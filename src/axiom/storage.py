"""Small AXIOM-owned SQLite records, independent of the SDK's private tables."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO
from uuid import uuid4

import aiosqlite

from axiom.records import (
    CandidateCheck,
    CandidateWorkspace,
    Chat,
    ChatDeletion,
    HistoryScope,
    MemoryBatch,
    MemoryState,
    Project,
    ProjectDeletion,
    ReferenceBinding,
    Run,
    Source,
    WorkspaceBinding,
    WorkspaceOperation,
    readable_text,
)

SCHEMA_VERSION = 9
ACTIVE_STATUSES = frozenset({"queued", "running", "interrupted", "paused"})
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
WORKSPACE_MODES = frozenset({"discussion", "readonly", "review", "edit"})
OPERATION_STATUSES = frozenset(
    {"prepared", "written", "verified", "bound", "failed", "unknown", "cancelled"}
)


class StorageError(RuntimeError):
    """Application persistence cannot complete the requested operation."""


class ConflictError(StorageError):
    """An idempotency identity was reused for a different request or result."""


class StaleHistoryError(ConflictError):
    """The captured history scope has been invalidated."""


class SchemaVersionError(StorageError):
    """The database requires an unsupported application schema version."""


class DataDirectoryInUseError(StorageError):
    """Another application process already owns the data directory."""


class DataDirectoryLease:
    """Hold an OS file lock for the app lifespan, without a stale PID or lockfile deletion."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory).expanduser().resolve()
        self._file: BinaryIO | None = None

    def __enter__(self) -> DataDirectoryLease:
        if self._file is not None:
            raise DataDirectoryInUseError("This data-directory lease is already held.")
        self.directory.mkdir(parents=True, exist_ok=True)
        handle = (self.directory / ".runtime.lock").open("a+b")
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                raise StorageError(
                    f"Cannot acquire the data-directory OS lock: {type(exc).__name__}."
                ) from exc
            raise DataDirectoryInUseError(
                "Another AXIOM process owns this data directory; stop it or use a separate directory."
            ) from exc
        self._file = handle
        return self

    def __exit__(self, *_: object) -> None:
        handle, self._file = self._file, None
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _digest(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat()


_DDL = (
    """CREATE TABLE IF NOT EXISTS axiom_schema_version (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1), version INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS axiom_projects (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, root TEXT,
        source_revision INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS axiom_chats (
        id TEXT PRIMARY KEY, project_id TEXT REFERENCES axiom_projects(id), title TEXT NOT NULL,
        thread_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
        source_revision INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS axiom_runs (
        id TEXT PRIMARY KEY, submission_id TEXT NOT NULL UNIQUE, request_digest TEXT NOT NULL,
        chat_id TEXT NOT NULL REFERENCES axiom_chats(id),
        project_id TEXT REFERENCES axiom_projects(id), thread_id TEXT NOT NULL,
        selection_json TEXT NOT NULL, status TEXT NOT NULL, user_source_id TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL, outcome_json TEXT NOT NULL DEFAULT '{}',
        source_order INTEGER NOT NULL, finalization_digest TEXT, UNIQUE(id, chat_id))""",
    """CREATE TABLE IF NOT EXISTS axiom_sources (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL, chat_id TEXT NOT NULL,
        project_id TEXT REFERENCES axiom_projects(id), ordinal INTEGER NOT NULL,
        role TEXT NOT NULL, content_json TEXT NOT NULL, metadata_json TEXT NOT NULL,
        digest TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
        state TEXT NOT NULL DEFAULT 'active', UNIQUE(chat_id, ordinal),
        FOREIGN KEY(run_id, chat_id) REFERENCES axiom_runs(id, chat_id))""",
    "CREATE INDEX IF NOT EXISTS axiom_runs_chat_order ON axiom_runs(chat_id, source_order)",
    """CREATE TABLE IF NOT EXISTS axiom_browser_screenshots (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES axiom_runs(id) ON DELETE CASCADE,
        tool_call_id TEXT NOT NULL, page_url TEXT NOT NULL, captured_at TEXT NOT NULL,
        media_type TEXT NOT NULL DEFAULT 'image/png', byte_size INTEGER NOT NULL, digest TEXT NOT NULL,
        png BLOB NOT NULL, window_title TEXT, UNIQUE(run_id, tool_call_id))""",
)

_SCREENSHOT_FIELDS = (
    "id,run_id,tool_call_id,page_url,window_title,captured_at,media_type,byte_size,digest"
)


def _screenshot_metadata(row: aiosqlite.Row) -> dict:
    result = dict(row)
    if result["window_title"] is None:
        del result["window_title"]
    else:
        del result["page_url"]
    return result

_PHASE2_DDL = (
    """CREATE TABLE IF NOT EXISTS axiom_workspace_bindings (
        project_id TEXT PRIMARY KEY REFERENCES axiom_projects(id),
        revision INTEGER NOT NULL, payload_json TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS axiom_workspace_operations (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL, chat_id TEXT NOT NULL,
        project_id TEXT NOT NULL REFERENCES axiom_projects(id), tool_call_id TEXT NOT NULL,
        kind TEXT NOT NULL, payload_json TEXT NOT NULL, request_digest TEXT NOT NULL,
        status TEXT NOT NULL, receipt_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        FOREIGN KEY(run_id,chat_id) REFERENCES axiom_runs(id,chat_id))""",
    """CREATE INDEX IF NOT EXISTS axiom_workspace_operations_run
        ON axiom_workspace_operations(run_id)""",
    """CREATE TABLE IF NOT EXISTS axiom_reference_bindings (
        project_id TEXT NOT NULL REFERENCES axiom_projects(id), revision INTEGER NOT NULL,
        operation_id TEXT NOT NULL UNIQUE REFERENCES axiom_workspace_operations(id),
        path TEXT NOT NULL, digest TEXT NOT NULL, identity_json TEXT NOT NULL,
        source_id TEXT NOT NULL REFERENCES axiom_sources(id), workspace_revision INTEGER NOT NULL,
        PRIMARY KEY(project_id,revision))""",
)

_CHAT_DELETIONS_DDL = """CREATE TABLE IF NOT EXISTS axiom_chat_deletions (
    chat_id TEXT PRIMARY KEY NOT NULL, thread_id TEXT NOT NULL UNIQUE, completed_at TEXT)"""

_PROJECT_DELETIONS_DDL = """CREATE TABLE IF NOT EXISTS axiom_project_deletions (
    project_id TEXT PRIMARY KEY NOT NULL, completed_at TEXT)"""

_HISTORY_DDL = (
    """CREATE TABLE IF NOT EXISTS axiom_history (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL UNIQUE,
        archive_id TEXT REFERENCES axiom_sources(id) ON DELETE CASCADE,
        operation_id TEXT REFERENCES axiom_workspace_operations(id) ON DELETE CASCADE,
        chat_id TEXT NOT NULL, project_id TEXT, run_id TEXT NOT NULL, recorded_at TEXT NOT NULL,
        kind TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL, body TEXT NOT NULL,
        superseded_by TEXT)""",
    """CREATE INDEX IF NOT EXISTS axiom_history_project_order
        ON axiom_history(project_id,recorded_at,seq)""",
    """CREATE INDEX IF NOT EXISTS axiom_history_chat_order
        ON axiom_history(chat_id,recorded_at,seq)""",
    """CREATE INDEX IF NOT EXISTS axiom_history_operation ON axiom_history(operation_id)""",
    """CREATE INDEX IF NOT EXISTS axiom_history_archive ON axiom_history(archive_id)""",
    """CREATE INDEX IF NOT EXISTS axiom_sources_run_role ON axiom_sources(run_id,role)""",
    """CREATE INDEX IF NOT EXISTS axiom_runs_thread ON axiom_runs(thread_id)""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS axiom_history_fts USING fts5(
        body, content='axiom_history', content_rowid='seq',
        tokenize="unicode61 categories 'L* N* Co M*'")""",
    """CREATE TRIGGER IF NOT EXISTS axiom_history_insert AFTER INSERT ON axiom_history BEGIN
        INSERT INTO axiom_history_fts(rowid,body) VALUES (new.seq,new.body);
    END""",
    """CREATE TRIGGER IF NOT EXISTS axiom_history_remove AFTER DELETE ON axiom_history BEGIN
        INSERT INTO axiom_history_fts(axiom_history_fts,rowid,body)
            VALUES ('delete',old.seq,old.body);
    END""",
    """CREATE TRIGGER IF NOT EXISTS axiom_history_edit AFTER UPDATE OF body ON axiom_history BEGIN
        INSERT INTO axiom_history_fts(axiom_history_fts,rowid,body)
            VALUES ('delete',old.seq,old.body);
        INSERT INTO axiom_history_fts(rowid,body) VALUES (new.seq,new.body);
    END""",
    """CREATE TRIGGER IF NOT EXISTS axiom_history_hide AFTER UPDATE OF state ON axiom_sources
        WHEN new.state='deleted' BEGIN
        DELETE FROM axiom_history WHERE archive_id=new.id;
    END""",
    """CREATE TABLE IF NOT EXISTS axiom_history_migration (
        stream TEXT PRIMARY KEY, last_row INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS axiom_history_epochs (
        kind TEXT NOT NULL, scope_id TEXT NOT NULL, epoch INTEGER NOT NULL,
        PRIMARY KEY(kind,scope_id))""",
    """CREATE TABLE IF NOT EXISTS axiom_retired_threads (
        thread_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS axiom_history_reads (
        source_id TEXT NOT NULL REFERENCES axiom_sources(id) ON DELETE CASCADE,
        reader_run_id TEXT NOT NULL REFERENCES axiom_runs(id) ON DELETE CASCADE,
        PRIMARY KEY(source_id,reader_run_id))""",
)

_MEMORY_DDL = (
    """CREATE TABLE IF NOT EXISTS axiom_memory_state (
        project_id TEXT PRIMARY KEY REFERENCES axiom_projects(id) ON DELETE CASCADE,
        cursor_seq INTEGER NOT NULL DEFAULT 0,
        publication_seq INTEGER NOT NULL DEFAULT 0,
        last_extracted_epoch INTEGER NOT NULL DEFAULT 0,
        last_status TEXT NOT NULL DEFAULT 'idle',
        last_error TEXT,
        updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS axiom_memory_batches (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES axiom_projects(id) ON DELETE CASCADE,
        from_seq INTEGER NOT NULL,
        to_seq INTEGER NOT NULL,
        history_epoch INTEGER NOT NULL,
        baseline_pub_seq INTEGER NOT NULL,
        schema_version TEXT NOT NULL,
        model_selection_json TEXT NOT NULL,
        candidates_json TEXT NOT NULL,
        status TEXT NOT NULL,
        publication_seq INTEGER,
        error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS axiom_memory_batches_project
        ON axiom_memory_batches(project_id,status,created_at)""",
    """CREATE TABLE IF NOT EXISTS axiom_memory_index (
        project_id TEXT NOT NULL REFERENCES axiom_projects(id) ON DELETE CASCADE,
        logical_id TEXT NOT NULL,
        batch_id TEXT NOT NULL REFERENCES axiom_memory_batches(id) ON DELETE CASCADE,
        store_key TEXT NOT NULL,
        publication_seq INTEGER NOT NULL,
        tombstone INTEGER NOT NULL DEFAULT 0,
        source_refs_json TEXT NOT NULL,
        PRIMARY KEY(project_id,logical_id))""",
    """CREATE INDEX IF NOT EXISTS axiom_memory_index_pub
        ON axiom_memory_index(project_id,publication_seq DESC)""",
)

_CANDIDATES_DDL = (
    """CREATE TABLE IF NOT EXISTS axiom_candidates (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES axiom_projects(id) ON DELETE CASCADE,
        chat_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        workspace_revision INTEGER NOT NULL,
        root_identity_json TEXT NOT NULL,
        base_manifest_json TEXT NOT NULL,
        candidate_digest TEXT NOT NULL,
        container_id TEXT,
        status TEXT NOT NULL DEFAULT 'open',
        apply_progress_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS axiom_candidates_project_thread
        ON axiom_candidates(project_id,thread_id,status,created_at DESC)""",
    """CREATE TABLE IF NOT EXISTS axiom_candidate_checks (
        id TEXT PRIMARY KEY,
        candidate_id TEXT NOT NULL REFERENCES axiom_candidates(id) ON DELETE CASCADE,
        run_id TEXT NOT NULL,
        candidate_digest TEXT NOT NULL,
        settled_digest TEXT NOT NULL,
        layer TEXT NOT NULL,
        command TEXT NOT NULL,
        network_mode TEXT NOT NULL,
        image TEXT NOT NULL,
        exit_code INTEGER,
        passed INTEGER NOT NULL,
        output_excerpt TEXT NOT NULL DEFAULT '',
        mutated_files_json TEXT NOT NULL DEFAULT '{}',
        keyframes_json TEXT NOT NULL DEFAULT '[]',
        duration_ms INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS axiom_candidate_checks_lookup
        ON axiom_candidate_checks(candidate_id,settled_digest,created_at DESC)""",
)


class Store:
    """Serialize short application transactions on one connection; never invoke a graph here."""

    def __init__(self, path: Path, connection: aiosqlite.Connection) -> None:
        self.path = path
        self._connection = connection
        self._lock = asyncio.Lock()
        self._closed = False

    @classmethod
    async def open(cls, path: str | Path) -> Store:
        path = Path(path).expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = await aiosqlite.connect(path, isolation_level=None)
        connection.row_factory = aiosqlite.Row
        store = cls(path, connection)
        try:
            await store._execute("PRAGMA foreign_keys=ON")
            await store._execute("PRAGMA busy_timeout=5000")
            await store._execute("PRAGMA journal_mode=WAL")
            async with store._transaction():
                await store._execute(_DDL[0])
                row = await store._one("SELECT version FROM axiom_schema_version WHERE singleton=1")
                if row is not None and row["version"] not in {1, 2, 3, 4, 5, 6, 7, 8, SCHEMA_VERSION}:
                    raise SchemaVersionError(
                        f"Unsupported AXIOM schema {row['version']}; this build supports {SCHEMA_VERSION}."
                    )
                for statement in _DDL[1:]:
                    await store._execute(statement)
                if row is not None and row["version"] < 7:
                    columns = await store._all("PRAGMA table_info(axiom_browser_screenshots)")
                    if not any(column["name"] == "window_title" for column in columns):
                        await store._execute(
                            "ALTER TABLE axiom_browser_screenshots ADD COLUMN window_title TEXT"
                        )
                for statement in _PHASE2_DDL:
                    await store._execute(statement)
                await store._execute(_CHAT_DELETIONS_DDL)
                await store._execute(_PROJECT_DELETIONS_DDL)
                for statement in _HISTORY_DDL:
                    await store._execute(statement)
                for statement in _MEMORY_DDL:
                    await store._execute(statement)
                for statement in _CANDIDATES_DDL:
                    await store._execute(statement)
                if row is None:
                    await store._execute(
                        "INSERT INTO axiom_schema_version(singleton,version) VALUES (1,?)",
                        (SCHEMA_VERSION,),
                    )
                elif row["version"] != SCHEMA_VERSION:
                    await store._execute(
                        "UPDATE axiom_schema_version SET version=? WHERE singleton=1",
                        (SCHEMA_VERSION,),
                    )
            await store._backfill_history()
        except BaseException:
            await connection.close()
            raise
        return store

    async def _backfill_history(self) -> None:
        # Commit progress with each batch. New writes already maintain the index,
        # so replay after process loss is safe even after the schema version advances.
        for stream, query in (
            ("sources", """SELECT s.rowid AS position, s.*, r.created_at AS recorded_at
                FROM axiom_sources s JOIN axiom_runs r ON r.id=s.run_id
                WHERE s.rowid>? ORDER BY s.rowid LIMIT 256"""),
            ("operations", """SELECT rowid AS position, * FROM axiom_workspace_operations
                WHERE rowid>? ORDER BY rowid LIMIT 256"""),
        ):
            while True:
                async with self._transaction():
                    progress = await self._one(
                        "SELECT last_row FROM axiom_history_migration WHERE stream=?", (stream,)
                    )
                    if progress is not None and progress["last_row"] == -1:
                        break
                    rows = await self._all(query, (progress["last_row"] if progress else 0,))
                    previous_stamp = ""
                    if rows and stream == "sources":
                        previous = await self._one(
                            """SELECT recorded_at FROM axiom_history WHERE archive_id IS NOT NULL
                                ORDER BY seq DESC LIMIT 1"""
                        )
                        previous_stamp = previous["recorded_at"] if previous else ""
                    for row in rows:
                        if stream == "sources":
                            # Legacy sources have run timestamps, which can go
                            # backwards between interleaved, queued turns.
                            previous_stamp = max(previous_stamp, row["recorded_at"])
                            await self._index_message(row, previous_stamp)
                        else:
                            await self._index_effect(row)
                    await self._execute(
                        """INSERT INTO axiom_history_migration(stream,last_row) VALUES (?,?)
                            ON CONFLICT(stream) DO UPDATE SET last_row=excluded.last_row""",
                        (stream, rows[-1]["position"] if rows else -1),
                    )
                    if not rows:
                        break

    async def _index_message(self, row: aiosqlite.Row, recorded_at: str) -> None:
        role = row["role"]
        if role not in {"user", "assistant"} or row["state"] == "deleted":
            return
        text = readable_text(json.loads(row["content_json"]))
        if text.strip():
            await self._execute(
                """INSERT INTO axiom_history(source_id,archive_id,chat_id,project_id,run_id,
                    recorded_at,kind,status,revision,body) VALUES (?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(source_id) DO NOTHING""",
                (row["id"], row["id"], row["chat_id"], row["project_id"], row["run_id"],
                 recorded_at, role, "user_statement" if role == "user" else "discussion",
                 row["revision"], text),
            )

    async def _index_effect(self, row: aiosqlite.Row) -> None:
        status = row["status"]
        if status not in {"written", "verified", "bound", "failed", "unknown"}:
            return
        payload, receipt = json.loads(row["payload_json"]), json.loads(row["receipt_json"])
        # Only the operation ledger can establish an effect. Index its fixed
        # receipt fields, never the draft, arbitrary error text or a tool result.
        body = _json({
            "kind": row["kind"], "status": status, "path": payload.get("path"),
            **{key: receipt[key] for key in
               ("digest", "saved", "verified", "bound", "deleted", "reference_revision")
               if key in receipt},
        })
        previous = await self._one(
            "SELECT body FROM axiom_history WHERE operation_id=? ORDER BY seq DESC LIMIT 1",
            (row["id"],),
        )
        if previous is not None and previous["body"] == body:
            return
        identity = f"effect:{row['id']}:{_digest([row['updated_at'], body])}"
        await self._execute(
            """INSERT INTO axiom_history(source_id,operation_id,chat_id,project_id,run_id,
                recorded_at,kind,status,revision,body) VALUES (?,?,?,?,?,?,?,?,1,?)
                ON CONFLICT(source_id) DO NOTHING""",
            (identity, row["id"], row["chat_id"], row["project_id"], row["run_id"],
             row["updated_at"], "effect", status, body),
        )

    async def close(self) -> None:
        async with self._lock:
            if not self._closed:
                self._closed = True
                await self._connection.close()

    def _check_open(self) -> None:
        if self._closed:
            raise StorageError("The AXIOM store is closed.")

    async def _execute(self, sql: str, parameters: tuple = ()) -> None:
        async with self._connection.execute(sql, parameters):
            pass

    async def _one(self, sql: str, parameters: tuple = ()) -> aiosqlite.Row | None:
        async with self._connection.execute(sql, parameters) as cursor:
            return await cursor.fetchone()

    async def _all(self, sql: str, parameters: tuple = ()) -> list[aiosqlite.Row]:
        async with self._connection.execute(sql, parameters) as cursor:
            return list(await cursor.fetchall())

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[None]:
        async with self._lock:
            self._check_open()
            try:
                await self._execute("BEGIN IMMEDIATE")
                yield
                await self._connection.commit()
            except BaseException:
                await asyncio.shield(self._connection.rollback())
                raise

    @staticmethod
    def _project(row: aiosqlite.Row) -> Project:
        return Project(**dict(row))

    @staticmethod
    def _chat(row: aiosqlite.Row) -> Chat:
        return Chat(
            *(row[name] for name in ("id", "project_id", "title", "thread_id", "created_at"))
        )

    @staticmethod
    def _run(row: aiosqlite.Row) -> Run:
        return Run(
            id=row["id"],
            submission_id=row["submission_id"],
            chat_id=row["chat_id"],
            project_id=row["project_id"],
            thread_id=row["thread_id"],
            selection=json.loads(row["selection_json"]),
            status=row["status"],
            user_source_id=row["user_source_id"],
            created_at=row["created_at"],
            outcome=json.loads(row["outcome_json"]),
            order=row["source_order"],
        )

    @staticmethod
    def _source(row: aiosqlite.Row) -> Source:
        values = dict(row)
        values["content"] = json.loads(values.pop("content_json"))
        values["metadata"] = json.loads(values.pop("metadata_json"))
        return Source(**values)

    async def create_project(
        self,
        name: str,
        root: str | None = None,
        *,
        project_id: str | None = None,
        workspace: dict | None = None,
    ) -> Project:
        if not name.strip():
            raise ValueError("A project name is required.")
        workspace = json.loads(_json(workspace)) if workspace is not None else None
        project = Project(project_id or str(uuid4()), name, root, 0, _now())
        async with self._transaction():
            if await self._one(
                "SELECT 1 FROM axiom_project_deletions WHERE project_id=?", (project.id,)
            ):
                raise ConflictError("Deleted project identities cannot be reused.")
            await self._execute(
                "INSERT INTO axiom_projects(id,name,root,source_revision,created_at) VALUES (?,?,?,?,?)",
                (project.id, project.name, project.root, 0, project.created_at),
            )
            if workspace is not None:
                await self._set_workspace(project.id, workspace, expected_revision=0)
        return project

    async def list_projects(self) -> list[Project]:
        async with self._lock:
            self._check_open()
            return [
                self._project(row)
                for row in await self._all(
                    """SELECT * FROM axiom_projects
                        WHERE id NOT IN (SELECT project_id FROM axiom_project_deletions)
                        ORDER BY created_at,id"""
                )
            ]

    async def get_project(self, project_id: str) -> Project | None:
        async with self._lock:
            self._check_open()
            row = await self._visible_project(project_id)
            return self._project(row) if row is not None else None

    async def _visible_project(self, project_id: str) -> aiosqlite.Row | None:
        return await self._one(
            """SELECT * FROM axiom_projects WHERE id=?
                AND id NOT IN (SELECT project_id FROM axiom_project_deletions)""",
            (project_id,),
        )

    async def _project_deletion(
        self, project_id: str, completed_at: str | None
    ) -> ProjectDeletion:
        chats = await self._all(
            """SELECT d.* FROM axiom_chat_deletions d
                JOIN axiom_chats c ON c.id=d.chat_id
                WHERE c.project_id=? ORDER BY c.created_at,c.id""",
            (project_id,),
        )
        return ProjectDeletion(
            project_id, tuple(ChatDeletion(**dict(chat)) for chat in chats), completed_at
        )

    async def begin_project_deletion(self, project_id: str) -> ProjectDeletion:
        """Fence every chat and the project in one transaction before saver cleanup."""
        async with self._transaction():
            existing = await self._one(
                "SELECT completed_at FROM axiom_project_deletions WHERE project_id=?",
                (project_id,),
            )
            if existing is not None:
                return await self._project_deletion(project_id, existing["completed_at"])
            if await self._visible_project(project_id) is None:
                raise StorageError("Project not found.")
            if await self._one(
                """SELECT 1 FROM axiom_runs WHERE project_id=?
                    AND status NOT IN ('completed', 'failed', 'cancelled') LIMIT 1""",
                (project_id,),
            ):
                raise ConflictError(
                    "Resolve this project's queued, running, paused, or interrupted work first."
                )
            await self._execute(
                "INSERT INTO axiom_project_deletions(project_id) VALUES (?)", (project_id,)
            )
            await self._execute(
                """INSERT INTO axiom_chat_deletions(chat_id,thread_id)
                    SELECT id,thread_id FROM axiom_chats WHERE project_id=?
                    ON CONFLICT(chat_id) DO NOTHING""",
                (project_id,),
            )
            return await self._project_deletion(project_id, None)

    async def pending_project_deletions(self) -> list[ProjectDeletion]:
        async with self._lock:
            self._check_open()
            return [
                await self._project_deletion(row["project_id"], None)
                for row in await self._all(
                    "SELECT project_id FROM axiom_project_deletions WHERE completed_at IS NULL"
                )
            ]

    async def finish_project_deletion(self, project_id: str) -> None:
        """Remove project-owned records after its pending SDK threads have been purged."""
        async with self._transaction():
            deletion = await self._one(
                "SELECT completed_at FROM axiom_project_deletions WHERE project_id=?",
                (project_id,),
            )
            if deletion is None:
                raise StorageError("Project deletion not found.")
            if deletion["completed_at"] is not None:
                return
            stamp = _now()
            await self._execute(
                """UPDATE axiom_chat_deletions SET completed_at=?
                    WHERE completed_at IS NULL
                    AND chat_id IN (SELECT id FROM axiom_chats WHERE project_id=?)""",
                (stamp, project_id),
            )
            await self._execute(
                "DELETE FROM axiom_reference_bindings WHERE project_id=?", (project_id,)
            )
            await self._execute(
                "DELETE FROM axiom_workspace_operations WHERE project_id=?", (project_id,)
            )
            await self._execute("DELETE FROM axiom_sources WHERE project_id=?", (project_id,))
            await self._execute("DELETE FROM axiom_runs WHERE project_id=?", (project_id,))
            await self._execute("DELETE FROM axiom_chats WHERE project_id=?", (project_id,))
            await self._execute(
                "DELETE FROM axiom_memory_index WHERE project_id=?", (project_id,)
            )
            await self._execute(
                "DELETE FROM axiom_memory_batches WHERE project_id=?", (project_id,)
            )
            await self._execute(
                "DELETE FROM axiom_memory_state WHERE project_id=?", (project_id,)
            )
            await self._execute(
                "DELETE FROM axiom_workspace_bindings WHERE project_id=?", (project_id,)
            )
            await self._execute("DELETE FROM axiom_projects WHERE id=?", (project_id,))
            await self._execute(
                "UPDATE axiom_project_deletions SET completed_at=? WHERE project_id=?",
                (stamp, project_id),
            )

    async def create_chat(
        self,
        project_id: str | None = None,
        title: str = "New chat",
        *,
        chat_id: str | None = None,
        thread_id: str | None = None,
    ) -> Chat:
        if not title.strip():
            raise ValueError("A chat title is required.")
        chat = Chat(chat_id or str(uuid4()), project_id, title, thread_id or str(uuid4()), _now())
        async with self._transaction():
            if await self._one(
                "SELECT 1 FROM axiom_chat_deletions WHERE chat_id=? OR thread_id=?",
                (chat.id, chat.thread_id),
            ):
                raise ConflictError("Deleted chat and thread identities cannot be reused.")
            if project_id is not None and await self._visible_project(project_id) is None:
                raise StorageError("Project not found.")
            await self._execute(
                "INSERT INTO axiom_chats(id,project_id,title,thread_id,created_at) VALUES (?,?,?,?,?)",
                (chat.id, chat.project_id, chat.title, chat.thread_id, chat.created_at),
            )
        return chat

    async def list_chats(self, project_id: str | None = None) -> list[Chat]:
        async with self._lock:
            self._check_open()
            return [
                self._chat(row)
                for row in await self._all(
                    """SELECT * FROM axiom_chats WHERE project_id IS ?
                        AND id NOT IN (SELECT chat_id FROM axiom_chat_deletions)
                        ORDER BY created_at,id""",
                    (project_id,),
                )
            ]

    async def get_chat(self, chat_id: str) -> Chat | None:
        async with self._lock:
            self._check_open()
            row = await self._visible_chat(chat_id)
            return self._chat(row) if row is not None else None

    async def _visible_chat(self, chat_id: str) -> aiosqlite.Row | None:
        return await self._one(
            """SELECT * FROM axiom_chats WHERE id=?
                AND id NOT IN (SELECT chat_id FROM axiom_chat_deletions)""",
            (chat_id,),
        )

    async def begin_chat_deletion(self, chat_id: str) -> ChatDeletion:
        async with self._transaction():
            existing = await self._one(
                "SELECT * FROM axiom_chat_deletions WHERE chat_id=?", (chat_id,)
            )
            if existing is not None:
                return ChatDeletion(**dict(existing))
            chat = await self._visible_chat(chat_id)
            if chat is None:
                raise StorageError("Chat not found.")
            active = await self._one(
                """SELECT 1 FROM axiom_runs WHERE chat_id=?
                    AND status NOT IN ('completed', 'failed', 'cancelled') LIMIT 1""",
                (chat_id,),
            )
            if active is not None:
                raise ConflictError(
                    "Resolve this chat's queued, running, paused, or interrupted work first."
                )
            await self._withdraw_history_copies("SELECT id FROM axiom_sources WHERE chat_id=?", chat_id)
            await self._execute(
                "INSERT INTO axiom_chat_deletions(chat_id,thread_id) VALUES (?,?)",
                (chat_id, chat["thread_id"]),
            )
            await self._bump_revision(chat_id, chat["project_id"], 1)
            if chat["project_id"] is not None:
                await self._invalidate_history(HistoryScope(chat_id, chat["project_id"], 0))
            return ChatDeletion(chat_id, chat["thread_id"], None)

    async def pending_chat_deletions(self) -> list[ChatDeletion]:
        async with self._lock:
            self._check_open()
            return [
                ChatDeletion(**dict(row))
                for row in await self._all(
                    """SELECT d.* FROM axiom_chat_deletions d
                        WHERE d.completed_at IS NULL AND NOT EXISTS (
                            SELECT 1 FROM axiom_chats c
                            JOIN axiom_project_deletions p ON p.project_id=c.project_id
                            WHERE c.id=d.chat_id
                        )"""
                )
            ]

    async def finish_chat_deletion(self, chat_id: str) -> None:
        """Remove transcript payloads after the saver has erased this chat's thread."""
        async with self._transaction():
            deletion = await self._one(
                "SELECT completed_at FROM axiom_chat_deletions WHERE chat_id=?", (chat_id,)
            )
            if deletion is None:
                raise StorageError("Chat deletion not found.")
            if deletion["completed_at"] is not None:
                return
            await self._execute(
                """DELETE FROM axiom_workspace_operations WHERE chat_id=?
                    AND status NOT IN ('written', 'verified', 'bound', 'unknown')
                    AND id NOT IN (SELECT operation_id FROM axiom_reference_bindings)""",
                (chat_id,),
            )
            await self._execute(
                "DELETE FROM axiom_browser_screenshots WHERE run_id IN (SELECT id FROM axiom_runs WHERE chat_id=?)",
                (chat_id,),
            )
            # Keep project effects as metadata only. A reference's foreign keys
            # can still identify the actual operation and its removed source.
            await self._execute(
                """UPDATE axiom_workspace_operations SET request_digest='',
                    payload_json=json_object(
                        'path', json_extract(payload_json, '$.path'),
                        'workspace_revision', json_extract(payload_json, '$.workspace_revision'),
                        'before_digest', json_extract(payload_json, '$.before_digest'),
                        'after_digest', json_extract(payload_json, '$.after_digest')
                    ),
                    receipt_json=json_object(
                        'path', json_extract(receipt_json, '$.path'),
                        'digest', json_extract(receipt_json, '$.digest'),
                        'identity', receipt_json -> '$.identity',
                        'saved', receipt_json -> '$.saved',
                        'verified', receipt_json -> '$.verified',
                        'bound', receipt_json -> '$.bound',
                        'reference_revision', receipt_json -> '$.reference_revision',
                        'deleted', receipt_json -> '$.deleted'
                    )
                    WHERE chat_id=?""",
                (chat_id,),
            )
            await self._execute(
                """DELETE FROM axiom_sources WHERE chat_id=?
                    AND id NOT IN (SELECT source_id FROM axiom_reference_bindings)""",
                (chat_id,),
            )
            await self._execute(
                """UPDATE axiom_sources SET content_json='""', metadata_json='{}',
                    digest='', state='deleted' WHERE chat_id=?""",
                (chat_id,),
            )
            await self._execute(
                """DELETE FROM axiom_runs WHERE chat_id=?
                    AND id NOT IN (SELECT run_id FROM axiom_sources WHERE chat_id=?)
                    AND id NOT IN (SELECT run_id FROM axiom_workspace_operations WHERE chat_id=?)""",
                (chat_id, chat_id, chat_id),
            )
            await self._execute(
                """UPDATE axiom_runs SET selection_json='{}', outcome_json='{}', request_digest='',
                    finalization_digest=NULL WHERE chat_id=?""",
                (chat_id,),
            )
            await self._execute(
                """DELETE FROM axiom_chats WHERE id=?
                    AND id NOT IN (SELECT chat_id FROM axiom_runs WHERE chat_id=?)""",
                (chat_id, chat_id),
            )
            await self._execute("UPDATE axiom_chats SET title='' WHERE id=?", (chat_id,))
            await self._execute(
                "UPDATE axiom_chat_deletions SET completed_at=? WHERE chat_id=?", (_now(), chat_id)
            )

    async def _next_order(self, chat_id: str) -> int:
        row = await self._one(
            "SELECT COALESCE(MAX(ordinal),0)+1 AS ordinal FROM axiom_sources WHERE chat_id=?",
            (chat_id,),
        )
        assert row is not None
        return int(row["ordinal"])

    async def _bump_revision(self, chat_id: str, project_id: str | None, count: int) -> None:
        if count:
            await self._execute(
                "UPDATE axiom_chats SET source_revision=source_revision+? WHERE id=?",
                (count, chat_id),
            )
            if project_id is not None:
                await self._execute(
                    "UPDATE axiom_projects SET source_revision=source_revision+? WHERE id=?",
                    (count, project_id),
                )

    async def _insert_source(self, run: Run, item: dict, ordinal: int) -> bool:
        source_id, role, content = item["id"], item["role"], item["content"]
        metadata = item.get("metadata", {})
        if not isinstance(source_id, str) or not source_id or not isinstance(role, str) or not role:
            raise ValueError("Source ID and role must be non-empty strings.")
        if not isinstance(content, (str, list)) or not isinstance(metadata, dict):
            raise ValueError("Source content must be text/blocks and metadata must be an object.")
        digest = _digest({"role": role, "content": content, "metadata": metadata})
        existing = await self._one("SELECT * FROM axiom_sources WHERE id=?", (source_id,))
        if existing is not None:
            if existing["run_id"] != run.id or existing["digest"] != digest:
                raise ConflictError(
                    "A source identity already belongs to different exact evidence."
                )
            return False
        await self._execute(
            """INSERT INTO axiom_sources(
                id,run_id,chat_id,project_id,ordinal,role,content_json,metadata_json,digest)
                VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                source_id,
                run.id,
                run.chat_id,
                run.project_id,
                ordinal,
                role,
                _json(content),
                _json(metadata),
                digest,
            ),
        )
        row = await self._one("SELECT * FROM axiom_sources WHERE id=?", (source_id,))
        await self._index_message(row, _now())
        return True

    async def submit(
        self, chat_id: str, submission_id: str, text: str, selection: dict
    ) -> tuple[Run, bool]:
        if not isinstance(text, str) or not text.strip() or not submission_id:
            raise ValueError("A non-empty message and submission identity are required.")
        if not isinstance(selection, dict):
            raise ValueError("Run selection must be an object.")
        selection = json.loads(_json(selection))
        request_digest = _digest({"chat_id": chat_id, "text": text, "selection": selection})
        async with self._transaction():
            chat_row = await self._visible_chat(chat_id)
            if chat_row is None:
                raise StorageError("Chat not found.")
            existing = await self._one(
                "SELECT * FROM axiom_runs WHERE submission_id=?", (submission_id,)
            )
            if existing is not None:
                if existing["request_digest"] != request_digest:
                    # A browser retry can arrive after a source change rotates the
                    # thread. Compare the same request with its original capture.
                    captured = json.loads(existing["selection_json"])
                    retry = dict(selection)
                    for key in ("history_epoch", "thread_id"):
                        if key in captured:
                            retry[key] = captured[key]
                        else:
                            retry.pop(key, None)
                    if existing["request_digest"] != _digest(
                        {"chat_id": chat_id, "text": text, "selection": retry}
                    ):
                        raise ConflictError("Submission identity was reused for a different request.")
                return self._run(existing), False
            chat = self._chat(chat_row)
            scope = await self._history_scope(chat_id)
            if selection.get("history_epoch", scope.epoch) != scope.epoch:
                raise StaleHistoryError("History changed while submitting this turn.")
            if scope.epoch or "history_epoch" in selection:
                selection["history_epoch"] = scope.epoch
            selection_json = _json(selection)
            request_digest = _digest({"chat_id": chat_id, "text": text, "selection": selection})
            run_id = str(uuid4())
            run = Run(
                run_id,
                submission_id,
                chat.id,
                chat.project_id,
                chat.thread_id,
                json.loads(selection_json),
                "queued",
                f"user:{run_id}",
                _now(),
                order=await self._next_order(chat.id),
            )
            await self._execute(
                """INSERT INTO axiom_runs(id,submission_id,request_digest,chat_id,project_id,
                    thread_id,selection_json,status,user_source_id,created_at,source_order)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run.id,
                    submission_id,
                    request_digest,
                    run.chat_id,
                    run.project_id,
                    run.thread_id,
                    selection_json,
                    run.status,
                    run.user_source_id,
                    run.created_at,
                    run.order,
                ),
            )
            await self._insert_source(
                run,
                {
                    "id": run.user_source_id,
                    "role": "user",
                    "content": text,
                    "metadata": {},
                },
                run.order,
            )
            await self._bump_revision(chat.id, chat.project_id, 1)
            return run, True

    async def get_run(self, run_id: str) -> Run | None:
        async with self._lock:
            self._check_open()
            row = await self._visible_run(run_id)
            return self._run(row) if row is not None else None

    async def _visible_run(self, run_id: str) -> aiosqlite.Row | None:
        return await self._one(
            """SELECT * FROM axiom_runs WHERE id=?
                AND chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions)""",
            (run_id,),
        )

    async def list_runs(self, chat_id: str | None = None) -> list[Run]:
        async with self._lock:
            self._check_open()
            scope, params = ("", ()) if chat_id is None else (" AND chat_id=?", (chat_id,))
            return [
                self._run(row)
                for row in await self._all(
                    f"""SELECT * FROM axiom_runs
                        WHERE chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions){scope}
                        ORDER BY chat_id,source_order""",
                    params,
                )
            ]

    async def save_screenshot(
        self,
        run: Run,
        call_id: str,
        png: bytes,
        *,
        page_url: str | None = None,
        window_title: str | None = None,
    ) -> dict:
        if (page_url is None) == (window_title is None):
            raise ValueError("A screenshot needs exactly one page or window.")
        digest = hashlib.sha256(png).hexdigest()
        url = page_url or ""
        async with self._transaction():
            await self._check_history_scope(self.run_scope(run))
            current = await self._visible_run(run.id)
            if current is None or current["status"] != "running":
                raise ConflictError("This run can no longer record a screenshot.")
            existing = await self._one(
                f"SELECT {_SCREENSHOT_FIELDS} FROM axiom_browser_screenshots WHERE run_id=? AND tool_call_id=?",
                (run.id, call_id),
            )
            if existing is not None:
                if (
                    existing["digest"] != digest
                    or existing["page_url"] != url
                    or existing["window_title"] != window_title
                ):
                    raise ConflictError("The screenshot call already has different evidence.")
                return _screenshot_metadata(existing)
            row = await self._one(
                f"""INSERT INTO axiom_browser_screenshots(
                    id,run_id,tool_call_id,page_url,captured_at,byte_size,digest,png,window_title
                ) VALUES (?,?,?,?,?,?,?,?,?) RETURNING {_SCREENSHOT_FIELDS}""",
                (str(uuid4()), run.id, call_id, url, _now(), len(png), digest, png, window_title),
            )
            assert row is not None
            return _screenshot_metadata(row)

    async def list_screenshots(self, chat_id: str) -> list[dict]:
        async with self._lock:
            self._check_open()
            return [
                _screenshot_metadata(row)
                for row in await self._all(
                    f"""SELECT {_SCREENSHOT_FIELDS} FROM axiom_browser_screenshots
                WHERE run_id IN (SELECT id FROM axiom_runs WHERE chat_id=?
                    AND chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions))
                ORDER BY captured_at,id""",
                    (chat_id,),
                )
            ]

    async def read_screenshot(
        self, chat_id: str, run_id: str, screenshot_id: str
    ) -> bytes | None:
        async with self._lock:
            self._check_open()
            row = await self._one(
                """SELECT s.png FROM axiom_browser_screenshots s JOIN axiom_runs r ON r.id=s.run_id
                WHERE s.id=? AND r.id=? AND r.chat_id=?
                    AND r.chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions)""",
                (screenshot_id, run_id, chat_id),
            )
            return None if row is None else row["png"]

    async def list_sources(self, chat_id: str) -> list[Source]:
        async with self._lock:
            self._check_open()
            return [
                self._source(row)
                for row in await self._all(
                    """SELECT * FROM axiom_sources WHERE chat_id=?
                        AND chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions)
                        ORDER BY ordinal""",
                    (chat_id,),
                )
            ]

    async def _history_scope(self, chat_id: str) -> HistoryScope:
        row = await self._one(
            """SELECT c.project_id,COALESCE(e.epoch,0) AS epoch FROM axiom_chats c
                LEFT JOIN axiom_history_epochs e
                    ON e.kind=CASE WHEN c.project_id IS NULL THEN 'chat' ELSE 'project' END
                    AND e.scope_id=COALESCE(c.project_id,c.id)
                WHERE c.id=? AND c.id NOT IN (SELECT chat_id FROM axiom_chat_deletions)""",
            (chat_id,),
        )
        if row is None:
            raise StorageError("Chat not found.")
        return HistoryScope(chat_id, row["project_id"], row["epoch"])

    async def history_scope(self, chat_id: str) -> HistoryScope:
        async with self._lock:
            return await self._history_scope(chat_id)

    async def _check_history_scope(self, scope: HistoryScope) -> None:
        try:
            current = await self._history_scope(scope.chat_id)
        except StorageError:
            raise StaleHistoryError("This history scope is unavailable.") from None
        if current != replace(scope, run_id=None):
            raise StaleHistoryError("History changed. Start a new turn with the current sources.")

    @staticmethod
    def run_scope(run: Run) -> HistoryScope:
        return HistoryScope(run.chat_id, run.project_id, run.selection.get("history_epoch", 0), run.id)

    async def check_run_history(self, run: Run) -> None:
        async with self._lock:
            await self._check_history_scope(self.run_scope(run))

    async def check_history_scope(self, scope: HistoryScope) -> None:
        async with self._lock:
            await self._check_history_scope(scope)

    @staticmethod
    def _history_filter(scope: HistoryScope) -> tuple[str, tuple]:
        membership = "h.project_id=?" if scope.project_id is not None else "h.chat_id=?"
        parameters = (scope.project_id or scope.chat_id,)
        if scope.run_id is not None:
            membership += " AND h.run_id<>?"
            parameters += (scope.run_id,)
        return (
            f"""{membership} AND (h.chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions)
                OR (h.kind='effect' AND h.status IN ('written','verified','bound','unknown')))""",
            parameters,
        )

    async def history_source(self, scope: HistoryScope, source_id: str) -> dict | None:
        async with self._lock:
            await self._check_history_scope(scope)
            where, params = self._history_filter(scope)
            row = await self._one(
                f"SELECT h.* FROM axiom_history h WHERE {where} AND h.source_id=?",
                (*params, source_id),
            )
            return dict(row) if row is not None else None

    async def recent_history_effects(self, scope: HistoryScope) -> list[dict]:
        async with self._lock:
            await self._check_history_scope(scope)
            where, params = self._history_filter(scope)
            rows = await self._all(
                f"""SELECT h.source_id,h.body FROM axiom_history h WHERE {where}
                    AND h.kind='effect' AND h.seq=(
                        SELECT MAX(seq) FROM axiom_history WHERE operation_id=h.operation_id
                    ) ORDER BY h.recorded_at DESC,h.seq DESC LIMIT 3""",
                params,
            )
            return [{"source_id": row["source_id"], **json.loads(row["body"])} for row in rows]

    async def remember_history_reads(self, run: Run, source_ids: list[str]) -> None:
        if not source_ids:
            return
        async with self._transaction():
            await self._check_history_scope(self.run_scope(run))
            async with self._connection.executemany(
                """INSERT INTO axiom_history_reads(source_id,reader_run_id) VALUES (?,?)
                    ON CONFLICT(source_id,reader_run_id) DO NOTHING""",
                [(source_id, run.id) for source_id in source_ids],
            ):
                pass

    async def _withdraw_history_copies(self, roots: str, value: str) -> None:
        # Replies generated after a tool exposed a removed revision may quote or
        # paraphrase it. Follow recorded dependencies without scanning unrelated text.
        withdrawn = await self._all(
            f"""WITH RECURSIVE roots(id) AS ({roots}), withdrawn(id) AS (
                    SELECT id FROM roots
                    UNION
                    SELECT s.id FROM withdrawn w
                    JOIN axiom_history_reads d ON d.source_id=w.id
                    JOIN axiom_sources s ON s.run_id=d.reader_run_id AND s.role IN ('assistant','tool')
                    WHERE s.state!='deleted'
                )
                UPDATE axiom_sources SET state='deleted',revision=revision+1,
                    content_json='""',metadata_json='{{}}',digest=''
                WHERE id IN (SELECT id FROM withdrawn EXCEPT SELECT id FROM roots)
                RETURNING run_id""",
            (value,),
        )
        if withdrawn:
            run_ids = [(run_id,) for run_id in {row["run_id"] for row in withdrawn}]
            async with self._connection.executemany(
                "UPDATE axiom_runs SET outcome_json=json_remove(outcome_json,'$.work_trace') WHERE id=?",
                run_ids,
            ):
                pass
            async with self._connection.executemany(
                "DELETE FROM axiom_browser_screenshots WHERE run_id=?", run_ids,
            ):
                pass

    async def history_page(
        self,
        scope: HistoryScope,
        *,
        match: str | None,
        horizon: int | None,
        after: tuple[str, int] | None,
        limit: int,
    ) -> tuple[list[dict], int]:
        async with self._lock:
            await self._check_history_scope(scope)
            where, params = self._history_filter(scope)
            if horizon is None:
                last = await self._one(f"SELECT MAX(h.seq) FROM axiom_history h WHERE {where}", params)
                horizon = last[0] or 0
            tables = "axiom_history h"
            where += " AND h.seq<=?"
            params = (*params, horizon)
            direction, comparison = ("ASC", ">") if match is None else ("DESC", "<")
            if match is not None:
                tables += " JOIN axiom_history_fts ON axiom_history_fts.rowid=h.seq"
                where += " AND axiom_history_fts MATCH ?"
                params = (*params, match)
            if after is not None:
                where += f" AND (h.recorded_at,h.seq) {comparison} (?,?)"
                params = (*params, *after)
            rows = await self._all(
                f"""SELECT h.* FROM {tables} WHERE {where}
                    ORDER BY h.recorded_at {direction},h.seq {direction} LIMIT ?""",
                (*params, limit),
            )
            return [dict(row) for row in rows], horizon

    async def _invalidate_history(
        self, scope: HistoryScope, *, correction: Run | None = None
    ) -> None:
        """Fence old contexts and retire their SDK threads in the same archive transaction."""
        project = scope.project_id is not None
        scope_id = scope.project_id if project else scope.chat_id
        await self._execute(
            """INSERT INTO axiom_history_epochs(kind,scope_id,epoch) VALUES (?,?,1)
                ON CONFLICT(kind,scope_id) DO UPDATE SET epoch=epoch+1""",
            ("project" if project else "chat", scope_id),
        )
        column = "project_id" if project else "id"
        chats = await self._all(
            f"""SELECT id,thread_id FROM axiom_chats WHERE {column}=?
                AND id NOT IN (SELECT chat_id FROM axiom_chat_deletions)""",
            (scope_id,),
        )
        outcome = _json({
            "reason": "history_invalidated",
            "message": "History changed. Submit a new turn to continue.",
            "unfinished": True,
        })
        for chat in chats:
            chat_id, thread_id = chat["id"], chat["thread_id"]
            await self._execute(
                "INSERT INTO axiom_retired_threads(thread_id,chat_id) VALUES (?,?)",
                (thread_id, chat_id),
            )
            await self._execute(
                "UPDATE axiom_chats SET thread_id=? WHERE id=?", (str(uuid4()), chat_id)
            )
            await self._execute(
                """UPDATE axiom_sources SET state='deleted',revision=revision+1,
                    content_json='""',metadata_json='{}',digest=''
                    WHERE chat_id=? AND state!='deleted' AND role IN ('assistant','tool')
                    AND run_id IN (SELECT id FROM axiom_runs WHERE chat_id=?
                        AND status IN ('queued','running','paused','interrupted'))""",
                (chat_id, chat_id),
            )
            await self._execute(
                """UPDATE axiom_workspace_operations
                    SET payload_json=json_remove(payload_json,'$.content','$.old_string','$.new_string')
                    WHERE chat_id=? AND run_id IN
                        (SELECT id FROM axiom_runs WHERE chat_id=? AND thread_id=?)""",
                (chat_id, chat_id, thread_id),
            )
            await self._execute(
                """DELETE FROM axiom_browser_screenshots WHERE run_id IN (SELECT id FROM axiom_runs
                    WHERE chat_id=? AND status IN ('queued','running','paused','interrupted'))""",
                (chat_id,),
            )
            await self._execute(
                """UPDATE axiom_runs SET status='cancelled',outcome_json=?
                    WHERE chat_id=? AND status IN ('queued','running','paused','interrupted')""",
                (outcome, chat_id),
            )
        if correction is not None:
            await self._execute(
                "UPDATE axiom_runs SET status='completed',outcome_json=? WHERE id=?",
                (_json({"reason": "history_superseded", "unfinished": False}), correction.id),
            )
        if project:
            await self._execute(
                """UPDATE axiom_memory_state SET last_status='pending',updated_at=?
                    WHERE project_id=?""",
                (_now(), scope_id),
            )

    async def retired_threads(self) -> list[tuple[str, str]]:
        async with self._lock:
            return [
                (row["thread_id"], row["chat_id"])
                for row in await self._all("SELECT * FROM axiom_retired_threads")
            ]

    async def finish_thread_retirement(self, thread_id: str) -> None:
        async with self._transaction():
            await self._execute("DELETE FROM axiom_retired_threads WHERE thread_id=?", (thread_id,))

    async def change_history_source(
        self, scope: HistoryScope, source_id: str, revision: int, *, replacement: str | None
    ) -> None:
        """Edit user text or tombstone a conversation source with revision checking."""
        async with self._transaction():
            await self._check_history_scope(scope)
            column, value = ("project_id", scope.project_id) if scope.project_id is not None else (
                "chat_id", scope.chat_id,
            )
            row = await self._one(
                f"""SELECT * FROM axiom_sources WHERE id=? AND {column}=?
                    AND role IN ('user','assistant')
                    AND chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions)""",
                (source_id, value),
            )
            if row is None:
                raise StorageError("Source not found.")
            if replacement is not None and (row["role"] != "user" or not replacement.strip()):
                raise ValueError("An edit requires non-empty user message text.")
            if row["revision"] in {revision, revision + 1} and (
                (replacement is None and row["state"] == "deleted")
                or (replacement is not None and row["state"] != "deleted"
                    and json.loads(row["content_json"]) == replacement)
            ):
                return
            if row["revision"] != revision or row["state"] == "deleted":
                raise ConflictError("The source revision changed. Read it again before editing.")
            await self._withdraw_history_copies("SELECT ?", source_id)
            if replacement is None:
                await self._execute(
                    """UPDATE axiom_sources SET state='deleted',revision=revision+1,
                        content_json='""',metadata_json='{}',digest='' WHERE id=?""",
                    (source_id,),
                )
            else:
                digest = _digest({"role": "user", "content": replacement, "metadata": {}})
                await self._execute(
                    """UPDATE axiom_sources SET content_json=?,metadata_json='{}',
                        digest=?,revision=revision+1 WHERE id=?""",
                    (_json(replacement), digest, source_id),
                )
                await self._execute(
                    "UPDATE axiom_history SET body=?,revision=revision+1 WHERE archive_id=?",
                    (replacement, source_id),
                )
                if scope.project_id is not None:
                    edited = await self._one(
                        "SELECT seq FROM axiom_history WHERE archive_id=?", (source_id,)
                    )
                    if edited is not None:
                        await self._execute(
                            """UPDATE axiom_memory_state
                                SET cursor_seq=MIN(cursor_seq, ?),updated_at=?
                                WHERE project_id=?""",
                            (max(0, int(edited["seq"]) - 1), _now(), scope.project_id),
                        )
            await self._bump_revision(row["chat_id"], scope.project_id, 1)
            await self._invalidate_history(scope)

    async def supersede_history_source(
        self, run: Run, source_id: str, revision: int, correction_quote: str
    ) -> None:
        """Link an older user statement to the current user's explicit correction."""
        scope = self.run_scope(run)
        async with self._transaction():
            await self._check_history_scope(scope)
            current = await self._visible_run(run.id)
            if current is None or current["status"] != "running":
                raise ConflictError("This turn can no longer record a correction.")
            where, params = self._history_filter(scope)
            earlier = await self._one(
                f"""SELECT h.* FROM axiom_history h WHERE {where}
                    AND h.source_id=? AND h.kind='user'""",
                (*params, source_id),
            )
            evidence = await self._one(
                "SELECT * FROM axiom_history WHERE archive_id=?", (run.user_source_id,)
            )
            if (
                earlier is None or evidence is None or earlier["seq"] >= evidence["seq"]
                or earlier["revision"] != revision or earlier["superseded_by"] is not None
            ):
                raise ValueError("Read the current revision of an earlier user statement first.")
            if not correction_quote.strip() or correction_quote not in evidence["body"]:
                raise ValueError("Quote the explicit correction from the current user message.")
            await self._execute(
                """UPDATE axiom_history SET status='superseded',superseded_by=?,revision=revision+1
                    WHERE source_id=?""",
                (run.user_source_id, source_id),
            )
            await self._execute("UPDATE axiom_sources SET revision=revision+1 WHERE id=?", (source_id,))
            await self._bump_revision(earlier["chat_id"], scope.project_id, 1)
            await self._invalidate_history(scope, correction=run)
            answer = f"Recorded the correction in {run.user_source_id}. It supersedes {source_id}."
            await self._insert_source(
                run, {"id": f"correction:{run.id}", "role": "assistant", "content": answer},
                await self._next_order(run.chat_id),
            )
            await self._bump_revision(run.chat_id, scope.project_id, 1)

    async def archive_sources(self, run_id: str, sources: list[dict]) -> None:
        """Commit finalized native receipts without changing the running task's status/outcome."""
        sources = json.loads(_json(sources))
        async with self._transaction():
            row = await self._visible_run(run_id)
            if row is None:
                raise StorageError("Run not found.")
            run = self._run(row)
            await self._check_history_scope(self.run_scope(run))
            ordinal, added = await self._next_order(run.chat_id), 0
            for item in sources:
                if await self._insert_source(run, item, ordinal):
                    if run.status in TERMINAL_STATUSES:
                        raise ConflictError("New sources cannot be added to a finalized run.")
                    added += 1
                    ordinal += 1
            await self._bump_revision(run.chat_id, run.project_id, added)

    async def set_status(self, run_id: str, status: str, outcome: dict | None = None) -> Run:
        if status not in ACTIVE_STATUSES:
            raise ValueError("Use finalize for a terminal run status.")
        async with self._transaction():
            row = await self._visible_run(run_id)
            if row is None:
                raise StorageError("Run not found.")
            if row["status"] in TERMINAL_STATUSES:
                raise ConflictError("A finalized run cannot return to an active status.")
            await self._check_history_scope(self.run_scope(self._run(row)))
            payload = row["outcome_json"] if outcome is None else _json(outcome)
            await self._execute(
                "UPDATE axiom_runs SET status=?,outcome_json=? WHERE id=?",
                (status, payload, run_id),
            )
            updated = await self._one("SELECT * FROM axiom_runs WHERE id=?", (run_id,))
            assert updated is not None
            return self._run(updated)

    async def finalize(self, run_id: str, status: str, sources: list[dict], outcome: dict) -> Run:
        if status not in TERMINAL_STATUSES | {"interrupted", "paused"}:
            raise ValueError("Finalize requires a terminal, interrupted or paused status.")
        if not isinstance(outcome, dict):
            raise ValueError("Run outcome must be an object.")
        # Snapshot caller-owned objects before the first await.
        sources = json.loads(_json(sources))
        outcome_json = _json(outcome)
        receipt = _digest({"status": status, "sources": sources, "outcome": outcome})
        async with self._transaction():
            row = await self._visible_run(run_id)
            if row is None:
                raise StorageError("Run not found.")
            if row["finalization_digest"] is not None:
                if row["finalization_digest"] != receipt:
                    raise ConflictError("Finalization identity was reused for a different result.")
                return self._run(row)
            run = self._run(row)
            await self._check_history_scope(self.run_scope(run))
            ordinal, added = await self._next_order(run.chat_id), 0
            for item in sources:
                if await self._insert_source(run, item, ordinal):
                    added += 1
                    ordinal += 1
            await self._execute(
                "UPDATE axiom_runs SET status=?,outcome_json=?,finalization_digest=? WHERE id=?",
                (status, outcome_json, receipt if status in TERMINAL_STATUSES else None, run_id),
            )
            await self._bump_revision(run.chat_id, run.project_id, added)
            updated = await self._one("SELECT * FROM axiom_runs WHERE id=?", (run_id,))
            assert updated is not None
            return self._run(updated)

    @staticmethod
    def _workspace(row: aiosqlite.Row) -> WorkspaceBinding:
        return WorkspaceBinding(row["project_id"], row["revision"], json.loads(row["payload_json"]))

    @staticmethod
    def _operation(row: aiosqlite.Row) -> WorkspaceOperation:
        return WorkspaceOperation(
            id=row["id"],
            run_id=row["run_id"],
            chat_id=row["chat_id"],
            project_id=row["project_id"],
            tool_call_id=row["tool_call_id"],
            kind=row["kind"],
            payload=json.loads(row["payload_json"]),
            status=row["status"],
            receipt=json.loads(row["receipt_json"]),
        )

    @staticmethod
    def _reference(row: aiosqlite.Row) -> ReferenceBinding:
        return ReferenceBinding(
            project_id=row["project_id"],
            revision=row["revision"],
            operation_id=row["operation_id"],
            path=row["path"],
            digest=row["digest"],
            identity=json.loads(row["identity_json"]),
            source_id=row["source_id"],
            workspace_revision=row["workspace_revision"],
        )

    async def get_workspace(self, project_id: str) -> WorkspaceBinding | None:
        async with self._lock:
            self._check_open()
            row = await self._one(
                """SELECT * FROM axiom_workspace_bindings WHERE project_id=?
                    AND project_id NOT IN (SELECT project_id FROM axiom_project_deletions)""",
                (project_id,),
            )
            return self._workspace(row) if row is not None else None

    async def set_workspace(
        self, project_id: str, binding_payload: dict, *, expected_revision: int
    ) -> WorkspaceBinding:
        if (
            not isinstance(binding_payload, dict)
            or binding_payload.get("mode") not in WORKSPACE_MODES
        ):
            raise ValueError(
                "Workspace binding requires discussion, readonly, review or edit mode."
            )
        payload = json.loads(_json(binding_payload))
        async with self._transaction():
            return await self._set_workspace(project_id, payload, expected_revision)

    async def _set_workspace(
        self, project_id: str, payload: dict, expected_revision: int
    ) -> WorkspaceBinding:
        if await self._visible_project(project_id) is None:
            raise StorageError("Project not found.")
        row = await self._one(
            "SELECT * FROM axiom_workspace_bindings WHERE project_id=?", (project_id,)
        )
        current_revision = row["revision"] if row is not None else 0
        if current_revision != expected_revision:
            raise ConflictError("Workspace binding changed; inspect it before updating access.")
        binding = WorkspaceBinding(project_id, current_revision + 1, payload)
        await self._execute(
            """INSERT INTO axiom_workspace_bindings(project_id,revision,payload_json)
                VALUES (?,?,?) ON CONFLICT(project_id) DO UPDATE
                SET revision=excluded.revision,payload_json=excluded.payload_json""",
            (project_id, binding.revision, _json(payload)),
        )
        return binding

    async def revoke_workspace(
        self, project_id: str, *, expected_revision: int
    ) -> WorkspaceBinding:
        async with self._transaction():
            row = await self._one(
                "SELECT * FROM axiom_workspace_bindings WHERE project_id=?", (project_id,)
            )
            if row is None:
                raise StorageError("Workspace binding not found.")
            payload = json.loads(row["payload_json"])
            payload.update(mode="discussion", revoked=True)
            return await self._set_workspace(project_id, payload, expected_revision)

    async def prepare_operation(
        self,
        run_id: str,
        operation_id: str,
        tool_call_id: str,
        kind: str,
        payload: dict,
        *,
        allow_direct_commit: bool = False,
    ) -> tuple[WorkspaceOperation, bool]:
        if not all(
            isinstance(value, str) and value for value in (operation_id, tool_call_id, kind)
        ):
            raise ValueError("Operation, tool-call and kind identities are required.")
        if not isinstance(payload, dict):
            raise ValueError("An operation payload must be an object.")
        payload_json = _json(payload)
        digest = _digest(
            {
                "run_id": run_id,
                "tool_call_id": tool_call_id,
                "kind": kind,
                "payload": payload,
            }
        )
        async with self._transaction():
            parent = await self._visible_run(run_id)
            if parent is None or parent["project_id"] is None:
                raise StorageError("Workspace operations require an existing project-bound run.")
            await self._check_history_scope(self.run_scope(self._run(parent)))
            existing = await self._visible_operation(operation_id)
            if existing is not None:
                if existing["request_digest"] != digest:
                    raise ConflictError("Operation identity was reused for a different action.")
                return self._operation(existing), False
            if parent["status"] in TERMINAL_STATUSES and not (
                allow_direct_commit and kind.startswith("candidate_")
            ):
                raise ConflictError("A finalized run cannot prepare a new workspace operation.")
            stamp = _now()
            await self._execute(
                """INSERT INTO axiom_workspace_operations(id,run_id,chat_id,project_id,tool_call_id,
                    kind,payload_json,request_digest,status,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    operation_id,
                    run_id,
                    parent["chat_id"],
                    parent["project_id"],
                    tool_call_id,
                    kind,
                    payload_json,
                    digest,
                    "prepared",
                    stamp,
                    stamp,
                ),
            )
            row = await self._one(
                "SELECT * FROM axiom_workspace_operations WHERE id=?", (operation_id,)
            )
            assert row is not None
            return self._operation(row), True

    async def get_operation(self, operation_id: str) -> WorkspaceOperation | None:
        async with self._lock:
            self._check_open()
            row = await self._visible_operation(operation_id)
            return self._operation(row) if row is not None else None

    async def _visible_operation(self, operation_id: str) -> aiosqlite.Row | None:
        return await self._one(
            """SELECT * FROM axiom_workspace_operations WHERE id=?
                AND chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions)""",
            (operation_id,),
        )

    async def update_operation(
        self, operation_id: str, status: str, receipt: dict | None = None
    ) -> WorkspaceOperation:
        if status not in OPERATION_STATUSES:
            raise ValueError("Unsupported workspace operation status.")
        if receipt is not None and not isinstance(receipt, dict):
            raise ValueError("An operation receipt must be an object.")
        receipt_json = _json(receipt) if receipt is not None else None
        async with self._transaction():
            row = await self._visible_operation(operation_id)
            if row is None:
                raise StorageError("Workspace operation not found.")
            if row["status"] == "bound" and (
                status != "bound"
                or (receipt_json is not None and receipt_json != row["receipt_json"])
            ):
                raise ConflictError(
                    "A bound operation cannot be replaced with a different outcome."
                )
            await self._execute(
                """UPDATE axiom_workspace_operations
                    SET status=?,receipt_json=?,updated_at=? WHERE id=?""",
                (
                    status,
                    receipt_json if receipt_json is not None else row["receipt_json"],
                    _now(),
                    operation_id,
                ),
            )
            updated = await self._one(
                "SELECT * FROM axiom_workspace_operations WHERE id=?", (operation_id,)
            )
            assert updated is not None
            await self._index_effect(updated)
            return self._operation(updated)

    async def list_operations(
        self,
        chat_id: str | None = None,
        run_id: str | None = None,
        unfinished_only: bool = False,
        *,
        thread_id: str | None = None,
    ) -> list[WorkspaceOperation]:
        async with self._lock:
            self._check_open()
            clauses = ["chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions)"]
            parameters = []
            if chat_id is not None:
                clauses.append("chat_id=?")
                parameters.append(chat_id)
            if run_id is not None:
                clauses.append("run_id=?")
                parameters.append(run_id)
            if thread_id is not None:
                clauses.append("run_id IN (SELECT id FROM axiom_runs WHERE thread_id=?)")
                parameters.append(thread_id)
            where = " WHERE " + " AND ".join(clauses)
            rows = await self._all(
                f"SELECT * FROM axiom_workspace_operations{where} ORDER BY rowid",
                tuple(parameters),
            )
            operations = [self._operation(row) for row in rows]
            if unfinished_only:
                operations = [
                    op
                    for op in operations
                    if op.status != "bound"
                    and not (
                        op.status == "verified" and not op.payload.get("bind_reference", False)
                    )
                ]
            return operations

    async def get_reference(self, project_id: str) -> ReferenceBinding | None:
        async with self._lock:
            self._check_open()
            row = await self._one(
                """SELECT * FROM axiom_reference_bindings WHERE project_id=?
                    AND project_id NOT IN (SELECT project_id FROM axiom_project_deletions)
                    ORDER BY revision DESC LIMIT 1""",
                (project_id,),
            )
            return self._reference(row) if row is not None else None

    async def commit_reference(
        self, operation_id: str, *, expected_revision: int
    ) -> ReferenceBinding:
        async with self._transaction():
            row = await self._visible_operation(operation_id)
            if row is None:
                raise StorageError("Workspace operation not found.")
            # Preserve the original receipt even if a later save superseded its reference.
            existing = await self._one(
                "SELECT * FROM axiom_reference_bindings WHERE operation_id=?", (operation_id,)
            )
            if existing is not None:
                return self._reference(existing)
            operation = self._operation(row)
            parent = await self._visible_run(operation.run_id)
            assert parent is not None
            await self._check_history_scope(self.run_scope(self._run(parent)))
            receipt, payload = operation.receipt, operation.payload
            if payload.get("bind_reference") is not True:
                raise ConflictError("This operation did not request a project reference binding.")
            if operation.status != "verified" or not all(
                key in receipt and receipt[key] is not None
                for key in ("path", "digest", "identity")
            ):
                raise ConflictError(
                    "Reference binding requires a verified path, digest and identity."
                )
            if not all(
                isinstance(receipt[key], str) and receipt[key] for key in ("path", "digest")
            ):
                raise ConflictError("Reference path and digest must be non-empty strings.")
            binding_row = await self._one(
                "SELECT * FROM axiom_workspace_bindings WHERE project_id=?", (operation.project_id,)
            )
            binding = self._workspace(binding_row) if binding_row is not None else None
            if (
                binding is None
                or binding.revision != payload.get("workspace_revision")
                or binding.payload.get("root_identity") != payload.get("root_identity")
                or payload.get("root_identity") is None
                or binding.payload.get("mode") not in {"edit", "review"}
                or binding.payload.get("revoked", False)
            ):
                raise ConflictError("Workspace access or its root identity changed before binding.")
            source_id = payload.get("source_id")
            if not isinstance(source_id, str) or not source_id:
                raise ConflictError("A retained reference source identity is required.")
            source = await self._one(
                """SELECT * FROM axiom_sources WHERE id=? AND project_id=? AND state='active'
                    AND chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions)""",
                (source_id, operation.project_id),
            )
            if source is None:
                raise ConflictError("The reference source is unavailable in this project.")
            current = await self._one(
                "SELECT MAX(revision) AS revision FROM axiom_reference_bindings WHERE project_id=?",
                (operation.project_id,),
            )
            assert current is not None
            current_revision = current["revision"] or 0
            if current_revision != expected_revision:
                raise ConflictError("The project reference changed before this binding commit.")
            reference = ReferenceBinding(
                operation.project_id,
                current_revision + 1,
                operation.id,
                receipt["path"],
                receipt["digest"],
                receipt["identity"],
                source_id,
                binding.revision,
            )
            await self._execute(
                """INSERT INTO axiom_reference_bindings(project_id,revision,operation_id,path,digest,
                    identity_json,source_id,workspace_revision) VALUES (?,?,?,?,?,?,?,?)""",
                (
                    reference.project_id,
                    reference.revision,
                    reference.operation_id,
                    reference.path,
                    reference.digest,
                    _json(reference.identity),
                    reference.source_id,
                    reference.workspace_revision,
                ),
            )
            await self._execute(
                """UPDATE axiom_workspace_operations SET status='bound',receipt_json=?,
                    updated_at=? WHERE id=?""",
                (
                    _json({**receipt, "bound": True, "reference_revision": reference.revision}),
                    _now(),
                    operation.id,
                ),
            )
            await self._index_effect(await self._visible_operation(operation.id))
            return reference

    @staticmethod
    def _memory_state(row: aiosqlite.Row) -> MemoryState:
        return MemoryState(
            project_id=row["project_id"],
            cursor_seq=int(row["cursor_seq"]),
            publication_seq=int(row["publication_seq"]),
            last_extracted_epoch=int(row["last_extracted_epoch"]),
            last_status=row["last_status"],
            last_error=row["last_error"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _memory_batch(row: aiosqlite.Row) -> MemoryBatch:
        return MemoryBatch(
            id=row["id"],
            project_id=row["project_id"],
            from_seq=int(row["from_seq"]),
            to_seq=int(row["to_seq"]),
            history_epoch=int(row["history_epoch"]),
            baseline_pub_seq=int(row["baseline_pub_seq"]),
            schema_version=row["schema_version"],
            model_selection=json.loads(row["model_selection_json"]),
            candidates=tuple(json.loads(row["candidates_json"])),
            status=row["status"],
            publication_seq=int(row["publication_seq"]) if row["publication_seq"] is not None else None,
            error=row["error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def _project_epoch(self, project_id: str) -> int:
        row = await self._one(
            "SELECT epoch FROM axiom_history_epochs WHERE kind='project' AND scope_id=?",
            (project_id,),
        )
        return int(row["epoch"]) if row is not None else 0

    async def _project_memory_state(self, project_id: str) -> MemoryState:
        row = await self._one(
            "SELECT * FROM axiom_memory_state WHERE project_id=?", (project_id,)
        )
        if row is not None:
            return self._memory_state(row)
        return MemoryState(project_id, 0, 0, 0, "idle", None, "")

    @staticmethod
    def _project_history_where() -> str:
        return (
            "h.project_id=? AND ("
            "h.chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions) "
            "OR (h.kind='effect' AND h.status IN ('written','verified','bound','unknown'))"
            ")"
        )

    async def project_history_epoch(self, project_id: str) -> int:
        async with self._lock:
            self._check_open()
            return await self._project_epoch(project_id)

    async def project_memory_state(self, project_id: str) -> MemoryState:
        async with self._lock:
            self._check_open()
            return await self._project_memory_state(project_id)

    async def set_memory_status(
        self, project_id: str, status: str, *, error: str | None = None
    ) -> MemoryState | None:
        if status not in {"idle", "pending", "running", "error"}:
            raise ValueError("Unsupported memory worker status.")
        async with self._transaction():
            if await self._visible_project(project_id) is None:
                return None
            stamp = _now()
            await self._execute(
                """INSERT INTO axiom_memory_state(
                    project_id,cursor_seq,publication_seq,last_extracted_epoch,
                    last_status,last_error,updated_at
                ) VALUES (?,0,0,0,?,?,?)
                ON CONFLICT(project_id) DO UPDATE SET
                    last_status=excluded.last_status,
                    last_error=excluded.last_error,
                    updated_at=excluded.updated_at""",
                (project_id, status, error, stamp),
            )
            return await self._project_memory_state(project_id)

    async def project_history_since(
        self, project_id: str, after_seq: int, *, limit: int = 64
    ) -> tuple[list[dict], int, int]:
        async with self._lock:
            self._check_open()
            if await self._visible_project(project_id) is None:
                return [], 0, after_seq
            epoch = await self._project_epoch(project_id)
            where = self._project_history_where()
            rows = await self._all(
                f"""SELECT h.* FROM axiom_history h
                    WHERE {where} AND h.seq>?
                    ORDER BY h.seq ASC LIMIT ?""",
                (project_id, after_seq, limit),
            )
            latest_row = await self._one(
                f"SELECT MAX(h.seq) AS latest FROM axiom_history h WHERE {where}",
                (project_id,),
            )
            latest = int(latest_row["latest"]) if latest_row and latest_row["latest"] is not None else after_seq
            return [dict(row) for row in rows], epoch, latest

    async def project_latest_run_selection(self, project_id: str) -> dict | None:
        async with self._lock:
            self._check_open()
            row = await self._one(
                """SELECT selection_json FROM axiom_runs
                    WHERE project_id=? AND status='completed'
                    AND chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions)
                    ORDER BY created_at DESC, source_order DESC LIMIT 1""",
                (project_id,),
            )
            return json.loads(row["selection_json"]) if row is not None else None

    async def project_history_by_ids(
        self, project_id: str, source_ids: Iterable[str]
    ) -> dict[str, dict]:
        ids = list(dict.fromkeys(sid for sid in source_ids if isinstance(sid, str) and sid))
        if not ids:
            return {}
        async with self._lock:
            self._check_open()
            if await self._visible_project(project_id) is None:
                return {}
            placeholders = ",".join("?" for _ in ids)
            where = self._project_history_where()
            rows = await self._all(
                f"""SELECT h.* FROM axiom_history h
                    WHERE {where} AND h.source_id IN ({placeholders})""",
                (project_id, *ids),
            )
            return {row["source_id"]: dict(row) for row in rows}

    async def memory_projects_needing_work(self) -> list[str]:
        async with self._lock:
            self._check_open()
            rows = await self._all(
                """SELECT p.id FROM axiom_projects p
                    LEFT JOIN axiom_memory_state s ON s.project_id=p.id
                    LEFT JOIN axiom_history_epochs e ON e.kind='project' AND e.scope_id=p.id
                    WHERE p.id NOT IN (SELECT project_id FROM axiom_project_deletions)
                    AND (
                        EXISTS (
                            SELECT 1 FROM axiom_memory_batches b
                            WHERE b.project_id=p.id AND b.status='prepared'
                        )
                        OR COALESCE((
                            SELECT MAX(h.seq) FROM axiom_history h
                            WHERE h.project_id=p.id AND (
                                h.chat_id NOT IN (SELECT chat_id FROM axiom_chat_deletions)
                                OR (h.kind='effect' AND h.status IN ('written','verified','bound','unknown'))
                            )
                        ), 0) > COALESCE(s.cursor_seq, 0)
                        OR (
                            COALESCE(e.epoch, 0) > COALESCE(s.last_extracted_epoch, 0)
                            AND EXISTS (
                                SELECT 1 FROM axiom_memory_index idx WHERE idx.project_id=p.id
                            )
                        )
                    )
                    ORDER BY p.created_at, p.id"""
            )
            return [row["id"] for row in rows]

    async def pending_memory_batches(self, project_id: str | None = None) -> list[MemoryBatch]:
        async with self._lock:
            self._check_open()
            if project_id is None:
                rows = await self._all(
                    """SELECT * FROM axiom_memory_batches
                        WHERE status='prepared'
                        AND project_id NOT IN (SELECT project_id FROM axiom_project_deletions)
                        ORDER BY created_at ASC, id ASC"""
                )
            else:
                rows = await self._all(
                    """SELECT * FROM axiom_memory_batches
                        WHERE project_id=? AND status='prepared'
                        AND project_id NOT IN (SELECT project_id FROM axiom_project_deletions)
                        ORDER BY created_at ASC, id ASC""",
                    (project_id,),
                )
            return [self._memory_batch(row) for row in rows]

    async def get_memory_batch(self, batch_id: str) -> MemoryBatch | None:
        async with self._lock:
            self._check_open()
            row = await self._one(
                "SELECT * FROM axiom_memory_batches WHERE id=?", (batch_id,)
            )
            return self._memory_batch(row) if row is not None else None

    async def save_prepared_memory_batch(self, batch: MemoryBatch) -> MemoryBatch:
        """Persist the exact validated candidate batch BEFORE the first AsyncSqliteStore write."""
        model_json = _json(batch.model_selection)
        candidates_json = _json(list(batch.candidates))
        async with self._transaction():
            if await self._visible_project(batch.project_id) is None:
                raise StaleHistoryError("Project is no longer visible for memory publication.")
            existing = await self._one(
                "SELECT * FROM axiom_memory_batches WHERE id=?", (batch.id,)
            )
            if existing is not None:
                if (
                    existing["project_id"] == batch.project_id
                    and existing["candidates_json"] == candidates_json
                    and existing["history_epoch"] == batch.history_epoch
                    and existing["baseline_pub_seq"] == batch.baseline_pub_seq
                ):
                    return self._memory_batch(existing)
                raise ConflictError("Memory batch identity was reused for different candidates.")
            current_epoch = await self._project_epoch(batch.project_id)
            state = await self._project_memory_state(batch.project_id)
            if current_epoch != batch.history_epoch or state.publication_seq != batch.baseline_pub_seq:
                raise StaleHistoryError("Project memory state changed before preparing this batch.")
            stamp = batch.created_at or _now()
            await self._execute(
                """INSERT INTO axiom_memory_batches(
                    id,project_id,from_seq,to_seq,history_epoch,baseline_pub_seq,
                    schema_version,model_selection_json,candidates_json,status,
                    publication_seq,error,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,'prepared',NULL,NULL,?,?)""",
                (
                    batch.id,
                    batch.project_id,
                    batch.from_seq,
                    batch.to_seq,
                    batch.history_epoch,
                    batch.baseline_pub_seq,
                    batch.schema_version,
                    model_json,
                    candidates_json,
                    stamp,
                    stamp,
                ),
            )
            saved = await self._one("SELECT * FROM axiom_memory_batches WHERE id=?", (batch.id,))
            assert saved is not None
            return self._memory_batch(saved)

    async def publish_memory_batch(self, batch_id: str) -> tuple[MemoryBatch, bool]:
        """Atomically verify fences, allocate publication sequence, update index and advance cursor."""
        stale_reason: str | None = None
        async with self._transaction():
            row = await self._one(
                "SELECT * FROM axiom_memory_batches WHERE id=?", (batch_id,)
            )
            if row is None:
                raise StorageError("Memory batch not found.")
            batch = self._memory_batch(row)
            if batch.status == "published":
                return batch, False
            if batch.status != "prepared":
                raise ConflictError(f"Memory batch {batch.id} cannot publish from status {batch.status}.")
            stamp = _now()
            if await self._visible_project(batch.project_id) is None:
                stale_reason = "Project was deleted before memory publication."
            else:
                current_epoch = await self._project_epoch(batch.project_id)
                state = await self._project_memory_state(batch.project_id)
                if (
                    current_epoch != batch.history_epoch
                    or state.publication_seq != batch.baseline_pub_seq
                ):
                    stale_reason = "Project history epoch or publication baseline changed before commit."
                else:
                    # Verify every non-delete candidate's cited source revisions are still current.
                    needed_ids = {
                        sid
                        for item in batch.candidates
                        if item.get("op") != "delete"
                        for sid in item.get("source_revisions", {})
                    }
                    if needed_ids:
                        placeholders = ",".join("?" for _ in needed_ids)
                        where = self._project_history_where()
                        found_rows = await self._all(
                            f"""SELECT h.source_id,h.revision,h.superseded_by FROM axiom_history h
                                WHERE {where} AND h.source_id IN ({placeholders})""",
                            (batch.project_id, *needed_ids),
                        )
                        by_id = {r["source_id"]: r for r in found_rows}
                        for item in batch.candidates:
                            if item.get("op") == "delete":
                                continue
                            for sid, expected_rev in item.get("source_revisions", {}).items():
                                current_src = by_id.get(sid)
                                if current_src is None or int(current_src["revision"]) != int(expected_rev):
                                    stale_reason = f"Cited source {sid} changed or was deleted."
                                    break
                                if (
                                    item.get("status") == "accepted"
                                    and current_src["superseded_by"] is not None
                                ):
                                    stale_reason = f"Cited source {sid} was superseded."
                                    break
                            if stale_reason:
                                break
            if stale_reason is not None:
                await self._execute(
                    "UPDATE axiom_memory_batches SET status='invalidated',error=?,updated_at=? WHERE id=?",
                    (stale_reason, stamp, batch.id),
                )
            else:
                new_pub_seq = state.publication_seq + 1 if batch.candidates else state.publication_seq
                for item in batch.candidates:
                    logical_id = item["id"]
                    store_key = f"{logical_id}:{batch.id}"
                    tombstone = 1 if item.get("op") == "delete" else 0
                    source_refs = _json(item.get("source_revisions", {}))
                    await self._execute(
                        """INSERT INTO axiom_memory_index(
                            project_id,logical_id,batch_id,store_key,
                            publication_seq,tombstone,source_refs_json
                        ) VALUES (?,?,?,?,?,?,?)
                        ON CONFLICT(project_id,logical_id) DO UPDATE SET
                            batch_id=excluded.batch_id,
                            store_key=excluded.store_key,
                            publication_seq=excluded.publication_seq,
                            tombstone=excluded.tombstone,
                            source_refs_json=excluded.source_refs_json""",
                        (
                            batch.project_id,
                            logical_id,
                            batch.id,
                            store_key,
                            new_pub_seq,
                            tombstone,
                            source_refs,
                        ),
                    )
                await self._execute(
                    """UPDATE axiom_memory_batches
                        SET status='published',publication_seq=?,error=NULL,updated_at=?
                        WHERE id=?""",
                    (new_pub_seq, stamp, batch.id),
                )
                await self._execute(
                    """INSERT INTO axiom_memory_state(
                        project_id,cursor_seq,publication_seq,last_extracted_epoch,
                        last_status,last_error,updated_at
                    ) VALUES (?,?,?,?,'idle',NULL,?)
                    ON CONFLICT(project_id) DO UPDATE SET
                        cursor_seq=MAX(axiom_memory_state.cursor_seq, excluded.cursor_seq),
                        publication_seq=excluded.publication_seq,
                        last_extracted_epoch=MAX(
                            axiom_memory_state.last_extracted_epoch, excluded.last_extracted_epoch
                        ),
                        last_status='idle',
                        last_error=NULL,
                        updated_at=excluded.updated_at""",
                    (batch.project_id, batch.to_seq, new_pub_seq, batch.history_epoch, stamp),
                )
                updated = await self._one(
                    "SELECT * FROM axiom_memory_batches WHERE id=?", (batch.id,)
                )
                assert updated is not None
                return self._memory_batch(updated), True
        raise StaleHistoryError(stale_reason)

    async def invalidate_memory_batch(self, batch_id: str, reason: str) -> None:
        async with self._transaction():
            await self._execute(
                """UPDATE axiom_memory_batches
                    SET status='invalidated',error=?,updated_at=?
                    WHERE id=? AND status='prepared'""",
                (reason, _now(), batch_id),
            )

    async def list_memory_index(
        self, project_id: str, *, include_tombstones: bool = False
    ) -> list[dict]:
        async with self._lock:
            self._check_open()
            if await self._visible_project(project_id) is None:
                return []
            extra = "" if include_tombstones else " AND tombstone=0"
            rows = await self._all(
                f"""SELECT * FROM axiom_memory_index
                    WHERE project_id=?{extra}
                    ORDER BY publication_seq DESC, logical_id ASC""",
                (project_id,),
            )
            return [
                {
                    "project_id": row["project_id"],
                    "logical_id": row["logical_id"],
                    "batch_id": row["batch_id"],
                    "store_key": row["store_key"],
                    "publication_seq": int(row["publication_seq"]),
                    "tombstone": bool(row["tombstone"]),
                    "source_refs": json.loads(row["source_refs_json"]),
                }
                for row in rows
            ]

    @staticmethod
    def _candidate(row: aiosqlite.Row) -> CandidateWorkspace:
        return CandidateWorkspace(
            id=row["id"],
            project_id=row["project_id"],
            chat_id=row["chat_id"],
            thread_id=row["thread_id"],
            workspace_revision=int(row["workspace_revision"]),
            root_identity=json.loads(row["root_identity_json"]),
            base_manifest=json.loads(row["base_manifest_json"]),
            candidate_digest=row["candidate_digest"],
            container_id=row["container_id"],
            status=row["status"],
            apply_progress=json.loads(row["apply_progress_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _candidate_check(row: aiosqlite.Row) -> CandidateCheck:
        return CandidateCheck(
            id=row["id"],
            candidate_id=row["candidate_id"],
            run_id=row["run_id"],
            candidate_digest=row["candidate_digest"],
            settled_digest=row["settled_digest"],
            layer=row["layer"],
            command=row["command"],
            network_mode=row["network_mode"],
            image=row["image"],
            exit_code=row["exit_code"],
            passed=bool(row["passed"]),
            output_excerpt=row["output_excerpt"],
            mutated_files=json.loads(row["mutated_files_json"]),
            keyframes=tuple(json.loads(row["keyframes_json"])),
            duration_ms=int(row["duration_ms"]),
            created_at=row["created_at"],
        )

    async def create_candidate(
        self,
        *,
        candidate_id: str,
        project_id: str,
        chat_id: str,
        thread_id: str,
        workspace_revision: int,
        root_identity: Any,
        base_manifest: dict[str, Any],
        candidate_digest: str,
    ) -> CandidateWorkspace:
        stamp = _now()
        async with self._transaction():
            await self._execute(
                """INSERT INTO axiom_candidates(
                    id,project_id,chat_id,thread_id,workspace_revision,
                    root_identity_json,base_manifest_json,candidate_digest,
                    container_id,status,apply_progress_json,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,?,?,NULL,'open','{}',?,?)""",
                (
                    candidate_id,
                    project_id,
                    chat_id,
                    thread_id,
                    workspace_revision,
                    _json(root_identity),
                    _json(base_manifest),
                    candidate_digest,
                    stamp,
                    stamp,
                ),
            )
            row = await self._one("SELECT * FROM axiom_candidates WHERE id=?", (candidate_id,))
            assert row is not None
            return self._candidate(row)

    async def get_candidate(self, candidate_id: str) -> CandidateWorkspace | None:
        async with self._lock:
            self._check_open()
            row = await self._one("SELECT * FROM axiom_candidates WHERE id=?", (candidate_id,))
            return self._candidate(row) if row is not None else None

    async def active_candidate(
        self, project_id: str, thread_id: str | None = None
    ) -> CandidateWorkspace | None:
        async with self._lock:
            self._check_open()
            if thread_id is not None:
                row = await self._one(
                    """SELECT * FROM axiom_candidates
                        WHERE project_id=? AND thread_id=? AND status IN ('open','applying')
                        ORDER BY created_at DESC LIMIT 1""",
                    (project_id, thread_id),
                )
            else:
                row = await self._one(
                    """SELECT * FROM axiom_candidates
                        WHERE project_id=? AND status IN ('open','applying')
                        ORDER BY created_at DESC LIMIT 1""",
                    (project_id,),
                )
            return self._candidate(row) if row is not None else None

    async def list_candidates(
        self, project_id: str, *, status: str | None = None
    ) -> list[CandidateWorkspace]:
        async with self._lock:
            self._check_open()
            if status is not None:
                rows = await self._all(
                    "SELECT * FROM axiom_candidates WHERE project_id=? AND status=? ORDER BY created_at DESC",
                    (project_id, status),
                )
            else:
                rows = await self._all(
                    "SELECT * FROM axiom_candidates WHERE project_id=? ORDER BY created_at DESC",
                    (project_id,),
                )
            return [self._candidate(row) for row in rows]

    async def update_candidate(
        self,
        candidate_id: str,
        *,
        candidate_digest: str | None = None,
        container_id: str | None | object = ...,
        status: str | None = None,
        apply_progress: dict[str, Any] | None = None,
    ) -> CandidateWorkspace:
        async with self._transaction():
            row = await self._one("SELECT * FROM axiom_candidates WHERE id=?", (candidate_id,))
            if row is None:
                raise StorageError(f"Candidate {candidate_id} not found.")
            new_digest = candidate_digest if candidate_digest is not None else row["candidate_digest"]
            new_cid = row["container_id"] if container_id is ... else container_id
            new_status = status if status is not None else row["status"]
            new_progress = (
                _json(apply_progress)
                if apply_progress is not None
                else row["apply_progress_json"]
            )
            await self._execute(
                """UPDATE axiom_candidates
                    SET candidate_digest=?,container_id=?,status=?,apply_progress_json=?,updated_at=?
                    WHERE id=?""",
                (new_digest, new_cid, new_status, new_progress, _now(), candidate_id),
            )
            updated = await self._one("SELECT * FROM axiom_candidates WHERE id=?", (candidate_id,))
            assert updated is not None
            return self._candidate(updated)

    async def record_candidate_check(
        self,
        *,
        candidate_id: str,
        run_id: str,
        candidate_digest: str,
        settled_digest: str,
        layer: str,
        command: str,
        network_mode: str,
        image: str,
        exit_code: int | None,
        passed: bool,
        output_excerpt: str,
        mutated_files: dict[str, list[str]],
        keyframes: list[dict[str, Any]],
        duration_ms: int,
    ) -> CandidateCheck:
        check_id = str(uuid4())
        stamp = _now()
        async with self._transaction():
            await self._execute(
                """INSERT INTO axiom_candidate_checks(
                    id,candidate_id,run_id,candidate_digest,settled_digest,
                    layer,command,network_mode,image,exit_code,passed,
                    output_excerpt,mutated_files_json,keyframes_json,duration_ms,created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    check_id,
                    candidate_id,
                    run_id,
                    candidate_digest,
                    settled_digest,
                    layer,
                    command,
                    network_mode,
                    image,
                    exit_code,
                    1 if passed else 0,
                    output_excerpt[:16_000],
                    _json(mutated_files),
                    _json(keyframes),
                    duration_ms,
                    stamp,
                ),
            )
            row = await self._one("SELECT * FROM axiom_candidate_checks WHERE id=?", (check_id,))
            assert row is not None
            return self._candidate_check(row)

    async def list_candidate_checks(
        self, candidate_id: str, *, settled_digest: str | None = None
    ) -> list[CandidateCheck]:
        async with self._lock:
            self._check_open()
            if settled_digest is not None:
                rows = await self._all(
                    """SELECT * FROM axiom_candidate_checks
                        WHERE candidate_id=? AND settled_digest=?
                        ORDER BY created_at DESC""",
                    (candidate_id, settled_digest),
                )
            else:
                rows = await self._all(
                    """SELECT * FROM axiom_candidate_checks
                        WHERE candidate_id=? ORDER BY created_at DESC""",
                    (candidate_id,),
                )
            return [self._candidate_check(row) for row in rows]
