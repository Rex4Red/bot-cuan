"""PR.Social Playwright handler for Instagram and TikTok tasks."""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from playwright.sync_api import BrowserContext, Locator, Page, TimeoutError as PlaywrightTimeoutError

from config import BASE_DIR, BotConfig, NetworkType
from cookies_tool import normalize_cookie_list

logger = logging.getLogger("pr_social")

TaskAction = Literal["follow", "like"]


def tasks_url_for(network: NetworkType) -> str:
    return f"https://pr.social/tasks?net={network}"


@dataclass(frozen=True)
class PRTaskItem:
    """Represents a single task row in the PR.Social task list."""

    index: int
    row_id: str
    network: NetworkType
    action: TaskAction
    title: str
    target: str
    reward: str
    places_left: str

    @property
    def unique_key(self) -> str:
        if self.row_id:
            return f"{self.network}:{self.action}:{self.row_id}"
        return f"{self.network}:{self.action}:{self.target}:{self.reward}"


@dataclass(frozen=True)
class StartResult:
    """Result of clicking Start on a PR.Social task."""

    started: bool
    code: str
    message: str


@dataclass(frozen=True)
class ConfirmResult:
    """Result of confirming or submitting a PR.Social task."""

    success: bool
    message: str


def _try_reapply_saved_cookies(page: Page, target_url: str) -> bool:
    cookie_file = BASE_DIR / "cookies_pr_social.json"
    if not cookie_file.exists():
        return False
    try:
        raw = json.loads(cookie_file.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return False
        cookies = normalize_cookie_list(raw, site="pr_social")
        if not cookies:
            return False
        page.context.add_cookies(cookies)
        page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2000)
        return "/login" not in page.url
    except Exception as exc:
        logger.debug("Gagal memuat ulang cookies_pr_social.json: %s", exc)
        return False


def ensure_logged_in(page: Page, config: BotConfig) -> None:
    """Navigate to PR.Social tasks for the chosen network and ensure user session is active."""
    target_url = tasks_url_for(config.network)
    logger.info("Membuka %s ...", target_url)
    page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(2000)

    if "/login" not in page.url:
        logger.info("Sesi PR.Social sudah aktif (%s).", page.url)
        return

    if _try_reapply_saved_cookies(page, target_url):
        logger.info("Sesi PR.Social dipulihkan dari cookies_pr_social.json.")
        return

    if config.headless:
        raise RuntimeError(
            "PR.Social membutuhkan login & verifikasi Cloudflare Turnstile. "
            "Jalankan pertama kali dengan HEADLESS=false atau perbarui cookies_pr_social.json."
        )

    if config.pr_social_email:
        email_input = page.locator(
            'input[placeholder*="name@mail.com"], input[type="email"], input[type="text"]'
        ).first
        if email_input.count() > 0 and email_input.is_visible() and not email_input.input_value():
            email_input.fill(config.pr_social_email)

    if config.pr_social_password:
        pwd_input = page.locator('input[type="password"]').first
        if pwd_input.count() > 0 and pwd_input.is_visible() and not pwd_input.input_value():
            pwd_input.fill(config.pr_social_password)

    print(
        "\n[PR.SOCIAL LOGIN] Halaman login terdeteksi (dilindungi Cloudflare Turnstile).\n"
        "Email & password sudah diisi otomatis jika kosong.\n"
        "Silakan selesaikan verifikasi Turnstile & klik 'Sign in' di jendela browser.\n"
        "Menunggu hingga masuk ke halaman Tasks..."
    )

    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        if "/login" not in page.url and "/tasks" in page.url:
            page.wait_for_timeout(1500)
            logger.info("Login PR.Social berhasil!")
            return
        page.wait_for_timeout(1000)

    raise TimeoutError("Waktu tunggu login manual PR.Social habis (5 menit).")


def ensure_network_tasks_view(page: Page, network: NetworkType) -> None:
    """Ensure PR.Social is showing the tasks list for the selected network."""
    target_url = tasks_url_for(network)
    if f"net={network}" not in page.url or "/tasks" not in page.url:
        page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2000)

    try:
        locator = (
            page.locator("button.trow")
            .or_(
                page.get_by_text(
                    re.compile(r"(Follow|Like) on (Instagram|TikTok)|No tasks", re.I)
                )
            )
            .first
        )
        locator.wait_for(state="visible", timeout=15000)
    except PlaywrightTimeoutError:
        logger.warning("Daftar task %s lambat dimuat atau kosong.", network)


