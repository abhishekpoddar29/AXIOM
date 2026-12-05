"""Explicit launch entry. Doctor checks do not perform live API calls."""

from __future__ import annotations

import argparse
import json
import os
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AXIOM durable project chat")
    parser.add_argument("command", nargs="?", choices=("serve", "doctor"), default="serve")
    parser.add_argument("--config", help="Non-secret TOML configuration path")
    parser.add_argument("--json", action="store_true", help="Print the doctor report as JSON")
    parser.add_argument("--legacy-ui", action="store_true", help="Serve the Gradio workspace")
    args = parser.parse_args(argv)

    from dotenv import load_dotenv

    load_dotenv(os.environ.get("AXIOM_ENV_FILE", ".env"), override=False)
    for name, value in {
        "GRADIO_ANALYTICS_ENABLED": "False",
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

    import uvicorn

    from axiom.app import create_app

    bundle = settings.config_path.parent / "ui" / "dist"
    legacy = args.legacy_ui or os.environ.get("AXIOM_USE_GRADIO") == "1"
    frontend = bundle if not legacy and (bundle / "index.html").is_file() else None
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
