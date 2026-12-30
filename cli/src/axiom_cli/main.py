"""AXIOM Workspace CLI entry point (`axiom`)."""

from __future__ import annotations

import argparse
import getpass
import sys
import webbrowser
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from axiom_cli import DEFAULT_IMAGE_TAG, __version__
from axiom_cli.auth import (
    LoginError,
    fetch_usage,
    is_headless_session,
    login_device_flow,
    login_pkce,
    revoke_key,
)
from axiom_cli.runner import (
    RunnerError,
    ensure_docker,
    ensure_images,
    runtime_status,
    start_runtime,
    stop_runtime,
)
from axiom_cli.store import LocalStore

console = Console()


def _format_credits(bucket: dict[str, Any] | None) -> str:
    if not isinstance(bucket, dict):
        return "—"
    used = float(bucket.get("used_usd", 0.0))
    limit = float(bucket.get("limit_usd", 0.0))
    used_cr = round(used * 100.0, 1)
    limit_cr = round(limit * 100.0, 1)
    pct = int(round((used / limit) * 100)) if limit > 0 else 0
    return f"{used_cr:g} / {limit_cr:g} credits ({pct}%)"


def _cmd_login(args: argparse.Namespace, store: LocalStore) -> int:
    cfg = store.load_config()
    gateway_url = (args.gateway or cfg["gateway_url"]).rstrip("/")
    use_device = bool(args.device_flow or is_headless_session())

    try:
        if use_device:
            console.print("[bold cyan]AXIOM Device Sign-In[/bold cyan]")
            payload = login_device_flow(
                gateway_url,
                on_prompt=lambda url, code: console.print(
                    Panel(
                        f"1. Open: [bold]{url}[/bold]\n2. Enter code: [bold green]{code}[/bold green]",
                        title="Connect AXIOM",
                        border_style="cyan",
                    )
                ),
            )
        else:
            console.print("[bold cyan]Opening browser to sign in to AXIOM...[/bold cyan]")
            payload = login_pkce(
                gateway_url,
                open_browser=not args.no_browser,
                on_url=lambda url: console.print(f"[dim]If the browser did not open, visit:[/dim]\n{url}"),
            )
    except LoginError as exc:
        console.print(f"[bold red]Sign-in failed:[/bold red] {exc}")
        return 1

    virtual_key = str(payload.get("api_key") or payload.get("virtual_key") or "").strip()
    if not virtual_key:
        console.print("[bold red]Sign-in failed:[/bold red] Gateway did not return a session key.")
        return 1

    in_keyring = store.set_hosted_key(virtual_key)
    handle = payload.get("handle") or payload.get("email") or "member"
    plan = payload.get("plan") or "free"
    store.save_config(
        {
            "gateway_url": gateway_url,
            "auth_mode": "hosted",
            "handle": handle,
            "email": payload.get("email"),
            "plan": plan,
        }
    )

    storage_note = (
        "Saved securely in your OS Keyring."
        if in_keyring
        else f"OS Keyring unavailable; saved with 0600 permissions in {store.fallback_creds_path}."
    )
    console.print(
        Panel(
            f"[bold green]Signed in as {handle}[/bold green] (plan: [cyan]{plan}[/cyan])\n"
            f"[dim]{storage_note}[/dim]\n\n"
            "Next step: run [bold]axiom up[/bold] to launch your local AXIOM workspace.",
            title="AXIOM Connected",
            border_style="green",
        )
    )
    return 0


def _resolve_active_credentials(store: LocalStore) -> tuple[str, str]:
    cfg = store.load_config()
    mode = cfg["auth_mode"]
    if mode == "byok":
        key = store.get_byok_key()
        if not key:
            raise RunnerError("BYOK mode is selected, but no DeepSeek API key is saved. Run `axiom config --byok`.")
        return "byok", key
    key = store.get_hosted_key()
    if not key:
        raise RunnerError(
            "You are not signed in yet. Run `axiom login` for a free hosted account, "
            "or `axiom config --byok` to use your own DeepSeek API key."
        )
    return "hosted", key


