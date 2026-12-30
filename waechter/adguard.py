"""Ersatz-AdGuard: läuft mit, gleicht die Einstellungen ab und übernimmt bei Ausfall die Adresse des Haupt-AdGuard."""
import ipaddress
import json
import logging
import os
import random
import re
import socket
import struct
import subprocess
import threading
import time

import requests

from . import checks

log = logging.getLogger("adguard")
BINARY = os.environ.get("WAECHTER_ADGUARD", "/opt/waechter/adguard/AdGuardHome")
DNS_PORT = int(os.environ.get("WAECHTER_DNS_PORT", "53"))
LOCAL = "http://127.0.0.1:3085"
STEP = 5                # Sekunden zwischen zwei Blicken auf den Haupt-AdGuard
TAKE_AFTER = 25         # so lange muss er stumm sein, bevor der Ersatz einspringt
SYNC_EVERY, SYNC_RETRY = 3600, 300

CONFIG = """http:
  address: 127.0.0.1:3085
users: []
dns:
  bind_hosts: [0.0.0.0]
  port: {port}
  upstream_dns: [https://1.1.1.1/dns-query, https://9.9.9.9/dns-query]
  bootstrap_dns: [1.1.1.1, 9.9.9.9]
querylog:
  enabled: false
statistics:
  enabled: false
schema_version: 29
"""
# Was vom Haupt-AdGuard übernommen wird. Protokoll und Statistik bleiben aus, das schont die SD-Karte.
DNS_FIELDS = ("upstream_dns", "bootstrap_dns", "fallback_dns", "upstream_mode", "upstream_timeout",
              "local_ptr_upstreams", "use_private_ptr_resolvers", "resolve_clients", "ratelimit",
              "ratelimit_subnet_len_ipv4",
              "ratelimit_subnet_len_ipv6", "ratelimit_whitelist", "blocking_mode", "blocking_ipv4", "blocking_ipv6",
              "blocked_response_ttl", "edns_cs_enabled", "edns_cs_use_custom", "edns_cs_custom_ip", "dnssec_enabled",
              "disable_ipv6", "cache_enabled", "cache_size", "cache_ttl_min", "cache_ttl_max", "cache_optimistic")


class SyncError(Exception):
    pass


# --- Abgleich der Einstellungen ---
class Api:
    def __init__(self, url, auth=None):
        self.url, self.session = url.rstrip("/"), requests.Session()
        self.session.auth, self.session.verify = auth, False

    def __call__(self, method, path, data=None):
        r = self.session.request(method, f"{self.url}/control/{path}", json=data, timeout=(5, 60),
                                 allow_redirects=False)
        if r.status_code in (301, 302, 401, 403):
            raise SyncError("Benutzer oder Passwort vom Haupt-AdGuard stimmt nicht.")
        if r.status_code != 200:
            raise SyncError(f"AdGuard meldet Fehler {r.status_code} bei {path}: {r.text[:120].strip()}")
        try:
            return r.json()
        except ValueError:
            return None

    def get(self, path):
        return self("GET", path)


