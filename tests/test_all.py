import json
import socket
import ssl
import struct
import subprocess
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import paho.mqtt.client as mqtt
import pytest
from conftest import TOKEN, free_port, until

from waechter import checks
from waechter.app import App, length
from waechter.bluetooth import parse_ibeacon
from waechter.settings import DEFAULT_TARGETS, Settings, check_targets
from waechter.web import create_web

NET = {t["name"]: (None, 5) for t in DEFAULT_TARGETS}
UUID = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def rounds(app, monkeypatch):
    """Spielt Prüfrunden durch, ohne zu warten: rounds(30 s später, ausgefallene Geräte)."""
    app.cfg.data.update(tg_token=TOKEN, tg_chat="1")
    clock = [1000.0]
    monkeypatch.setattr("waechter.app.time.monotonic", lambda: clock[0])

    def go(*down, step=30, count=1):
        for _ in range(count):
            clock[0] += step
            app.judge(DEFAULT_TARGETS, {n: ("antwortet nicht", None) if n in down else ok for n, ok in NET.items()})
        return [i["text"] for i in app.state["outbox"]]
    return go


# --- Regeln ---
def test_kurzer_aussetzer_bleibt_still(rounds):
    assert rounds("hosec", count=5) == []
    assert rounds(count=3) == []


def test_ausfall_wird_einmal_gemeldet_und_auch_die_rueckkehr(rounds, app):
    texts = rounds("hosec", count=20)
    assert len(texts) == 1 and "hosec" in texts[0] and "antwortet nicht" in texts[0]
    app.state["outbox"].clear()      # schon verschickt
    assert rounds() == []            # ein einzelner Erfolg reicht noch nicht
    texts = rounds()
    assert len(texts) == 1 and "hosec wieder da" in texts[0]
    assert not app.state["down"]


def test_optiplex_aus_ergibt_eine_meldung(rounds):
    rounds("Proxmox")
    texts = rounds("Proxmox", "Home Assistant", "AdGuard", "hosec", count=20)
    assert len(texts) == 1
    assert all(n in texts[0] for n in ("Proxmox", "Home Assistant", "AdGuard", "hosec"))


def test_ohne_internet_kein_falscher_adguard_alarm(rounds):
    texts = rounds("Internet", "AdGuard", count=20)
    assert len(texts) == 1 and "AdGuard" not in texts[0]


def test_nicht_verschickter_ausfall_wird_durch_rueckkehr_ersetzt(rounds):
    rounds("Internet", count=20)
    texts = rounds(count=2)
    assert len(texts) == 1 and "Internet wieder da" in texts[0]


def test_eigenes_netz_weg_zaehlt_nicht_als_ausfall(rounds, app):
    rounds("hosec", count=5)
    app._offline()
    assert rounds("hosec", step=3600) == []
    assert rounds("hosec", count=7) != []


def test_runde_ohne_netz_prueft_nichts(app, monkeypatch):
    monkeypatch.setattr(checks, "network_ok", lambda: False)
    monkeypatch.setattr(checks, "check", lambda t: pytest.fail("darf nicht laufen"))
    app.round()
    assert app.offline_since


def test_netz_bricht_waehrend_der_runde_weg(app, monkeypatch):
    answers = iter([True, False])
    monkeypatch.setattr(checks, "network_ok", lambda: next(answers))
    monkeypatch.setattr(checks, "check", lambda t: ("antwortet nicht", None))
    app.round()
    assert app.offline_since and not app.results


def test_pause(rounds, app):
    app.set_quiet(60)
    assert rounds("hosec", count=20) == []
    assert app.state["down"]


def test_ausfall_ueberlebt_neustart(rounds, app, tmp_path):
    rounds("hosec", count=20)
    again = App(str(tmp_path))
    assert "hosec" in again.state["down"] and len(again.state["outbox"]) == 1


