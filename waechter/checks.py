"""Die einzelnen Prüfungen. Jede gibt None zurück, wenn alles gut ist, sonst den Grund."""
import os
import re
import secrets
import socket
import struct
import subprocess
import time

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)   # Proxmox hat ein eigenes Zertifikat
INTERNET = [("1.1.1.1", 443), ("8.8.8.8", 443), ("9.9.9.9", 443)]
PUBLIC_DNS = ["1.1.1.1", "9.9.9.9"]
REMEMBER = 300           # Sekunden, die eine nachgeschlagene Adresse gilt


def dns_query(server, name, timeout=3, port=53):
    """Fragt einen DNS-Server direkt nach IPv4-Adressen. Gibt (Antwortcode, Adressen) zurück."""
    number = secrets.randbits(16)
    question = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0" + struct.pack("!HH", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.connect((server, port))
        s.send(struct.pack("!HHHHHH", number, 0x0100, 1, 0, 0, 0) + question)
        data = s.recv(4096)
    got, flags, _, answers = struct.unpack("!HHHH", data[:8])
    if got != number:
        raise OSError("fremde Antwort")
    pos, out = 12 + len(question), []
    for _ in range(answers):
        while data[pos] and data[pos] < 192:      # Name überspringen
            pos += data[pos] + 1
        pos += 2 if data[pos] >= 192 else 1
        kind, _, _, length = struct.unpack("!HHIH", data[pos:pos + 10])
        pos += 10
        if kind == 1 and length == 4:
            out.append(socket.inet_ntoa(data[pos:pos + 4]))
        pos += length
    return flags & 15, out


_system_lookup = socket.getaddrinfo
_known = {}              # gemerkte Adressen, damit AdGuard nicht bei jeder Runde gefragt wird


def _lookup(host, *args, **kwargs):
    key = (host, args, tuple(sorted(kwargs.items())))
    found, until = _known.get(key, (None, 0))
    if time.monotonic() >= until:
        found = _ask(host, *args, **kwargs)
        _known[key] = found, time.monotonic() + REMEMBER
    return list(found)


def _ask(host, *args, **kwargs):
    """Fällt AdGuard aus, muss die Meldung trotzdem raus: dann öffentliche Server fragen."""
    try:
        return _system_lookup(host, *args, **kwargs)
    except socket.gaierror:
        if not isinstance(host, str) or "." not in host:
            raise
        for server in PUBLIC_DNS:
            try:
                found = dns_query(server, host)[1]
            except (OSError, struct.error, IndexError):
                continue
            if found:
                return [x for ip in found for x in _system_lookup(ip, *args, **kwargs)]
        raise


def install_dns_fallback():
    socket.getaddrinfo = _lookup


def tcp(address, timeout=4):
    host, port = address.rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), timeout).close()
    except ConnectionRefusedError:
        return "Gerät ist da, der Dienst nicht"
    except OSError:
        return "antwortet nicht"


def http(address):
    try:
        with requests.get(address, timeout=(5, 10), verify=False, allow_redirects=False, stream=True) as r:
            return f"meldet Fehler {r.status_code}" if r.status_code >= 500 else None
    except requests.exceptions.Timeout:
        return "antwortet nicht"
    except requests.RequestException as e:
        if "refused" in str(e).lower():
            return "Gerät ist da, der Dienst nicht"
        # Verbindung kam zustande, wurde aber gekappt: Der Dienst spricht vermutlich nur https
        if address.startswith("http://") and re.match(r"http://[^/]+:\d+", address):
            return http("https" + address[4:])
        return "antwortet nicht"


def dns(address):
    try:
        code, _ = dns_query(address, "example.com")
        return "kann keine Namen auflösen" if code in (2, 5) else None
    except ConnectionRefusedError:
        return "Gerät ist da, der Dienst nicht"
    except (OSError, struct.error, IndexError):
        return "antwortet nicht"


def ping(address):
    done = subprocess.run(["ping", "-n", "-c1", "-W2", address], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=10, env={**os.environ, "LC_ALL": "C"})
    return None if done.returncode == 0 else "antwortet nicht"


def internet(_=""):
    return None if any(tcp(f"{h}:{p}", 3) is None for h, p in INTERNET) else "keine Verbindung"


KINDS = {"tcp": tcp, "http": http, "dns": dns, "ping": ping, "internet": internet}


def check(target):
    """Zweiter Versuch, bevor etwas als Fehler zählt. Gibt (Grund oder None, Millisekunden) zurück."""
    for attempt in range(2):
        start = time.monotonic()
        try:
            error = KINDS[target["kind"]](target["address"])
        except Exception as e:   # eine kaputte Prüfung darf die anderen nicht aufhalten
            error = f"Prüfung ging schief ({type(e).__name__})"
        if error is None:
            return None, round((time.monotonic() - start) * 1000)
        if attempt == 0:
            _known.clear()       # vielleicht ist das Gerät umgezogen: beim zweiten Versuch neu nachschlagen
            time.sleep(2)
    return error, None


def gateway():
    """Adresse der Fritzbox: das Standard-Gateway."""
    try:
        with open("/proc/net/route", encoding="ascii") as f:
            routes = [line.split() for line in f][1:]
    except OSError:
        return None
    best = min((r for r in routes if r[1] == "00000000" and int(r[3], 16) & 2), key=lambda r: int(r[6]), default=None)
    return socket.inet_ntoa(struct.pack("<L", int(best[2], 16))) if best else None


def network_ok():
    """Erreicht der Wächter selbst das Heimnetz?"""
    for attempt in range(3):
        address = gateway()
        try:
            if address and ping(address) is None:
                return True
        except (OSError, subprocess.SubprocessError):
            pass
        if attempt < 2:
            time.sleep(2)
    return False


def wifi_signal():
    """Empfang in dBm oder None, wenn kein WLAN benutzt wird."""
    try:
        with open("/proc/net/wireless", encoding="ascii") as f:
            for line in f:
                if ":" in line:
                    value = int(float(line.split()[3].rstrip(".")))
                    return value if -120 < value < 0 else None
    except (OSError, ValueError, IndexError):
        pass
    return None
