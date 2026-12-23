"""Host grant and file contract using disposable folders and no network or model."""

import asyncio
import base64
import os

import pytest

from axiom.windows_files import WindowsFiles
from axiom.workspace import WorkspaceError


@pytest.fixture
def connector(tmp_path):
    root = tmp_path / "selected"
    root.mkdir()
    state = tmp_path / "connector"
    service = WindowsFiles(state)
    grant = service.grant(root)
    return service, root, state, grant


def stamp(snapshot):
    return {key: snapshot[key] for key in ("digest", "identity")}


def write_request(grant, path, data, before=None):
    return {
        "grant_id": grant["grant_id"],
        "path": path,
        "kind": "write",
        "data": base64.b64encode(data).decode("ascii"),
        "before": before,
    }


async def test_grants_survive_restart_and_rpc_cannot_grant_arbitrary_roots(connector, tmp_path):
    service, root, state, grant = connector
    reopened = WindowsFiles(state)
    assert await reopened.dispatch("inspect", {"grant_id": grant["grant_id"]}) == grant
    with pytest.raises(WorkspaceError, match="request is invalid"):
        await service.dispatch("grant", {"path": str(root)})
    with pytest.raises(WorkspaceError, match="grant is unavailable"):
        await service.dispatch("inspect", {"grant_id": "0" * 36})
    with pytest.raises(WorkspaceError, match="application data"):
        service.grant(state)
    with pytest.raises(WorkspaceError, match="application data"):
        service.grant(tmp_path)

    root.rename(tmp_path / "former-root")
    root.mkdir()
    with pytest.raises(WorkspaceError, match="folder was replaced"):
        await reopened.dispatch("inspect", {"grant_id": grant["grant_id"]})


async def test_create_read_edit_delete_share_verified_stamps_and_preserve_bytes(connector):
    service, root, _state, grant = connector
    payload = {"grant_id": grant["grant_id"], "path": "document.md"}
    assert await service.dispatch("snapshot", {**payload, "missing": True}) is None
    original = b"# Draft\r\nFirst line\r\n"
    created = await service.dispatch("apply", write_request(grant, payload["path"], original))
    assert (root / payload["path"]).read_bytes() == original
    snapshot = await service.dispatch("snapshot", payload)
    assert base64.b64decode(snapshot["data"]) == original
    assert snapshot["identity"] == created["identity"]
    read = await service.dispatch("files", {**payload, "method": "read", "offset": 1, "limit": 1})
    assert read["result"]["file_data"]["content"].startswith("First line")
    assert read["observed"] == stamp(snapshot)

    edited = b"# Draft\r\nVerified\r\n"
    await service.dispatch("apply", write_request(grant, payload["path"], edited, stamp(snapshot)))
    with pytest.raises(WorkspaceError, match="changed"):
        await service.dispatch("apply", write_request(grant, payload["path"], b"Stale", stamp(snapshot)))
    assert (root / payload["path"]).read_bytes() == edited
    current = await service.dispatch("snapshot", payload)
    deleted = await service.dispatch("apply", {**payload, "kind": "delete", "before": stamp(current)})
    assert deleted == {"identity": None}
    assert await service.dispatch("snapshot", {**payload, "missing": True}) is None


async def test_competing_create_and_edits_require_the_current_precondition(connector):
    service, root, _state, grant = connector
    path = "note.txt"
    await service.dispatch("apply", write_request(grant, path, b"Original"))
    with pytest.raises(WorkspaceError):
        await service.dispatch("apply", write_request(grant, path, b"Existing"))
    before = stamp(await service.dispatch("snapshot", {"grant_id": grant["grant_id"], "path": path}))
    writes = await asyncio.gather(
        service.dispatch("apply", write_request(grant, path, b"First", before)),
        service.dispatch("apply", write_request(grant, path, b"Second", before)),
        return_exceptions=True,
    )
    assert sum(isinstance(result, WorkspaceError) for result in writes) == 1
    assert (root / path).read_bytes() in (b"First", b"Second")


async def test_rejects_unsafe_paths_and_hardlinks(connector, tmp_path):
    service, root, _state, grant = connector
    for path in ("../escape.txt", "/outside.txt", "C:/outside.txt", "a\\file.txt", ".git/config",
                 "NUL.txt", "document.md:extra", ".env.local"):
        with pytest.raises(WorkspaceError):
            await service.dispatch("apply", write_request(grant, path, b"Blocked"))
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"Untouched")
    os.link(outside, root / "alias.txt")
    with pytest.raises(WorkspaceError):
        await service.dispatch("snapshot", {"grant_id": grant["grant_id"], "path": "alias.txt"})
    assert outside.read_bytes() == b"Untouched"


async def test_reparse_targets_are_neither_listed_nor_followed(connector, tmp_path):
    service, root, _state, grant = connector
    outside = tmp_path / "external"
    outside.mkdir()
    (outside / "hidden.md").write_bytes(b"External file")
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlink creation is unavailable on this host.")
    scope = {"grant_id": grant["grant_id"]}
    assert (await service.dispatch("files", {**scope, "method": "ls"}))["result"]["entries"] == []
    with pytest.raises(WorkspaceError):
        await service.dispatch("snapshot", {**scope, "path": "link/hidden.md"})
    with pytest.raises(WorkspaceError):
        await service.dispatch("apply", write_request(grant, "link/escape.md", b"Blocked"))
    assert not (outside / "escape.md").exists()


async def test_search_skips_protected_folders_and_enforces_bounds(connector):
    service, root, _state, grant = connector
    (root / "docs").mkdir()
    (root / "docs" / "visible.md").write_bytes(b"Find a needle here\n")
    (root / ".git").mkdir()
    (root / ".git" / "private.md").write_bytes(b"Find a needle here\n")
    (root / "large.md").write_bytes(b"x" * (4 * 1024 * 1024 + 1))
    scope = {"grant_id": grant["grant_id"], "path": ""}
    matches = await service.dispatch("files", {**scope, "method": "glob", "pattern": "*.md"})
    assert {item["path"] for item in matches["result"]["matches"]} == {
        "/docs/visible.md", "/large.md"
    }
    matches = await service.dispatch("files", {**scope, "method": "grep", "pattern": "needle"})
    assert matches["result"]["matches"] == [
        {"path": "/docs/visible.md", "line": 1, "text": "Find a needle here"}
    ]
    with pytest.raises(WorkspaceError, match="4 MiB"):
        await service.dispatch("snapshot", {**scope, "path": "large.md"})


async def test_nested_parent_directories_are_created_safely_without_following_links(
    connector, tmp_path
):
    service, root, _state, grant = connector
    nested = "src/audio/sfx.ts"
    assert await service.dispatch(
        "snapshot", {"grant_id": grant["grant_id"], "path": nested, "missing": True}
    ) is None
    created = await service.dispatch("apply", write_request(grant, nested, b"export const ok = 1;\n"))
    assert created["identity"] is not None
    assert (root / "src" / "audio" / "sfx.ts").read_bytes() == b"export const ok = 1;\n"

    # Symlink parent must still be rejected before any nested mkdir occurs.
    outside = tmp_path / "ext-nested"
    outside.mkdir()
    try:
        (root / "linked").symlink_to(outside, target_is_directory=True)
    except OSError:
        return
    with pytest.raises(WorkspaceError):
        await service.dispatch("apply", write_request(grant, "linked/deep/escape.ts", b"no"))
    assert not (outside / "deep").exists()