def _cmd_up(args: argparse.Namespace, store: LocalStore) -> int:
    cfg = store.load_config()
    port = int(args.port or cfg["port"])
    tag = args.tag or cfg["image_tag"] or DEFAULT_IMAGE_TAG
    try:
        auth_mode, api_key = _resolve_active_credentials(store)
        with_web = bool(args.with_web_sandbox or args.full)
        info = start_runtime(
            store,
            port=port,
            tag=tag,
            auth_mode=auth_mode,
            gateway_url=cfg["gateway_url"],
            api_key=api_key,
            project_dirs=args.project,
            with_web_sandbox=with_web,
            enable_public_web=bool(args.full),
            enable_sidecars=not args.no_sidecars,
            pull_always=bool(args.pull),
            on_status=lambda msg: console.print(f"[cyan]•[/cyan] {msg}"),
        )
    except RunnerError as exc:
        console.print(f"[bold red]Could not start AXIOM:[/bold red] {exc}")
        return 1

    store.save_config({"port": port, "image_tag": tag})
    url = info["url"]
    open_url = info.get("open_url") or url
    if not args.no_browser:
        webbrowser.open(open_url)

    sandbox_label = "[green]ready[/green]" if info["sidecars"].get("sandbox") else "[yellow]off[/yellow]"
    win_state = info["sidecars"].get("windows")
    lines = [
        f"Workspace: [bold cyan]{open_url if args.no_browser else url}[/bold cyan]",
        f"Mode:      [bold]{auth_mode.upper()}[/bold]  |  Image: [dim]{info['image']}[/dim]",
        f"Sandbox:   {sandbox_label}",
    ]
    if win_state is not None:
        win_label = "[green]ready[/green]" if win_state else "[yellow]off[/yellow]"
        lines.append(f"Windows:   {win_label} (native folder picker)")
    if info["projects"]:
        lines.append(f"Projects:  {', '.join(info['projects'])}")
    lines.append("\nStop anytime with [bold]axiom down[/bold].")

    console.print(Panel("\n".join(lines), title="AXIOM is Running", border_style="green"))
    return 0


def _cmd_down(_args: argparse.Namespace, store: LocalStore) -> int:
    stopped = stop_runtime(store)
    if stopped:
        console.print("[green]AXIOM stopped.[/green] Your chats and local memory are preserved.")
    else:
        console.print("[dim]AXIOM was not running. Local sidecars cleaned up.[/dim]")
    return 0


def _cmd_status(_args: argparse.Namespace, store: LocalStore) -> int:
    cfg = store.load_config()
    st = runtime_status(store, cfg["port"])
    table = Table(title="AXIOM Workspace Status", show_header=False, border_style="cyan")
    table.add_column("Item", style="bold")
    table.add_column("Value")
    table.add_row("CLI Version", __version__)
    table.add_row("Auth Mode", cfg["auth_mode"])
    table.add_row("Account", cfg.get("handle") or ("BYOK" if cfg["auth_mode"] == "byok" else "Not signed in"))
    table.add_row("Image Tag", cfg["image_tag"])
    table.add_row("Container", st["container_state"])
    table.add_row("Workspace URL", f"{st['url']} ({'healthy' if st['healthy'] else 'offline'})")
    table.add_row("Sandbox Runner", "online" if st["sandbox_runner"] else "offline")
    if st["windows_connector"] is not None:
        table.add_row("Windows Picker", "online" if st["windows_connector"] else "offline")
    console.print(table)
    return 0


def _cmd_usage(_args: argparse.Namespace, store: LocalStore) -> int:
    cfg = store.load_config()
    if cfg["auth_mode"] == "byok":
        console.print(
            Panel(
                "You are running in [bold]BYOK mode[/bold] directly against DeepSeek.\n"
                "AXIOM applies no daily credit limits. Check billing directly in your DeepSeek console.",
                title="AXIOM Usage",
                border_style="cyan",
            )
        )
        return 0
    key = store.get_hosted_key()
    if not key:
        console.print("[yellow]Not signed in.[/yellow] Run `axiom login` first.")
        return 1
    try:
        data = fetch_usage(cfg["gateway_url"], key)
    except LoginError as exc:
        console.print(f"[bold red]Usage check failed:[/bold red] {exc}")
        return 1

    table = Table(title="AXIOM Account & Credits", show_header=False, border_style="cyan")
    table.add_column("Field", style="bold")
    table.add_column("Value")
    table.add_row("Account", str(data.get("handle") or data.get("email") or "member"))
    table.add_row("Plan", str(data.get("plan_label") or data.get("plan") or "Free Starter"))
    table.add_row("Models", ", ".join(data.get("models_allowed") or ["flash"]))
    table.add_row("Today", _format_credits(data.get("daily")))
    table.add_row("This Month", _format_credits(data.get("monthly")))
    update = data.get("update")
    if isinstance(update, dict) and update.get("available"):
        table.add_row("Update", f"New release {update.get('latest_tag')} available — run `axiom update`")
    console.print(table)
    return 0


