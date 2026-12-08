"""Console utility to capture, login, import, export, and inspect PR.Social & Instagram cookies."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Literal

from playwright.sync_api import Cookie, sync_playwright
from rich.console import Console
from rich.table import Table

from config import BASE_DIR, load_config

console = Console()

SiteScope = Literal["pr_social", "instagram", "tiktok", "all"]

SITE_URLS: dict[SiteScope, list[str]] = {
    "pr_social": ["https://pr.social"],
    "instagram": ["https://www.instagram.com"],
    "tiktok": ["https://www.tiktok.com"],
    "all": ["https://pr.social", "https://www.instagram.com", "https://www.tiktok.com"],
}

SITE_DOMAINS: dict[SiteScope, tuple[str, ...]] = {
    "pr_social": ("pr.social",),
    "instagram": ("instagram.com",),
    "tiktok": ("tiktok.com",),
    "all": ("pr.social", "instagram.com", "tiktok.com"),
}

DEFAULT_PROFILE_DIR = BASE_DIR / "browser_profile"


def _default_cookie_file(site: SiteScope) -> Path:
    if site == "pr_social":
        return BASE_DIR / "cookies_pr_social.json"
    if site == "instagram":
        return BASE_DIR / "cookies_instagram.json"
    if site == "tiktok":
        return BASE_DIR / "cookies_tiktok.json"
    return BASE_DIR / "cookies.json"


def _normalize_same_site(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    if val in {"strict"}:
        return "Strict"
    if val in {"no_restriction", "none"}:
        return "None"
    return "Lax"


def _matches_site(domain: str, site: SiteScope) -> bool:
    clean = domain.lstrip(".").lower()
    return any(clean == d or clean.endswith('.' + d) for d in SITE_DOMAINS[site])


def normalize_cookie_list(
    raw_cookies: list[dict[str, Any]], site: SiteScope = "pr_social"
) -> list[Cookie]:
    """Normalize Playwright or browser-extension cookie JSON for the selected site."""
    normalized: list[Cookie] = []
    for item in raw_cookies:
        name = item.get("name")
        value = item.get("value")
        domain = item.get("domain")
        if not name or value is None or not domain:
            continue

        if not _matches_site(str(domain), site):
            continue

        cookie: Cookie = {
            "name": str(name),
            "value": str(value),
            "domain": str(domain),
            "path": str(item.get("path") or "/"),
            "httpOnly": bool(item.get("httpOnly", False)),
            "secure": bool(item.get("secure", True)),
            "sameSite": _normalize_same_site(item.get("sameSite")),  # type: ignore[typeddict-item]
        }

        expires = item.get("expires") or item.get("expirationDate")
        if isinstance(expires, (int, float)) and expires > 0:
            cookie["expires"] = float(expires)
        else:
            # Session cookies without 'expires' are discarded when persistent context closes.
            cookie["expires"] = time.time() + 7 * 86400

        normalized.append(cookie)
    return normalized


def _filter_cookies(cookies: list[Cookie], site: SiteScope) -> list[Cookie]:
    return [c for c in cookies if _matches_site(str(c.get("domain", "")), site)]


def format_cookie_header(cookies: list[Cookie]) -> str:
    """Format cookies into an HTTP 'Cookie: k=v; ...' header string."""
    return "; ".join(f"{c['name']}={c['value']}" for c in cookies if c.get("name"))


def _print_cookie_table(
    cookies: list[Cookie], site: SiteScope, show_values: bool = False
) -> None:
    table = Table(title=f"Cookies ({site}) - {len(cookies)} total")
    table.add_column("Domain", style="cyan")
    table.add_column("Name", style="bold white")
    table.add_column("HttpOnly", style="magenta")
    table.add_column("Secure", style="green")
    if show_values:
        table.add_column("Value", style="yellow")

    for c in sorted(
        cookies, key=lambda x: (str(x.get("domain", "")), str(x.get("name", "")))
    ):
        row = [
            str(c.get("domain", "")),
            str(c.get("name", "")),
            "Yes" if c.get("httpOnly") else "No",
            "Yes" if c.get("secure") else "No",
        ]
        if show_values:
            row.append(str(c.get("value", "")))
        table.add_row(*row)

    console.print(table)
    if show_values and cookies:
        console.print("\n[bold cyan]Header Cookie:[/bold cyan]")
        console.print(format_cookie_header(cookies))


def cmd_login_pr(out_file: Path, profile_dir: Path, show_values: bool) -> int:
    """Open PR.Social login, pre-fill credentials, wait for Turnstile, and save cookies."""
    config = load_config([])
    profile_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=False,
            viewport={"width": 1280, "height": 800},
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto("https://pr.social/tasks?net=instagram", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(2000)

            if "/login" in page.url:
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

                console.print(
                    "\n[yellow]Selesaikan Cloudflare Turnstile & klik 'Sign in' di browser.[/yellow]\n"
                    "Menunggu hingga masuk ke halaman PR.Social Tasks..."
                )
                deadline = time.monotonic() + 300
                while time.monotonic() < deadline:
                    if "/login" not in page.url and "/tasks" in page.url:
                        page.wait_for_timeout(1500)
                        break
                    page.wait_for_timeout(1000)
                else:
                    console.print("[red]Timeout menunggu login PR.Social (5 menit).[/red]")
                    return 1

            cookies = _filter_cookies(context.cookies(SITE_URLS["pr_social"]), "pr_social")
        finally:
            context.close()

    if not cookies:
        console.print("[red]Cookie PR.Social tidak ditemukan setelah login.[/red]")
        return 1

    out_file.write_text(json.dumps(cookies, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[green]Berhasil mengambil {len(cookies)} cookies PR.Social ke {out_file}[/green]")
    _print_cookie_table(cookies, "pr_social", show_values=show_values)
    return 0


def cmd_login_ig(out_file: Path, profile_dir: Path, show_values: bool) -> int:
    """Open Instagram, pre-fill credentials if needed, wait for sessionid, and save cookies."""
    import instagram

    config = load_config([])
    profile_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=False,
            viewport={"width": 1280, "height": 800},
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            instagram.ensure_logged_in(context, config)
            cookies = _filter_cookies(context.cookies(SITE_URLS["instagram"]), "instagram")
        finally:
            context.close()

    if not cookies:
        console.print("[red]Cookie Instagram tidak ditemukan setelah login.[/red]")
        return 1

    out_file.write_text(json.dumps(cookies, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[green]Berhasil mengambil {len(cookies)} cookies Instagram ke {out_file}[/green]")
    _print_cookie_table(cookies, "instagram", show_values=show_values)
    return 0


def cmd_set_ig(
    sessionid: str,
    ds_user_id: str,
    csrftoken: str,
    out_file: Path,
    profile_dir: Path,
) -> int:
    """Save manually copied Instagram sessionid (from DevTools Application->Cookies) and import it."""
    exp = time.time() + 90 * 86400
    cookies: list[Cookie] = [
        {
            "name": "sessionid",
            "value": sessionid.strip(),
            "domain": ".instagram.com",
            "path": "/",
            "httpOnly": True,
            "secure": True,
            "sameSite": "None",
            "expires": exp,
        }
    ]
    if ds_user_id.strip():
        cookies.append(
            {
                "name": "ds_user_id",
                "value": ds_user_id.strip(),
                "domain": ".instagram.com",
                "path": "/",
                "httpOnly": False,
                "secure": True,
                "sameSite": "Lax",
                "expires": exp,
            }
        )
    if csrftoken.strip():
        cookies.append(
            {
                "name": "csrftoken",
                "value": csrftoken.strip(),
                "domain": ".instagram.com",
                "path": "/",
                "httpOnly": False,
                "secure": True,
                "sameSite": "Lax",
                "expires": exp,
            }
        )

    out_file.write_text(json.dumps(cookies, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[green]Berhasil menyimpan {len(cookies)} cookies Instagram ke {out_file}[/green]")
    return cmd_import(out_file, "instagram", profile_dir, quiet=False)


def cmd_set_pr(
    token: str,
    out_file: Path,
    profile_dir: Path,
) -> int:
    """Save manually copied PR.Social token cookie and import it."""
    exp = time.time() + 30 * 86400
    cookies: list[Cookie] = [
        {
            "name": "door",
            "value": "new",
            "domain": "pr.social",
            "path": "/",
            "httpOnly": False,
            "secure": False,
            "sameSite": "Lax",
            "expires": exp,
        },
        {
            "name": "token",
            "value": token.strip(),
            "domain": "pr.social",
            "path": "/",
            "httpOnly": True,
            "secure": True,
            "sameSite": "Strict",
            "expires": exp,
        },
    ]

    out_file.write_text(json.dumps(cookies, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[green]Berhasil menyimpan {len(cookies)} cookies PR.Social ke {out_file}[/green]")
    return cmd_import(out_file, "pr_social", profile_dir, quiet=False)


def cmd_set_tt(
    sessionid: str,
    out_file: Path,
    profile_dir: Path,
) -> int:
    """Save manually copied TikTok sessionid cookie and import it."""
    exp = time.time() + 90 * 86400
    val = sessionid.strip()
    cookies: list[Cookie] = [
        {
            "name": "sessionid",
            "value": val,
            "domain": ".tiktok.com",
            "path": "/",
            "httpOnly": True,
            "secure": True,
            "sameSite": "None",
            "expires": exp,
        },
        {
            "name": "sessionid_ss",
            "value": val,
            "domain": ".tiktok.com",
            "path": "/",
            "httpOnly": True,
            "secure": True,
            "sameSite": "None",
            "expires": exp,
        },
        {
            "name": "sid_tt",
            "value": val,
            "domain": ".tiktok.com",
            "path": "/",
            "httpOnly": True,
            "secure": True,
            "sameSite": "Lax",
            "expires": exp,
        },
    ]

    out_file.write_text(json.dumps(cookies, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[green]Berhasil menyimpan {len(cookies)} cookies TikTok ke {out_file}[/green]")
    return cmd_import(out_file, "tiktok", profile_dir, quiet=False)


def cmd_capture(
    cdp_url: str, site: SiteScope, out_file: Path, profile_dir: Path, show_values: bool
) -> int:
    """Connect to an already-running Chrome via CDP and save cookies for the selected site."""
    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(cdp_url)
        except Exception as exc:
            console.print(
                f"[red]Gagal terhubung ke Chrome CDP di {cdp_url}:[/red] {exc}\n"
                "Pastikan Chrome dijalankan dengan remote debugging, misalnya:\n"
                '  chrome.exe --remote-debugging-port=9222 --user-data-dir="C:\\temp\\chrome-debug"\n'
                "atau gunakan 'python cookies_tool.py login-pr' untuk login langsung."
            )
            return 1

        try:
            if not browser.contexts:
                console.print("[red]Tidak ada context browser yang aktif di Chrome.[/red]")
                return 1
            cookies = _filter_cookies(browser.contexts[0].cookies(SITE_URLS[site]), site)
        finally:
            browser.close()

    if not cookies:
        console.print(
            f"[yellow]Tidak ditemukan cookie untuk {site}.[/yellow] "
            "Pastikan Anda sudah login di Chrome tersebut."
        )
        return 1

    out_file.write_text(json.dumps(cookies, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[green]Berhasil menyimpan {len(cookies)} cookies ({site}) ke {out_file}[/green]")
    _print_cookie_table(cookies, site, show_values=show_values)

    return cmd_import(out_file, site, profile_dir, quiet=False)


def cmd_import(
    in_file: Path, site: SiteScope, profile_dir: Path, quiet: bool = False
) -> int:
    """Import cookies JSON into the bot's persistent browser profile."""
    if not in_file.exists():
        console.print(f"[red]File tidak ditemukan:[/red] {in_file}")
        return 1

    raw = json.loads(in_file.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        console.print("[red]Format JSON harus berupa list/array objek cookie.[/red]")
        return 1

    cookies = normalize_cookie_list(raw, site=site)
    if not cookies:
        console.print(f"[yellow]Tidak ada cookie ({site}) yang valid di file.[/yellow]")
        return 1

    profile_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=True,
        )
        try:
            context.add_cookies(cookies)
        finally:
            context.close()

    if not quiet:
        console.print(
            f"[green]Berhasil mengimpor {len(cookies)} cookies ({site}) ke profil {profile_dir}[/green]"
        )
    return 0


