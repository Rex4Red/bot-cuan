"""Main runner for the PR.Social bot (Instagram & TikTok Follow/Like)."""

from __future__ import annotations

import logging
import random
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import BrowserContext, Page, sync_playwright
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

import instagram
import pr_social
import tiktok_handler
from config import BotConfig, load_config

console = Console()


@dataclass
class RunStats:
    completed: int = 0
    on_review: int = 0
    unconfirmed: int = 0
    failed: int = 0
    skipped: int = 0
    total_reward: float = 0.0
    tiktok_likes_in_review: int = 0

    @property
    def processed(self) -> int:
        return self.completed + self.tiktok_likes_in_review


def _setup_logging(config: BotConfig) -> None:
    log_file = config.log_dir / "bot.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[
            RichHandler(console=console, rich_tracebacks=True, show_path=False),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
    )


def _parse_reward(reward_str: str) -> float:
    cleaned = reward_str.replace("$", "").replace(",", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def _random_between(low: float, high: float) -> float:
    return random.uniform(low, high)


def _execute_active_task(
    pr_page: Page,
    context: BrowserContext,
    action: str,
    target_label: str,
    reward_str: str,
    config: BotConfig,
    stats: RunStats,
) -> bool:
    """Run the Open -> Target Action (Instagram/TikTok) -> Check/Upload flow on an active task.

    Returns False if the bot must halt immediately (e.g. rate-limit or login challenge).
    """
    logger = logging.getLogger("bot")
    target_page: Page | None = None
    network = config.network
    screenshot_path: Path | None = None

    if network == "tiktok" and action == "like":
        return _execute_tiktok_like(pr_page, config, stats, reward_str)

    try:
        if network == "tiktok" and action == "follow":
            panel = pr_page.locator(".tk:visible")
            links = panel.locator('a[data-go="do-open"]:visible')
            urls = set(links.evaluate_all("els => els.map(el => el.href)"))
            if len(urls) != 1 or not panel.get_by_text("Follow on TikTok", exact=True).is_visible():
                logger.warning("Target Follow belum jelas. Task tetap aktif.")
                return False
            match = re.fullmatch(r"https://(?:www\.)?tiktok\.com/@([\w.-]+)/?(?:[?#].*)?", urls.pop(), re.I)
            if not match or (target_label.startswith("@") and target_label[1:].casefold() != match[1].casefold()):
                logger.warning("Identitas profil pada task tidak cocok.")
                return False
            expected_profile = match[1]
        target_page = pr_social.open_target_in_new_tab(pr_page, context, network=network)
        hold_sec = _random_between(config.action_hold_min_sec, config.action_hold_max_sec)

        if network == "tiktok":
            if action == "follow":
                title = target_page.locator('[data-e2e="user-title"]:visible')
                title.wait_for(timeout=10000)
                if (not re.fullmatch(r"https://(?:www\.)?tiktok\.com/@" + re.escape(expected_profile) + r"/?(?:[?#].*)?", target_page.url, re.I)
                    or title.inner_text().strip().lstrip("@").casefold() != expected_profile.casefold()):
                    logger.warning("Profil TikTok yang terbuka berbeda dari target.")
                    return False
                logger.info("Profil target Follow terverifikasi: @%s", expected_profile)
                res = tiktok_handler.execute_follow(
                    target_page, hold_seconds=hold_sec, screenshot_dir=config.screenshot_dir
                )
            else:
                logger.warning("Tipe task TikTok '%s' belum didukung. Melewati %s.", action, target_label)
                pr_social.cancel_or_report_task(pr_page, broken_link=False)
                stats.skipped += 1
                return True
            platform_name = "TikTok"
            screenshot_path = res.screenshot_path
            if not screenshot_path or res.status not in {"already_done", "success"}:
                logger.warning("Follow belum terkonfirmasi: %s. Task tetap aktif.", res.message)
                return False
        else:
            if action == "follow":
                res = instagram.execute_follow(target_page, hold_seconds=hold_sec)
            elif action == "like":
                res = instagram.execute_like(target_page, hold_seconds=hold_sec)
            else:
                logger.warning("Tipe task Instagram '%s' belum didukung. Melewati %s.", action, target_label)
                pr_social.cancel_or_report_task(pr_page, broken_link=False)
                stats.skipped += 1
                return True
            platform_name = "Instagram"

        logger.info("[%s] %s: %s", target_label, platform_name, res.message)

        if res.status in {"rate_limited", "challenge"}:
            logger.error(
                "%s mendeteksi batas aktivitas / tantangan login (%s). "
                "Membatalkan task aktif & menghentikan bot demi keamanan akun.",
                platform_name,
                res.status,
            )
            try:
                pr_social.cancel_or_report_task(pr_page, broken_link=False)
            except Exception:
                pass
            return False

        if res.status == "unavailable":
            pr_social.cancel_or_report_task(pr_page, broken_link=config.cancel_on_broken_link)
            stats.skipped += 1
            return True

        if res.status == "not_found":
            pr_social.cancel_or_report_task(pr_page, broken_link=False)
            stats.skipped += 1
            return True

    finally:
        if target_page is not None and not target_page.is_closed():
            target_page.close()

    confirm = pr_social.confirm_selected_task(pr_page, screenshot_path=screenshot_path)
    if confirm.success:
        reward_val = _parse_reward(reward_str)
        stats.completed += 1
        if "on review" in confirm.message.lower():
            stats.on_review += 1
        stats.total_reward += reward_val
        logger.info(
            "[green]SUKSES[/green] %s (%s/%s) +%s | %s | Total selesai: %d",
            target_label,
            network,
            action,
            reward_str,
            confirm.message,
            stats.completed,
            extra={"markup": True},
        )
    else:
        stats.failed += 1
        stats.unconfirmed += 1
        logger.warning(
            "[yellow]GAGAL VERIFIKASI[/yellow] %s: %s",
            target_label,
            confirm.message,
            extra={"markup": True},
        )
        pr_social.cancel_or_report_task(pr_page, broken_link=False)

    return True


def _execute_tiktok_like(page, config, stats, reward):
    logger = logging.getLogger("bot")
    panel = page.locator(".tk:visible")
    links = panel.locator('a[data-go="do-open"]:visible')
    link = links.first
    try:
        if not panel.get_by_text("Like on TikTok", exact=True).is_visible():
            raise ValueError("Panel aktif bukan Like on TikTok.")
        href = link.get_attribute("href", timeout=5000) or ""
        if any(other.get_attribute("href") != href for other in links.all()):
            raise ValueError("Panel mempunyai beberapa target berbeda.")
        expected = tiktok_handler.video_id(href)
        if not expected and not re.fullmatch(r"https://(?:vt|vm)\.tiktok\.com/[a-zA-Z0-9]+/?", href):
            raise ValueError("Tautan task belum dikenali sebagai video TikTok.")
        with page.expect_popup(timeout=10000) as popup:
            link.click()
        tab = popup.value
        try:
            tab.wait_for_load_state("domcontentloaded")
            expected = expected or tiktok_handler.video_id(tab.url)
            if not expected:
                raise ValueError("Tautan TikTok tidak mengarah ke halaman video.")
            pending = config.profile_dir / f".tiktok-like-{expected}"
            res = tiktok_handler.execute_like(tab, expected, pending, config.action_hold_min_sec)
        finally:
            tab.close()
        logger.info("%s", res.message)
        clicked = pending.exists() and pending.read_text(encoding="utf-8") == "clicked"
        if res.status not in {"success", "already_done"} and not (clicked and res.status == "unconfirmed"
                and res.message.startswith("Status Like video")):
            raise ValueError(res.message)
        if link.get_attribute("href") != href:
            raise ValueError("Panel verifikasi sudah berpindah video.")
        panel.get_by_role("button", name="Check my like", exact=True).click(timeout=8000)
        logger.info("Check my like diklik untuk video %s.", expected)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            text = "\n".join(panel.all_inner_texts())
            status = re.search(r"^(Approved|On review|Sent for review|Rejected)[.!]?$", text, re.I | re.M)
            if status:
                logger.info("Verifikasi PR.Social video %s: %s", expected, status[1])
                if status[1].lower() == "rejected":
                    stats.failed += 1
                    return False
                if status[1].lower() == "approved":
                    stats.completed += 1
                    stats.total_reward += _parse_reward(reward)
                else:
                    stats.on_review += 1
                    stats.tiktok_likes_in_review += 1
                pending.unlink(missing_ok=True)
                return True
            again = panel.get_by_role("button", name=re.compile(r"^Check again", re.I))
            if again.is_visible():
                raise ValueError("PR.Social meminta pemeriksaan ulang: " + text[-450:])
            page.wait_for_timeout(500)
        raise ValueError("PR.Social belum memberikan hasil eksplisit setelah Check my like.")
    except Exception as exc:
        stats.unconfirmed += 1
        logger.warning("Task Like tetap aktif: %s", exc)
        return False


def _print_summary(stats: RunStats, network: str) -> None:
    table = Table(title=f"Ringkasan Sesi PR.Social ({network.upper()}) Bot")
    table.add_column("Metrik", style="cyan")
    table.add_column("Nilai", style="bold white")
    table.add_row("Task Selesai", str(stats.completed))
    table.add_row("Menunggu Review", str(stats.on_review))
    table.add_row("Belum Terkonfirmasi", str(stats.unconfirmed))
    table.add_row("Gagal Verifikasi", str(stats.failed))
    table.add_row("Dilewati", str(stats.skipped))
    table.add_row("Estimasi Reward", f"${stats.total_reward:.4f}")
    console.print()
    console.print(table)


def run_bot(config: BotConfig) -> int:
    logger = logging.getLogger("bot")
    stats = RunStats()
    attempted_keys: set[str] = set()
    blocked_actions: set[str] = set()

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(config.profile_dir),
            headless=config.headless,
            viewport={"width": 1366, "height": 840},
            args=["--disable-blink-features=AutomationControlled"],
        )

        try:
            pr_page = context.pages[0] if context.pages else context.new_page()

            # 1. Verify target network session first
            if config.network == "tiktok":
                preferred_acc = tiktok_handler.ensure_logged_in(context, config)
            else:
                instagram.ensure_logged_in(context, config)
                preferred_acc = config.ig_username

            # 2. Verify PR.Social session & navigate to selected network tasks
            pr_social.ensure_logged_in(pr_page, config)
            pr_social.ensure_network_tasks_view(pr_page, config.network)

            if config.inspect_dom:
                out_path = config.log_dir / "dom_inspect.json"
                pr_social.dump_dom_snapshot(pr_page, out_path, network=config.network)
                logger.info("Snapshot DOM disimpan ke %s", out_path)
                return 0

            if config.dry_run:
                tasks = pr_social.list_visible_tasks(pr_page, network=config.network)
                filtered = [t for t in tasks if t.action in config.allowed_actions]
                logger.info(
                    "Dry-run (%s): ditemukan %d task (%d sesuai filter '%s').",
                    config.network,
                    len(tasks),
                    len(filtered),
                    config.task_types,
                )
                for t in filtered:
                    console.print(
                        f"  - [{t.action.upper()}] {t.target} | {t.reward} | {t.places_left}"
                    )
                return 0

            # 3. Check if there's an existing 'In progress' task left open
            if config.network == "tiktok" and "like" in config.allowed_actions:
                pr_page.goto("https://pr.social/my-tasks", wait_until="domcontentloaded")
                pr_page.locator(".trow:visible").or_(pr_page.get_by_text(
                    re.compile(r"^No tasks(?: yet)?[.!]?$", re.I))).first.wait_for(timeout=10000)
                active = pr_page.locator(".trow:visible").filter(has_text="Like on TikTok").filter(
                    has=pr_page.get_by_text("In progress", exact=True))
                if active.count() == 1:
                    active.click()
                    pr_page.get_by_role("button", name="Check my like", exact=True).wait_for()
                else:
                    pr_social.ensure_network_tasks_view(pr_page, config.network)
            panel_state = pr_social.get_detail_panel_state(pr_page)
            if panel_state.get("hasInProgress") and panel_state.get("checkBtn"):
                active_action = str(panel_state.get("activeAction") or "")
                if active_action in config.allowed_actions:
                    logger.info(
                        "Melanjutkan task 'In progress' yang sudah aktif (%s)...",
                        active_action,
                    )
                    keep_going = _execute_active_task(
                        pr_page=pr_page,
                        context=context,
                        action=active_action,
                        target_label="in_progress_task",
                        reward_str="$0",
                        config=config,
                        stats=stats,
                    )
                    if not keep_going:
                        return 1
                    delay = _random_between(config.min_delay_sec, config.max_delay_sec)
                    logger.info("Jeda %.1f detik sebelum task berikutnya...", delay)
                    time.sleep(delay)

            # 4. Main task loop
            empty_page_rounds = 0
            while stats.processed < config.max_tasks:
                visible_tasks = pr_social.list_visible_tasks(pr_page, network=config.network)
                candidate = next(
                    (
                        t
                        for t in visible_tasks
                        if t.action in config.allowed_actions
                        and t.action not in blocked_actions
                        and t.unique_key not in attempted_keys
                    ),
                    None,
                )

                if candidate is None:
                    if pr_social.go_next_page(pr_page):
                        empty_page_rounds = 0
                        continue
                    empty_page_rounds += 1
                    if empty_page_rounds >= 2:
                        logger.info("Tidak ada lagi task %s baru yang tersedia.", config.network)
                        break
                    logger.info("Refresh daftar task PR.Social (%s)...", config.network)
                    pr_page.reload(wait_until="domcontentloaded", timeout=30000)
                    pr_social.ensure_network_tasks_view(pr_page, config.network)
                    continue

                empty_page_rounds = 0
                attempted_keys.add(candidate.unique_key)
                logger.info(
                    "Memulai task [%s/%s] %s (%s)...",
                    config.network.upper(),
                    candidate.action.upper(),
                    candidate.target,
                    candidate.reward,
                )

                try:
                    pr_social.select_task(pr_page, candidate)
                    start_res = pr_social.start_selected_task(
                        pr_page, preferred_account=preferred_acc
                    )
                    if not start_res.started:
                        logger.warning(
                            "[yellow]Tidak bisa mulai %s (%s):[/yellow] %s",
                            candidate.target,
                            start_res.code,
                            start_res.message,
                            extra={"markup": True},
                        )
                        if "another task in progress" in start_res.message.lower():
                            return 1
                        if start_res.code == "limit":
                            logger.info(
                                "PR.Social membatasi task sementara (%s). Bot berhenti agar aman.",
                                start_res.code,
                            )
                            break
                        if start_res.code in {"iggone", "igprivate", "igfirst"}:
                            blocked_actions.add(candidate.action)
                            stats.skipped += 1
                            if config.allowed_actions.issubset(blocked_actions):
                                logger.info(
                                    "Semua tipe task yang dipilih ditahan PR.Social (%s). Bot berhenti.",
                                    start_res.code,
                                )
                                break
                            logger.warning(
                                "Task %s ditahan PR.Social (%s); lanjut mencari tipe task lain.",
                                candidate.action,
                                start_res.code,
                            )
                            continue
                        if start_res.code == "cooldown":
                            time.sleep(15)
                            attempted_keys.discard(candidate.unique_key)
                            continue
                        stats.skipped += 1
                        continue

                    keep_going = _execute_active_task(
                        pr_page=pr_page,
                        context=context,
                        action=candidate.action,
                        target_label=candidate.target,
                        reward_str=candidate.reward,
                        config=config,
                        stats=stats,
                    )
                    if not keep_going:
                        return 1
                except Exception as exc:
                    stats.failed += 1
                    logger.exception("Error saat memproses %s: %s", candidate.target, exc)
                    if config.network == "tiktok":
                        return 1
                    try:
                        pr_social.cancel_or_report_task(pr_page, broken_link=False)
                    except Exception:
                        pass

                if stats.processed >= config.max_tasks:
                    break

                delay = _random_between(config.min_delay_sec, config.max_delay_sec)
                logger.info("Jeda %.1f detik sebelum task berikutnya...", delay)
                time.sleep(delay)

        finally:
            _print_summary(stats, config.network)
            context.close()

    return 0


def main() -> int:
    try:
        config = load_config()
    except ValueError as exc:
        console.print(f"[red]Konfigurasi tidak valid:[/red] {exc}")
        return 2

    _setup_logging(config)

    try:
        return run_bot(config)
    except KeyboardInterrupt:
        console.print("\n[yellow]Bot dihentikan oleh pengguna (Ctrl+C).[/yellow]")
        return 130
    except Exception as exc:
        logging.getLogger("bot").exception("Bot berhenti karena error: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