def test_entferntes_geraet_verschwindet(rounds, app, monkeypatch):
    rounds("hosec", count=20)
    app.cfg.data["targets"] = [DEFAULT_TARGETS[0]]
    monkeypatch.setattr(checks, "network_ok", lambda: True)
    monkeypatch.setattr(checks, "check", lambda t: (None, 1))
    app.round()
    assert not app.state["down"] and set(app.results) == {"Internet"}


def test_dauer():
    assert [length(s) for s in (5, 600, 3600, 5400, 300000)] == ["1 min", "10 min", "1 h", "1 h 30 min", "3 Tage"]


# --- Prüfungen gegen echte Gegenstellen ---
def test_http_und_tcp(server, monkeypatch):
    monkeypatch.setattr(checks.time, "sleep", lambda s: None)
    assert checks.check({"kind": "http", "address": server.url})[0] is None
    assert checks.check({"kind": "tcp", "address": server.url[7:]})[0] is None
    server.code = 502
    assert "502" in checks.check({"kind": "http", "address": server.url})[0]
    closed = f"127.0.0.1:{free_port()}"
    assert "Dienst nicht" in checks.check({"kind": "tcp", "address": closed})[0]
    assert "Dienst nicht" in checks.check({"kind": "http", "address": f"http://{closed}"})[0]


def test_http_adresse_eines_https_dienstes(tmp_path, monkeypatch):
    monkeypatch.setattr(checks.time, "sleep", lambda s: None)
    key, cert = str(tmp_path / "k"), str(tmp_path / "c")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                    "-subj", "/CN=test", "-days", "1"], check=True, capture_output=True)
    web = ThreadingHTTPServer(("127.0.0.1", 0), SimpleHTTPRequestHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    web.socket = context.wrap_socket(web.socket, server_side=True)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    for scheme in ("http", "https"):
        assert checks.check({"kind": "http", "address": f"{scheme}://127.0.0.1:{web.server_port}"})[0] is None
    web.shutdown()


def fake_dns(rcode=0):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))

    def run():
        data, peer = s.recvfrom(512)
        answer = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton("127.0.0.9")
        s.sendto(data[:2] + struct.pack("!HHHHH", 0x8180 | rcode, 1, 0 if rcode else 1, 0, 0) + data[12:]
                 + (b"" if rcode else answer), peer)
    threading.Thread(target=run, daemon=True).start()
    return s.getsockname()[1]


def test_dns():
    assert checks.dns_query("127.0.0.1", "example.com", port=fake_dns()) == (0, ["127.0.0.9"])
    assert checks.dns_query("127.0.0.1", "example.com", port=fake_dns(2)) == (2, [])


def test_telegram_geht_auch_ohne_adguard(monkeypatch):
    def broken(host, *a, **k):
        if host == "api.telegram.org":
            raise socket.gaierror("AdGuard ist weg")
        return real(host, *a, **k)
    real = checks._system_lookup
    monkeypatch.setattr(checks, "_system_lookup", broken)
    monkeypatch.setattr(checks, "dns_query", lambda server, name: (0, ["127.0.0.9"]))
    assert checks._lookup("api.telegram.org", 443)[0][4] == ("127.0.0.9", 443)


# --- Senden ---
def test_meldung_bleibt_liegen_bis_telegram_geht(app, server):
    app.cfg.data.update(tg_token=TOKEN, tg_chat="1")
    server.code = 500
    threading.Thread(target=app._send_loop, daemon=True).start()
    app.notify("Hallo")
    until(lambda: app.tg_error)
    assert len(app.state["outbox"]) == 1
    server.code = 200
    app.send_wake.set()
    until(lambda: not app.state["outbox"])
    assert server.texts == ["Hallo\n— Wächter"] and app.tg_error is None


