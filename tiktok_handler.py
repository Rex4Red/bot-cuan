"""TikTok Web Playwright handler for Follow and Like actions."""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from playwright.sync_api import BrowserContext, Page

from config import BASE_DIR, BotConfig

logger = logging.getLogger("tiktok")

TT_PROFILE_URL = "https://www.tiktok.com/profile"

TTStatus = Literal[
    "success",
    "already_done",
    "unavailable",
    "rate_limited",
    "challenge",
    "not_found",
    "unconfirmed",
]


@dataclass(frozen=True)
class TTActionResult:
    """Outcome of executing a Follow or Like action on TikTok."""

    status: TTStatus
    message: str
    screenshot_path: Path | None = None


def has_session_cookie(context: BrowserContext) -> bool:
    """Return True if TikTok sessionid cookie is present."""
    for c in context.cookies(["https://www.tiktok.com"]):
        if c.get("name") in {"sessionid", "sessionid_ss"} and str(c.get("value") or "").strip():
            return True
    return False


def _is_login_required(page: Page) -> bool:
    if "/login" in page.url:
        return True
    if not has_session_cookie(page.context):
        return True
    login_btn = page.locator('[data-e2e="top-login-button"]').first
    return login_btn.count() > 0 and login_btn.is_visible()


def _is_unavailable_or_blocked(page: Page) -> TTStatus | None:
    text = page.evaluate("() => (document.body && document.body.innerText) || ''")
    low = text.lower()
    if any(
        p in low
        for p in (
            "couldn't find this account",
            "video currently unavailable",
            "page not available",
            "tidak dapat menemukan akun ini",
            "video saat ini tidak tersedia",
        )
    ):
        return "unavailable"
    if any(
        p in low
        for p in (
            "verify to continue",
            "drag the slider",
            "seret penggeser",
            "captcha",
        )
    ):
        return "challenge"
    if "too fast" in low or "try again later" in low:
        return "rate_limited"
    return None


def ensure_logged_in(context: BrowserContext, config: BotConfig) -> str:
    from cookies_tool import normalize_cookie_list

    path = BASE_DIR / "cookies_tiktok.json"
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, list):
        raise ValueError("cookies_tiktok.json harus berisi daftar cookie.")
    cookies = normalize_cookie_list(raw, site="tiktok")
    if not any(c["name"] in {"sessionid", "sessionid_ss"} and c["value"] and c["expires"] > time.time()
               for c in cookies):
        raise ValueError("Cookie sesi TikTok kosong atau sudah kedaluwarsa.")
    previous = [dict(c, expires=1) for c in context.cookies()
                if c["domain"].lstrip(".").lower() == "tiktok.com"
                or c["domain"].lower().endswith(".tiktok.com")]
    if previous:
        context.add_cookies(previous)
    context.add_cookies(cookies)
    page = context.new_page()
    try:
        response = page.goto(TT_PROFILE_URL, wait_until="domcontentloaded", timeout=30000)
        if response is None or response.status >= 400:
            raise RuntimeError("TikTok gagal memuat profil sesi.")
        page.wait_for_url(re.compile(r"^https://www\.tiktok\.com/(?:@[\w.]+/?|login(?:/[^?#]*)?)(?:[?#].*)?$"), wait_until="commit", timeout=15000)
        match = re.fullmatch(r"/@([\w.]+)/?", urlsplit(page.url).path)
        if not match:
            raise RuntimeError("TikTok meminta login saat membuka profil dari cookies_tiktok.json.")
        actor = match[1]
        if config.tt_username and config.tt_username.lstrip("@").casefold() != actor.casefold():
            raise RuntimeError(f"Profil sesi TikTok @{actor} berbeda dari TT_USERNAME.")
        logger.info("Login dari cookies_tiktok.json terverifikasi sebagai @%s.", actor)
        return actor
    finally:
        page.close()


def _save_screenshot(page: Page, screenshot_dir: Path, prefix: str) -> Path:
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    ts = int(time.time() * 1000)
    out = screenshot_dir / f"tiktok_{prefix}_{ts}.png"
    page.screenshot(path=str(out), full_page=False, type="png")
    return out


