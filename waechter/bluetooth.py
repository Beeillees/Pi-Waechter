"""Bluetooth: hört auf das Signal (iBeacon), das die Home-Assistant-App vom Handy sendet."""
import asyncio
import logging
import statistics
import threading
import time
import uuid
from collections import deque

log = logging.getLogger("bluetooth")
WINDOW = 8          # Sekunden, über die gemittelt wird
NEAR_COUNT = 3      # so viele Signale im Fenster, bevor „nah“ gilt
NEAR_GONE = 20      # so lange ohne Signal, dann nicht mehr nah
SEEN_GONE = 60      # so lange ohne Signal, dann nicht mehr da
HYSTERESIS = 8      # dB, damit „nah“ nicht flattert


def parse_ibeacon(data):
    """Herstellerdaten von Apple (0x004C) -> UUID oder None."""
    return str(uuid.UUID(bytes=bytes(data[2:18]))) if data and len(data) >= 23 and data[:2] == b"\x02\x15" else None


class Bluetooth:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.signals = {}         # UUID -> letzte (Zeit, dBm)
        self.near = self.seen = False
        self.error = None
        self.scanning = False

    def start(self):
        threading.Thread(target=lambda: asyncio.run(self._run()), daemon=True, name="bluetooth").start()

    async def _run(self):
        while True:
            if not self.app.cfg.role_bluetooth:
                self.scanning, self.error = False, None
                await asyncio.sleep(2)
                continue
            try:
                from bleak import BleakScanner

                async with BleakScanner(detection_callback=self._found):
                    self.scanning, self.error = True, None
                    log.info("Bluetooth-Empfang läuft")
                    started = time.monotonic()
                    # alle 30 min neu starten: BlueZ hört nach langer Laufzeit manchmal still auf
                    while self.app.cfg.role_bluetooth and time.monotonic() - started < 1800:
                        await asyncio.sleep(2)
            except Exception as e:
                self.scanning = False
                text = str(e) or type(e).__name__
                if self.error is None:
                    log.warning("Bluetooth geht nicht: %s", text)
                self.error = "Bluetooth ist auf diesem Gerät nicht verfügbar oder ausgeschaltet."
                await asyncio.sleep(15)

    def _found(self, device, adv):
        beacon = parse_ibeacon(adv.manufacturer_data.get(0x004C))
        if beacon:
            self.heard(beacon, adv.rssi)

    def heard(self, beacon, rssi):
        now = time.monotonic()
        with self.lock:
            if beacon not in self.signals and len(self.signals) >= 50:
                self.signals.pop(min(self.signals, key=lambda k: self.signals[k][-1][0]))
            self.signals.setdefault(beacon, deque(maxlen=20)).append((now, rssi))
        if beacon == self.app.cfg.bt_uuid:
            self.update()

    def _recent(self, seconds):
        limit = time.monotonic() - seconds
        with self.lock:
            return [r for t, r in self.signals.get(self.app.cfg.bt_uuid, ()) if t >= limit]

    @property
    def rssi(self):
        values = self._recent(WINDOW)
        return round(statistics.median(values)) if values else None

    def update(self):
        """Wird bei jedem Signal und jede Sekunde aufgerufen. Gibt True zurück, wenn sich etwas geändert hat."""
        before = (self.near, self.seen)
        on = self.app.cfg.role_bluetooth
        values = self._recent(WINDOW)
        level = statistics.median(values) if values else None
        limit = self.app.cfg.bt_near
        if self.near:
            self.near = on and bool(self._recent(NEAR_GONE)) and (level is None or level >= limit - HYSTERESIS)
        else:
            self.near = on and len(values) >= NEAR_COUNT and level >= limit
        self.seen = on and bool(self._recent(SEEN_GONE))
        if before != (self.near, self.seen):
            self.app.bluetooth_changed(before[0])
            return True
        return False

    def around(self):
        """Alle Sender der letzten Minute, stärkster zuerst: hilft beim Einrichten."""
        limit = time.monotonic() - 60
        with self.lock:
            found = [(k, v[-1][1]) for k, v in self.signals.items() if v[-1][0] >= limit]
        return [{"uuid": k, "rssi": r} for k, r in sorted(found, key=lambda x: -x[1])]