def get_detail_panel_state(page: Page) -> dict[str, object]:
    """Inspect the right-hand task detail panel on PR.Social."""
    return page.evaluate(
        """() => {
            const buttons = Array.from(document.querySelectorAll('button, a'))
                .filter(el => el.offsetParent !== null)
                .map(el => (el.innerText || '').trim())
                .filter(Boolean);

            const tk = document.querySelector('.tk');
            const tkText = tk ? (tk.innerText || '') : (document.body.innerText || '');

            const hasInProgress = tkText.includes('In progress');
            const startBtn = document.querySelector('button[data-go="start"]')?.innerText?.trim()
                || buttons.find(t => /^Start\\b/i.test(t))
                || null;
            const checkBtn = document.querySelector('button[data-go="apicheck"], button[data-go="file"], button[data-go="send"]')?.innerText?.trim()
                || buttons.find(t => /^(Check\\s+my|Add screenshot|Send for review)/i.test(t))
                || null;

            let activeAction = null;
            if (/Follow on (Instagram|TikTok)\\s+In progress/i.test(tkText)) activeAction = 'follow';
            else if (/Like on (Instagram|TikTok)\\s+In progress/i.test(tkText)) activeAction = 'like';

            return {
                hasInProgress,
                startBtn,
                checkBtn,
                activeAction,
            };
        }"""
    )


def list_visible_tasks(page: Page, network: NetworkType = "instagram") -> list[PRTaskItem]:
    """Extract Follow and Like task rows currently visible in the center list."""
    raw_items = page.evaluate(
        """(net) => {
            document.querySelectorAll('[data-bot-task-idx]').forEach(el => {
                el.removeAttribute('data-bot-task-idx');
            });

            const results = [];
            const seenEls = new Set();

            const primaryRows = Array.from(document.querySelectorAll('button.trow, .trow'));
            for (const row of primaryRows) {
                if (row.offsetParent === null || seenEls.has(row)) continue;
                const rowText = (row.innerText || '').trim();

                let action = null;
                if (net === 'tiktok') {
                    if (/Follow on TikTok/i.test(rowText)) action = 'follow';
                    else if (/Like on TikTok/i.test(rowText)) action = 'like';
                } else {
                    if (/Follow on Instagram/i.test(rowText)) action = 'follow';
                    else if (/Like on Instagram/i.test(rowText)) action = 'like';
                }
                if (!action) continue;

                seenEls.add(row);
                const idx = results.length;
                row.setAttribute('data-bot-task-idx', String(idx));

                const rowId = (row.getAttribute('data-row') || '').trim();
                const titleLine = rowText.split('\\n')[0].trim();
                const rewardMatch = rowText.match(/\\$\\d+\\.\\d+/);
                const targetMatch = rowText.match(/@[A-Za-z0-9._-]+/);
                const leftMatch = rowText.match(/([\\d,]+\\s+left)/i);

                results.push({
                    index: idx,
                    row_id: rowId,
                    action,
                    title: titleLine,
                    target: targetMatch ? targetMatch[0] : (rowId ? `${action}#${rowId}` : `task_${idx}`),
                    reward: rewardMatch ? rewardMatch[0] : '$0',
                    places_left: leftMatch ? leftMatch[1] : '',
                });
            }

            return results;
        }""",
        network,
    )

    return [
        PRTaskItem(
            index=int(item["index"]),
            row_id=str(item["row_id"]),
            network=network,
            action=item["action"],
            title=str(item["title"]),
            target=str(item["target"]),
            reward=str(item["reward"]),
            places_left=str(item["places_left"]),
        )
        for item in raw_items
    ]


def select_task(page: Page, task: PRTaskItem) -> None:
    """Click a task row in the list and wait for the detail panel to show it."""
    row = page.locator(f'[data-bot-task-idx="{task.index}"]').first
    row.scroll_into_view_if_needed()
    row.click()
    page.wait_for_timeout(800)


def _classify_note(note_text: str) -> str:
    low = note_text.lower()
    if "cannot find your instagram account" in low:
        return "iggone"
    if "account is private" in low or "found the account private" in low:
        return "igprivate"
    if "checking the follows you have sent" in low or "your follows are being checked" in low:
        return "igfirst"
    if "already have" in low and ("active" in low or "progress" in low):
        return "active"
    if "start in" in low or "cooldown" in low or "wait" in low:
        return "cooldown"
    if "daily limit" in low or "hourly limit" in low or "limit" in low:
        return "limit"
    if "no longer available" in low or "taken" in low:
        return "taken"
    return "blocked"