# --- Bluetooth ---
@pytest.fixture
def bt(app, monkeypatch):
    app.cfg.data.update(role_bluetooth=True, bt_uuid=UUID, bt_near=-65)
    now = [500.0]
    monkeypatch.setattr("waechter.bluetooth.time.monotonic", lambda: now[0])

    def hear(*values, wait=0):
        for v in values:
            now[0] += 1
            app.bluetooth.heard(UUID, v)
        now[0] += wait
        app.bluetooth.update()
        return app.bluetooth.near, app.bluetooth.seen
    return hear


def test_ibeacon_lesen():
    data = b"\x02\x15" + bytes.fromhex(UUID.replace("-", "")) + b"\0\x64\x9c\x44\xc5"
    assert parse_ibeacon(data) == UUID
    assert parse_ibeacon(b"\x10\x05abc") is None and parse_ibeacon(None) is None


def test_nah_braucht_mehrere_starke_signale(bt):
    assert bt(-50) == (False, True)
    assert bt(-50, -52) == (True, True)


def test_ein_ausreisser_macht_nicht_nah(bt):
    assert bt(-85, -84, -40, -86) == (False, True)


def test_nah_flattert_nicht_und_geht_wieder_weg(bt):
    bt(-60, -60, -60)
    assert bt(-70, -70, -70, -70, -70, -70, -70, -70, -70)[0] is True      # innerhalb der Hysterese
    assert bt(*[-80] * 9)[0] is False
    bt(*[-55] * 9)
    assert bt(wait=21) == (False, True)
    assert bt(wait=60) == (False, False)


def test_fremde_sender_zaehlen_nicht(bt, app):
    for _ in range(5):
        app.bluetooth.heard("99999999-2222-3333-4444-555555555555", -30)
    assert bt() == (False, False)
    assert app.bluetooth.around()[0]["rssi"] == -30


# --- Einstellungen und Web ---
def test_geraete_pruefen():
    assert check_targets(DEFAULT_TARGETS) == DEFAULT_TARGETS
    for bad in ({"name": "", "kind": "ping", "address": "a"}, {"name": "x", "kind": "ping", "address": "-f 1.1.1.1"},
                {"name": "x", "kind": "tcp", "address": "1.2.3.4"}, {"name": "x", "kind": "tcp", "address": "a:99999"},
                {"name": "x", "kind": "http", "address": "file:///etc/passwd"}, {"name": "x", "kind": "böse"}):
        with pytest.raises(ValueError):
            check_targets([bad])


def test_uuid_ohne_striche(tmp_path):
    s = Settings(str(tmp_path / "c.json"))
    assert s.update({"bt_uuid": UUID.replace("-", "").upper()}) == ({"bt_uuid"}, {})
    assert s.bt_uuid == UUID
    assert "bt_uuid" in s.update({"bt_uuid": "abc"})[1]


def test_web(app, server):
    c = create_web(app).test_client()
    h = {"X-Waechter": "1"}
    assert c.get("/").status_code == 200
    assert c.get("/api/status").status_code == 401
    assert c.post("/api/setup", json={"password": "geheimgeheim"}).status_code == 403     # ohne Kopfzeile
    assert c.post("/api/setup", json={"password": "geheimgeheim"}, headers=h).status_code == 200
    assert c.post("/api/setup", json={"password": "anderesanderes"}, headers=h).status_code == 409
    r = c.post("/api/settings", json={"tg_token": TOKEN, "tg_chat": "1", "role_bluetooth": True}, headers=h)
    assert r.json["changed"] == ["role_bluetooth", "tg_chat", "tg_token"]
    assert TOKEN not in c.get("/api/settings").text
    assert c.post("/api/telegram/test", json={}, headers=h).status_code == 200 and server.texts
    s = c.get("/api/status").json
    assert len(s["targets"]) == 5 and s["bluetooth"]["on"]
    assert c.get("/api/status", environ_base={"REMOTE_ADDR": "8.8.8.8"}).status_code == 403
    other = create_web(app).test_client()
    for _ in range(5):
        assert other.post("/api/login", json={"password": "falsch"}, headers=h).status_code == 403
    assert other.post("/api/login", json={"password": "geheimgeheim"}, headers=h).status_code == 429


