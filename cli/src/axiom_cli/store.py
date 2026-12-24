"""Local config, loopback tokens, and OS Keyring secret storage (with 0600 fallback)."""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Any

import keyring
from keyring.errors import KeyringError

from axiom_cli import DEFAULT_GATEWAY_URL, DEFAULT_IMAGE_TAG, DEFAULT_PORT

_KEYRING_SERVICE = "axiom-workspace-cli"
_HOSTED_KEY_ENTRY = "hosted_virtual_key"
_BYOK_KEY_ENTRY = "byok_deepseek_key"


def cli_home() -> Path:
    override = os.environ.get("AXIOM_CLI_HOME", "").strip()
    root = Path(override).expanduser().resolve() if override else Path.home() / ".axiom"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, payload: dict[str, Any], *, secret: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    if secret:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    tmp.replace(path)


class LocalStore:
    """Manages non-secret CLI state (~/.axiom/) and secrets via OS Keyring."""

    def __init__(self, home: Path | None = None, *, use_keyring: bool = True) -> None:
        self.home = (home or cli_home()).resolve()
        self.home.mkdir(parents=True, exist_ok=True)
        self._use_keyring = use_keyring
        self.config_path = self.home / "config.json"
        self.tokens_path = self.home / "tokens.json"
        self.sidecars_path = self.home / "sidecars.json"
        self.fallback_creds_path = self.home / "credentials.json"
        self.used_file_fallback = False

    def load_config(self) -> dict[str, Any]:
        raw = _read_json(self.config_path)
        return {
            "gateway_url": raw.get("gateway_url") or DEFAULT_GATEWAY_URL,
            "image_tag": raw.get("image_tag") or DEFAULT_IMAGE_TAG,
            "auth_mode": raw.get("auth_mode") or "hosted",
            "port": int(raw.get("port") or DEFAULT_PORT),
            "handle": raw.get("handle"),
            "email": raw.get("email"),
            "plan": raw.get("plan"),
        }

    def save_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        merged = {**self.load_config(), **updates}
        _write_json(self.config_path, merged)
        return merged

    def ensure_loopback_tokens(self) -> dict[str, str]:
        """Auto-generate unique 64-char local loopback tokens once (never asks user to run Python)."""
        tokens = _read_json(self.tokens_path)
        changed = False
        for name in ("windows_token", "sandbox_token"):
            val = tokens.get(name)
            if not isinstance(val, str) or len(val) < 32:
                tokens[name] = secrets.token_hex(32)
                changed = True
        if changed:
            _write_json(self.tokens_path, tokens, secret=True)
        return {"windows_token": tokens["windows_token"], "sandbox_token": tokens["sandbox_token"]}

    def _get_secret(self, name: str) -> str | None:
        if self._use_keyring:
            try:
                val = keyring.get_password(_KEYRING_SERVICE, name)
                if val:
                    return val.strip()
            except KeyringError:
                pass
        fallback = _read_json(self.fallback_creds_path)
        val = fallback.get(name)
        return val.strip() if isinstance(val, str) and val.strip() else None

    def _set_secret(self, name: str, value: str) -> bool:
        """Store secret in OS Keyring; returns True if Keyring succeeded, False if 0600 file fallback used."""
        if self._use_keyring:
            try:
                keyring.set_password(_KEYRING_SERVICE, name, value)
                # Remove any stale fallback copy if keyring is working.
                fallback = _read_json(self.fallback_creds_path)
                if name in fallback:
                    fallback.pop(name, None)
                    _write_json(self.fallback_creds_path, fallback, secret=True)
                return True
            except KeyringError:
                pass
        self.used_file_fallback = True
        fallback = _read_json(self.fallback_creds_path)
        fallback[name] = value
        _write_json(self.fallback_creds_path, fallback, secret=True)
        return False

    def _delete_secret(self, name: str) -> None:
        if self._use_keyring:
            try:
                keyring.delete_password(_KEYRING_SERVICE, name)
            except KeyringError:
                pass
        fallback = _read_json(self.fallback_creds_path)
        if name in fallback:
            fallback.pop(name, None)
            _write_json(self.fallback_creds_path, fallback, secret=True)

    def get_hosted_key(self) -> str | None:
        return self._get_secret(_HOSTED_KEY_ENTRY)

    def set_hosted_key(self, key: str) -> bool:
        return self._set_secret(_HOSTED_KEY_ENTRY, key)

    def delete_hosted_key(self) -> None:
        self._delete_secret(_HOSTED_KEY_ENTRY)

    def get_byok_key(self) -> str | None:
        return self._get_secret(_BYOK_KEY_ENTRY)

    def set_byok_key(self, key: str) -> bool:
        return self._set_secret(_BYOK_KEY_ENTRY, key)

    def delete_byok_key(self) -> None:
        self._delete_secret(_BYOK_KEY_ENTRY)

    def load_sidecars(self) -> dict[str, Any]:
        return _read_json(self.sidecars_path)

    def save_sidecars(self, data: dict[str, Any]) -> None:
        _write_json(self.sidecars_path, data)