def start_selected_task(page: Page, preferred_account: str = "") -> StartResult:
    """Click Start on the selected task and detect either active state or PR.Social notice."""
    start_btn = page.locator('button[data-go="start"]').first
    if start_btn.count() == 0:
        start_btn = page.locator("button").filter(has_text=re.compile(r"^Start\b", re.I)).first

    if start_btn.count() == 0 or not start_btn.is_visible():
        active_el = page.locator(
            'button[data-go="apicheck"], button[data-go="file"], a[data-go="do-open"]'
        ).first
        if active_el.count() > 0 and active_el.is_visible():
            return StartResult(True, "ok", "Task sudah dalam status aktif.")
        note_text = _read_detail_note(page)
        if note_text:
            return StartResult(False, _classify_note(note_text), note_text)
        return StartResult(False, "no_start_btn", "Tombol Start tidak ditemukan.")

    start_btn.click()

    deadline = time.monotonic() + 14.0
    picked_account = False
    while time.monotonic() < deadline:
        page.wait_for_timeout(350)

        active_loc = page.locator(
            'a[data-go="do-open"], button[data-go="apicheck"], button[data-go="file"], .drop[data-go="file"]'
        ).first
        if active_loc.count() > 0 and active_loc.is_visible():
            page.wait_for_timeout(400)
            return StartResult(True, "ok", "Task berhasil dimulai.")

        pick_rows = page.locator('[data-go="ax-pick"]')
        if pick_rows.count() > 0 and not picked_account:
            picked_account = True
            chosen = pick_rows.first
            if preferred_account:
                matched = pick_rows.filter(
                    has_text=re.compile(re.escape(preferred_account), re.I)
                ).first
                if matched.count() > 0:
                    chosen = matched
            chosen.click()
            continue

        note_text = _read_detail_note(page)
        start_still_visible = (
            page.locator('button[data-go="start"]').count() > 0
            and page.locator('button[data-go="start"]').first.is_visible()
        )
        if note_text and not start_still_visible:
            return StartResult(False, _classify_note(note_text), note_text)

        toast_txt = page.evaluate(
            """() => {
                const el = document.querySelector('.toast, [role="status"]');
                return el ? (el.innerText || '').trim() : '';
            }"""
        )
        if toast_txt and any(
            w in toast_txt.lower() for w in ("error", "limit", "wait", "taken", "unavailable")
        ):
            return StartResult(False, _classify_note(toast_txt), toast_txt)

    note_text = _read_detail_note(page)
    if note_text:
        return StartResult(False, _classify_note(note_text), note_text)
    return StartResult(False, "timeout", "Timeout menunggu PR.Social memulai task.")


def _read_detail_note(page: Page) -> str:
    return page.evaluate(
        """() => {
            const notes = Array.from(document.querySelectorAll('.tk .note, .tk .ferr, .tk-b'));
            for (const n of notes) {
                if (n.offsetParent !== null) {
                    const txt = (n.innerText || '').trim();
                    if (txt) return txt.replace(/\\s+/g, ' ');
                }
            }
            return '';
        }"""
    )


def _find_step1_link_locator(page: Page, network: NetworkType) -> Locator | None:
    """Locate the clickable target link/button inside the Step 1 panel."""
    domain = "tiktok.com" if network == "tiktok" else "instagram.com"
    selectors = [
        'a[data-go="do-open"]',
        f'a[href*="{domain}"]',
        '.lrow a',
    ]
    for sel in selectors:
        loc = page.locator(sel)
        count = loc.count()
        for i in range(count):
            candidate = loc.nth(i)
            try:
                if candidate.is_visible():
                    return candidate
            except Exception:
                continue
    return None


def open_target_in_new_tab(
    page: Page, context: BrowserContext, network: NetworkType = "instagram"
) -> Page:
    """Click the PR.Social Step 1 link so PR.Social records Step 1, returning the target tab."""
    link_loc = _find_step1_link_locator(page, network)
    if link_loc is None:
        raise RuntimeError(f"Link target {network} pada panel task tidak ditemukan.")

    href = link_loc.get_attribute("href")
    logger.debug("Menemukan elemen link %s (href=%s)", network, href)

    try:
        with context.expect_page(timeout=8000) as new_page_info:
            link_loc.click()
        target_page = new_page_info.value
        target_page.wait_for_load_state("domcontentloaded", timeout=20000)
        return target_page
    except PlaywrightTimeoutError:
        logger.debug("Klik link tidak membuka tab baru langsung; cek fallback href/URL.")

    domain = "tiktok.com" if network == "tiktok" else "instagram.com"
    if domain in page.url:
        raise RuntimeError("Link terbuka di tab yang sama bukan tab baru.")

    if href and domain in href:
        target_page = context.new_page()
        target_page.goto(href, wait_until="domcontentloaded", timeout=20000)
        return target_page

    raw_text = (link_loc.inner_text() or "").strip()
    if f"{domain}/" in raw_text and "..." not in raw_text:
        url = raw_text if raw_text.startswith("http") else f"https://{raw_text}"
        target_page = context.new_page()
        target_page.goto(url, wait_until="domcontentloaded", timeout=20000)
        return target_page

    raise RuntimeError(f"Tidak bisa membuka tab {network} dari tombol link PR.Social.")


