# Phase 5: Source-Backed Derived Memory

Implemented 6 December 2026 against Section 11 of [AXIOM_Phase.md](../AXIOM_Phase.md) and Section 9 of [AXIOM_research.md](../AXIOM_research.md).

## Overview

Phase 5 adds asynchronous, source-backed **derived project knowledge** on top of Phase 3's exact archive (`axiom_history` + FTS5) using:

- **LangMem (`langmem==0.0.30`)** functional `create_memory_manager` as a pure candidate proposer.
- **Official `AsyncSqliteStore`** (`langgraph-checkpoint-sqlite==3.1.3`) under `("axiom", "projects", project_uuid, "knowledge")` in `axiom.sqlite3` (with `PRAGMA busy_timeout=5000`).
- **AXIOM's source-aware commit boundary** (`DerivedMemory`) and **per-project coalescing background worker** (`MemoryWorker`) so chat replies are never delayed and ungrounded/stale candidates cannot overwrite newer decisions.

## Architecture & Module Ownership

| File | Responsibility |
| --- | --- |
| [`src/axiom/config.py`](../src/axiom/config.py) | `MemoryConfig` (`enabled`, `extraction_model`, `semantic_index`, `briefing_limit`) with `AXIOM_MEMORY_ENABLED` and `AXIOM_MEMORY_MODEL` overrides. |
| [`src/axiom/records.py`](../src/axiom/records.py) | `KnowledgeRecord`, `MemoryState`, and `MemoryBatch` dataclasses. |
| [`src/axiom/storage.py`](../src/axiom/storage.py) | Migrates `axiom.sqlite3` to `SCHEMA_VERSION = 8`; adds `axiom_memory_state`, `axiom_memory_batches`, and `axiom_memory_index`; short atomic transactions for saving prepared batches, publishing monotonic sequences, advancing cursors, rewinding on in-place edits, and cleanup on project deletion. |
| [`src/axiom/memory.py`](../src/axiom/memory.py) | `ProjectKnowledgeCandidate` schema, pure `extract_candidates` wrapper around `create_memory_manager`, `DerivedMemory` validation/publication/reconciliation/retrieval, `search_project_knowledge` tool, and optional lazy `fastembed` index helper. |
| [`src/axiom/memory_worker.py`](../src/axiom/memory_worker.py) | Per-project coalescing worker (`MemoryWorker`), startup recovery/replay of prepared batches, immutable model-selection capture, and graceful shutdown. |
| [`src/axiom/runtime.py`](../src/axiom/runtime.py) | Opens `AsyncSqliteStore`, passes `store=` to `create_deep_agent`, wires `DerivedMemory` + `MemoryWorker`, injects compact project knowledge briefings across chats in the same project, exposes `search_project_knowledge` to the main agent and `general-purpose` subagent, purges project namespaces on deletion, and preserves backward compatibility with Phases 2–4 paused checkpoints. |
| [`src/axiom/api.py`](../src/axiom/api.py) | Surfaces `memory_status` in chat snapshots, `memory_enabled` in `/api/v1/workspace`, and `GET /api/v1/projects/{project_id}/memory`. |
| [`src/axiom/diagnostics.py`](../src/axiom/diagnostics.py) | Reports `derived_memory` availability (`enabled`, `available_disabled`, or `extra_not_installed`) without making `/healthz` fail when the optional extra is absent. |
| [`skills/project-work/SKILL.md`](../skills/project-work/SKILL.md) | Instructs the agent how to interpret derived knowledge statuses and verify verbatim wording via `read_history_source`. |
| [`Dockerfile`](../Dockerfile), [`compose.yaml`](../compose.yaml), [`config.toml`](../config.toml), [`.env.example`](../.env.example) | Installs `--extra memory` in container builds, enables `AXIOM_MEMORY_ENABLED` by default in the Compose `axiom` service while keeping tests opt-in/isolated. |

## Knowledge Schema & Epistemic Validation Rules

Each extracted record uses `ProjectKnowledgeCandidate`:

