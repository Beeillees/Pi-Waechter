"""Legt den Wächter über MQTT als Gerät in Home Assistant an."""
import json
import logging
import re
import threading

import paho.mqtt.client as mqtt

log = logging.getLogger("homeassistant")


def slug(text):
    for a, b in (("ä", "a"), ("ö", "o"), ("ü", "u"), ("ß", "ss")):
        text = text.lower().replace(a, b)
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_") or "waechter"


class HomeAssistant:
    def __init__(self, app):
        self.app = app
        self.base = f"waechter/{app.cfg.data['node_id']}"
        self.client = None
        self.lock = threading.Lock()
        self.connected = False
        self.error = None
        self.last = None

    def start(self):
        """Verbindet neu, z. B. nach geänderten Einstellungen."""
        self.stop()
        with self.lock:
            cfg = self.app.cfg
            self.connected, self.error, self.last = False, None, None
            if not cfg.mqtt_host:
                return
            c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.base.replace("/", "-"))
            if cfg.mqtt_user:
                c.username_pw_set(cfg.mqtt_user, cfg.mqtt_password or None)
            c.will_set(f"{self.base}/availability", "offline", qos=1, retain=True)
            c.reconnect_delay_set(2, 60)
            c.on_connect, c.on_disconnect, c.on_message = self._on_connect, self._on_disconnect, self._on_message
            c.on_connect_fail = self._on_connect_fail
            self.client = c
            c.connect_async(cfg.mqtt_host, cfg.mqtt_port, keepalive=30)
            c.loop_start()

    def stop(self):
        with self.lock:
            c, self.client = self.client, None
            if c:
                if self.connected:
                    c.publish(f"{self.base}/availability", "offline", qos=1, retain=True).wait_for_publish(2)
                c.disconnect()
                c.loop_stop()

    def _on_connect(self, client, userdata, flags, reason, properties):
        if reason.is_failure:
            self.connected = False
            self.error = ("Benutzer oder Passwort stimmt nicht." if reason.value in (134, 135)
                          else f"Abgelehnt: {reason}")
            return
        self.connected, self.error = True, None
        client.subscribe("homeassistant/status")
        self.announce()
        log.info("Mit Home Assistant verbunden")

    def _on_connect_fail(self, client, userdata):
        self.connected = False
        self.error = "Der MQTT-Broker ist nicht erreichbar."

    def _on_disconnect(self, client, userdata, flags, reason, properties):
        self.connected = False

    def _on_message(self, client, userdata, msg):
        if msg.payload == b"online":
            self.announce()

    def announce(self):
        c, cfg = self.client, self.app.cfg
        if not c or not self.connected:
            return
        node = cfg.data["node_id"]
        prefix = slug(cfg.name)

        def item(on, platform, key, name, **extra):
            if not on:
                return {"p": platform}   # so entfernt Home Assistant die Entität wieder
            return dict({"p": platform, "name": name, "unique_id": f"waechter_{node}_{key}",
                         "default_entity_id": f"{platform}.{prefix}_{key}", "state_topic": f"{self.base}/state",
                         "value_template": "{{ value_json." + key + " }}"}, **extra)
        bt, signal = cfg.role_bluetooth, {"device_class": "signal_strength", "unit_of_measurement": "dBm",
                                          "state_class": "measurement"}
        payload = {
            "device": {"identifiers": [f"waechter_{node}"], "name": cfg.name, "manufacturer": "Bruno",
                       "model": "Wächter", "sw_version": self.app.version},
            "origin": {"name": "waechter"},
            "availability": [{"topic": f"{self.base}/availability"}],
            "components": {
                "alive": item(True, "binary_sensor", "alive", "Läuft", device_class="running",
                              entity_category="diagnostic"),
                "problem": item(cfg.role_watch, "binary_sensor", "problem", "Ausfall", device_class="problem"),
                "down": item(cfg.role_watch, "sensor", "down", "Nicht erreichbar", icon="mdi:lan-disconnect"),
                "updates": item(True, "binary_sensor", "updates", "Updates", device_class="update",
                                entity_category="diagnostic"),
                "news": item(True, "sensor", "news", "Verfügbare Updates", icon="mdi:package-up",
                             entity_category="diagnostic"),
                "wifi": item(True, "sensor", "wifi", "WLAN-Signal", entity_category="diagnostic", **signal),
                "standby": item(cfg.role_adguard, "binary_sensor", "standby", "Ersatz-AdGuard springt ein",
                                icon="mdi:shield-refresh"),
                "near": item(bt, "binary_sensor", "near", "Handy ganz nah", icon="mdi:cellphone-marker"),
                "seen": item(bt, "binary_sensor", "seen", "Handy in Reichweite", icon="mdi:bluetooth"),
                "rssi": item(bt, "sensor", "rssi", "Handy-Signal", **signal),
            },
        }
        self.last = None
        c.publish(f"homeassistant/device/waechter_{node}/config", json.dumps(payload), qos=1, retain=True)
        c.publish(f"{self.base}/availability", "online", qos=1, retain=True)
        self.publish(self.app.ha_state())

    def publish(self, state):
        c = self.client
        if c and self.connected and state != self.last:
            out = {k: ("ON" if v else "OFF") if isinstance(v, bool) else v for k, v in state.items()}
            c.publish(f"{self.base}/state", json.dumps(out), qos=1, retain=True)
            self.last = state
