"""Updates: nachsehen darf der Wächter selbst, einspielen macht ein eigener Dienst mit root-Rechten.

Der Wächter legt nur eine Datei mit einem festen Wort ab, install/updater.sh erledigt den Rest."""
import json
import logging
import os
import platform
import re
import subprocess
import threading
import time
from datetime import datetime, timedelta

import requests

from . import __version__

log = logging.getLogger("updates")
RAW = "https://raw.githubusercontent.com/Beeillees/Pi-Waechter/main/waechter/__init__.py"
SUMS = "https://github.com/AdguardTeam/AdGuardHome/releases/latest/download/checksums.txt"
ADGUARD_VERSION = "/opt/waechter/adguard/version"
RUN = os.environ.get("WAECHTER_RUN", "/run/waechter-update")
JOBS = ("suchen", "waechter", "system", "alles", "neustart")
EVERY = 6 * 3600


def numbers(version):
    return [int(n) for n in re.findall(r"\d+", version)]


def reboot_needed():
    """Neuer Kernel installiert, aber noch der alte im Einsatz?"""
    if os.path.exists("/run/reboot-required"):
        return True
    running = platform.release()
    flavour = re.sub(r"^[\d.]+", "", running)      # z. B. +rpt-rpi-v8: nur gleiche Bauart vergleichen
    try:
        same = [m for m in os.listdir("/lib/modules") if re.sub(r"^[\d.]+", "", m) == flavour]
    except OSError:
        return False
    return bool(same) and max(same, key=numbers) != running and numbers(max(same, key=numbers)) > numbers(running)


def system_packages():
    """Namen der Pakete, für die es Neues gibt, und wie viele davon Sicherheitsupdates sind."""
    out = subprocess.run(["apt-get", "-s", "-q", "-o", "Debug::NoLocking=true", "upgrade", "--with-new-pkgs"],
                         capture_output=True, text=True, timeout=180, env={**os.environ, "LC_ALL": "C"})
    if out.returncode:
        raise OSError("apt-get")
    lines = [line for line in out.stdout.splitlines() if line.startswith("Inst ")]
    return [line.split()[1] for line in lines], sum("security" in line.lower() for line in lines)


def due(at, now):
    """Der Tag, dessen Update jetzt dran ist, sonst None. Eine verpasste Uhrzeit wird eine Stunde lang nachgeholt."""
    start = now.replace(hour=int(at[:2]), minute=int(at[3:]), second=0, microsecond=0)
    if start > now:
        start -= timedelta(days=1)
    return start.strftime("%Y-%m-%d") if now - start < timedelta(hours=1) else None


