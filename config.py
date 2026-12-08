"""Configuration and CLI argument loader for the PR.Social bot."""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

NetworkType = Literal["instagram", "tiktok"]
TaskTypeFilter = Literal["all", "follow", "like"]

BASE_DIR = Path(__file__).resolve().parent


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _parse_int(value: str | None, default: int, minimum: int = 0) -> int:
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value.strip())
    except ValueError as exc:
        raise ValueError(f"Expected integer, got {value!r}") from exc
    return max(minimum, parsed)


def _parse_float(value: str | None, default: float, minimum: float = 0.0) -> float:
    if value is None or not value.strip():
        return default
    try:
        parsed = float(value.strip())
    except ValueError as exc:
        raise ValueError(f"Expected number, got {value!r}") from exc
    return max(minimum, parsed)


@dataclass(frozen=True)
class BotConfig:
    """Runtime settings for PR.Social, Instagram, and TikTok automation."""

    pr_social_email: str
    pr_social_password: str
    ig_username: str
    ig_password: str
    tt_username: str
    network: NetworkType
    task_types: TaskTypeFilter
    max_tasks: int
    min_delay_sec: float
    max_delay_sec: float
    action_hold_min_sec: float
    action_hold_max_sec: float
    headless: bool
    cancel_on_broken_link: bool
    dry_run: bool
    inspect_dom: bool
    profile_dir: Path
    log_dir: Path
    screenshot_dir: Path

    @property
    def allowed_actions(self) -> set[str]:
        if self.task_types == "follow":
            return {"follow"}
        if self.task_types == "like":
            return {"like"}
        return {"follow", "like"}


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="PR.Social Bot (Instagram & TikTok Follow/Like via Playwright)."
    )
    parser.add_argument(
        "--net",
        dest="network",
        choices=["instagram", "tiktok"],
        default=None,
        help="Target social network on PR.Social (default from .env or 'instagram').",
    )
    parser.add_argument(
        "--type",
        dest="task_types",
        choices=["all", "follow", "like"],
        default=None,
        help="Filter task types to process (default from .env or 'all').",
    )
    parser.add_argument(
        "--max-tasks",
        type=int,
        default=None,
        help="Maximum number of tasks to attempt in this run.",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        default=None,
        help="Run browser without visible window (only use after sessions are already logged in).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect sessions and list detected tasks without clicking Start.",
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="Dump DOM structure of PR.Social tasks page to logs/dom_inspect.json for debugging.",
    )
    return parser


def load_config(argv: list[str] | None = None) -> BotConfig:
    """Load settings from .env and override with CLI arguments."""
    load_dotenv(BASE_DIR / ".env")
    args = build_arg_parser().parse_args(argv)

    pr_email = os.getenv("PR_SOCIAL_EMAIL", "").strip()
    pr_password = os.getenv("PR_SOCIAL_PASSWORD", "").strip()
    ig_username = os.getenv("IG_USERNAME", "").strip()
    ig_password = os.getenv("IG_PASSWORD", "").strip()
    tt_username = os.getenv("TT_USERNAME", "").strip()

    raw_net = (args.network or os.getenv("NETWORK", "instagram")).strip().lower()
    if raw_net not in {"instagram", "tiktok"}:
        raise ValueError("NETWORK must be one of: instagram, tiktok")
    network: NetworkType = raw_net  # type: ignore[assignment]

    raw_task_types = (args.task_types or os.getenv("TASK_TYPES", "all")).strip().lower()
    if raw_task_types not in {"all", "follow", "like"}:
        raise ValueError("TASK_TYPES must be one of: all, follow, like")
    task_types: TaskTypeFilter = raw_task_types  # type: ignore[assignment]

    max_tasks = (
        max(1, args.max_tasks)
        if args.max_tasks is not None
        else _parse_int(os.getenv("MAX_TASKS"), 15, minimum=1)
    )

    min_delay = _parse_float(os.getenv("MIN_DELAY_SEC"), 10.0, minimum=1.0)
    max_delay = _parse_float(os.getenv("MAX_DELAY_SEC"), 20.0, minimum=min_delay)

    hold_min = _parse_float(os.getenv("ACTION_HOLD_MIN_SEC"), 3.0, minimum=1.0)
    hold_max = _parse_float(os.getenv("ACTION_HOLD_MAX_SEC"), 6.0, minimum=hold_min)

    headless = (
        True if args.headless else _parse_bool(os.getenv("HEADLESS"), default=False)
    )
    if args.inspect or args.dry_run:
        headless = False if args.headless is None else headless

    cancel_on_broken = _parse_bool(os.getenv("CANCEL_ON_BROKEN_LINK"), default=False)

    profile_dir = BASE_DIR / "browser_profile"
    log_dir = BASE_DIR / "logs"
    screenshot_dir = BASE_DIR / "screenshots"
    profile_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    return BotConfig(
        pr_social_email=pr_email,
        pr_social_password=pr_password,
        ig_username=ig_username,
        ig_password=ig_password,
        tt_username=tt_username,
        network=network,
        task_types=task_types,
        max_tasks=max_tasks,
        min_delay_sec=min_delay,
        max_delay_sec=max_delay,
        action_hold_min_sec=hold_min,
        action_hold_max_sec=hold_max,
        headless=headless,
        cancel_on_broken_link=cancel_on_broken,
        dry_run=args.dry_run,
        inspect_dom=args.inspect,
        profile_dir=profile_dir,
        log_dir=log_dir,
        screenshot_dir=screenshot_dir,
    )
