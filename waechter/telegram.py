"""Telegram: nur senden. Dadurch darf derselbe Bot auch von hosec benutzt werden."""
import logging
import os

import requests

log = logging.getLogger("telegram")
API = os.environ.get("WAECHTER_TELEGRAM_API", "https://api.telegram.org")
PERMANENT = (400, 403)   # nochmal senden hilft nicht


class TelegramError(Exception):
    def __init__(self, code, text, retry_after=0):
        super().__init__(f"{code}: {text}")
        self.code, self.text, self.retry_after = code, text, retry_after


def send(token, chat, text):
    r = requests.post(f"{API}/bot{token}/sendMessage", data={"chat_id": chat, "text": text}, timeout=(10, 20))
    try:
        body = r.json()
    except ValueError:
        raise TelegramError(r.status_code, "unerwartete Antwort") from None
    if not body.get("ok"):
        raise TelegramError(body.get("error_code", r.status_code), body.get("description", ""),
                            body.get("parameters", {}).get("retry_after", 0))


def explain(error):
    """Fehler so, dass man weiß, was zu tun ist."""
    if isinstance(error, TelegramError):
        if error.code in (401, 404):
            return "Der Bot-Token stimmt nicht."
        if error.code == 403:
            return "Der Bot darf dir nicht schreiben. Öffne den Chat mit ihm und tippe auf Start."
        if error.code == 400 and "chat" in error.text.lower():
            return "Die Chat-ID stimmt nicht, oder du hast dem Bot noch nie geschrieben."
        return f"Telegram meldet: {error.text}"
    return "Telegram ist nicht erreichbar."