def cmd_export(
    site: SiteScope, out_file: Path, profile_dir: Path, show_values: bool
) -> int:
    """Export cookies for the selected site from ./browser_profile to JSON."""
    if not profile_dir.exists():
        console.print(f"[yellow]Profil belum ada di {profile_dir}[/yellow]")
        return 1

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=True,
        )
        try:
            cookies = _filter_cookies(context.cookies(SITE_URLS[site]), site)
        finally:
            context.close()

    if not cookies:
        console.print(f"[yellow]Belum ada cookie ({site}) di browser_profile.[/yellow]")
        return 1

    out_file.write_text(json.dumps(cookies, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[green]Diekspor {len(cookies)} cookies ({site}) ke {out_file}[/green]")
    _print_cookie_table(cookies, site, show_values=show_values)
    return 0


def cmd_status(site: SiteScope, profile_dir: Path, show_values: bool) -> int:
    """Display cookies currently stored in ./browser_profile."""
    if not profile_dir.exists():
        console.print(f"[yellow]Profil belum ada di {profile_dir}[/yellow]")
        return 1

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=True,
        )
        try:
            cookies = _filter_cookies(context.cookies(SITE_URLS[site]), site)
        finally:
            context.close()

    if not cookies:
        console.print(f"[yellow]Belum ada cookie ({site}) tersimpan.[/yellow]")
        return 0

    _print_cookie_table(cookies, site, show_values=show_values)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Tool console untuk mengambil, impor, dan ekspor cookies PR.Social (default) / Instagram."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_login = sub.add_parser(
        "login-pr",
        help="Login PR.Social lewat browser (Turnstile manual sekali), lalu ambil & simpan cookies PR.Social saja.",
    )
    p_login.add_argument(
        "--file",
        type=Path,
        default=_default_cookie_file("pr_social"),
        help="File output JSON (default: cookies_pr_social.json).",
    )
    p_login.add_argument("--show-values", action="store_true", help="Tampilkan nilai cookie & header di console.")

    p_login_ig = sub.add_parser(
        "login-ig",
        help="Login Instagram lewat browser (2FA/checkpoint manual jika ada), lalu simpan cookies Instagram.",
    )
    p_login_ig.add_argument(
        "--file",
        type=Path,
        default=_default_cookie_file("instagram"),
        help="File output JSON (default: cookies_instagram.json).",
    )
    p_login_ig.add_argument("--show-values", action="store_true", help="Tampilkan nilai cookie & header di console.")

    p_set_pr = sub.add_parser(
        "set-pr",
        help="Simpan cookie token PR.Social hasil salin manual dari DevTools Application -> Cookies.",
    )
    p_set_pr.add_argument("--token", required=True, help="Nilai cookie token PR.Social.")
    p_set_pr.add_argument(
        "--file",
        type=Path,
        default=_default_cookie_file("pr_social"),
        help="File output JSON (default: cookies_pr_social.json).",
    )

    p_set_ig = sub.add_parser(
        "set-ig",
        help="Simpan cookie sessionid Instagram hasil salin manual dari DevTools Application -> Cookies.",
    )
    p_set_ig.add_argument("--sessionid", required=True, help="Nilai cookie sessionid Instagram.")
    p_set_ig.add_argument("--ds-user-id", default="", help="Opsional: nilai cookie ds_user_id.")
    p_set_ig.add_argument("--csrftoken", default="", help="Opsional: nilai cookie csrftoken.")
    p_set_ig.add_argument(
        "--file",
        type=Path,
        default=_default_cookie_file("instagram"),
        help="File output JSON (default: cookies_instagram.json).",
    )

    p_set_tt = sub.add_parser(
        "set-tt",
        help="Simpan cookie sessionid TikTok hasil salin manual dari DevTools Application -> Cookies.",
    )
    p_set_tt.add_argument("--sessionid", required=True, help="Nilai cookie sessionid TikTok.")
    p_set_tt.add_argument(
        "--file",
        type=Path,
        default=_default_cookie_file("tiktok"),
        help="File output JSON (default: cookies_tiktok.json).",
    )

    p_cap = sub.add_parser(
        "capture",
        help="Ambil cookies (termasuk HttpOnly) dari Chrome aktif via CDP (default: pr_social saja).",
    )
    p_cap.add_argument("--site", choices=["pr_social", "instagram", "tiktok", "all"], default="pr_social")
    p_cap.add_argument("--cdp", default="http://127.0.0.1:9222", help="URL remote debugging Chrome.")
    p_cap.add_argument("--file", type=Path, default=None, help="File output JSON.")
    p_cap.add_argument("--show-values", action="store_true", help="Tampilkan nilai cookie & header di console.")

    p_imp = sub.add_parser(
        "import",
        help="Impor file cookies JSON ke browser_profile bot (default: pr_social saja).",
    )
    p_imp.add_argument("--site", choices=["pr_social", "instagram", "tiktok", "all"], default="pr_social")
    p_imp.add_argument("--file", type=Path, default=None, help="File input JSON.")

    p_exp = sub.add_parser(
        "export",
        help="Ekspor cookies dari browser_profile bot ke JSON (default: pr_social saja).",
    )
    p_exp.add_argument("--site", choices=["pr_social", "instagram", "tiktok", "all"], default="pr_social")
    p_exp.add_argument("--file", type=Path, default=None, help="File output JSON.")
    p_exp.add_argument("--show-values", action="store_true", help="Tampilkan nilai cookie & header di console.")

    p_st = sub.add_parser("status", help="Cek cookies yang tersimpan di browser_profile bot.")
    p_st.add_argument("--site", choices=["pr_social", "instagram", "tiktok", "all"], default="pr_social")
    p_st.add_argument("--show-values", action="store_true", help="Tampilkan nilai cookie & header di console.")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "login-pr":
        return cmd_login_pr(args.file, DEFAULT_PROFILE_DIR, args.show_values)
    if args.command == "login-ig":
        return cmd_login_ig(args.file, DEFAULT_PROFILE_DIR, args.show_values)
    if args.command == "set-pr":
        return cmd_set_pr(
            args.token,
            args.file,
            DEFAULT_PROFILE_DIR,
        )
    if args.command == "set-ig":
        return cmd_set_ig(
            args.sessionid,
            args.ds_user_id,
            args.csrftoken,
            args.file,
            DEFAULT_PROFILE_DIR,
        )
    if args.command == "set-tt":
        return cmd_set_tt(
            args.sessionid,
            args.file,
            DEFAULT_PROFILE_DIR,
        )

    site: SiteScope = args.site
    if args.command == "capture":
        out_file = args.file or _default_cookie_file(site)
        return cmd_capture(args.cdp, site, out_file, DEFAULT_PROFILE_DIR, args.show_values)
    if args.command == "import":
        in_file = args.file or _default_cookie_file(site)
        return cmd_import(in_file, site, DEFAULT_PROFILE_DIR)
    if args.command == "export":
        out_file = args.file or _default_cookie_file(site)
        return cmd_export(site, out_file, DEFAULT_PROFILE_DIR, args.show_values)
    if args.command == "status":
        return cmd_status(site, DEFAULT_PROFILE_DIR, args.show_values)
    return 1


if __name__ == "__main__":
    sys.exit(main())