def sync(main, spare):
    """Bringt den Ersatz auf den Stand des Haupt-AdGuard, ändert dort aber nichts. Gibt nicht ladbare Listen zurück."""
    broken = []
    want, have = main.get("dns_info"), spare.get("dns_info")
    dns = {k: want[k] for k in DNS_FIELDS if k in want and want[k] != have.get(k)}
    if dns:
        if dns.get("blocking_mode") == "custom_ip" or {"blocking_ipv4", "blocking_ipv6"} & set(dns):
            dns |= {k: want[k] for k in ("blocking_mode", "blocking_ipv4", "blocking_ipv6")}
        if want.get("upstream_dns_file"):
            dns.pop("upstream_dns", None)     # Liste liegt als Datei auf dem Haupt-AdGuard, nicht auslesbar
        spare("POST", "dns_config", dns)

    want, have = main.get("filtering/status"), spare.get("filtering/status")
    if (want["enabled"], want["interval"]) != (have["enabled"], have["interval"]):
        spare("POST", "filtering/config", {"enabled": want["enabled"], "interval": want["interval"]})
    for key, white in (("filters", False), ("whitelist_filters", True)):
        # Eigene Dateien als Liste kann der Ersatz nicht lesen
        new = {f["url"]: f for f in want[key] or [] if f["url"].startswith(("http://", "https://"))}
        old = {f["url"]: f for f in have[key] or []}
        for url in old.keys() - new.keys():
            spare("POST", "filtering/remove_url", {"url": url, "whitelist": white})
        for url in list(new.keys() - old.keys()):
            try:
                spare("POST", "filtering/add_url", {"url": url, "name": new[url]["name"], "whitelist": white})
            except SyncError:           # eine kaputte Liste darf den Rest nicht aufhalten
                broken.append(new.pop(url)["name"])
                continue
            old[url] = {"name": new[url]["name"], "enabled": True}
        for url, f in new.items():
            if (f["name"], f["enabled"]) != (old[url]["name"], old[url]["enabled"]):
                spare("POST", "filtering/set_url", {"url": url, "whitelist": white, "data": {
                    "url": url, "name": f["name"], "enabled": f["enabled"]}})
    if (want["user_rules"] or []) != (have["user_rules"] or []):
        spare("POST", "filtering/set_rules", {"rules": want["user_rules"] or []})

    def keyed(items):
        return {json.dumps(i, sort_keys=True): i for i in items or []}
    new, old = keyed(main.get("rewrite/list")), keyed(spare.get("rewrite/list"))
    for k in old.keys() - new.keys():
        spare("POST", "rewrite/delete", old[k])
    for k in new.keys() - old.keys():
        spare("POST", "rewrite/add", new[k])

    new = {c["name"]: c for c in main.get("clients")["clients"] or []}
    old = {c["name"]: c for c in spare.get("clients")["clients"] or []}
    for name in old.keys() - new.keys():
        spare("POST", "clients/delete", {"name": name})
    for name, c in new.items():
        if name not in old:
            spare("POST", "clients/add", c)
        elif c != old[name]:
            spare("POST", "clients/update", {"name": name, "data": c})

    for read, method, write in (("blocked_services/get", "PUT", "blocked_services/update"),
                                ("safesearch/status", "PUT", "safesearch/settings"),
                                ("rewrite/settings", "PUT", "rewrite/settings/update"),
                                ("access/list", "POST", "access/set")):
        want = main.get(read)
        if want != spare.get(read):
            spare(method, write, {k: [] if v is None else v for k, v in want.items()})
    for part in ("safebrowsing", "parental"):
        want = main.get(f"{part}/status")["enabled"]
        if want != spare.get(f"{part}/status")["enabled"]:
            spare("POST", f"{part}/{'enable' if want else 'disable'}")
    return broken


# --- Netz ---
def interface():
    """Karte, über die es zur Fritzbox geht."""
    with open("/proc/net/route", encoding="ascii") as f:
        routes = [line.split() for line in f][1:]
    found = min((r for r in routes if r[1] == "00000000"), key=lambda r: int(r[6]), default=None)
    return found and found[0]


def ip_tool(*args):
    return subprocess.run(["ip", *args], capture_output=True, text=True, timeout=10)


def addresses(card):
    data = json.loads(ip_tool("-4", "-j", "addr", "show", "dev", card).stdout or "[]")
    return [(a["local"], a["prefixlen"]) for d in data for a in d.get("addr_info", [])]


def mac_of(card):
    with open(f"/sys/class/net/{card}/address", encoding="ascii") as f:
        return bytes.fromhex(f.read().strip().replace(":", ""))


def arp_packet(own, op, sender_mac, sender_ip, target_ip):
    return (b"\xff" * 6 + own + struct.pack("!HHHBBH", 0x0806, 1, 0x0800, 6, 4, op) + sender_mac
            + socket.inet_aton(sender_ip) + (b"\0" * 6 if op == 1 else b"\xff" * 6) + socket.inet_aton(target_ip))


def who_has(card, address, wait=1.0):
    """Fragt ins Netz, ob ein ANDERES Gerät diese Adresse benutzt. Gibt dessen MAC oder None zurück."""
    own = mac_of(card)
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806)) as s:
        s.bind((card, 0x0806))
        for _ in range(2):
            s.send(arp_packet(own, 1, own, "0.0.0.0", address))
            end = time.monotonic() + wait
            while (left := end - time.monotonic()) > 0:
                s.settimeout(left)
                try:
                    data = s.recv(100)
                except TimeoutError:
                    break
                if (len(data) >= 42 and data[12:14] == b"\x08\x06" and data[28:32] == socket.inet_aton(address)
                        and data[22:28] != own):
                    return data[22:28]
    return None