# --- Home Assistant ---
def test_home_assistant(app, broker):
    got = {}
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    c.username_pw_set("ha", "geheim")
    c.on_message = lambda _c, _u, m: got.__setitem__(m.topic, m.payload.decode())
    c.connect("127.0.0.1", broker)
    c.subscribe("#")
    c.loop_start()
    app.cfg.data.update(name="Wächter Haustür", mqtt_host="127.0.0.1", mqtt_port=broker, mqtt_user="ha",
                        mqtt_password="geheim")
    app.ha.start()
    node = app.cfg.data["node_id"]
    config = json.loads(until(lambda: got.get(f"homeassistant/device/waechter_{node}/config")))
    assert config["components"]["problem"]["default_entity_id"] == "binary_sensor.wachter_haustur_problem"
    assert config["components"]["near"] == {"p": "binary_sensor"}
    state = json.loads(until(lambda: got.get(f"waechter/{node}/state")))
    assert state["problem"] == "OFF" and state["alive"] == "ON" and state["news"] == "nichts"
    app.cfg.data["role_bluetooth"] = True
    app.ha.announce()
    until(lambda: "near" in json.loads(got[f"waechter/{node}/state"]))
    app.ha.stop()
    until(lambda: got.get(f"waechter/{node}/availability") == "offline")
    c.loop_stop()


def test_falsches_mqtt_passwort(app, broker):
    app.cfg.data.update(mqtt_host="127.0.0.1", mqtt_port=broker, mqtt_user="ha", mqtt_password="falsch")
    app.ha.start()
    until(lambda: app.ha.error == "Benutzer oder Passwort stimmt nicht.")
    time.sleep(0)


# --- Updates ---
def test_updates(app, monkeypatch, tmp_path):
    from waechter import updates
    run = tmp_path / "run"
    monkeypatch.setattr(updates, "RUN", str(run))
    c, h = create_web(app).test_client(), {"X-Waechter": "1"}
    c.post("/api/setup", json={"password": "geheimgeheim"}, headers=h)

    def order(what):
        return c.post("/api/updates", json={"what": what}, headers=h).status_code
    assert order("system") == 400                    # Updater fehlt noch
    run.mkdir()
    assert order("rm -rf /") == 400
    app.standby.taken = ("eth0", "192.168.178.5")
    assert order("system") == 409                    # springt gerade für AdGuard ein
    app.standby.taken = None
    assert order("system") == 200 and (tmp_path / "update-auftrag").read_text() == "system\n"
    assert order("waechter") == 409                  # läuft schon
    (tmp_path / "update-auftrag").unlink()
    (run / "status.json").write_text(json.dumps({"job": "system", "state": "running", "text": "x",
                                                 "started": time.time(), "finished": None}))
    assert c.get("/api/status").json["updates"]["busy"]


def test_neue_version_und_neustart(app, monkeypatch):
    from waechter import updates
    app.updates.latest = "99.0.0"
    assert app.updates.newer == "99.0.0" and app.updates.count == 1
    assert app.updates.summary == "Wächter 99.0.0"
    app.updates.packages, app.updates.reboot = ["a", "b"], True
    assert app.updates.summary == "Wächter 99.0.0, Betriebssystem (2 Pakete), Neustart nötig"
    app.updates.packages, app.updates.reboot = [], False
    app.updates.latest = "0.9.12"
    assert app.updates.newer is None and app.updates.summary == "nichts"
    real = updates.os.path.exists
    monkeypatch.setattr(updates.os.path, "exists", lambda p: p != "/run/reboot-required" and real(p))
    monkeypatch.setattr(updates.platform, "release", lambda: "6.12.9+rpt-rpi-v8")
    for modules, needed in ((["6.12.9+rpt-rpi-v8", "6.12.34+rpt-rpi-v8"], True), (["6.12.9+rpt-rpi-v8"], False),
                            (["6.12.9+rpt-rpi-v8", "6.12.34+rpt-rpi-2712"], False)):
        monkeypatch.setattr(updates.os, "listdir", lambda p, m=modules: m)
        assert updates.reboot_needed() is needed


