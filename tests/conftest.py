import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOKEN = "123456:TEST_token_nur_fuer_die_Tests"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def until(check, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("Zeit abgelaufen")


class Server:
    """Kleiner Webserver, der als Telegram und als überwachtes Gerät dient."""
    def __init__(self):
        self.texts, self.code, fake = [], 200, self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, code, body):
                out = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_GET(self):
                self.reply(fake.code, {})

            def do_POST(self):
                data = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                if TOKEN not in self.path:
                    return self.reply(401, {"ok": False, "error_code": 401, "description": "Unauthorized"})
                if fake.code != 200:
                    return self.reply(fake.code, {"ok": False, "error_code": fake.code, "description": "kaputt"})
                fake.texts.append(data["text"][0])
                self.reply(200, {"ok": True, "result": {}})

            def log_message(self, *args):
                pass
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


@pytest.fixture
def server(monkeypatch):
    s = Server()
    monkeypatch.setattr("waechter.telegram.API", s.url)
    yield s
    s.http.shutdown()


@pytest.fixture
def app(tmp_path):
    from waechter.app import App
    a = App(str(tmp_path))
    yield a
    a.ha.stop()


@pytest.fixture
def broker(tmp_path):
    port, conf, pw = free_port(), tmp_path / "m.conf", tmp_path / "pw"
    subprocess.run(["mosquitto_passwd", "-b", "-c", str(pw), "ha", "geheim"], check=True)
    conf.write_text(f"listener {port} 127.0.0.1\nallow_anonymous false\npassword_file {pw}\nuser root\n")
    p = subprocess.Popen([shutil.which("mosquitto") or "/usr/sbin/mosquitto", "-c", str(conf)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    until(lambda: socket.socket().connect_ex(("127.0.0.1", port)) == 0)
    yield port
    p.terminate()
    p.wait()
