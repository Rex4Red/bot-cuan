"""Instagram Web Playwright handler for Follow and Like actions."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from playwright.sync_api import BrowserContext, Error as PlaywrightError, Page, TimeoutError as PlaywrightTimeoutError

from config import BASE_DIR, BotConfig

logger = logging.getLogger("instagram")

IG_HOME_URL = "https://www.instagram.com/"

IGStatus = Literal[
    "success",
    "already_done",
    "unavailable",
    "rate_limited",
    "challenge",
    "not_found",
    "click_blocked",
    "unconfirmed",
]


@dataclass(frozen=True)
class IGActionResult:
    """Outcome of executing a Follow or Like action on Instagram."""

    status: IGStatus
    message: str


def has_session_cookie(context: BrowserContext) -> bool:
    """Return True if Instagram's authenticated sessionid cookie is present."""
    for c in context.cookies([IG_HOME_URL]):
        if c.get("name") == "sessionid" and str(c.get("value") or "").strip():
            return True
    return False


class LoginRenewalRequired(Exception):
    pass


class ActivityPaused(Exception):
    pass


def _is_login_required(page: Page) -> bool:
    required = (
        "/accounts/login" in page.url or not has_session_cookie(page.context)
        or page.locator('input[name="username"], input[name="email"]').count() > 0
        or page.locator('div[role="button"][aria-label="Log In"]').count() > 0
    )
    if required and os.getenv("IG_SESSION_MONITOR") == "1":
        (BASE_DIR / ".ig-login-required").touch()
        if os.getenv("IG_WAIT_FOR_COOKIE") == "1":
            raise LoginRenewalRequired()
    return required


def _is_challenge_or_blocked(page: Page) -> str | None:
    reason = _activity_warning(page)
    if reason and os.getenv("IG_WAIT_FOR_COOKIE") == "1":
        raise ActivityPaused(reason)
    return reason


def _activity_warning(page: Page) -> str | None:
    """Detect Instagram security challenges or rate-limit warnings."""
    url = page.url.lower()
    if any(k in url for k in ("/challenge", "/two_factor", "/suspended", "checkpoint")):
        return "challenge"

    text = page.evaluate("() => (document.body && document.body.innerText) || ''")
    lowered = text.lower()
    if any(
        phrase in lowered
        for phrase in (
            "try again later",
            "we restrict certain activity",
            "action blocked",
            "coba lagi nanti",
            "kami membatasi aktivitas tertentu",
        )
    ):
        return "rate_limited"

    if any(
        phrase in lowered
        for phrase in (
            "confirm you're human",
            "suspicious login",
            "verify your account",
            "enter the code",
        )
    ):
        return "challenge"

    return None


def _is_page_unavailable(page: Page) -> bool:
    text = page.evaluate("() => (document.body && document.body.innerText) || ''")
    lowered = text.lower()
    return any(
        phrase in lowered
        for phrase in (
            "sorry, this page isn't available",
            "the link you followed may be broken",
            "halaman ini tidak tersedia",
            "tautan yang anda ikuti mungkin telah rusak",
        )
    )


