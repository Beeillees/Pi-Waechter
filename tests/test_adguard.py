"""Echter Durchlauf mit zwei AdGuards in getrennten Netzen. Braucht root, ip, bcrypt und WAECHTER_ADGUARD."""
import json
import os
import shutil
import subprocess
import sys
import time

import pytest

BINARY = os.environ.get("WAECHTER_ADGUARD", "")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
pytestmark = pytest.mark.skipif(os.geteuid() != 0 or not os.access(BINARY, os.X_OK) or not shutil.which("ip"),
                                reason="braucht root, ip und AdGuard")
MAIN = "10.9.0.5"


def sh(cmd, check=True):
    return subprocess.run(cmd, shell=True, check=check, capture_output=True, text=True).stdout


def until(check, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        if check():
            return
        time.sleep(1)
    raise AssertionError(what)


@pytest.fixture
def lab(tmp_path):
    names = {"wm": MAIN, "wp": "10.9.0.20", "wc": "10.9.0.30"}
    sh("ip link add wbr type bridge && ip addr add 10.9.0.1/24 dev wbr && ip link set wbr up")
    for ns, ip in names.items():
        sh(f"ip netns add {ns}; ip link add {ns}0 type veth peer name eth0 netns {ns}; ip link set {ns}0 master wbr up;"
           f"ip -n {ns} addr add {ip}/24 dev eth0; ip -n {ns} link set eth0 up; ip -n {ns} link set lo up;"
           f"ip -n {ns} route add default via 10.9.0.1")
    (tmp_path / "www").mkdir()
    (tmp_path / "www" / "liste.txt").write_text("||werbung.test^\n")
    procs = [subprocess.Popen([sys.executable, "-m", "http.server", "8099", "-b", "10.9.0.1", "-d",
                               str(tmp_path / "www")], stderr=subprocess.DEVNULL)]
    yield tmp_path, procs
    for p in procs:
        p.terminate()
        p.wait()
    for ns in names:
        sh(f"ip netns del {ns}", check=False)
    sh("ip link del wbr", check=False)


def ask(name, server=MAIN):
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from waechter.checks import dns_query;"
            "print(dns_query(sys.argv[2], sys.argv[3], 2)[1])")
    r = subprocess.run(["ip", "netns", "exec", "wc", sys.executable, "-c", code, ROOT, server, name],
                       capture_output=True, text=True)
    return r.stdout.strip() or "keine Antwort"


def test_uebernehmen_und_zurueckgeben(lab):
    import bcrypt
    tmp, procs = lab
    pw = bcrypt.hashpw(b"geheim", bcrypt.gensalt(4)).decode()
    (tmp / "main").mkdir()
    (tmp / "main" / "c.yaml").write_text(f"""http:
  address: 0.0.0.0:80
users:
  - name: bruno
    password: {pw}
dns:
  bind_hosts: [0.0.0.0]
  port: 53
  upstream_dns: [10.9.0.1]
filters:
  - {{enabled: true, url: "http://10.9.0.1:8099/liste.txt", name: Testliste, id: 7}}
  - {{enabled: true, url: "http://10.9.0.1:8099/fehlt.txt", name: Kaputt, id: 8}}
user_rules: ["||auchweg.test^"]
schema_version: 29
""")

    def start_main():
        p = subprocess.Popen(["ip", "netns", "exec", "wm", BINARY, "-c", str(tmp / "main/c.yaml"), "-w",
                              str(tmp / "main"), "--no-check-update"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        procs.append(p)
        return p
    main = start_main()
    until(lambda: "0.0.0.0" in ask("auchweg.test"), 20, "Haupt-AdGuard startet nicht")
    curl = f"ip netns exec wm curl -sf -u bruno:geheim http://{MAIN}/control"
    sh(f"""{curl}/rewrite/add -H 'Content-Type: application/json' -d '{{"domain":"nas.lan","answer":"10.1.2.3"}}'""")
    sh(f"""{curl}/clients/add -H 'Content-Type: application/json' -d '{{"name":"PC","ids":["10.9.0.77"],"""
       f""""use_global_settings":true,"use_global_blocked_services":true,"tags":[],"upstreams":[]}}'""")

    data = tmp / "pi"
    data.mkdir()
    (data / "config.json").write_text(json.dumps({"role_watch": True, "role_adguard": True, "ag_url": f"http://{MAIN}",
                                                  "ag_user": "bruno", "ag_password": "geheim", "targets": [
                                                      {"name": "AdGuard", "kind": "dns", "address": MAIN}]}))
    env = {**os.environ, "WAECHTER_DATA": str(data), "WAECHTER_ADGUARD": BINARY, "PYTHONPATH": ROOT}
    pi = subprocess.Popen(["ip", "netns", "exec", "wp", sys.executable, "-m", "waechter"], env=env,
                          stdout=open(tmp / "pi.log", "w"), stderr=subprocess.STDOUT)
    procs.append(pi)

    def log():
        return (tmp / "pi.log").read_text()

    def state():
        path = data / "state.json"
        return json.loads(path.read_text()) if path.exists() else {}
    try:
        until(lambda: state().get("ag_synced"), 40, "kein Abgleich")
        assert "Kaputt" in state()["ag_error"] and "Testliste" not in state()["ag_error"]
        for name, answer in (("nas.lan", "10.1.2.3"), ("auchweg.test", "0.0.0.0"), ("werbung.test", "0.0.0.0")):
            assert answer in ask(name, "10.9.0.20"), name       # der Ersatz antwortet wie das Original
        assert '"PC"' in sh("ip netns exec wp curl -sf http://127.0.0.1:3085/control/clients")

        # Nur das Programm hängt, das Gerät ist noch da: nicht dazwischenfunken
        main.terminate()
        main.wait()
        time.sleep(45)
        assert "übernommen" not in log().split("Einstellungen vom")[-1].split("\n", 1)[1]

        # Gerät ganz weg: Ersatz übernimmt
        sh("ip -n wm link set eth0 down")
        began = time.time()
        until(lambda: "10.1.2.3" in ask("nas.lan"), 45, "nicht übernommen")
        print("übernommen nach", round(time.time() - began), "s")
        until(lambda: state()["events"][-1]["kind"] == "standby", 5, "kein Eintrag")

        # Gerät kommt zurück: Ersatz gibt die Adresse her, das Original antwortet wieder
        sh("ip -n wm link set eth0 up; ip -n wm route replace default via 10.9.0.1")
        main = start_main()
        until(lambda: "zurückgegeben" in log(), 30, "nicht zurückgegeben")
        until(lambda: "10.1.2.3" in ask("nas.lan"), 10, "Original nicht erreichbar")
        assert MAIN not in sh("ip -n wp -4 addr show dev eth0")
        neighbour = sh(f"ip -n wc neigh show {MAIN}")
        assert sh("ip netns exec wm cat /sys/class/net/eth0/address").strip() in neighbour

        # Ausschalten räumt auf
        sh("ip -n wm link set eth0 down")
        until(lambda: MAIN in sh("ip -n wp -4 addr show dev eth0"), 60, "zweites Mal nicht übernommen")
        sh("pkill -TERM -f '^[^ ]*python[^ ]* -m waechter'")
        pi.wait(20)
        assert MAIN not in sh("ip -n wp -4 addr show dev eth0")
        assert "3085" not in sh("ip netns exec wp ss -ltn")
    finally:
        print(log())