def test_adguard_zugang(app, server):
    server.code = 401
    app.cfg.data["ag_url"] = server.url
    app.standby._sync()
    assert "Trage den Zugang" in app.state["ag_error"]
    app.cfg.data.update(ag_user="x", ag_password="y")
    app.standby._sync()
    assert "stimmt nicht" in app.state["ag_error"]


def test_adresse_merken(monkeypatch):
    asked, now = [], [1000.0]
    monkeypatch.setattr(checks, "_known", {})
    monkeypatch.setattr(checks, "_system_lookup", lambda host, *a, **k: asked.append(host) or ["adresse"])
    monkeypatch.setattr(checks.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(checks.time, "sleep", lambda s: None)
    for _ in range(10):      # 10 Runden in knapp 5 Minuten: eine Anfrage
        assert checks._lookup("claude.test", 443) == ["adresse"]
        now[0] += 30
    assert len(asked) == 1
    checks._lookup("claude.test", 443)
    assert len(asked) == 2   # danach wieder nachsehen
    monkeypatch.setitem(checks.KINDS, "tcp", lambda address: checks._lookup("claude.test", 443) and "antwortet nicht")
    checks.check({"kind": "tcp", "address": "claude.test:443"})
    assert len(asked) == 3   # antwortet das Gerät nicht, gilt die gemerkte Adresse nicht mehr

def test_automatische_updates(app, monkeypatch, tmp_path):
    from datetime import datetime, timedelta

    from waechter import updates
    at = lambda h, m=0: datetime(2027, 1, 3, h, m)  # noqa: E731
    assert updates.due("04:00", at(3, 59)) is None and updates.due("04:00", at(5)) is None
    assert updates.due("04:00", at(4)) == updates.due("04:00", at(4, 59)) == "2027-01-03"
    assert updates.due("23:30", at(0, 15)) == "2027-01-02"      # über Mitternacht

    run = tmp_path / "run"
    run.mkdir()
    monkeypatch.setattr(updates, "RUN", str(run))
    up, file, orders = app.updates, tmp_path / "update-auftrag", []
    monkeypatch.setattr(up, "check", lambda: None)
    app.cfg.data.update(tg_token=TOKEN, tg_chat="1", auto_time=f"{datetime.now() - timedelta(minutes=5):%H:%M}")

    def updater(state="done"):
        """Spielt den root-Dienst: nimmt den Auftrag und meldet ihn als erledigt."""
        what = file.read_text().strip()
        file.unlink()
        orders.append(what)
        (run / "status.json").write_text(json.dumps({"job": what, "state": state, "text": "Kaputt", "started": 1,
                                                     "finished": int(time.time())}))
    up._auto()
    assert not file.exists()                # ohne Haken passiert nichts
    app.cfg.data["auto_update"] = True
    app.standby.taken = ("eth0", "192.168.178.5")
    up._auto()
    assert not file.exists()                # gerade unpassend
    app.standby.taken = None
    up._auto()
    updater()
    up._auto()
    assert orders == ["suchen"] and not file.exists()           # nichts Neues, nichts zu tun
    up._auto()
    assert not file.exists()                # nur einmal am Tag

    app.state["auto_day"] = ""
    up.latest = "99.0.0"
    up._auto()
    updater()
    up._auto()
    updater("failed")
    assert orders[2:] == ["waechter"] and app.state["auto_run"]
    up._auto()
    assert not app.state["auto_run"] and "fehlgeschlagen" in app.state["outbox"][-1]["text"]
    up._auto()
    assert not file.exists()                # erst morgen wieder
