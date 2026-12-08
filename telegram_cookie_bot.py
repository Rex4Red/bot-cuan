import hmac
import json
import logging
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen

from playwright.sync_api import Error as PlaywrightError, sync_playwright

from config import BASE_DIR
from cookies_tool import normalize_cookie_list


PRIVATE = BASE_DIR / ".telegram-cookie"
STATE = PRIVATE / "state.json"
COOKIES = BASE_DIR / "cookies_instagram.json"
SIGNAL = BASE_DIR / ".ig-login-required"
HELP = "Kirim nilai sessionid Instagram dari akun yang terpasang (boleh diawali sessionid=). Gunakan /status untuk memeriksa sesi."


def save(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as f:
        name = f.name
        try:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise
    try:
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def telegram(method, **params):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    req = Request(f"https://api.telegram.org/bot{token}/{method}", data=json.dumps(params).encode(),
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=40) as response:
        reply = json.load(response)
    if not reply.get("ok"):
        raise RuntimeError("Telegram API request failed")
    return reply["result"]


def candidate(text):
    value = text.removeprefix("/cookie ").strip().removeprefix("sessionid=").rstrip(";")
    if not re.fullmatch(r"[A-Za-z0-9%:_.=-]{20,512}", value):
        raise ValueError
    rows = json.loads(COOKIES.read_text())
    session = next(r for r in rows if r["name"] == "sessionid")
    uid = unquote(session["value"]).split(":")[0]
    if not uid.isdecimal() or not unquote(value).startswith(uid + ":"):
        raise ValueError
    session.update(value=value, secure=True, httpOnly=True)
    session.pop("expires", None)
    session.pop("expirationDate", None)
    return rows


def verification_url(url):
    parsed = urlsplit(url)
    if (parsed.scheme == "https" and parsed.netloc in {"instagram.com", "www.instagram.com"}
            and re.fullmatch(r"/(?:accounts/(?:suspended|confirm_email)|challenge|checkpoint|accounts/login/two_factor)(?:/[A-Za-z0-9_-]+)*/?", parsed.path)):
        return "https://www.instagram.com" + parsed.path
    return "https://www.instagram.com/"


def check(rows, *, challenge_links=None):
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context()
            context.add_cookies(normalize_cookie_list(rows, site="instagram"))
            page = context.new_page()
            response = page.goto("https://www.instagram.com/accounts/edit/",
                                 wait_until="domcontentloaded", timeout=30000)
            try:
                page.locator('textarea:visible, input[name="username"]:visible, input[name="password"]:visible').first.wait_for(timeout=9000)
            except PlaywrightError:
                pass
            path = urlsplit(page.url).path
            from instagram import _activity_warning
            warning = _activity_warning(page)
            if warning:
                if warning == "challenge" and challenge_links is not None:
                    challenge_links.append(verification_url(page.url))
                return warning
            if path.startswith("/accounts/login") or page.locator('input[name="password"]:visible').count():
                return "login"
            if "/challenge" in path or "checkpoint" in path:
                if challenge_links is not None:
                    challenge_links.append(verification_url(page.url))
                return "challenge"
            if response and response.ok and path.rstrip("/") == "/accounts/edit" and page.locator("textarea:visible").count():
                return "active"
    except PlaywrightError:
        pass
    return "unknown"


STATUS = {
    "rate_limited": "Instagram membatasi aktivitas. Bot menunggu sebelum memeriksa kembali.",
    "login": "Instagram meminta login. Kirim sessionid baru di chat pribadi ini.",
    "active": "Sesi Instagram di VPS aktif.",
    "challenge": "Instagram meminta verifikasi akun. Buka tombol di bawah lewat HP, masuk dengan akun Instagram yang sama, lalu ikuti petunjuk Instagram. Setelah selesai, kirim /status.",
    "unknown": "Status sesi belum bisa dipastikan. Coba /status lagi nanti.",
}


def send_status(uid, status, links, prefix=""):
    options = {}
    if status == "challenge":
        url = verification_url(links[-1]) if links else "https://www.instagram.com/"
        options["reply_markup"] = {"inline_keyboard": [[{"text": "Buka verifikasi Instagram", "url": url}]]}
    return telegram("sendMessage", chat_id=uid, text=prefix + STATUS[status], **options)


def handle(message, state):
    chat = message.get("chat", {})
    owner = state.get("owner")
    uid = chat.get("id")
    if chat.get("type") != "private" or not uid or message.get("from", {}).get("id") != uid:
        return
    text = message.get("text", "").strip()
    if not owner:
        if text.startswith("/start ") and hmac.compare_digest(text[7:].encode(), state["pair"].encode()):
            state["owner"] = uid
            del state["pair"]
            save(STATE, state)
            telegram("sendMessage", chat_id=uid, text="Telegram sudah terhubung ke bot Instagram VPS. " + HELP)
        elif text == "/start":
            telegram("sendMessage", chat_id=uid, text="Buka tautan pairing pribadi yang diberikan saat pemasangan.")
        return
    if uid != owner:
        return
    if text in ("/start", "/help", "/cookie") or not text:
        telegram("sendMessage", chat_id=uid, text=HELP)
        return
    if text == "/status":
        links = []
        result = check(json.loads(COOKIES.read_text()), challenge_links=links)
        send_status(uid, result, links)
        return
    try:
        telegram("deleteMessage", chat_id=uid, message_id=message["message_id"])
    except Exception:
        logging.warning("Telegram tidak dapat menghapus pesan masuk.")
    try:
        rows = candidate(text)
    except ValueError:
        telegram("sendMessage", chat_id=uid, text="Format sessionid atau akun tidak cocok. " + HELP)
        return
    links = []
    result = check(rows, challenge_links=links)
    if result == "active":
        save(COOKIES, rows)
        state["notice"] = None
        save(STATE, state)
        reply = "Cookie baru berhasil login dan sudah disimpan di VPS. Bot Instagram memakainya saat mulai atau sebelum task berikutnya."
    else:
        send_status(uid, result, links, prefix="Pembaruan belum disimpan. ")
        return
    telegram("sendMessage", chat_id=uid, text=reply)


def main():
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    state = json.loads(STATE.read_text()) if STATE.exists() else {"pair": secrets.token_urlsafe(24), "offset": 0}
    save(STATE, state)
    due = 0
    logging.basicConfig(level=logging.INFO)
    logging.info("Listener Telegram aktif.")
    while True:
        try:
            pause = BASE_DIR / ".ig-activity-pause"
            reason = pause.read_text().strip() if pause.exists() else None
            if state.get("owner") and reason != state.get("activity_pause"):
                if reason in {"challenge", "rate_limited"}:
                    links = []
                    if reason == "challenge":
                        check(json.loads(COOKIES.read_text()), challenge_links=links)
                    send_status(state["owner"], reason, links)
                    state["notice"] = reason
                state["activity_pause"] = reason
                save(STATE, state)
            stamp = SIGNAL.stat().st_mtime_ns if SIGNAL.exists() else 0
            if state.get("owner") and (time.monotonic() >= due or stamp != state.get("signal", 0)):
                links = []
                status = check(json.loads(COOKIES.read_text()), challenge_links=links)
                if stamp != state.get("signal", 0) and status == "unknown":
                    telegram("sendMessage", chat_id=state["owner"], text="Bot Instagram mendeteksi permintaan login. Cookie tersimpan belum bisa diverifikasi. Gunakan /status atau kirim sessionid baru.")
                if status in {"login", "challenge"} and state.get("notice") != status:
                    send_status(state["owner"], status, links)
                    state["notice"] = status
                if status == "active":
                    state["notice"] = None
                state["signal"] = stamp
                save(STATE, state)
                due = time.monotonic() + (300 if status == "unknown" else 3600)
            for update in telegram("getUpdates", offset=state["offset"], timeout=12, allowed_updates=["message"]):
                handle(update.get("message", {}), state)
                state["offset"] = update["update_id"] + 1
                save(STATE, state)
        except Exception as exc:
            logging.warning("Operasi tertunda (%s). Mencoba kembali.", type(exc).__name__)
            time.sleep(8)


if __name__ == "__main__":
    main()