class Updates:
    def __init__(self, app, data_dir):
        self.app = app
        self.request = os.path.join(data_dir, "update-auftrag")
        self.latest, self.adguard, self.packages, self.security = None, False, [], 0
        self.reboot = False
        self.checked = self.error = None
        self.wake = threading.Event()
        self.searching = None      # Beginn der täglichen Suche

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="updates").start()

    @property
    def possible(self):
        return os.path.isdir(RUN)          # legt der Dienst waechter-updater an

    @property
    def newer(self):
        return self.latest if self.latest and numbers(self.latest) > numbers(__version__) else None

    @property
    def count(self):
        return bool(self.newer) + bool(self.adguard) + bool(self.packages)

    @property
    def summary(self):
        """Alles Offene in einer Zeile, für Home Assistant."""
        n = len(self.packages)
        return ", ".join(filter(None, [
            self.newer and f"Wächter {self.newer}", self.adguard and "AdGuard",
            n and f"Betriebssystem ({n} {'Paket' if n == 1 else 'Pakete'})",
            self.reboot and "Neustart nötig"])) or "nichts"

    def job(self):
        """Was der Updater gerade macht oder zuletzt gemacht hat."""
        try:
            with open(os.path.join(RUN, "status.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def log_lines(self):
        try:
            with open(os.path.join(RUN, "log"), encoding="utf-8", errors="replace") as f:
                return [line.rstrip() for line in f][-200:]
        except OSError:
            return []

    @property
    def busy(self):
        job = self.job() or {}
        return self._waiting() or (job.get("state") == "running" and time.time() - job["started"] < 3 * 3600)

    def _waiting(self):
        """Liegt ein frischer Auftrag da? Holt ihn niemand ab, soll die Seite nicht ewig warten."""
        try:
            return time.time() - os.path.getmtime(self.request) < 60
        except OSError:
            return False

    def open_job(self):
        """Passender Auftrag für alles, was offen ist, und die Namen dazu."""
        own = bool(self.newer or self.adguard)
        names = [n for n in (self.newer and f"Wächter {self.newer}", self.adguard and "AdGuard",
                             self.packages and "Betriebssystem") if n]
        return ("alles" if own and self.packages else "waechter" if own else "system" if self.packages else None,
                ", ".join(names))

    def order(self, what, text=None):
        with open(self.request, "w", encoding="ascii") as f:
            f.write(what + "\n")
        self.app.event("update", text or {"suchen": "Suche nach Updates", "waechter": "Update des Wächters gestartet",
                                  "system": "Update des Betriebssystems gestartet", "alles": "Alle Updates gestartet",
                                  "neustart": "Neustart des Pi angefordert"}[what])

    def _loop(self):
        finished, due = None, 0
        while True:
            done = (self.job() or {}).get("finished")
            if time.monotonic() >= due or (done and done != finished):
                finished, due = done, time.monotonic() + EVERY
                self.check()
            try:
                self._auto()
            except Exception:
                log.exception("Automatisches Update")
            self.wake.wait(5)
            self.wake.clear()

    def _auto(self):
        """Einmal am Tag: erst suchen, dann einspielen. Der Stand liegt in state.json, weil das Update neu startet."""
        state, cfg, job = self.app.state, self.app.cfg, self.job() or {}
        run = state.get("auto_run")
        if run:
            if job.get("job") == run["job"] and (job.get("finished") or 0) >= run["time"]:
                state["auto_run"] = None
                if job["state"] == "failed":
                    self.app.event("update", f"Automatisches Update fehlgeschlagen: {job['text']}")
                    self.app.notify(f"🟡 Automatisches Update fehlgeschlagen. {job['text']}.")
                else:
                    self.app.event("update", "Automatisches Update fertig")
            elif time.time() - run["time"] > 4 * 3600:
                state["auto_run"] = None
                self.app.save()
            return
        if not cfg.auto_update or not self.possible or self.busy or self.app.standby.active:
            return
        if self.searching:
            if job.get("job") == "suchen" and (job.get("finished") or 0) >= self.searching:
                self.searching = None
                self.check()
                what, names = self.open_job()
                if what:
                    state["auto_run"] = {"time": int(time.time()), "job": what}
                    self.app.save()
                    self.order(what, f"Automatisches Update gestartet: {names}")
            elif time.time() - self.searching > 1800:
                self.searching = None
            return
        day = due(cfg.auto_time, datetime.now())
        if day and state.get("auto_day") != day:
            state["auto_day"] = day
            self.app.save()
            self.searching = int(time.time())
            self.order("suchen", "Tägliche Suche nach Updates")

    def check(self):
        problems = []
        try:
            r = requests.get(RAW, timeout=20)
            r.raise_for_status()
            found = re.search(r'__version__ = "([\d.]+)"', r.text)
            self.latest = found and found[1]
            with open(ADGUARD_VERSION, encoding="ascii") as f:
                have = f.read().strip()
            r = requests.get(SUMS, timeout=20)
            r.raise_for_status()
            self.adguard = have not in r.text
        except FileNotFoundError:
            self.adguard = False
        except (requests.RequestException, OSError):
            problems.append("GitHub war nicht erreichbar.")
        try:
            self.packages, self.security = system_packages()
        except (OSError, subprocess.SubprocessError):
            problems.append("Die Paketliste des Betriebssystems ließ sich nicht lesen.")
        self.reboot = reboot_needed()
        self.checked, self.error = time.time(), " ".join(problems) or None

    def status(self):
        return {"possible": self.possible, "version": __version__, "newer": self.newer, "adguard": self.adguard,
                "packages": self.packages, "security": self.security, "reboot": self.reboot, "checked": self.checked,
                "error": self.error, "busy": self.busy, "auto": self.app.cfg.auto_update,
                "auto_time": self.app.cfg.auto_time, "job": self.job(), "count": self.count}