- `id`: stable logical record ID (allocated or updated across batches)
- `kind`: `decision | preference | fact | outcome | constraint`
- `content`: concise factual summary (1–600 chars)
- `status`: `proposed | accepted | rejected | superseded | implemented | verified | failed | unknown`
- `source_ids` + `source_revisions`: exact active `axiom_history` source IDs and database revisions captured at commit time
- `supersedes_id`: optional logical ID of an earlier project record replaced by this record

**Source-aware commit boundary (`DerivedMemory.validate_candidates`)**:

1. **Scope & existence**: Every `source_id` must resolve to an active row inside the target project's `axiom_history`. Foreign or missing sources are rejected.
2. **Proposals vs. user acceptance**:
   - `accepted` requires at least one active, non-superseded `kind="user"` source.
   - If the model proposes a direction (`kind="assistant"`) and the user has not explicitly confirmed or redirected it, an `accepted` candidate backed only by assistant evidence is **downgraded to `proposed`** (and `proposed` candidates are kept) so model-provided direction is preserved without falsely marking it user-accepted.
   - `rejected` requires an active `kind="user"` source.
3. **Observed effect evidence**:
   - `verified` requires an `effect` receipt with status `verified` or `bound`.
   - `implemented` requires an `effect` receipt with status `written`, `verified`, or `bound`.
   - `failed` / `unknown` against an `effect` receipt must match the actual effect status; assistant prose alone cannot mark a failed build as verified or implemented.
4. **Supersession propagation**: When a validated candidate specifies `supersedes_id` pointing to an existing active record, that older record is automatically transitioned to `superseded` (or tombstoned if its source was removed) in the same batch.
5. **No-op filtering**: Because `langmem.create_memory_manager` echoes unchanged existing memories in its output, AXIOM diffs against current published records and skips unchanged entries.

## Crash-Safe Publication & Invalidation Invariants

Because AXIOM's `Store`, `AsyncSqliteSaver`, and `AsyncSqliteStore` use separate SQLite connections, Phase 5 uses a versioned prepare-write-publish protocol:

1. **Separated append cursor vs. invalidation fence**:
   - Normal new turns advance `axiom_history.seq` without bumping `axiom_history_epochs`, so continuous chatting does not starve an in-flight batch.
   - Source edits, deletions, supersessions, and chat deletions bump `axiom_history_epochs` (`kind='project'`).
2. **Model execution outside locks & SQLite transactions**:
   - `MemoryWorker` snapshots `from_seq`, `to_seq`, `history_epoch`, `baseline_pub_seq`, existing records, and the captured extraction model (latest completed project run by default, or `memory.extraction_model` if pinned) before invoking LangMem outside any lock or DB transaction.
3. **Persist before first store mutation**:
   - Under the per-project commit lock (`workspace.effect_lock(project_id)`), AXIOM rechecks the epoch and publication baseline, validates candidates, and saves the exact candidate batch in `axiom_memory_batches(status='prepared')` before writing to `AsyncSqliteStore`.
4. **Versioned store keys & atomic publication**:
   - Each record is written to `AsyncSqliteStore` under key `f"{logical_id}:{batch_id}"`. Partial writes from a crash never overwrite prior published versions and remain invisible to readers.
   - A single short SQLite transaction (`Store.publish_memory_batch`) rechecks epoch, baseline, and every cited source revision, allocates a monotonic `publication_seq`, updates `axiom_memory_index`, marks the batch `'published'`, and advances `cursor_seq`.
   - Replaying an already-published batch is a no-op; tombstones (`tombstone=1`) suppress a logical ID permanently without falling back to older versions.
5. **Immediate read-time validation & copy tracking**:
   - `DerivedMemory.current_records` / `search` / `briefing` verify cited `source_refs` against current `axiom_history` on read and page past invalidated entries before background cleanup completes.
   - Sources surfaced via briefings or `search_project_knowledge` are recorded in `axiom_history_reads` so subsequent deletion also withdraws downstream copies.

## Configuration

In [`config.toml`](../config.toml):

