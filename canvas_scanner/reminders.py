"""Compare exact QR payloads, showing only a redacted destination."""

import re
from hashlib import sha256
from urllib.parse import urlsplit

# Only show recognizable routes. Other path segments can be invitation tokens.
PUBLIC_ROUTES = {
    "lms",
    "mobile2",
    "forscan",
    "survey",
    "forms",
    "form",
    "login",
    "join",
    "meeting",
    "share",
    "docs",
    "document",
    "checkin",
    "sign",
    "signin",
    "attendance",
    "questionnaire",
    "quiz",
    "poll",
    "register",
    "vote",
    "s",
    "vm",
    "vj",
    "jq",
    "m",
    "qr",
    "qrcode",
    "course",
    "courses",
    "index.html",
}


def destination(text):
    try:
        url = urlsplit(text)
        host = url.hostname
        if url.scheme not in ("https", "http") or not host or not text.isprintable():
            return "非网页二维码"
        host = host.encode("idna").decode("ascii")
        if not re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", host):
            return "无法识别网址"
        port = url.port
    except ValueError:
        return "无法识别网址"
    if len(host) > 72:
        host = "…" + host[-71:]
    if ":" in host:
        host = f"[{host}]"
    if port is not None:
        host += f":{port}"
    route = ""
    for part in url.path.strip("/").split("/") if url.path.strip("/") else ():
        if part.lower() not in PUBLIC_ROUTES or len(route) > 40:
            route += "/…"
            break
        route += "/" + part
    return host + route + ("?…" if url.query else "") + ("#…" if url.fragment else "")


def reminder(db, prefix, text, now):
    """Call inside the same transaction as the notification outbox insert."""
    digest = sha256(text.encode()).hexdigest()
    key = prefix + "qr:" + digest
    row = db.execute("SELECT seen FROM events WHERE id=?", (key,)).fetchone()
    if row and 0 <= now - row[0] < 60:
        return None
    db.execute("INSERT OR REPLACE INTO events VALUES (?, 'qr', ?)", (key, now))
    return f"{destination(text)} · 编号 {digest[:6]}"
