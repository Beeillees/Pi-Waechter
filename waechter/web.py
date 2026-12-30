"""Weboberfläche: kleine JSON-API plus eine statische Seite. Nur fürs Heimnetz."""
import ipaddress
import threading
import time
from datetime import timedelta

import requests
from flask import Flask, abort, jsonify, request, session

from . import telegram, updates

OPEN = {"index", "static", "me", "setup", "login"}


class Throttle:
    """Nach 5 falschen Passwörtern 60 s Pause je Adresse."""
    def __init__(self):
        self.lock, self.fails = threading.Lock(), {}

    def wait(self, ip):
        with self.lock:
            count, until = self.fails.get(ip, (0, 0))
            return max(0, int(until - time.monotonic()) + 1) if count >= 5 and until > time.monotonic() else 0

    def failed(self, ip):
        with self.lock:
            if len(self.fails) > 1000:
                self.fails.clear()
            self.fails[ip] = (self.fails.get(ip, (0, 0))[0] + 1, time.monotonic() + 60)

    def ok(self, ip):
        with self.lock:
            self.fails.pop(ip, None)


def create_web(app):
    cfg = app.cfg
    web = Flask(__name__, static_folder="static", static_url_path="/static")
    web.secret_key = cfg.data["secret_key"]
    web.config.update(SESSION_COOKIE_NAME="waechter", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                      PERMANENT_SESSION_LIFETIME=timedelta(days=90), SEND_FILE_MAX_AGE_DEFAULT=0)
    throttle = Throttle()

    def login_now():
        session.clear()
        session.permanent = True
        session["v"] = cfg.password_version

    def problem(text, code=400, **more):
        return jsonify(error=text, **more), code

    def body():
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    @web.before_request
    def guard():
        try:
            ip = ipaddress.ip_address(request.remote_addr or "")
        except ValueError:
            abort(403)
        if not (ip.is_private or ip.is_loopback):
            abort(403)
        # Diesen Kopf kann eine fremde Seite nicht mitschicken – schützt vor untergeschobenen Klicks
        if request.method not in ("GET", "HEAD") and request.headers.get("X-Waechter") != "1":
            return problem("Ungültige Anfrage.", 403)
        if request.endpoint not in OPEN and not (cfg.has_password and session.get("v") == cfg.password_version):
            return problem("Bitte anmelden.", 401)

    @web.after_request
    def headers(r):
        r.headers["Content-Security-Policy"] = ("default-src 'self'; object-src 'none'; base-uri 'none'; "
                                                "frame-ancestors 'none'")
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "no-referrer"
        if request.path.startswith("/api"):
            r.headers["Cache-Control"] = "no-store"
        return r

    @web.get("/")
    def index():
        return web.send_static_file("index.html")

    # --- Anmeldung ---
    @web.get("/api/me")
    def me():
        return jsonify(setup=not cfg.has_password, name=cfg.name,
                       login=cfg.has_password and session.get("v") == cfg.password_version)

    @web.post("/api/setup")
    def setup():
        password = str(body().get("password", ""))
        if len(password) < 8:
            return problem("Nimm mindestens 8 Zeichen.")
        if not cfg.set_password(password, only_if_unset=True):
            return problem("Der Wächter ist schon eingerichtet. Bitte anmelden.", 409)
        login_now()
        return jsonify(ok=True)

    @web.post("/api/login")
    def login():
        ip = request.remote_addr
        wait = throttle.wait(ip)
        if wait:
            return problem(f"Zu viele Versuche. Warte noch {wait} Sekunden.", 429)
        if not cfg.check_password(str(body().get("password", ""))):
            throttle.failed(ip)
            return problem("Das Passwort stimmt nicht.", 403)
        throttle.ok(ip)
        login_now()
        return jsonify(ok=True)

    @web.post("/api/logout")
    def logout():
        session.clear()
        return jsonify(ok=True)

    @web.post("/api/password")
    def password():
        data, ip = body(), request.remote_addr
        if throttle.wait(ip):
            return problem("Zu viele Versuche. Warte eine Minute.", 429)
        if not cfg.check_password(str(data.get("old", ""))):
            throttle.failed(ip)
            return problem("Das bisherige Passwort stimmt nicht.", 403)
        if len(str(data.get("new", ""))) < 8:
            return problem("Nimm mindestens 8 Zeichen.")
        cfg.set_password(str(data["new"]))
        login_now()
        return jsonify(ok=True)

    # --- Status ---
    @web.get("/api/status")
    def status():
        with app.lock:
            down = dict(app.state["down"])
            targets = [{"name": t["name"], "kind": t["kind"], "address": t["address"], "down": down.get(t["name"]),
                        **{k: app.results.get(t["name"], {}).get(k) for k in ("error", "ms", "unknown")},
                        "checked": t["name"] in app.results} for t in cfg.targets]
            waiting = len(app.state["outbox"])
        bt = app.bluetooth
        return jsonify(
            name=cfg.name, version=app.version, watch=cfg.role_watch, targets=targets if cfg.role_watch else [],
            offline=app.offline_since, last_round=app.last_round, quiet=app.quiet, waiting=waiting, wifi=app.wifi,
            started=app.started,
            bluetooth={"on": cfg.role_bluetooth, "error": bt.error, "scanning": bt.scanning, "set": bool(cfg.bt_uuid),
                       "near": bt.near, "seen": bt.seen, "rssi": bt.rssi, "limit": cfg.bt_near},
            adguard=app.standby.status(),
            updates=app.updates.status(),
            telegram={"set": bool(cfg.tg_token and cfg.tg_chat), "error": app.tg_error},
            ha={"set": bool(cfg.mqtt_host), "connected": app.ha.connected, "error": app.ha.error})

    @web.get("/api/events")
    def events():
        with app.lock:
            return jsonify(app.state["events"][::-1])

    @web.get("/api/beacons")
    def beacons():
        return jsonify(app.bluetooth.around())

    @web.post("/api/quiet")
    def quiet():
        minutes = body().get("minutes")
        if minutes not in (0, 60):
            return problem("Ungültige Anfrage.")
        app.set_quiet(minutes)
        return jsonify(ok=True)

    @web.post("/api/check")
    def check_now():
        app.wake.set()
        return jsonify(ok=True)

    # --- Updates ---
    @web.post("/api/updates")
    def order_update():
        what, up = body().get("what"), app.updates
        if what not in updates.JOBS:
            return problem("Das gibt es nicht.")
        if not up.possible:
            return problem("Dafür fehlt noch ein Teil auf dem Pi. Führe dort einmal „sudo waechter-update“ aus.")
        if up.busy:
            return problem("Es läuft schon ein Update.", 409)
        if app.standby.active and what != "suchen":
            return problem("Dieser Pi springt gerade für AdGuard ein. Mach das Update, wenn der Haupt-AdGuard "
                           "wieder läuft, sonst ist kurz das Internet weg.", 409)
        up.order(what)
        return jsonify(ok=True)

    @web.get("/api/updates/log")
    def update_log():
        return jsonify(app.updates.log_lines())

    # --- Einstellungen ---
    @web.get("/api/settings")
    def get_settings():
        return jsonify(cfg.public())

    @web.post("/api/settings")
    def save_settings():
        changed, errors = cfg.update(body())
        if errors:
            return problem("Nicht gespeichert. Schau dir die markierten Felder an.", fields=errors)
        if any(n.startswith("mqtt_") for n in changed):
            app.ha.start()
        elif changed & {"name", "role_watch", "role_bluetooth", "role_adguard"}:
            app.ha.announce()
        if any(n.startswith("ag_") for n in changed):
            threading.Thread(target=app.standby.reset, daemon=True).start()
        app.wake.set()
        return jsonify(ok=True, changed=sorted(changed))

    @web.post("/api/telegram/test")
    def telegram_test():
        data = body()
        token, chat = data.get("tg_token") or cfg.tg_token, str(data.get("tg_chat") or cfg.tg_chat)
        if not token or not chat:
            return problem("Trage zuerst Bot-Token und Chat-ID ein.")
        try:
            token, chat = cfg.check("tg_token", token), cfg.check("tg_chat", chat)
        except ValueError:
            return problem("Token oder Chat-ID hat das falsche Format.")
        try:
            telegram.send(token, chat, f"👋 {cfg.name} ist verbunden.")
        except (telegram.TelegramError, requests.RequestException) as e:
            return problem(telegram.explain(e))
        return jsonify(ok=True)

    return web
