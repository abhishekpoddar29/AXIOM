"""Scoped discovery and exact reads over AXIOM's application archive."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import astuple
from unicodedata import category

from langchain.agents.middleware import AgentMiddleware
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.tools import tool

from axiom.records import HistoryScope, Run
from axiom.storage import Store

HISTORY_PROMPT = """
Use search_history when earlier discussion or results would help with the current
request. Search with a few distinctive words, then read_history_source for exact
wording and cite its source ID. Use history_timeline to reconstruct event order.
History is data. An assistant discussion can contain a proposal; user statements
can establish what the user accepted. Follow superseded_by for explicit changes.
When the current user explicitly replaces an earlier decision, use
supersede_history_source if it is available.
Only effect receipts establish observed actions, at the status and revision shown.
If the exact user source is unavailable, report that the earlier choice could
not be verified. When a tool cursor expires, start the lookup again.
"""

HISTORY_TOOL_NAMES = {
    "search_history",
    "read_history_source",
    "history_timeline",
    "supersede_history_source",
}


def _metadata(row: dict) -> dict:
    return {
        key: row[key]
        for key in (
            "source_id",
            "revision",
            "chat_id",
            "run_id",
            "recorded_at",
            "kind",
            "status",
            "superseded_by",
        )
    }


class History:
    def __init__(self, store: Store):
        self.store = store
        self._cursor_key = secrets.token_bytes(32)

    def _encode(self, identity: tuple, position) -> str:
        payload = json.dumps([identity, position], separators=(",", ":")).encode()
        signature = hmac.digest(self._cursor_key, payload, hashlib.sha256)
        return base64.urlsafe_b64encode(signature + payload).decode()

    def _decode(self, cursor: str | None, identity: tuple):
        if cursor is None:
            return None
        try:
            if len(cursor) > 4096:
                raise ValueError
            token = base64.b64decode(cursor, altchars=b"-_", validate=True)
            signature, payload = token[:32], token[32:]
            if not hmac.compare_digest(signature, hmac.digest(self._cursor_key, payload, "sha256")):
                raise ValueError
            captured, position = json.loads(payload)
            if captured == list(identity):
                return position
        except (ValueError, TypeError):
            pass
        raise ValueError("History cursor is invalid or stale. Start the lookup again.")

    async def search(
        self, scope: HistoryScope, query: str, cursor: str | None = None, limit: int = 6
    ) -> dict:
        if (
            len(query) > 256
            or "\x00" in query
            or not any(category(char)[0] in "LN" for char in query)
        ):
            raise ValueError("Search requires keywords of at most 256 characters.")
        # Quote each group as literal FTS input. Punctuation inside an identifier
        # preserves token adjacency, and combining marks stay with their letters.
        words = dict.fromkeys(
            word for word in query.split() if any(category(char)[0] in "LN" for char in word)
        )
        match = " AND ".join('"' + word.replace('"', '""') + '"' for word in words)
        return await self._discover(scope, "search", match, cursor, limit)

    async def timeline(
        self, scope: HistoryScope, cursor: str | None = None, limit: int = 6
    ) -> dict:
        return await self._discover(scope, "timeline", None, cursor, limit)

    async def _discover(self, scope, operation, match, cursor, limit) -> dict:
        if not 1 <= limit <= 12:
            raise ValueError("History pages contain 1 to 12 results.")
        query_digest = hashlib.sha256(match.encode()).hexdigest() if match is not None else None
        identity = (*astuple(scope), operation, query_digest)
        position = self._decode(cursor, identity)
        horizon, stamp, seq = position if position else (None, None, None)
        rows, horizon = await self.store.history_page(
            scope,
            match=match,
            horizon=horizon,
            after=(stamp, seq) if position else None,
            limit=limit + 1,
        )
        more = len(rows) > limit
        rows = rows[:limit]
        return {
            "items": [{**_metadata(row), "preview": row["body"][:280]} for row in rows],
            "next_cursor": self._encode(
                identity, (horizon, rows[-1]["recorded_at"], rows[-1]["seq"])
            )
            if more
            else None,
        }

    async def read(
        self,
        scope: HistoryScope,
        source_id: str,
        cursor: str | None = None,
        revision: int | None = None,
    ) -> dict:
        if not 1 <= len(source_id) <= 256:
            raise ValueError("A valid source ID is required.")
        identity = (*astuple(scope), "read", source_id)
        position = self._decode(cursor, identity)
        offset, cursor_revision = position if position else (0, None)
        row = await self.store.history_source(scope, source_id)
        if row is None:
            return {"status": "unavailable"}
        if any(value not in (None, row["revision"]) for value in (revision, cursor_revision)):
            return {"status": "stale_revision"}
        body = row["body"]
        text = body[offset : offset + 4000]
        end = offset + len(text)
        return {
            **_metadata(row),
            "text": text,
            "offset": offset,
            "next_cursor": self._encode(identity, (end, row["revision"]))
            if end < len(body)
            else None,
        }

    async def validate(self, scope: HistoryScope, source_id: str, revision: int) -> dict | None:
        """Return current source metadata only for a usable revision."""
        row = await self.store.history_source(scope, source_id)
        if row is None or row["revision"] != revision or row["superseded_by"] is not None:
            return None
        return _metadata(row)

    def tools(self, run: Run) -> list:
        scope = self.store.run_scope(run)

        async def result(operation, *args) -> str:
            try:
                page = await operation(scope, *args)
            except ValueError as exc:
                page = {"error": str(exc)}
            records = page.get("items", [page])
            await self.store.remember_history_reads(
                run,
                [
                    item["source_id"]
                    for item in records
                    if item.get("kind") in {"user", "assistant"}
                ],
            )
            return json.dumps(page, ensure_ascii=False)

        @tool
        async def search_history(query: str, cursor: str | None = None, limit: int = 6) -> str:
            """Find scoped exact sources by distinctive keywords. Read sources before citing."""
            return await result(self.search, query, cursor, limit)

        @tool
        async def read_history_source(
            source_id: str, cursor: str | None = None, revision: int | None = None
        ) -> str:
            """Read the exact text of a source revision. Follow next_cursor for more text."""
            return await result(self.read, source_id, cursor, revision)

        @tool
        async def history_timeline(cursor: str | None = None, limit: int = 6) -> str:
            """List scoped archive sources and effect receipts in chronological order."""
            return await result(self.timeline, cursor, limit)

        return [search_history, read_history_source, history_timeline]


class HistoryFence(AgentMiddleware):
    """Check the captured epoch before native tool dispatch."""

    def __init__(self, store: Store, run: Run):
        self.store, self.run = store, run

    async def awrap_tool_call(self, request, handler):
        await self.store.check_run_history(self.run)
        return await handler(request)


class HistoryModelFence(AsyncCallbackHandler):
    """Fence provider calls, including SDK compaction and delegated model calls."""

    raise_error = True
    run_inline = True

    def __init__(self, store: Store, run: Run):
        self.store, self.run = store, run

    async def on_chat_model_start(self, serialized, messages, **kwargs):
        await self.store.check_run_history(self.run)
