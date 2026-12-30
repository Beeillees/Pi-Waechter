"""Start: python -m waechter [--reset-password]"""
import argparse
import logging
import os
import re
import signal
import sys
import threading

DATA = os.environ.get("WAECHTER_DATA", "/var/lib/waechter")
PORT = int(os.environ.get("WAECHTER_PORT", "8090"))


class Redact(logging.Formatter):
    """Fehlermeldungen enthalten manchmal die Telegram-Adresse samt Token – das darf nie ins Log."""
    def format(self, record):
        return re.sub(r"\d{5,}:[\w-]{20,}", "<token>", super().format(record))


def main():
    parser = argparse.ArgumentParser(prog="waechter")
    parser.add_argument("--reset-password", action="store_true", help="Passwort der Weboberfläche zurücksetzen")
    args = parser.parse_args()
    os.umask(0o077)
    os.makedirs(DATA, exist_ok=True)

    from .settings import Settings
    if args.reset_password:
        Settings(os.path.join(DATA, "config.json")).reset_password()
        print("Passwort gelöscht. Im Browser kannst du jetzt ein neues festlegen.")
        return

    # Nur ins Journal: das begrenzt sich selbst und schont die SD-Karte
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(Redact("%(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    logging.getLogger("waitress.queue").setLevel(logging.ERROR)

    from waitress import serve

    from .app import App
    from .web import create_web
    app = App(DATA)

    def stop(*_):
        def run():
            app.standby.stop()
            app.ha.stop()
            os._exit(0)
        threading.Thread(target=run).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    app.start()
    serve(create_web(app), host="0.0.0.0", port=PORT, threads=4, ident=None, max_request_body_size=65536)


if __name__ == "__main__":
    main()