def announce(card, address, mac=None):
    """Sagt allen im Netz sofort, unter welcher MAC die Adresse jetzt zu finden ist."""
    own = mac_of(card)
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806)) as s:
        s.bind((card, 0x0806))
        for n in range(3):
            for op in (1, 2):
                s.send(arp_packet(own, op, mac or own, address, address))
            if n < 2:
                time.sleep(0.3)


def answers(server, port=53):
    """Lebt der DNS-Server? „localhost“ beantwortet AdGuard auch ohne Internet."""
    for name in ("localhost", "example.com"):
        try:
            checks.dns_query(server, name, timeout=2, port=port)
            return True
        except (OSError, struct.error, IndexError):
            pass
    return False


class Standby:
    def __init__(self, app, data_dir):
        self.app = app
        self.dir = os.path.join(data_dir, "adguard")
        self.process = None
        self.active_since = None
        self.taken = None              # (Karte, Adresse), solange übernommen
        self.silent_since = None
        self.main_ok = None
        self.note = self.error = None
        self.next_sync = 0
        self.lock = threading.Lock()
        self.wait = TAKE_AFTER + random.uniform(0, 5)     # zwei Ersatz-Pis sollen nicht gleichzeitig zugreifen

    @property
    def main_ip(self):
        return re.sub(r"^https?://|[:/].*$", "", self.app.cfg.ag_url)

    @property
    def active(self):
        return self.taken is not None

    @property
    def installed(self):
        return os.access(BINARY, os.X_OK)

    @property
    def synced(self):
        return self.app.state.get("ag_synced")

    def start(self):
        self._cleanup()
        threading.Thread(target=self._loop, daemon=True, name="adguard").start()

    def _cleanup(self):
        """Nach einem Absturz kann die übernommene Adresse noch an der Karte hängen."""
        try:
            card = interface()
            if self.main_ip and card and (self.main_ip, 32) in addresses(card):
                ip_tool("addr", "del", f"{self.main_ip}/32", "dev", card)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass

    def _loop(self):
        while True:
            try:
                with self.lock:
                    self.step()
            except Exception as e:
                log.exception("Ersatz-AdGuard")
                self.error = f"Unerwarteter Fehler ({type(e).__name__}). Details stehen im Log."
            time.sleep(STEP)

    def stop(self):
        with self.lock:
            self.release("Der Wächter wird beendet")
            self._stop_process()

    # --- eigener AdGuard ---
    def _start_process(self):
        os.makedirs(self.dir, exist_ok=True)
        path = os.path.join(self.dir, "AdGuardHome.yaml")
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write(CONFIG.format(port=DNS_PORT))
            self.next_sync = 0
        self.process = subprocess.Popen([BINARY, "-c", path, "-w", self.dir, "--no-check-update"],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log.info("Ersatz-AdGuard gestartet")

    def _stop_process(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(8)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None

    def reset(self):
        """Nach geänderten Einstellungen: Adresse zurückgeben und neu abgleichen."""
        with self.lock:
            self.release("Einstellungen geändert")
            self.next_sync, self.silent_since, self.main_ok = 0, None, None

    # --- Takt ---
    def step(self):
        if not self.app.cfg.role_adguard:
            self.release("Aufgabe ausgeschaltet")
            self._stop_process()
            self.error = self.note = self.main_ok = self.silent_since = None
            return
        if not self.installed:
            self.error = "AdGuard ist auf diesem Pi nicht installiert. Führe auf dem Pi „sudo waechter-update“ aus."
            return
        if self.process is None or self.process.poll() is not None:
            self.release("Der Ersatz-AdGuard ist abgestürzt")
            self._start_process()
            time.sleep(3)
        own_ok = answers("127.0.0.1", DNS_PORT)
        self.error = None if own_ok else ("Der Ersatz-AdGuard antwortet nicht. Läuft auf diesem Pi noch ein anderer "
                                          "DNS-Server?")
        if self.active:
            self._hold(own_ok)
        else:
            self._watch(own_ok)
        if own_ok and self.main_ok and not self.active and time.monotonic() >= self.next_sync:
            self._sync()

    def _watch(self, own_ok):
        self.main_ok = answers(self.main_ip)
        if self.main_ok:
            self.silent_since = self.note = None
            return
        now = time.monotonic()
        if self.silent_since is None:
            self.silent_since = now
        if now - self.silent_since < self.wait or not own_ok:
            return
        if not checks.network_ok():
            self.silent_since = None       # eigenes Netz weg: nichts übernehmen
            return
        card = interface()
        nets = [ipaddress.ip_network(f"{a}/{p}", strict=False) for a, p in addresses(card)]
        if not any(ipaddress.ip_address(self.main_ip) in n for n in nets):
            self.note = "Der Haupt-AdGuard liegt in einem anderen Netz, da kann der Ersatz nicht einspringen."
            return
        if who_has(card, self.main_ip):
            self.note = ("Der Haupt-AdGuard ist eingeschaltet, antwortet aber nicht. Solange er seine Adresse behält, "
                         "kann der Ersatz nicht einspringen. Starte ihn neu.")
            return
        done = ip_tool("addr", "replace", f"{self.main_ip}/32", "dev", card)
        if done.returncode:
            self.note = f"Adresse nicht übernommen: {done.stderr.strip()}"
            log.error(self.note)
            return
        self.taken, self.active_since, self.note = (card, self.main_ip), time.time(), None
        announce(card, self.main_ip)
        self.app.event("standby", "Haupt-AdGuard ist weg. Der Ersatz hat übernommen")
        self.app.notify("🟡 AdGuard ist weg. Der Ersatz hat übernommen, Internet und Werbeblocker laufen weiter.")

    def _hold(self, own_ok):
        self.main_ok = False
        card, address = self.taken
        if not own_ok:
            self.release("Der Ersatz antwortet selbst nicht")
            return
        mac = who_has(card, address)
        if mac:
            self.release("Der Haupt-AdGuard ist wieder da", mac)
            self.app.notify("🟢 Der Haupt-AdGuard ist wieder da und hat übernommen.")
        elif (address, 32) not in addresses(card):       # z. B. nach neuer Adresse von der Fritzbox
            ip_tool("addr", "replace", f"{address}/32", "dev", card)
            announce(card, address)

    def release(self, why, mac=None):
        if not self.taken:
            return
        card, address = self.taken
        ip_tool("addr", "del", f"{address}/32", "dev", card)
        self.taken = self.active_since = self.silent_since = None
        if mac:
            try:
                announce(card, address, mac)
            except OSError as e:
                log.warning("Rückgabe nicht angesagt: %s", e)
        self.app.event("standby", f"{why}. Der Ersatz hat die Adresse zurückgegeben")

    def _sync(self):
        cfg = self.app.cfg
        if not cfg.ag_user or not cfg.ag_password:
            self.app.state["ag_error"] = "Trage den Zugang zum Haupt-AdGuard ein, dann holt der Ersatz dessen Listen."
            self.next_sync = time.monotonic() + STEP
            return
        try:
            broken = sync(Api(cfg.ag_url, (cfg.ag_user, cfg.ag_password)), Api(LOCAL))
            first = not self.synced
            self.app.state.update(ag_synced=time.time(), ag_error=(
                f"Diese Listen ließen sich nicht laden: {', '.join(broken)}" if broken else None))
            self.app.save()
            self.next_sync = time.monotonic() + SYNC_EVERY
            if first:
                self.app.event("standby", "Einstellungen vom Haupt-AdGuard übernommen")
        except (SyncError, requests.RequestException, KeyError, TypeError) as e:
            text = str(e) if isinstance(e, SyncError) else f"Abgleich ging schief ({type(e).__name__})."
            if self.app.state.get("ag_error") != text:
                log.warning("Abgleich: %s", text)
            self.app.state["ag_error"] = text
            self.next_sync = time.monotonic() + SYNC_RETRY

    def status(self):
        return {"on": self.app.cfg.role_adguard, "installed": self.installed, "active": self.active_since,
                "running": bool(self.process and self.process.poll() is None), "main_ok": self.main_ok,
                "main": self.main_ip, "synced": self.synced, "note": self.note,
                "error": self.error or self.app.state.get("ag_error")}
