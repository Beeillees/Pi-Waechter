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


class Updates:
    def __init__(self, app, data_dir):
        self.app = app
        self.request = os.path.join(data_dir, "update-auftrag")
        self.latest, self.adguard, self.packages, self.security = None, False, [], 0
        self.reboot = False
        self.checked = self.error = None
        self.wake = threading.Event()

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

    def order(self, what):
        with open(self.request, "w", encoding="ascii") as f:
            f.write(what + "\n")
        self.app.event("update", {"suchen": "Suche nach Updates", "waechter": "Update des Wächters gestartet",
                                  "system": "Update des Betriebssystems gestartet", "alles": "Alle Updates gestartet",
                                  "neustart": "Neustart des Pi angefordert"}[what])

    def _loop(self):
        finished, due = None, 0
        while True:
            done = (self.job() or {}).get("finished")
            if time.monotonic() >= due or (done and done != finished):
                finished, due = done, time.monotonic() + EVERY
                self.check()
            self.wake.wait(5)
            self.wake.clear()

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
                "error": self.error, "busy": self.busy, "job": self.job(), "count": self.count}