```toml
[memory]
enabled = false
extraction_model = "run_default"
semantic_index = false
briefing_limit = 8
```

- `compose.yaml` sets `AXIOM_MEMORY_ENABLED=${AXIOM_MEMORY_ENABLED:-true}` for the `axiom` service.
- `semantic_index` remains `false` by default (Step 5.10): `fastembed` is lazily imported only if explicitly enabled, and any initialization/query failure falls back cleanly to lexical/structured retrieval.

## Verification & Benchmark Evidence

- **Fixture & recovery suite** ([`tests/test_memory_recovery.py`](../tests/test_memory_recovery.py), [`tests/fixtures/memory_candidates.json`](../tests/fixtures/memory_candidates.json)):
  - Proposal vs. acceptance vs. unconfirmed model direction vs. failed build receipt validation (`0%` false acceptance, `0%` false verified claims).
  - Real `langmem.create_memory_manager` (`0.0.30`) round trip for insert, unchanged-skip, and `RemoveDoc` tombstone deletion.
  - Crash recovery after partial `AsyncSqliteStore` write (replays exact saved batch on restart without re-invoking the model) and idempotent duplicate replay.
  - Mid-extraction edit/deletion race and stale prepared batch invalidation (`StaleHistoryError`).
  - Continuous chat coalescing without starvation and immutable per-batch model capture (`pro` vs `flash`).
  - Cross-chat project briefing injection, `search_project_knowledge` tool retrieval, cross-project/projectless isolation, `/api/v1/projects/{project_id}/memory`, and project deletion namespace purge.
  - Extraction failure resilience (chat replies and Phase 3 exact FTS5 search stay unaffected; `memory_status` reports `error` and `pending=True`).
  - Validated search benchmark (15 records with 5 top hits invalidated): ~42 ms across 3 paged reads; lexical/structured lookup + briefing covers exact project recall cleanly without requiring `fastembed` model downloads by default.
  - Phase 4 `phase4-windows-task-v1` (schema 7) paused review resumes cleanly after upgrading to Phase 5 (`SCHEMA_VERSION = 8`), alongside Phase 2, 3, 4A.1, and 4A.2 upgrade regressions.

## Post-Live-Test Hardening (11 December 2026)

Live multi-chat testing (`Phase-5-test`: confirming D-1..D-4 in `2nd_chat` and returning to `1st_chat`) surfaced five real-world failure modes that were fixed without schema changes:

1. **DeepSeek + `trustcall` extraction reliability**: `MemoryWorker._capture_model_selection` now forces `thinking="disabled"` on the background extraction model (preventing missing-`reasoning_content` degradation inside `trustcall`'s synthetic patch turns), `ProjectKnowledgeCandidate.content` raised `max_length` from `600` to `1000`, `format_extraction_messages` includes `chat` and `at` timestamps, and `EXTRACTION_INSTRUCTIONS` forbids placeholder IDs.
2. **Anti-contamination guard**: `DerivedMemory.validate_candidates` still records brand-new unconfirmed model directions as `proposed`, but rejects assistant-only mutations to existing `decision`/`constraint`/`outcome` records or already-authoritative (`accepted`/`rejected`/`verified`/`implemented`) records unless new `user` or `effect` evidence is cited.
3. **Cross-chat freshness & recency-aware briefing**: `DerivedMemory.briefing` includes `publication_seq` and `updated_at`, sorts active `decision`/`constraint`/`outcome`/`preference` records ahead of generic `fact` meta-chatter (newest `publication_seq` first), and `KNOWLEDGE_PROMPT` explicitly instructs models to check derived knowledge across chats rather than trusting earlier turns in the current chat alone.
4. **Scored multi-term knowledge search**: `DerivedMemory.search` replaced strict boolean `all(token in haystack)` with scored token-overlap ranking + hyphen/punctuation normalization (`D-1` ↔ `d1`) so multi-term queries return ranked hits instead of zero results.
5. **Unambiguous status fields**: `DerivedMemory.search` now returns `pending` and `caught_up` alongside `extraction_status` and `publication_seq`.

