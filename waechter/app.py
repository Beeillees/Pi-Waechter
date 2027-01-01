"""Herzstück: prüft reihum alle Geräte, merkt sich Ausfälle und schickt Meldungen."""
import logging
import os
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests

from . import __version__, checks, telegram
from .adguard import Standby
from .bluetooth import Bluetooth
from .homeassistant import HomeAssistant
from .settings import Settings, read_json, write_json
from .updates import Updates

log = logging.getLogger("waechter")
INTERVAL = 30           # Sekunden zwischen zwei Runden
KEEP_EVENTS = 500
QUEUE = 100


def sd_notify(message):
    """Meldet systemd, dass der Wächter lebt (WatchdogSec im Dienst)."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address[0] == "@":
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(message.encode(), address)
    except OSError:
        pass


def clock(ts):
    then = datetime.fromtimestamp(ts)
    return f"{then:%H:%M}" if then.date() == datetime.now().date() else f"{then:%d.%m. %H:%M}"


def length(seconds):
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {rest} min" if rest else f"{hours} h"
    return f"{hours // 24} Tage"


class App:
    def __init__(self, data_dir):
        self.version = __version__
        self.cfg = Settings(os.path.join(data_dir, "config.json"))
        self.state_path = os.path.join(data_dir, "state.json")
        self.state = {"events": [], "down": {}, "outbox": [], "quiet_until": 0} | read_json(self.state_path)
        self.lock = threading.RLock()
        self.results = {}         # Name -> {"error", "ms", "failing" (monotonic), "since" (Uhrzeit), "good"}
        self.offline_since = None     # der Wächter selbst hat kein Netz
        self.last_round = None
        self.tg_error = None
        self.started = time.time()
        self.wake, self.send_wake = threading.Event(), threading.Event()
        self.last_rssi = 0
        self.ha = HomeAssistant(self)
        self.bluetooth = Bluetooth(self)
        self.standby = Standby(self, data_dir)
        self.updates = Updates(self, data_dir)

    def start(self):
        checks.install_dns_fallback()
        self.ha.start()
        self.bluetooth.start()
        self.standby.start()
        self.updates.start()
        for target in (self._watch_loop, self._send_loop, self._pulse):
            threading.Thread(target=target, daemon=True, name=target.__name__).start()
        sd_notify("READY=1")
        self.event("start", "Der Wächter ist gestartet")

    def save(self):
        with self.lock:
            write_json(self.state_path, self.state)

    def event(self, kind, text, **more):
        with self.lock:
            self.state["events"].append({"time": time.time(), "kind": kind, "text": text, **more})
            del self.state["events"][:-KEEP_EVENTS]
            self.save()
        log.info(text)

    # --- Prüfen ---
    def _watch_loop(self):
        while True:
            try:
                self.round()
            except Exception:
                log.exception("Prüfrunde")
            self.wake.wait(INTERVAL)
            self.wake.clear()

    def round(self):
        targets = self.cfg.targets if self.cfg.role_watch else []
        with self.lock:
            names = {t["name"] for t in targets}
            for gone in set(self.results) - names:
                del self.results[gone]
            if set(self.state["down"]) - names:
                self.state["down"] = {k: v for k, v in self.state["down"].items() if k in names}
                self.save()
        if not checks.network_ok():
            self._offline()
            return
        self._online()
        if targets:
            with ThreadPoolExecutor(max_workers=8) as pool:
                found = dict(zip((t["name"] for t in targets), pool.map(checks.check, targets), strict=True))
            for t in targets:     # Gibt sich dieser Pi gerade selbst als AdGuard aus, ist das Original trotzdem weg
                if self.standby.active and self.standby.main_ip in re.split(r"[/:]+", t["address"]):
                    found[t["name"]] = ("Ersatz ist eingesprungen", None)
            # Bricht das eigene Netz mitten in der Runde weg, sagt das Ergebnis nichts über die Geräte
            if any(error for error, _ in found.values()) and not checks.network_ok():
                self._offline()
                return
            self.judge(targets, found)
        self.last_round = time.time()

    def _offline(self):
        with self.lock:
            if self.offline_since is None:
                self.offline_since = time.time()
                log.warning("Kein Netz: Die Fritzbox antwortet nicht")
            for r in self.results.values():      # die Zeit ohne eigenes Netz zählt nicht als Ausfall
                r["failing"] = None

    def _online(self):
        with self.lock:
            since, self.offline_since = self.offline_since, None
        if since and time.time() - since >= 60:
            text = (f"Der Wächter hatte {length(time.time() - since)} kein Netz ({clock(since)} bis "
                    f"{clock(time.time())}). Fritzbox oder WLAN war weg.")
            self.event("offline", text, start=since)
            if time.time() - since >= 15 * 60:
                self.notify(f"🟡 {text}")
        self.send_wake.set()

    def judge(self, targets, found):
        """Macht aus Fehlern Ausfälle: erst nach alert_after Minuten, alles Gleichzeitige in einer Meldung."""
        now, wall = time.monotonic(), time.time()
        limit = self.cfg.alert_after * 60
        no_internet = any(t["kind"] == "internet" and found[t["name"]][0] for t in targets)
        with self.lock:
            down, back = self.state["down"], []
            for t in targets:
                name, (error, ms) = t["name"], found[t["name"]]
                r = self.results.setdefault(name, {"failing": None, "since": None, "good": 0})
                if error and t["kind"] == "dns" and no_internet and name not in down:
                    r.update(error=None, ms=None, unknown=True, failing=None)   # ohne Internet nicht zu beurteilen
                    continue
                r.update(error=error, ms=ms, unknown=False)
                if error:
                    r["good"] = 0
                    if r["failing"] is None:
                        r["failing"] = now
                        r["since"] = down.get(name) or wall
                else:
                    r["good"] += 1
                    r["failing"] = None
                    if name in down and r["good"] >= 2:
                        back.append((name, down.pop(name)))
            late = [n for n, r in self.results.items()
                    if n not in down and r["failing"] is not None and now - r["failing"] >= limit]
            if late:
                # Was gleichzeitig ausfiel, gehört in dieselbe Meldung (z. B. Proxmox samt allen Containern)
                late = [t["name"] for t in targets if t["name"] in late or (
                    t["name"] not in down and self.results[t["name"]]["failing"] is not None
                    and now - self.results[t["name"]]["failing"] >= max(INTERVAL, limit - 2 * INTERVAL))]
                for n in late:
                    down[n] = self.results[n]["since"]
                self.save()
        if late:
            since = min(self.state["down"][n] for n in late)
            reason = f": {self.results[late[0]]['error']}" if len(late) == 1 else ""
            self.event("down", f"{', '.join(late)} nicht erreichbar seit {clock(since)}{reason}", names=late)
            self.notify(f"🔴 Nicht erreichbar seit {clock(since)}: {', '.join(late)}"
                        + (f"\n{reason[2:]}" if reason else ""), late)
        if back:
            names, since = [n for n, _ in back], min(s for _, s in back)
            text = f"{', '.join(names)} wieder da (weg von {clock(since)} bis {clock(wall)}, {length(wall - since)})"
            self.event("up", text, names=names, start=since)
            with self.lock:   # die Ausfallmeldung hängt noch? Dann reicht diese eine
                self.state["outbox"] = [i for i in self.state["outbox"]
                                        if not i.get("names") or set(i["names"]) - set(names)]
            self.notify(f"🟢 {text}")

    # --- Melden ---
    @property
    def quiet(self):
        return max(0, int(self.state["quiet_until"] - time.time()))

    def set_quiet(self, minutes):
        with self.lock:
            self.state["quiet_until"] = time.time() + minutes * 60 if minutes else 0
        self.event("quiet", f"Meldungen {minutes} Minuten pausiert" if minutes else "Meldungen wieder an")

    def notify(self, text, names=None):
        if self.quiet or not (self.cfg.tg_token and self.cfg.tg_chat):
            return
        with self.lock:
            self.state["outbox"].append({"text": f"{text}\n— {self.cfg.name}", "names": names or []})
            del self.state["outbox"][:-QUEUE]
            self.save()
        self.send_wake.set()

    def _send_loop(self):
        while True:
            self.send_wake.wait(60)
            self.send_wake.clear()
            while self.state["outbox"] and self.cfg.tg_token and self.cfg.tg_chat:
                item = self.state["outbox"][0]
                try:
                    telegram.send(self.cfg.tg_token, self.cfg.tg_chat, item["text"])
                    self.tg_error = None
                except (telegram.TelegramError, requests.RequestException, OSError) as e:
                    self.tg_error = telegram.explain(e)
                    log.warning("Senden fehlgeschlagen: %s", type(e).__name__)
                    if not (isinstance(e, telegram.TelegramError) and e.code in telegram.PERMANENT):
                        break       # später nochmal, die Meldung bleibt liegen
                with self.lock:
                    if item in self.state["outbox"]:
                        self.state["outbox"].remove(item)
                    self.save()

    # --- Bluetooth und Home Assistant ---
    def bluetooth_changed(self, was_near):
        bt = self.bluetooth
        if bt.near != was_near:
            self.event("near" if bt.near else "far", "Handy ganz nah" if bt.near else "Handy nicht mehr nah")
        self.ha.publish(self.ha_state())

    def ha_state(self):
        down = self.state["down"]
        out = {"alive": True, "wifi": self.wifi, "problem": bool(down), "down": (", ".join(down) or "nichts")[:250],
               "updates": bool(self.updates.count or self.updates.reboot), "news": self.updates.summary}
        if self.cfg.role_adguard:
            out["standby"] = self.standby.active
        if self.cfg.role_bluetooth:
            out |= {"near": self.bluetooth.near, "seen": self.bluetooth.seen, "rssi": self.rssi_slow}
        return out

    wifi = None
    rssi_slow = None

    def _pulse(self):
        """Jede Sekunde: Bluetooth altern lassen, Home Assistant versorgen, systemd beruhigen."""
        ticks = 0
        while True:
            try:
                self.bluetooth.update()
                if ticks % 10 == 0:       # Messwerte nur alle 10 s, sonst läuft die Datenbank voll
                    self.rssi_slow = self.bluetooth.rssi
                if ticks % 60 == 0:
                    self.wifi = checks.wifi_signal()
                self.ha.publish(self.ha_state())
                if ticks % 20 == 0 and (self.last_round is None or self.offline_since
                                        or time.time() - self.last_round < 600):
                    sd_notify("WATCHDOG=1")
            except Exception:
                log.exception("Takt")
            ticks += 1
            time.sleep(1)
