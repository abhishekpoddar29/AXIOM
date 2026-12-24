"""Tests for LocalStore config, loopback tokens, and keyring/file fallback."""

from __future__ import annotations

from pathlib import Path

from axiom_cli.store import LocalStore


def test_store_defaults_and_config_roundtrip(tmp_path: Path) -> None:
    store = LocalStore(home=tmp_path, use_keyring=False)
    cfg = store.load_config()
    assert cfg["auth_mode"] == "hosted"
    assert cfg["port"] == 7860
    assert cfg["gateway_url"].startswith("https://")

    updated = store.save_config({"auth_mode": "byok", "port": 7870, "handle": "octocat"})
    assert updated["auth_mode"] == "byok"
    assert updated["port"] == 7870
    assert store.load_config()["handle"] == "octocat"


def test_loopback_tokens_generated_once_and_stable(tmp_path: Path) -> None:
    store = LocalStore(home=tmp_path, use_keyring=False)
    first = store.ensure_loopback_tokens()
    second = store.ensure_loopback_tokens()
    assert first == second
    assert len(first["windows_token"]) == 64
    assert len(first["sandbox_token"]) == 64
    assert first["windows_token"] != first["sandbox_token"]


def test_file_fallback_secret_storage_and_deletion(tmp_path: Path) -> None:
    store = LocalStore(home=tmp_path, use_keyring=False)
    assert store.get_hosted_key() is None
    in_keyring = store.set_hosted_key("axm_live_test_token_12345")
    assert in_keyring is False
    assert store.used_file_fallback is True
    assert store.get_hosted_key() == "axm_live_test_token_12345"

    store.set_byok_key("sk-deepseek-secret-999")
    assert store.get_byok_key() == "sk-deepseek-secret-999"

    store.delete_hosted_key()
    assert store.get_hosted_key() is None
    assert store.get_byok_key() == "sk-deepseek-secret-999"