def execute_follow(
    tt_page: Page, hold_seconds: float, screenshot_dir: Path
) -> TTActionResult:
    """Follow a TikTok profile and capture a full-viewport screenshot for PR.Social."""
    tt_page.wait_for_timeout(3000)

    if _is_login_required(tt_page):
        return TTActionResult(status="challenge", message="TikTok belum login saat membuka profil.")

    issue = _is_unavailable_or_blocked(tt_page)
    if issue:
        return TTActionResult(status=issue, message=f"Halaman TikTok bermasalah ({issue}).")

    try:
        tt_page.wait_for_selector('[data-e2e="follow-button"]', timeout=12000)
    except Exception:
        pass

    state = tt_page.evaluate(
        """() => {
            const doneLabels = new Set(['following', 'friends', 'requested', 'mengikuti', 'teman', 'diminta']);
            const followLabels = new Set(['follow', 'follow back', 'ikuti', 'ikuti balik']);

            const btn = document.querySelector('[data-e2e="follow-button"]');
            if (btn && btn.offsetParent !== null) {
                const txt = (btn.innerText || '').trim().toLowerCase();
                if (doneLabels.has(txt)) {
                    return { found: 'already_done', text: txt };
                }
                if (followLabels.has(txt)) {
                    btn.setAttribute('data-bot-tt-follow', '1');
                    return { found: 'actionable', text: txt };
                }
            }
            return { found: 'none', text: '' };
        }"""
    )

    if state["found"] == "already_done":
        shot = _save_screenshot(tt_page, screenshot_dir, "follow")
        return TTActionResult(
            status="already_done",
            message=f"Akun TikTok sudah berstatus '{state['text']}'.",
            screenshot_path=shot,
        )

    if state["found"] != "actionable":
        return TTActionResult(status="not_found", message="Tombol Follow TikTok tidak ditemukan.")

    btn = tt_page.locator('[data-bot-tt-follow="1"]').first
    btn.click()
    tt_page.wait_for_timeout(int(hold_seconds * 1000))

    post_issue = _is_unavailable_or_blocked(tt_page)
    if post_issue:
        return TTActionResult(status=post_issue, message=f"TikTok menghentikan aksi ({post_issue}).")

    after = tt_page.evaluate(
        """() => {
            const doneLabels = new Set(['following', 'friends', 'requested', 'mengikuti', 'teman', 'diminta']);
            const btn = document.querySelector('[data-e2e="follow-button"]');
            if (!btn) return null;
            const txt = (btn.innerText || '').trim().toLowerCase();
            return doneLabels.has(txt) ? txt : null;
        }"""
    )
    if after:
        shot = _save_screenshot(tt_page, screenshot_dir, "follow")
        return TTActionResult(
            status="success",
            message=f"Berhasil Follow TikTok (status: {after}).",
            screenshot_path=shot,
        )

    return TTActionResult(
        status="not_found",
        message="Tombol Follow diklik tetapi status belum berubah menjadi Following/Requested.",
    )


def video_id(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc.lower() not in {"www.tiktok.com", "tiktok.com", "m.tiktok.com"}:
        return ""
    match = re.fullmatch(r"/(?:@[\w.\-]+/video|v)/(\d+)(?:\.html)?/?", parsed.path)
    return match[1] if match else ""


def _video_like_state(page: Page, expected: str):
    if not expected or video_id(page.url) != expected:
        return None, "wrong_target"
    icons = page.locator('[data-e2e="like-icon"]:visible, [data-e2e="browse-like-icon"]:visible')
    found = []
    for icon in icons.element_handles():
        state = icon.evaluate(r"""(el, id) => {
            const button = el.closest('button,[role=button]') || el;
            if (button.closest('[data-e2e*="comment"], aside')) return null;
            const fiberKey = Object.keys(el).find(k => k.startsWith('__reactFiber$'));
            let itemId;
            for (let fiber = el[fiberKey]; fiber; fiber = fiber.return) {
                const props = fiber.memoizedProps;
                itemId = props?.itemId || props?.item?.id;
                if (itemId || fiber.stateNode?.tagName === 'ARTICLE') break;
            }
            const article = button.closest('article,[data-item-id]');
            const cardId = itemId || article?.getAttribute('data-item-id');
            if (cardId) {
                if (String(cardId) !== id) return null;
            } else {
                const scope = article || button.closest('main');
                if (!scope || !scope.querySelector('video')) return null;
                const ids = [...scope.querySelectorAll('a[href*="/video/"]')]
                    .map(a => a.pathname.match(/\/video\/(\d+)/)?.[1]).filter(Boolean);
                if (!ids.length || ids.some(value => value !== id)) return null;
            }
            return button.getAttribute('aria-pressed') || el.getAttribute('aria-pressed') || 'unknown';
        }""", expected)
        if state is not None:
            found.append((icon, state))
    return found[0] if len(found) == 1 else (None, "ambiguous")


def execute_like(page: Page, expected: str, pending: Path, hold_seconds: float) -> TTActionResult:
    for attempt in range(2):
        if attempt:
            logger.info("Memuat ulang video %s untuk membaca status Like.", expected)
            page.reload(wait_until="domcontentloaded", timeout=30000)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            icon, state = _video_like_state(page, expected)
            if state == "wrong_target":
                return TTActionResult("unconfirmed", "URL TikTok berbeda dari video task.")
            if state == "true":
                return TTActionResult("success" if pending.exists() else "already_done", f"Like aktif pada video {expected}.")
            if state == "false" and attempt == 0 and not pending.exists():
                try:
                    pending.touch(exist_ok=False)
                except FileExistsError:
                    continue
                icon.click(timeout=5000)
                pending.write_text("clicked", encoding="utf-8")
                logger.info("Tombol Like pada video %s diklik satu kali.", expected)
                page.wait_for_timeout(int(hold_seconds * 1000))
            page.wait_for_timeout(350)
    return TTActionResult("unconfirmed", f"Status Like video {expected} belum pasti ({state}).")
