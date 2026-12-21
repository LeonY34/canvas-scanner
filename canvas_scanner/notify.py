"""A separate SQLite outbox so notification failures never resubmit attendance."""

import re
import time
from urllib.parse import urlsplit

import httpx

from .monitor import database


def validate(url, topic, token):
    parsed = urlsplit(url)
    if (
        not parsed.hostname
        or parsed.port == 0
        or parsed.username is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("NTFY_URL 需填写服务器根地址")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        raise ValueError("仅本机 ntfy 可使用 HTTP，远端请使用 HTTPS")
    if not re.fullmatch("[A-Za-z0-9_-]{1,64}", topic) or not re.fullmatch(
        r"[A-Za-z0-9_.-]+", token
    ):
        raise ValueError("请配置 NTFY_TOPIC 和 NTFY_TOKEN")


def deliver_one(db, client, config, now):
    row = db.execute(
        "SELECT id,message,tries FROM outbox WHERE due<=? ORDER BY id LIMIT 1", (now,)
    ).fetchone()
    if not row:
        return False
    ident, message, tries = row
    url, topic, token = config
    try:
        response = client.post(
            url,
            json={
                "topic": topic,
                "title": "Canvas Scanner",
                "message": message,
                "priority": 4,
            },
            headers={"Authorization": "Bearer " + token},
            timeout=3,
            follow_redirects=False,
        )
        response.raise_for_status()
        receipt = response.json()
        if not isinstance(receipt, dict) or not receipt.get("id"):
            raise ValueError("missing receipt")
    except (httpx.HTTPError, ValueError):
        print("ntfy 未确认接收", flush=True)
        with db:
            db.execute(
                "UPDATE outbox SET tries=tries+1,due=? WHERE id=?",
                (now + min(60, 2 ** min(tries, 6)), ident),
            )
    else:
        with db:
            db.execute("DELETE FROM outbox WHERE id=?", (ident,))
    return True


def worker(path, config, stop):
    db = database(path)
    try:
        with httpx.Client(trust_env=False) as client:
            while True:
                if not deliver_one(db, client, config, time.time()) and stop.wait(0.2):
                    # One last pass after the scanner has committed its final events.
                    while deliver_one(db, client, config, time.time()):
                        pass
                    return
    finally:
        db.close()