def _cmd_upgrade(_args: argparse.Namespace, store: LocalStore) -> int:
    cfg = store.load_config()
    key = store.get_hosted_key()
    if not key:
        console.print("[yellow]Sign in first with `axiom login` to view upgrade options.[/yellow]")
        return 1
    try:
        data = fetch_usage(cfg["gateway_url"], key)
    except LoginError as exc:
        console.print(f"[bold red]Could not check account:[/bold red] {exc}")
        return 1
    url = data.get("upgrade_url")
    if isinstance(url, str) and url.startswith(("https://", "http://")):
        console.print(f"[cyan]Opening upgrade checkout:[/cyan] {url}")
        webbrowser.open(url)
        return 0
    console.print(
        Panel(
            "AXIOM Pro ($9/month) checkout is opening in Wave 2.\n"
            "Need unlimited usage right now? Switch to your own DeepSeek key with:\n\n"
            "  [bold]axiom config --byok[/bold]",
            title="AXIOM Pro",
            border_style="cyan",
        )
    )
    return 0


def _cmd_config(args: argparse.Namespace, store: LocalStore) -> int:
    cfg = store.load_config()
    updates: dict[str, Any] = {}

    if args.byok is not None:
        key = args.byok.strip()
        if not key:
            key = getpass.getpass("Enter your DeepSeek API key (input hidden): ").strip()
        if not key or len(key) < 8:
            console.print("[bold red]Invalid API key.[/bold red] Provide a valid DeepSeek API key.")
            return 1
        in_keyring = store.set_byok_key(key)
        updates["auth_mode"] = "byok"
        storage_note = "OS Keyring" if in_keyring else str(store.fallback_creds_path)
        console.print(f"[green]BYOK key saved[/green] ({storage_note}). Switched to BYOK mode.")

    if args.hosted:
        if not store.get_hosted_key():
            console.print("[yellow]No hosted session key found.[/yellow] Run `axiom login` first.")
            return 1
        updates["auth_mode"] = "hosted"
        console.print("[green]Switched back to Hosted mode.[/green]")

    if args.gateway:
        updates["gateway_url"] = args.gateway.rstrip("/")
        console.print(f"Gateway URL set to [cyan]{updates['gateway_url']}[/cyan].")

    if args.tag:
        updates["image_tag"] = args.tag.strip()
        console.print(f"Image tag set to [cyan]{updates['image_tag']}[/cyan].")

    if args.port:
        updates["port"] = int(args.port)
        console.print(f"Default port set to [cyan]{updates['port']}[/cyan].")

    if updates:
        cfg = store.save_config(updates)
        console.print("[dim]Run `axiom up` to apply changes to your running workspace.[/dim]")
        return 0

    table = Table(title="AXIOM CLI Configuration", show_header=False, border_style="cyan")
    table.add_column("Setting", style="bold")
    table.add_column("Value")
    table.add_row("Home Directory", str(store.home))
    table.add_row("Auth Mode", cfg["auth_mode"])
    table.add_row("Gateway URL", cfg["gateway_url"])
    table.add_row("Image Tag", cfg["image_tag"])
    table.add_row("Port", str(cfg["port"]))
    table.add_row("Hosted Key", "saved" if store.get_hosted_key() else "not set")
    table.add_row("BYOK Key", "saved" if store.get_byok_key() else "not set")
    console.print(table)
    return 0


