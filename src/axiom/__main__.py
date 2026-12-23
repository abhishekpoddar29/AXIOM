"""Explicit launch entry. Doctor, backup, restore, and tray commands never call live LLM APIs."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AXIOM durable project chat")
    parser.add_argument(
        "command",
        nargs="?",
        choices=("serve", "doctor", "backup", "restore", "tray"),
        default="serve",
    )
    parser.add_argument("target", nargs="?", help="Archive path for backup or restore")
    parser.add_argument("--config", help="Non-secret TOML configuration path")
    parser.add_argument("--json", action="store_true", help="Print structured JSON output")
    parser.add_argument(
        "--include-credentials",
        action="store_true",
        help="Include local Google credentials directory inside a backup archive",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing AXIOM database during restore",
    )
    parser.add_argument(
        "--no-autostart",
        action="store_true",
        help="Start the tray supervisor without launching AXIOM automatically",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run the supervisor without a Windows tray icon",
    )
    parser.add_argument(
        "--install-startup",
        action="store_true",
        help="Install the Windows Startup folder launcher for AXIOM Tray and exit",
    )
    parser.add_argument(
        "--remove-startup",
        action="store_true",
        help="Remove the Windows Startup folder launcher for AXIOM Tray and exit",
    )
    args = parser.parse_args(argv)

    from dotenv import load_dotenv

    load_dotenv(os.environ.get("AXIOM_ENV_FILE", ".env"), override=False)
    for name, value in {
        "LANGSMITH_TRACING": "false",
        "ANONYMIZED_TELEMETRY": "false",
        "DO_NOT_TRACK": "1",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    }.items():
        os.environ.setdefault(name, value)

    from axiom.config import ConfigError, load_settings

    try:
        settings = load_settings(args.config)
    except ConfigError as exc:
        print(f"AXIOM configuration error: {exc}", file=sys.stderr)
        return 2

    if args.command == "doctor":
        from axiom.diagnostics import build_report

        report = build_report(settings)
        print(
            json.dumps(report, indent=2)
            if args.json
            else f"AXIOM Phase {report['phase']}: {report['status']}"
        )
        return 0 if report["status"] == "ok" else 1

    if args.command == "backup":
        from axiom.backup import BackupError, create_backup

        if not args.target:
            print("Specify a destination .tar.gz path: axiom backup <dest.tar.gz>", file=sys.stderr)
            return 2
        try:
            receipt = create_backup(
                settings.data_dir,
                Path(args.target),
                include_credentials=args.include_credentials,
            )
        except BackupError as exc:
            print(f"AXIOM backup failed: {exc}", file=sys.stderr)
            return 1
        print(
            json.dumps(receipt.to_dict(), indent=2)
            if args.json
            else f"Backup written: {receipt.archive} ({receipt.file_count} files, SHA-256 {receipt.archive_sha256[:16]})"
        )
        return 0

    if args.command == "restore":
        from axiom.backup import BackupError, restore_backup
        from axiom.storage import DataDirectoryInUseError

        if not args.target:
            print("Specify a backup .tar.gz path: axiom restore <archive.tar.gz>", file=sys.stderr)
            return 2
        try:
            receipt = restore_backup(Path(args.target), settings.data_dir, force=args.force)
        except (BackupError, DataDirectoryInUseError) as exc:
            print(f"AXIOM restore failed: {exc}", file=sys.stderr)
            return 1
        print(
            json.dumps(receipt.to_dict(), indent=2)
            if args.json
            else f"Restored {receipt.file_count} files into {receipt.data_dir} (schema v{receipt.schema_version})."
        )
        return 0

    if args.command == "tray":
        from axiom.desktop_host import AxiomSupervisor, run_desktop_host

        if args.install_startup:
            path = AxiomSupervisor(settings).install_startup()
            print(f"Installed Windows Startup launcher: {path}")
            return 0
        if args.remove_startup:
            removed = AxiomSupervisor(settings).remove_startup()
            print("Removed Windows Startup launcher." if removed else "Startup launcher not installed.")
            return 0
        return run_desktop_host(
            settings,
            auto_start=not args.no_autostart,
            headless=args.headless,
        )

    import uvicorn

    from axiom.app import create_app

    bundle = settings.config_path.parent / "ui" / "dist"
    frontend = bundle if (bundle / "index.html").is_file() else None
    uvicorn.run(
        create_app(settings, frontend_dir=frontend),
        host=settings.host,
        port=settings.port,
        access_log=False,
        timeout_graceful_shutdown=5,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