def _try_reapply_saved_cookies(context: BrowserContext) -> bool:
    from cookies_tool import normalize_cookie_list

    cookie_file = BASE_DIR / "cookies_instagram.json"
    if not cookie_file.exists():
        return False
    try:
        raw = json.loads(cookie_file.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return False
        cookies = normalize_cookie_list(raw, site="instagram")
        if not cookies:
            return False
        context.add_cookies(cookies)
        return has_session_cookie(context)
    except Exception as exc:
        logger.debug("Gagal memuat ulang cookies_instagram.json: %s", exc)
        return False


def ensure_logged_in(context: BrowserContext, config: BotConfig) -> None:
    """Ensure the persistent browser profile has an active Instagram session."""
    page = context.new_page()
    try:
        logger.info("Memeriksa sesi login Instagram...")
        if _try_reapply_saved_cookies(context):
            logger.info("Sesi Instagram dimuat dari cookies_instagram.json.")

        page.goto(IG_HOME_URL, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3500)

        if _is_login_required(page) and _try_reapply_saved_cookies(context):
            logger.info("Sesi Instagram dipulihkan dari cookies_instagram.json.")
            page.goto(IG_HOME_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(3500)

        if has_session_cookie(context) and not _is_login_required(page) and not _is_challenge_or_blocked(page):
            logger.info("Sesi Instagram sudah aktif (sessionid terdeteksi).")
            return

        if config.headless:
            raise RuntimeError(
                "Instagram belum login (sessionid tidak ada) atau membutuhkan verifikasi. "
                "Jalankan dengan HEADLESS=false terlebih dahulu untuk login manual."
            )

        # Dismiss cookie banner if present
        cookie_btn = page.locator(
            'button:has-text("Allow all cookies"), button:has-text("Accept All"), button:has-text("Izinkan semua cookie")'
        ).first
        if cookie_btn.count() > 0 and cookie_btn.is_visible():
            try:
                cookie_btn.click()
                page.wait_for_timeout(1000)
            except Exception:
                pass

        # Auto-fill email/username & password on either old or new Instagram login form
        if config.ig_username and config.ig_password:
            user_input = page.locator('input[name="email"], input[name="username"]').first
            pwd_input = page.locator('input[name="pass"], input[name="password"]').first
            if user_input.count() > 0 and user_input.is_visible() and pwd_input.count() > 0:
                if not user_input.input_value():
                    user_input.fill(config.ig_username)
                if not pwd_input.input_value():
                    pwd_input.fill(config.ig_password)

                submit_btn = page.locator(
                    'div[role="button"][aria-label="Log In"], '
                    'button[type="submit"], '
                    'div[role="button"]:has-text("Log in")'
                ).first
                if submit_btn.count() > 0 and submit_btn.is_visible():
                    submit_btn.click()
                    page.wait_for_timeout(6000)

        if has_session_cookie(context) and not _is_login_required(page) and not _is_challenge_or_blocked(page):
            logger.info("Login Instagram berhasil!")
            return

        print(
            "\n[INSTAGRAM LOGIN] Instagram belum login atau butuh verifikasi (2FA / CAPTCHA / checkpoint).\n"
            "Silakan selesaikan proses login Instagram di jendela browser.\n"
            "Menunggu hingga sessionid Instagram aktif..."
        )

        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            if has_session_cookie(context) and not _is_challenge_or_blocked(page):
                if "/accounts/login" not in page.url and "/challenge" not in page.url:
                    page.wait_for_timeout(1500)
                    logger.info("Sesi Instagram siap digunakan (sessionid aktif)!")
                    return
            page.wait_for_timeout(1200)

        raise TimeoutError("Waktu tunggu login manual Instagram habis (5 menit).")
    finally:
        if not page.is_closed():
            page.close()


def new_follow_candidate(context: BrowserContext, target: str) -> bool:
    if not re.fullmatch(r"@[A-Za-z0-9._]+", target):
        return False
    page = context.new_page()
    try:
        page.goto(f"{IG_HOME_URL}{target[1:]}/", wait_until="domcontentloaded", timeout=30000)
        label = page.locator("header:visible").get_by_text(re.compile(
            r"^(follow|follow back|ikuti|ikuti balik|following|requested|mengikuti|diminta)$", re.I
        )).first
        label.wait_for(state="visible", timeout=10000)
        value = label.inner_text().strip().casefold()
        logger.info("Status awal %s: %s", target, value)
        return (urlsplit(page.url).path.strip("/").casefold() == target[1:].casefold()
                and value in {"follow", "follow back", "ikuti", "ikuti balik"})
    except PlaywrightTimeoutError:
        _is_challenge_or_blocked(page)
        _is_login_required(page)
        logger.info("Status awal %s belum terbaca.", target)
        return False
    finally:
        page.close()


def execute_follow(ig_page: Page, hold_seconds: float, *, verify_only: bool = False) -> IGActionResult:
    """Follow an Instagram profile on the opened tab."""
    ig_page.wait_for_timeout(2500)

    if not has_session_cookie(ig_page.context):
        return IGActionResult(status="challenge", message="Instagram belum login (sessionid tidak ditemukan).")

    issue = _is_challenge_or_blocked(ig_page)
    if issue:
        return IGActionResult(status=issue, message=f"Instagram menghentikan aksi ({issue}).")

    if _is_page_unavailable(ig_page):
        return IGActionResult(status="unavailable", message="Profil Instagram tidak tersedia / rusak.")

    if _is_login_required(ig_page):
        return IGActionResult(status="challenge", message="Instagram meminta login ulang saat membuka profil.")

    try:
        ig_page.wait_for_selector("header button, main button", timeout=12000)
    except Exception:
        pass

    profile_control = """() => {
        const labels = /^(follow|follow back|ikuti|ikuti balik|following|requested|mengikuti|diminta)$/i;
        const buttons = [...document.querySelectorAll('button,[role="button"]')]
            .filter(b => b.offsetParent && labels.test(b.innerText.trim()));
        const header = buttons.filter(b => b.closest('header'));
        const candidates = header.length ? header : buttons;
        return candidates.length === 1 ? candidates[0] : null;
    }"""
    profile_url = ig_page.url.split("?")[0].split("#")[0]
    try:
        handle = ig_page.wait_for_function(profile_control, timeout=8000).as_element()
        label = handle.inner_text().strip().lower()
        if label in {"following", "requested", "mengikuti", "diminta"}:
            return IGActionResult("already_done", f"Status profil target: {label}.")
        if verify_only:
            return IGActionResult("unconfirmed", f"Profil masih menampilkan {label}.")
    except PlaywrightError as exc:
        return IGActionResult("unconfirmed", f"Tombol Follow profil belum dapat dipastikan: {exc}")

    def read_status(page: Page, timeout: int) -> str:
        status = page.locator("header:visible").get_by_text(
            re.compile(r"^(following|requested|mengikuti|diminta)$", re.I)
        ).first
        status.wait_for(state="visible", timeout=timeout)
        if urlsplit(page.url).path.strip("/").casefold() != urlsplit(profile_url).path.strip("/").casefold():
            return ""
        return status.inner_text(timeout=timeout).strip()

    try:
        logger.info("Mengeklik Follow pada %s", profile_url)
        handle.click(timeout=5000)
        ig_page.wait_for_timeout(int(hold_seconds * 1000))
        issue = _is_challenge_or_blocked(ig_page)
        if issue or _is_login_required(ig_page):
            return IGActionResult("unconfirmed", f"Verifikasi setelah klik Follow terhenti: {issue or 'login_required'}.")
        label = read_status(ig_page, 5000)
        if label:
            return IGActionResult("success", f"Status profil setelah klik: {label}.")
    except PlaywrightError as exc:
        logger.debug("Status belum terbaca setelah percobaan klik: %s", exc)

    logger.info("Membuka ulang profil %s untuk membaca status Follow.", profile_url)
    verification = ig_page.context.new_page()
    try:
        verification.goto(profile_url, wait_until="domcontentloaded", timeout=30000)
        label = read_status(verification, 15000)
        if label:
            return IGActionResult("success", f"Status profil setelah dibuka ulang: {label}.")
    except PlaywrightError as exc:
        logger.debug("Pembacaan ulang profil terhenti: %s", exc)
    finally:
        verification.close()
    return IGActionResult("unconfirmed", "Status profil masih belum terkonfirmasi setelah dibuka ulang.")


def execute_like(ig_page: Page, hold_seconds: float, *, verify_only: bool = False) -> IGActionResult:
    """Like an Instagram post or reel on the opened tab."""
    ig_page.wait_for_timeout(2500)

    if not has_session_cookie(ig_page.context):
        return IGActionResult(status="challenge", message="Instagram belum login (sessionid tidak ditemukan).")

    issue = _is_challenge_or_blocked(ig_page)
    if issue:
        return IGActionResult(status=issue, message=f"Instagram menghentikan aksi ({issue}).")

    if _is_page_unavailable(ig_page):
        return IGActionResult(status="unavailable", message="Postingan/Reel Instagram tidak tersedia.")

    if _is_login_required(ig_page):
        return IGActionResult(status="challenge", message="Instagram meminta login ulang saat membuka postingan.")

    # Resolve the control again after React replaces the post action bar.
    root = ig_page.locator('[role="dialog"]:visible, article:visible, main:visible, [role="main"]:visible').first
    dialog = ig_page.locator('[role="dialog"]:visible').first
    if dialog.is_visible():
        root = dialog
    comment_icon = root.locator('[aria-label="Comment" i]:visible, [aria-label="Komentar" i]:visible')
    if comment_icon.count() > 1:
        # Reels preloads neighboring videos below the viewport.
        comment_icon.evaluate_all("""icons => {
            const current = icons.filter(icon => {
                const rect = icon.getBoundingClientRect();
                const hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
                return hit && (icon.contains(hit) || hit.contains(icon));
            });
            if (current.length === 1) current[0].setAttribute('data-bot-current-reel', '1');
        }""")
        comment_icon = root.locator('[data-bot-current-reel="1"]')
    # The closest shared action row contains Share; comment hearts are outside this row.
    action_row = comment_icon.locator(
        "xpath=ancestor::*[descendant::*[@aria-label='Share' or @aria-label='Bagikan' "
        "or @aria-label='Send' or @aria-label='Kirim']][1]"
    )
    control = ':is(button, [role="button"]):visible'

    def heart(label: str, local_label: str):
        names = f'[aria-label="{label}" i], [aria-label="{local_label}" i]'
        return action_row.locator(f'{control}:is({names}), {control}:has(:is({names}):visible)')

    like = heart("Like", "Suka")
    unlike = heart("Unlike", "Batal Suka")
    try:
        like.or_(unlike).first.wait_for(state="visible", timeout=8000)
    except PlaywrightTimeoutError:
        issue = _is_challenge_or_blocked(ig_page)
        if issue or _is_login_required(ig_page):
            return IGActionResult(issue or "challenge", "Instagram meminta verifikasi atau membatasi aksi.")
        return IGActionResult("unconfirmed", "Baris Like/Comment/Share postingan belum ditemukan. Tidak ada klik.")

    if action_row.count() != 1 or like.count() + unlike.count() != 1:
        return IGActionResult("unconfirmed", "Baris aksi postingan memuat beberapa kandidat. Tidak ada klik.")
    logger.info("Postingan %s | Baris aksi: %s", ig_page.url.split("?")[0],
                action_row.locator('svg[aria-label]:visible').evaluate_all("es => es.map(e => e.ariaLabel)"))
    if unlike.is_visible():
        return IGActionResult("already_done", "Postingan sudah di-Like sebelumnya.")
    if verify_only:
        return IGActionResult("unconfirmed", "Tombol Unlike belum terlihat pada postingan target.")

    try:
        like.click(trial=True, timeout=5000)
    except PlaywrightTimeoutError:
        issue = _is_challenge_or_blocked(ig_page)
        if issue or _is_login_required(ig_page):
            return IGActionResult(issue or "challenge", "Instagram membatasi aksi atau meminta login sebelum klik Like.")
        return IGActionResult("click_blocked", "Tombol Like ditemukan tetapi belum bisa diklik dalam 5 detik.")

    try:
        like.click(timeout=5000)
    except PlaywrightError as exc:
        return IGActionResult("unconfirmed", f"Klik Like tidak selesai; pengiriman klik belum pasti ({exc.message.splitlines()[0]}).")

    try:
        ig_page.wait_for_timeout(int(hold_seconds * 1000))
        issue = _is_challenge_or_blocked(ig_page)
        if issue or _is_login_required(ig_page):
            return IGActionResult("unconfirmed", f"Verifikasi Like terhenti setelah klik ({issue or 'login_required'}).")
        unlike.wait_for(state="visible", timeout=4000)
    except PlaywrightTimeoutError:
        return IGActionResult("unconfirmed", "Like sudah diklik tetapi tombol Unlike belum terlihat saat verifikasi.")
    except PlaywrightError as exc:
        return IGActionResult("unconfirmed", f"Like sudah diklik tetapi halaman gagal diperiksa ({exc.message.splitlines()[0]}).")

    return IGActionResult("success", "Berhasil Like postingan (terverifikasi Unlike aktif).")