def _submit_screenshot_task(page: Page, screenshot_path: Path | None) -> ConfirmResult:
    """Upload screenshot via PR.Social file chooser and click 'Send for review'."""
    if screenshot_path is None or not screenshot_path.exists():
        return ConfirmResult(
            success=False,
            message="Task ini butuh screenshot bukti tetapi file screenshot tidak tersedia.",
        )

    trigger = page.locator('button[data-go="file"], .drop[data-go="file"]').first
    trigger.wait_for(state="visible", timeout=8000)

    with page.expect_file_chooser(timeout=8000) as fc_info:
        trigger.click()
    fc_info.value.set_files(str(screenshot_path))
    page.wait_for_timeout(1200)

    # Wait if "Send in {time}" countdown is active before Send for review enables
    deadline = time.monotonic() + 35.0
    send_btn = page.locator('button[data-go="send"]').first
    while time.monotonic() < deadline:
        if send_btn.count() > 0 and send_btn.is_visible() and send_btn.is_enabled():
            break
        page.wait_for_timeout(800)

    if send_btn.count() == 0 or not send_btn.is_visible():
        note_msg = _read_detail_note(page) or "Tombol Send for review tidak muncul setelah upload."
        return ConfirmResult(success=False, message=note_msg)

    send_btn.click()

    up_deadline = time.monotonic() + 25.0
    while time.monotonic() < up_deadline:
        page.wait_for_timeout(800)
        next_btn = page.locator('button[data-go="next"]').first
        if next_btn.count() > 0 and next_btn.is_visible():
            try:
                next_btn.click()
                page.wait_for_timeout(600)
            except Exception:
                pass
            return ConfirmResult(
                success=True,
                message="Screenshot berhasil dikirim ke antrean review PR.Social (On review).",
            )
        tk_text = page.locator(".tk").first.inner_text() if page.locator(".tk").count() > 0 else ""
        if "screenshot sent" in tk_text.lower() or "on review" in tk_text.lower():
            return ConfirmResult(
                success=True,
                message="Screenshot berhasil dikirim ke antrean review PR.Social (On review).",
            )
        if page.locator('button[data-go="send"]').count() == 0 and page.locator('button[data-go="file"]').count() == 0:
            return ConfirmResult(
                success=True,
                message="Screenshot berhasil dikirim (On review).",
            )

    return ConfirmResult(success=False, message="Timeout menunggu upload screenshot selesai.")


