"""Authorize a test Google account on the host and load its local read-only grant."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from functools import partial
from pathlib import Path

import aiohttp
import requests
from fastmcp.exceptions import ToolError
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from axiom.config import ConfigError, google_token_file, load_settings
from axiom.web_http import HTTP_TIMEOUT, request_json

SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events.readonly",
)
TOKEN_URI = "https://oauth2.googleapis.com/token"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
_FILE_LIMIT = 32_768


@dataclass(frozen=True)
class GoogleGrant:
    account: str
    client_id: str
    client_secret: str = field(repr=False)
    refresh_token: str = field(repr=False)

    @classmethod
    def parse(cls, raw: bytes) -> GoogleGrant:
        try:
            data = json.loads(raw)
            if (
                len(raw) <= _FILE_LIMIT
                and isinstance(data, dict)
                and set(data) == {"account", "client_id", "client_secret", "refresh_token"}
                and all(
                    isinstance(v, str)
                    and v
                    and v.isascii()
                    and v.isprintable()
                    and not any(c.isspace() for c in v)
                    for v in data.values()
                )
                and data["client_id"].endswith(".apps.googleusercontent.com")
                and "@" in data["account"]
                and len(data["account"]) <= 254
            ):
                return cls(**data)
        except (ValueError, RecursionError):
            pass
        raise ToolError("Invalid AXIOM Google grant. Run the Google sign-in command again.")

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=path.parent, mode="w", encoding="ascii", delete=False
            ) as file:
                temporary = Path(file.name)
                json.dump(asdict(self), file)
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def refresh(self) -> Credentials:
        credentials = Credentials(
            token=None,
            client_id=self.client_id,
            client_secret=self.client_secret,
            refresh_token=self.refresh_token,
            token_uri=TOKEN_URI,
            scopes=SCOPES,
        )
        try:
            with requests.Session() as session:
                session.trust_env = False
                credentials.refresh(partial(Request(session), timeout=6, allow_redirects=False))
        except RefreshError:
            raise ToolError("Google authorization expired or was revoked. Sign in again.") from None
        except TransportError:
            raise ToolError("Could not reach Google to refresh access.") from None
        _check_scopes(credentials)
        if (
            not credentials.token
            or not credentials.valid
            or not credentials.token.isascii()
            or not credentials.token.isprintable()
            or any(c.isspace() for c in credentials.token)
        ):
            raise ToolError("Google did not issue a usable access token.")
        return credentials


def _check_scopes(credentials: Credentials) -> None:
    granted = credentials.granted_scopes
    if granted is not None and set(granted) != set(SCOPES):
        raise ToolError(
            "Google did not grant exactly the requested Gmail and Calendar read access."
        )


async def verify_account(session: aiohttp.ClientSession, token: str, expected: str) -> None:
    profile = await request_json(
        session,
        "Gmail",
        "GET",
        f"{GMAIL}/profile",
        headers={"Authorization": f"Bearer {token}"},
        params={"fields": "emailAddress"},
    )
    address = profile.get("emailAddress")
    if not isinstance(address, str) or address.casefold() != expected.casefold():
        raise ToolError("Google returned a different account from the one selected for AXIOM.")


class GoogleAccess:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()
        self._grant: GoogleGrant | None = None
        self._credentials: Credentials | None = None

    async def authorize(self, session: aiohttp.ClientSession) -> tuple[str, dict[str, str]]:
        async with self._lock:
            try:
                with self.path.open("rb") as file:
                    grant = GoogleGrant.parse(file.read(_FILE_LIMIT + 1))
            except FileNotFoundError:
                raise ToolError(
                    "Google is disconnected. Run AXIOM's Google sign-in and import commands."
                ) from None
            except OSError:
                raise ToolError("AXIOM cannot read its local Google grant.") from None
            credentials = self._credentials
            if grant != self._grant or credentials is None or not credentials.valid:
                credentials = await asyncio.to_thread(grant.refresh)
                await verify_account(session, credentials.token, grant.account)
                self._grant, self._credentials = grant, credentials
            return grant.account, {"Authorization": f"Bearer {credentials.token}"}


async def _verify_login(token: str, account: str) -> None:
    async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
        await verify_account(session, token, account)


def login(client_json: Path, account: str) -> GoogleGrant:
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        raise ToolError("Run this command with uv run --locked --extra google-login.") from None
    try:
        with client_json.open("rb") as file:
            installed = json.loads(file.read(_FILE_LIMIT))["installed"]
        client_id, secret = installed["client_id"], installed["client_secret"]
        if not isinstance(client_id, str) or not client_id.endswith(".apps.googleusercontent.com"):
            raise ValueError
        if not isinstance(secret, str) or not secret:
            raise ValueError
    except (OSError, KeyError, ValueError, TypeError, RecursionError):
        raise ToolError(
            "Provide the downloaded OAuth client JSON for a Google Desktop app."
        ) from None

    flow = InstalledAppFlow.from_client_config(
        {
            "installed": {
                "client_id": client_id,
                "client_secret": secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
                "token_uri": TOKEN_URI,
            }
        },
        scopes=SCOPES,
        autogenerate_code_verifier=True,
    )
    logging.getLogger("requests_oauthlib.oauth2_session").setLevel(logging.WARNING)
    flow.oauth2session.trust_env = False
    flow.oauth2session.request = partial(flow.oauth2session.request, allow_redirects=False)
    flow.fetch_token = partial(flow.fetch_token, timeout=15)
    print(
        "Sign in with the selected test account. Chat results may enter the chat archive and model request.",
        flush=True,
    )
    try:
        credentials = flow.run_local_server(
            host="127.0.0.1",
            port=0,
            timeout_seconds=180,
            prompt="consent",
            login_hint=account,
            success_message="Return to the AXIOM terminal to check whether authorization succeeded.",
        )
    except Exception:
        # OAuth exceptions can include the callback URL, code or token response.
        raise ToolError(
            "Google sign-in did not complete. Check the consent screen and try again."
        ) from None
    _check_scopes(credentials)
    if not credentials.token or not credentials.refresh_token:
        raise ToolError(
            "Google did not issue both tokens. Run sign-in again and grant offline access."
        )
    asyncio.run(_verify_login(credentials.token, account))
    return GoogleGrant.parse(
        json.dumps(
            {
                "account": account,
                "client_id": client_id,
                "client_secret": secret,
                "refresh_token": credentials.refresh_token,
            }
        ).encode("ascii")
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sign_in = commands.add_parser("login", help="Authorize one account using the desktop browser.")
    sign_in.add_argument("--client-json", type=Path, required=True)
    sign_in.add_argument("--account", required=True)
    sign_in.add_argument("--token-file", type=Path)
    imported = commands.add_parser("import", help="Read an AXIOM grant from standard input.")
    imported.add_argument("--token-file", type=Path)
    try:
        args = parser.parse_args()
        from dotenv import load_dotenv

        load_dotenv(os.environ.get("AXIOM_ENV_FILE", ".env"), override=False)
        path = args.token_file or google_token_file(load_settings().data_dir)
        if args.command == "login":
            account = args.account.strip()
            if "@" not in account or not account.isascii() or any(c.isspace() for c in account):
                parser.error("Use the Google account's email address for --account.")
            grant = login(args.client_json, account)
        else:
            grant = GoogleGrant.parse(sys.stdin.buffer.read(_FILE_LIMIT + 1))
        grant.save(path)
    except (ToolError, ConfigError) as exc:
        parser.exit(1, f"{exc}\n")
    except OSError:
        parser.exit(1, "AXIOM could not save the grant in its private data directory.\n")
    print(f"Google authorization saved for {grant.account}.")


if __name__ == "__main__":
    main()
