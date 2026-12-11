"""Per-project coalescing background worker and restart catch-up for derived memory."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from langchain_core.language_models import BaseChatModel

from axiom.config import ModelConfig, Settings
from axiom.memory import MEMORY_SCHEMA_VERSION, DerivedMemory, extract_candidates
from axiom.models import build_model
from axiom.records import KnowledgeRecord, MemoryBatch
from axiom.storage import StaleHistoryError, Store

ExtractorFn = Callable[
    [BaseChatModel, list[dict[str, Any]], list[KnowledgeRecord]],
    Awaitable[list[dict[str, Any]]],
]
ModelFactory = Callable[[dict[str, Any]], BaseChatModel]

_MAX_STALE_RETRIES = 4
_BATCH_SOURCE_LIMIT = 64


class MemoryWorker:
    """Coalesce per-project derived-memory extraction without blocking chat delivery."""

    def __init__(
        self,
        settings: Settings,
        store: Store,
        derived: DerivedMemory,
        *,
        project_lock: Callable[[str | None], asyncio.Lock],
        model_factory: ModelFactory | None = None,
        extractor: ExtractorFn | None = None,
        on_change: Callable[[str], None] | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.derived = derived
        self._project_lock = project_lock
        self._model_factory = model_factory
        self._extractor: ExtractorFn = extractor or extract_candidates
        self._on_change = on_change
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._dirty: set[str] = set()
        self._closing = False

    def _emit_change(self, project_id: str) -> None:
        if self._on_change is not None:
            self._on_change(project_id)

    async def _capture_model_selection(self, project_id: str) -> dict[str, Any]:
        configured = self.settings.memory.extraction_model
        if configured == "run_default":
            latest = await self.store.project_latest_run_selection(project_id)
            if latest and isinstance(latest.get("model"), dict) and latest.get("model_key"):
                model_cfg = {**latest["model"], "thinking": "disabled"}
                return {
                    "model_key": latest["model_key"],
                    "model": model_cfg,
                    "api_base": latest.get("api_base", self.settings.api_base),
                    "api_key_env": latest.get("api_key_env", self.settings.api_key_env),
                }
            key = self.settings.default_model
        else:
            key = configured
        selected = self.settings.models[key]
        return {
            "model_key": key,
            "model": {**asdict(selected), "thinking": "disabled"},
            "api_base": self.settings.api_base,
            "api_key_env": self.settings.api_key_env,
        }

    def _build_model(self, selection: dict[str, Any]) -> BaseChatModel:
        if self._model_factory is not None:
            return self._model_factory(selection)
        captured = ModelConfig(**selection["model"])
        scoped = replace(
            self.settings,
            models={captured.key: captured},
            default_model=captured.key,
            api_base=selection["api_base"],
            api_key_env=selection["api_key_env"],
        )
        return build_model(scoped)

    async def _replay_prepared(self, project_id: str) -> None:
        for batch in await self.store.pending_memory_batches(project_id):
            try:
                await self.derived.publish_prepared_batch(batch.id)
            except StaleHistoryError:
                continue

    async def recover(self) -> None:
        """Replay any saved prepared batches on startup and schedule pending projects."""
        prepared = await self.store.pending_memory_batches()
        for project_id in dict.fromkeys(batch.project_id for batch in prepared):
            async with self._project_lock(project_id):
                await self._replay_prepared(project_id)
        if not self.settings.memory.enabled:
            return
        for project_id in await self.store.memory_projects_needing_work():
            self.notify(project_id)

    def notify(self, project_id: str | None) -> None:
        """Mark a project pending extraction; at most one worker runs per project."""
        if project_id is None or self._closing or not self.settings.memory.enabled:
            return
        self._dirty.add(project_id)
        current = self._tasks.get(project_id)
        if current is None or current.done():
            task = asyncio.create_task(self._run_project(project_id), name=f"memory:{project_id}")
            self._tasks[project_id] = task

    async def wait_idle(self, project_id: str | None = None, *, timeout: float = 15.0) -> None:
        """Await active background extraction tasks (for tests and graceful observation)."""
        async with asyncio.timeout(timeout):
            while True:
                if project_id is not None:
                    task = self._tasks.get(project_id)
                    active = [task] if task is not None and not task.done() else []
                else:
                    active = [task for task in self._tasks.values() if not task.done()]
                if not active:
                    return
                await asyncio.gather(*active, return_exceptions=True)

    async def close(self) -> None:
        self._closing = True
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            if not task.cancelling():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_project(self, project_id: str) -> None:
        stale_retries = 0
        try:
            while not self._closing:
                self._dirty.discard(project_id)
                async with self._project_lock(project_id):
                    if await self.store.get_project(project_id) is None:
                        return
                    await self._replay_prepared(project_id)
                    state = await self.store.project_memory_state(project_id)
                    epoch = await self.store.project_history_epoch(project_id)
                    if epoch > state.last_extracted_epoch:
                        await self.derived.reconcile_invalidated(project_id)
                        state = await self.store.project_memory_state(project_id)
                    rows, epoch, latest_seq = await self.store.project_history_since(
                        project_id, state.cursor_seq, limit=_BATCH_SOURCE_LIMIT
                    )
                    if not rows:
                        if epoch > state.last_extracted_epoch:
                            stamp = datetime.now(UTC).isoformat()
                            sync_batch = MemoryBatch(
                                id=str(uuid4()),
                                project_id=project_id,
                                from_seq=state.cursor_seq,
                                to_seq=state.cursor_seq,
                                history_epoch=epoch,
                                baseline_pub_seq=state.publication_seq,
                                schema_version=MEMORY_SCHEMA_VERSION,
                                model_selection={"mode": "epoch_sync"},
                                candidates=(),
                                status="prepared",
                                publication_seq=None,
                                error=None,
                                created_at=stamp,
                                updated_at=stamp,
                            )
                            await self.store.save_prepared_memory_batch(sync_batch)
                            await self.derived.publish_prepared_batch(sync_batch.id)
                            self._emit_change(project_id)
                        if project_id not in self._dirty:
                            return
                        continue
                    from_seq = state.cursor_seq
                    to_seq = int(rows[-1]["seq"])
                    baseline_pub_seq = state.publication_seq
                    existing_records = await self.derived.current_records(project_id)
                    model_selection = await self._capture_model_selection(project_id)
                    await self.store.set_memory_status(project_id, "running")
                self._emit_change(project_id)

                # Run the model extractor outside per-project commit locks and SQLite transactions.
                model = self._build_model(model_selection)
                raw_candidates = await self._extractor(model, rows, existing_records)

                if self._closing:
                    return

                async with self._project_lock(project_id):
                    if await self.store.get_project(project_id) is None:
                        return
                    current_epoch = await self.store.project_history_epoch(project_id)
                    current_state = await self.store.project_memory_state(project_id)
                    if (
                        current_epoch != epoch
                        or current_state.publication_seq != baseline_pub_seq
                    ):
                        stale_retries += 1
                        if stale_retries > _MAX_STALE_RETRIES:
                            await self.store.set_memory_status(project_id, "pending")
                            return
                        self._dirty.add(project_id)
                        continue
                    validated = await self.derived.validate_candidates(
                        project_id, raw_candidates, existing_records
                    )
                    stamp = datetime.now(UTC).isoformat()
                    batch = MemoryBatch(
                        id=str(uuid4()),
                        project_id=project_id,
                        from_seq=from_seq,
                        to_seq=to_seq,
                        history_epoch=epoch,
                        baseline_pub_seq=baseline_pub_seq,
                        schema_version=MEMORY_SCHEMA_VERSION,
                        model_selection=model_selection,
                        candidates=tuple(validated),
                        status="prepared",
                        publication_seq=None,
                        error=None,
                        created_at=stamp,
                        updated_at=stamp,
                    )
                    await self.store.save_prepared_memory_batch(batch)
                    try:
                        await self.derived.publish_prepared_batch(batch.id)
                    except StaleHistoryError:
                        stale_retries += 1
                        if stale_retries > _MAX_STALE_RETRIES:
                            await self.store.set_memory_status(project_id, "pending")
                            return
                        self._dirty.add(project_id)
                        continue
                    stale_retries = 0
                self._emit_change(project_id)

                if latest_seq > to_seq:
                    self._dirty.add(project_id)
                if project_id not in self._dirty:
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Derived memory extraction failed for project %s: %s",
                project_id,
                type(exc).__name__,
            )
            try:
                await self.store.set_memory_status(
                    project_id, "error", error=type(exc).__name__
                )
                self._emit_change(project_id)
            except Exception:
                pass
        finally:
            if self._tasks.get(project_id) is asyncio.current_task():
                self._tasks.pop(project_id, None)