def _cmd_update(args: argparse.Namespace, store: LocalStore) -> int:
    cfg = store.load_config()
    tag = args.tag or cfg["image_tag"] or DEFAULT_IMAGE_TAG
    try:
        docker_bin = ensure_docker()
        ensure_images(
            docker_bin,
            tag,
            with_web_sandbox=bool(args.with_web_sandbox),
            pull_always=True,
            on_status=lambda msg: console.print(f"[cyan]•[/cyan] {msg}"),
        )
    except RunnerError as exc:
        console.print(f"[bold red]Update failed:[/bold red] {exc}")
        return 1

    store.save_config({"image_tag": tag})
    console.print(f"[green]Updated AXIOM images to {tag}.[/green]")
    st = runtime_status(store, cfg["port"])
    if st["container_state"] == "running":
        console.print("[dim]Run `axiom up` to restart your workspace on the new image.[/dim]")
    return 0


def _cmd_logout(_args: argparse.Namespace, store: LocalStore) -> int:
    cfg = store.load_config()
    key = store.get_hosted_key()
    if key:
        revoke_key(cfg["gateway_url"], key)
        store.delete_hosted_key()
    store.save_config({"handle": None, "email": None, "plan": None})
    console.print("[green]Signed out of AXIOM.[/green] Your hosted session key has been revoked.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="axiom",
        description="AXIOM — Local-first AI engineering workspace CLI.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"axiom-workspace {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_login = sub.add_parser("login", help="Sign in once with GitHub to get a free hosted key.")
    p_login.add_argument("--device-flow", action="store_true", help="Use terminal code login (SSH/headless).")
    p_login.add_argument("--no-browser", action="store_true", help="Print the login URL without opening a browser.")
    p_login.add_argument("--gateway", help="Override the AXIOM gateway URL.")

    p_up = sub.add_parser("up", help="Start your local AXIOM workspace and open it in the browser.")
    p_up.add_argument("--port", type=int, help="Localhost port (default: 7860).")
    p_up.add_argument("--tag", help=f"Docker image tag (default: {DEFAULT_IMAGE_TAG}).")
    p_up.add_argument("--project", action="append", help="Mount a local project folder into AXIOM (repeatable).")
    p_up.add_argument("--full", action="store_true", help="Enable all capabilities at once (Python + Web/Playwright sandboxes, Windows folder picker, public web/PDF & weather tools).")
    p_up.add_argument("--with-web-sandbox", action="store_true", help="Also pull the Chromium web verification sandbox.")
    p_up.add_argument("--no-browser", action="store_true", help="Do not open the browser automatically.")
    p_up.add_argument("--no-sidecars", action="store_true", help="Skip local sandbox runner and Windows folder picker.")
    p_up.add_argument("--pull", action="store_true", help="Force re-pulling Docker images before starting.")

    sub.add_parser("down", help="Stop AXIOM cleanly while preserving your local chats and memory.")
    sub.add_parser("status", help="Show container, sandbox runner, and account status.")
    sub.add_parser("usage", help="Check your daily and monthly AXIOM credits.")
    sub.add_parser("upgrade", help="Open AXIOM Pro upgrade details.")

    p_cfg = sub.add_parser("config", help="Configure BYOK, hosted mode, gateway URL, or image tag.")
    p_cfg.add_argument("--byok", nargs="?", const="", help="Save your own DeepSeek API key and switch to BYOK mode.")
    p_cfg.add_argument("--hosted", action="store_true", help="Switch back to your hosted AXIOM account.")
    p_cfg.add_argument("--gateway", help="Set the AXIOM gateway URL.")
    p_cfg.add_argument("--tag", help="Set the default Docker image tag.")
    p_cfg.add_argument("--port", type=int, help="Set the default local port.")

    p_upd = sub.add_parser("update", help="Pull the latest prebuilt AXIOM Docker images.")
    p_upd.add_argument("--tag", help="Pull a specific image tag.")
    p_upd.add_argument("--with-web-sandbox", action="store_true", help="Also update the Web/Playwright sandbox image.")

    sub.add_parser("logout", help="Revoke your hosted session key and sign out.")
    return parser


def main(argv: list[str] | None = None, *, store: LocalStore | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    active_store = store or LocalStore()
    handlers = {
        "login": _cmd_login,
        "up": _cmd_up,
        "down": _cmd_down,
        "status": _cmd_status,
        "usage": _cmd_usage,
        "upgrade": _cmd_upgrade,
        "config": _cmd_config,
        "update": _cmd_update,
        "logout": _cmd_logout,
    }
    return handlers[args.command](args, active_store)


if __name__ == "__main__":
    sys.exit(main())
