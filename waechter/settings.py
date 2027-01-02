"""Einstellungen und Zustand als JSON. Beides wird atomar geschrieben."""
import json
import os
import re
import secrets
import threading

from werkzeug.security import check_password_hash, generate_password_hash


def write_json(path, data):
    tmp = f"{path}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except ValueError:
        os.replace(path, f"{path}.defekt")   # nicht starten zu können wäre schlimmer
        return {}


HOST = r"[A-Za-z0-9]([A-Za-z0-9.-]{0,252})"
# Art: (Prüfung der Adresse, was dort stehen muss)
KINDS = {
    "http": (rf"https?://{HOST}(:\d{{1,5}})?(/[^\s]{{0,300}})?", "http://Adresse:Port"),
    "tcp": (rf"{HOST}:\d{{1,5}}", "Adresse:Port"),
    "dns": (HOST, "nur die Adresse"),
    "ping": (HOST, "nur die Adresse"),
    "internet": ("", "leer lassen"),
}
DEFAULT_TARGETS = [
    {"name": "Internet", "kind": "internet", "address": ""},
    {"name": "Proxmox", "kind": "tcp", "address": "192.168.178.121:8006"},
    {"name": "Home Assistant", "kind": "http", "address": "https://192.168.178.107:8123"},
    {"name": "AdGuard", "kind": "dns", "address": "192.168.178.5"},
    {"name": "hosec", "kind": "http", "address": "http://192.168.178.72:8080"},
]

# Name: (Standardwert, Prüfung). Zahlen: (min, max), Texte: Regex, Schalter: None.
FIELDS = {
    "name": ("Wächter", r"[^\r\n<>&]{1,40}"),
    "role_watch": (True, None),
    "role_bluetooth": (False, None),
    "role_adguard": (False, None),
    "alert_after": (3, (1, 120)),
    "tg_token": ("", r"(\d+:[\w-]{20,})?"),
    "tg_chat": ("", r"(-?\d{1,20})?"),
    "mqtt_host": ("", r"[\w.:-]{0,253}"),
    "mqtt_port": (1883, (1, 65535)),
    "mqtt_user": ("", r"[^\r\n]{0,128}"),
    "mqtt_password": ("", r"[^\r\n]{0,256}"),
    "bt_uuid": ("", r"([0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12})?"),
    "bt_near": (-65, (-100, -20)),
    "ag_url": ("http://192.168.178.5", r"https?://((25[0-5]|2[0-4]\d|1?\d?\d)(\.(?!:|/|$)|(?=:|/|$))){4}(:\d{1,5})?/?"),
    "ag_user": ("", r"[^\r\n]{0,128}"),
    "ag_password": ("", r"[^\r\n]{0,256}"),
    "auto_update": (False, None),
    "auto_time": ("04:30", r"([01]\d|2[0-3]):[0-5]\d"),
}
SECRETS = ("tg_token", "mqtt_password", "ag_password")


def check_targets(value):
    if not isinstance(value, list) or len(value) > 30:
        raise ValueError("Höchstens 30 Geräte.")
    out, seen = [], set()
    for item in value:
        item = item if isinstance(item, dict) else {}
        name, kind = str(item.get("name", "")).strip(), item.get("kind")
        address = str(item.get("address", "")).strip()
        if not re.fullmatch(r"[^\r\n<>&]{1,40}", name):
            raise ValueError("Jedes Gerät braucht einen Namen ohne < > &.")
        if name.lower() in seen:
            raise ValueError(f"„{name}“ gibt es doppelt.")
        if kind not in KINDS:
            raise ValueError(f"{name}: Diese Art gibt es nicht.")
        pattern, hint = KINDS[kind]
        if kind == "internet":
            address = ""
        if not re.fullmatch(pattern, address):
            raise ValueError(f"{name}: Als Adresse gehört hier {hint} hin.")
        port = re.search(r":(\d+)(/|$)", address.split("//")[-1])
        if port and not 1 <= int(port[1]) <= 65535:
            raise ValueError(f"{name}: Der Port muss zwischen 1 und 65535 liegen.")
        seen.add(name.lower())
        out.append({"name": name, "kind": kind, "address": address})
    return out


class Settings:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.data = read_json(path)
        if "secret_key" not in self.data or "node_id" not in self.data:
            self.data.setdefault("secret_key", secrets.token_hex(32))
            self.data.setdefault("node_id", secrets.token_hex(3))
            write_json(self.path, self.data)

    def __getattr__(self, name):
        if name in FIELDS:
            return self.data.get(name, FIELDS[name][0])
        raise AttributeError(name)

    @property
    def targets(self):
        return self.data.get("targets", DEFAULT_TARGETS)

    @staticmethod
    def check(name, value):
        default, rule = FIELDS[name]
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise ValueError("An oder aus.")
        elif isinstance(default, int):
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ValueError("Bitte eine ganze Zahl eintragen.") from None
            if not rule[0] <= value <= rule[1]:
                raise ValueError(f"Erlaubt sind {rule[0]} bis {rule[1]}.")
        else:
            value = str(value or "").strip()
            if name == "bt_uuid" and value:
                raw = re.sub(r"[^0-9a-f]", "", value.lower())
                value = "-".join((raw[:8], raw[8:12], raw[12:16], raw[16:20], raw[20:]))
            if not re.fullmatch(rule, value):
                raise ValueError("Das Format passt nicht.")
        return value

    def update(self, values):
        """Prüft und speichert. Gibt (geänderte Namen, Fehler je Feld) zurück."""
        errors, clean = {}, {}
        for name, value in values.items():
            if name in SECRETS and value in (None, ""):
                continue   # leeres Geheimnis = unverändert lassen
            try:
                if name == "targets":
                    clean[name] = check_targets(value)
                elif name in FIELDS:
                    clean[name] = self.check(name, value)
            except ValueError as e:
                errors[name] = str(e)
        if errors:
            return set(), errors
        with self.lock:
            changed = {n for n, v in clean.items() if v != getattr(self, n)}
            self.data.update(clean)
            write_json(self.path, self.data)
        return changed, {}

    def public(self):
        out = {n: getattr(self, n) for n in FIELDS if n not in SECRETS}
        out.update({f"{n}_set": bool(getattr(self, n)) for n in SECRETS})
        return out | {"targets": self.targets}

    # Passwort der Weboberfläche
    @property
    def has_password(self):
        return bool(self.data.get("password_hash"))

    @property
    def password_version(self):
        return self.data.get("password_version", 0)

    def set_password(self, password, only_if_unset=False):
        hashed = generate_password_hash(password)
        with self.lock:
            if only_if_unset and self.has_password:
                return False
            self.data["password_hash"] = hashed
            self.data["password_version"] = self.password_version + 1
            write_json(self.path, self.data)
        return True

    def reset_password(self):
        with self.lock:
            self.data.pop("password_hash", None)
            self.data["password_version"] = self.password_version + 1
            write_json(self.path, self.data)

    def check_password(self, password):
        return self.has_password and check_password_hash(self.data["password_hash"], password)