def confirm_selected_task(page: Page, screenshot_path: Path | None = None) -> ConfirmResult:
    """Confirm task via 'Check my follow/like' OR upload screenshot + 'Send for review'."""
    page.bring_to_front()

    # Check if this task uses screenshot submission (e.g. Follow on TikTok)
    file_trigger = page.locator('button[data-go="file"], .drop[data-go="file"]').first
    apicheck_btn = page.locator('button[data-go="apicheck"]').first
    if (apicheck_btn.count() == 0 or not apicheck_btn.is_visible()) and (
        file_trigger.count() > 0 and file_trigger.is_visible()
    ):
        return _submit_screenshot_task(page, screenshot_path)

    check_btn = apicheck_btn
    if check_btn.count() == 0:
        check_btn = (
            page.locator("button")
            .filter(has_text=re.compile(r"Check\s+(my\s+(follow|like)|again)", re.I))
            .first
        )

    check_btn.wait_for(state="visible", timeout=8000)
    check_btn.click()

    retried_after_wait = False
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        page.wait_for_timeout(800)

        next_btn = page.locator('button[data-go="next"]').first
        if next_btn.count() > 0 and next_btn.is_visible():
            tk_text = page.locator(".tk").first.inner_text() if page.locator(".tk").count() > 0 else ""
            is_review = "on review" in tk_text.lower() or "sent for review" in tk_text.lower()
            try:
                next_btn.click()
                page.wait_for_timeout(600)
            except Exception:
                pass
            msg = (
                "Task dikirim ke antrean review PR.Social (On review)."
                if is_review
                else "Task terverifikasi dan disetujui PR.Social."
            )
            return ConfirmResult(success=True, message=msg)

        apicheck_visible = (
            page.locator('button[data-go="apicheck"]').count() > 0
            and page.locator('button[data-go="apicheck"]').first.is_visible()
        )
        checking_visible = (
            page.locator('button:has-text("Checking")').count() > 0
            and page.locator('button:has-text("Checking")').first.is_visible()
        )

        if not apicheck_visible and not checking_visible:
            wait_btn = page.locator('button:has-text("Check again in")').first
            if wait_btn.count() > 0 and wait_btn.is_visible():
                wait_txt = wait_btn.inner_text().strip()
                m = re.search(r"(\d+)\s*s", wait_txt)
                wait_sec = int(m.group(1)) if m else 30
                if not retried_after_wait and wait_sec <= 35:
                    retried_after_wait = True
                    logger.info(
                        "PR.Social masih mengecek (%s); menunggu %ds lalu Check again...",
                        wait_txt,
                        wait_sec + 1,
                    )
                    time.sleep(wait_sec + 1)
                    deadline = time.monotonic() + 25.0
                    again_btn = page.locator('button[data-go="apicheck"]').first
                    if again_btn.count() > 0 and again_btn.is_visible():
                        again_btn.click()
                        continue
                note_msg = _read_detail_note(page) or wait_txt
                return ConfirmResult(success=False, message=note_msg)
            return ConfirmResult(success=True, message="Task terverifikasi oleh PR.Social.")

        if apicheck_visible and not checking_visible:
            btn_text = (page.locator('button[data-go="apicheck"]').first.inner_text() or "").strip()
            if "check again" in btn_text.lower():
                if not retried_after_wait:
                    retried_after_wait = True
                    page.wait_for_timeout(2000)
                    page.locator('button[data-go="apicheck"]').first.click()
                    continue
                note_msg = _read_detail_note(page) or "PR.Social meminta Check again."
                return ConfirmResult(success=False, message=note_msg)

    return ConfirmResult(
        success=False,
        message="Timeout menunggu hasil konfirmasi Check my follow/like.",
    )


def cancel_or_report_task(page: Page, broken_link: bool = False) -> bool:
    """Click 'Link does not work' or 'Cancel task' and confirm the 2-step prompt."""
    page.bring_to_front()

    if broken_link:
        report_btn = page.locator('button[data-go="report"]').first
        if report_btn.count() > 0 and report_btn.is_visible():
            report_btn.click()
            page.wait_for_timeout(600)
            confirm_btn = page.locator('button[data-go="reported"]').first
            if confirm_btn.count() > 0 and confirm_btn.is_visible():
                confirm_btn.click()
                page.wait_for_timeout(1000)
                return True

    cancel_btn = page.locator('button[data-go="cancel"]').first
    if cancel_btn.count() > 0 and cancel_btn.is_visible():
        cancel_btn.click()
        page.wait_for_timeout(500)
        yes_btn = page.locator('button[data-go="cancel-yes"]').first
        if yes_btn.count() > 0 and yes_btn.is_visible():
            yes_btn.click()
            page.wait_for_timeout(1000)
            return True

    return False


def go_next_page(page: Page) -> bool:
    """Attempt to click the next-page pagination button in the task list."""
    next_btn = page.locator('button.pg-b[aria-label="Next page"]').first
    if next_btn.count() > 0 and next_btn.is_visible() and next_btn.is_enabled():
        next_btn.click()
        page.wait_for_timeout(1800)
        return True
    return False


def dump_dom_snapshot(page: Page, output_path: Path, network: NetworkType = "instagram") -> None:
    """Save visible controls and parsed task rows to JSON for selector debugging."""
    snapshot = page.evaluate(
        """() => {
            const buttons = Array.from(document.querySelectorAll('button, a'))
                .filter(el => el.offsetParent !== null)
                .map(el => ({
                    tag: el.tagName,
                    text: (el.innerText || '').trim().slice(0, 120),
                    href: el.getAttribute('href'),
                    cls: el.className,
                    aria: el.getAttribute('aria-label'),
                    go: el.getAttribute('data-go'),
                    row: el.getAttribute('data-row'),
                }));
            return {
                url: window.location.href,
                title: document.title,
                buttons,
            };
        }"""
    )
    tasks = [t.__dict__ for t in list_visible_tasks(page, network=network)]
    snapshot["parsed_tasks"] = tasks
    output_path.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
