# AXIOM compatibility evidence

Updated 9 November 2026, Asia/Kolkata. The sections below record each phase's implementation and acceptance separately.

This file separates inspected source, executed checks and live acceptance. A dependency solve, a fixture response or a green health probe does not establish real provider/tool behaviour. Phase 0 established the diagnostic/container foundation; Phase 1 adds durable text chat.

## Phase 2 status — 9 November 2026

The code and fixtures cover configured project bindings, the guarded `/project/` route, native SDK review decisions, verified saves and project reference revisions. The final revision awaits the user-run native suite, actual chat acceptance and Docker Desktop mount checks. See the [Phase 2 handoff](phase-2-design.md) for the start command, test commands and expected evidence.

## UI refinement — 8 November 2026

The implemented UI uses the exact `#7A1C1C` accent, related dark burgundy surfaces, native left project/chat navigation, a central conversation/composer and an initially closed Activity sidebar. Native Chatbot thought metadata projects provider-exposed reasoning and observed model/tool events separately from answer text. Stable user/trace/answer slots keep later queued traces at the same native component positions while earlier answers grow.

`run.outcome.work_trace` stores presentation receipts and measured execution segments at native model/tool update boundaries and finalization. It does not replace SDK checkpoints, enter exact conversation sources or feed another model-history serializer. Queue time and process downtime are excluded; uncertain crash tails are marked incomplete. Historical completed runs without timing do not receive an invented zero-second duration.

The user requested coded test cases only during final completion. Browser, responsive-layout, container packaging/recreation and broader acceptance are therefore left to [the user's manual checklist](ui-manual-checks.md). Docker Desktop's Linux engine was unavailable during the completion audit and was not started. No final UI container test or visual acceptance result is claimed here. The historical image identities and paid provider tests below do not certify this newer UI revision.

Final focused command, with `AXIOM_RUN_LIVE=0`: `uv run pytest -q tests/test_app.py tests/test_runtime.py` returned **32 passed**, one existing upstream MCP beta warning, in 21.57 seconds. This comprises 12 UI projection/transport cases and 20 native SDK/runtime cases. Ruff check and format check passed for 19 Python files. No paid API calls were made for this UI refinement. Runtime/Gradio tests inject deterministic models, and live-provider tests are not selected.

Compact-layout follow-up: the header is now one thin row, the composer is flush with the bottom, model selection has a fixed compact footprint, and the native one-line initial textarea submits on Enter while Shift+Enter adds a line. `uv run pytest -q tests/test_app.py` passed **12 cases** in 20.32 seconds, including Enter/Send binding and duplicate-delivery checks. Ruff check and formatting passed. No browser checks or paid calls were performed for this follow-up; final proportions and keyboard interaction are assigned to the user.

## Phase 1 status — 7 November 2026

The implementation now has stable project/chat/thread/run/source identities, immutable per-run model selection, atomic submission/finalization, one OS-held data-directory lease and application-owned per-chat workers. Queued requests keep their captured model; independent chats can progress concurrently. Stop drains actual SDK work and preserves an interrupted run for explicit Resume. Native completed AI/tool receipts are archived idempotently before working-context compaction can remove them; private reasoning stays in SDK checkpoints.

The UI exposes projects/chats, Flash/Pro, streaming, status/usage, Stop and Resume. Its `?chat=<id>` URL reconnects to the durable conversation. SDK filesystem access is private checkpointed scratch. User-project files, approval controls, source search, MCP connections, derived memory and code execution remain later phases.

| Evidence | Observed result | Remaining limit |
|---|---|---|
| Final Windows suite: `uv run pytest -q` | `61 passed, 3 skipped`, 14 upstream warnings, 55.85 seconds. | Skips: two opt-in live cases and the Linux-only mount fixture. Live acceptance was executed separately below. |
| Final Linux suite: `docker compose --profile test run --build --rm axiom-test` | `60 passed, 4 skipped`, 14 upstream warnings, 48.36 seconds. | Skips: two opt-in live cases and two Node-only client projection checks. Those JavaScript checks passed on Windows. |
| Storage boundaries | `13 passed`, 2.51 seconds. | Real SQLite, idempotency, rollback, exact receipts and subprocess lock ownership; not a test of later memory extraction. |
| Gradio/FastAPI and client projections | Seven cases included in the final suites; actual browser flow passed. | Covers guarded selectors/reconnect, duplicate acknowledgement, Stop/Resume, lifespan, safe failures and native Gradio request preprocessing. Node-only cases run on Windows. |
| SDK/runtime regressions | `16 passed`, 19.28 seconds in the focused run; included in both final suites. | Actual SDK/SQLite: queue isolation, switching, cancellation/shutdown, both crash gaps, attribution, compaction receipts, incompatible history and invalid/truncated output. |
| Native HTTP control serialization | Four mocked-transport cases passed for Flash/Pro and low/max effort with enabled/disabled thinking. | Proves the actual JSON request body, not provider acceptance of those non-default settings. |
| Current Linux image, new UI and Phase 1 recreation | Passed | Real Flash chat, container replacement, same chat/thread/source identities, then real Pro continuation recalling the earlier codeword and decision. Service left healthy. |
| Static checks and lock consistency | Passed | Ruff check and format check: 18 files; `uv lock --check`: 172 packages resolved. |

`aiosqlite>=0.22,<0.23` is now a direct application dependency (resolved 0.22.1). Core model/SDK pins remain those listed in the Phase 0 table. Python 3.12.16/Linux, SQLite 3.40.1, runtime/test package counts 151/156. Current identities:

- `uv.lock` SHA-256: `4500E50CC677739E6FDD6EB3C90FAC2759B45A67C2F583EAF5EF7EBB23495990`.
- Runtime image index: `sha256:1beccd1cd5cef3561cb279e78fc884b6ab31fe8a83a64c55fce89adf3e6a12b4`.
- Test image index: `sha256:98511066ff16f1d22ed8b8bab81eb39ca0d904fe12066a4b0869248291db8135`.

Final `/healthz` reported Phase 1 ready. `docker compose exec -T axiom python -m axiom doctor --json` returned `status=ok`, `phase=1`, exit 0; it checked local imports, FTS5 and data-directory access without making a provider request.

### Actual browser and recreation acceptance

Created project `Phase-1 verification` and chat `Restart and model switch` through the actual Gradio browser controls. Flash solved the two-job ordering fixture and returned `BA` and `AXIOM-CEDAR-7`. The run completed with two exact sources and usage `2949` input / `111` output / `3060` total tokens.

Replaced the application container with `docker compose up -d --force-recreate --wait axiom`. Container ID changed from `63b4fd583539...` to `1bf34bc4b3af...`; the retained named volume remained `axiom_axiom_data`. The same chat `cefceccf-f406-450b-bd53-b731b72e2536`, project `d780d3df-6b00-4e50-b146-ab4277c3df5a` and thread `3ee803eb-0037-4759-9cdb-b9d058a754a2` reopened. Exact first-turn source IDs/digests retained SHA-256 `06f6eab62b1a81da6117ccf8eb283c2c9b3f13dab04ebb0ac9e8f08146b545c3`.

Selected Pro for the next turn after reopening the chat URL. It correctly answered `BA order, codeword AXIOM-CEDAR-7.` from SDK conversation state. Both app runs are durably `completed`, captured models are `[flash, pro]`, and four exact sources exist. Pro usage: `3156` input / `58` output / `3214` total tokens. The new prompt did not repeat the codeword. Readback confirmed UID 10001, no Docker socket and no `/app/.env` in the image.

The browser check exposed a real Gradio boundary mismatch: browser-projected dropdown choices were absent from Gradio's initial server-side choices. Backend callbacks now receive raw selections and validate durable IDs against the Store. A regression goes through actual `Blocks.process_api`, and project/chat creation, submission, reload and switching passed in the browser after the fix. A new cold container also needed more time for Gradio imports under simultaneous builds/tests; the health startup grace is now 180 seconds. It still becomes healthy as soon as HTTP readiness succeeds.

All required Phase 1 gates passed for the configured text-chat/default-high workflow. Failure recovery, cancellation races, malformed output and compaction are verified using deterministic models with the actual SDK/SQLite; later host effects and integrations remain outside this delivery.

### Live model evidence and effort controls

- **Pro:** the original live fixture passed its streamed native tool turn, saver reconstruction and second turn. This result came from the first two-model run.
- **Flash:** the initial trivial echo completed its tool call but produced no reasoning metadata, so that reasoning gate correctly failed. A non-trivial diagnostic observed 630 reasoning characters preserved by the native integration. The strengthened complete Flash fixture then passed: `1 passed, 1 deselected`, 15.16 seconds.
- Both results concern the configured default **high** effort. Each model passed its complete provider gate in the recorded runs; no claim is made that one combined final command was run. The actual application/model-switching workflow also passed as recorded above. Non-default effort execution and vision are outside this acceptance.

The maintained LiteLLM mapping consumed the ordinary `reasoning_effort` setting without retaining the provider effort field. `models.py` now uses native `extra_body` for that field; the wire tests verify `reasoning_effort` reaches the actual JSON body, without an `extra_body` wrapper. Defaults stay high. Low/max transport correctness and live provider behaviour are separate acceptance claims. No custom message serializer or agent loop was introduced.

## Phase 0 foundation — historical evidence, 6 November 2026

### Adopted interfaces

| Responsibility | Upstream interface | Acceptance needed |
|---|---|---|
| Model construction and native messages | `langchain_litellm.ChatLiteLLM` | Offline conversion/tool/reasoning/streaming fixtures, followed by actual provider replay. |
| One reasoning/tool graph | `deepagents.create_deep_agent` | A fake-model graph using real SDK tools and checkpoint persistence. |
| Durable working state | `langgraph.checkpoint.sqlite.aio.AsyncSqliteSaver` | Save, close, reconstruct and resume the same interrupted thread. |
| Cross-thread knowledge storage | Official `AsyncSqliteStore` | Import/basic lifecycle now; Phase 5 owns source-aware publication and extraction acceptance. |
| Exact-source search | SQLite FTS5 | Feature availability now; Phase 3 implements AXIOM-owned archive search. |
| Diagnostic interface | Gradio Blocks | Local HTTP/process readiness without a model call. |

The installed lock/image identities and measured results below describe this implementation. The earlier Windows/Python dependency-only solves in [the research document](../AXIOM_research.md#15-dependency-decisions-and-what-was-actually-resolved) remain reference candidates; Linux acceptance comes from the executed checks here.

Verified image inputs and runtime layout:

- Python base: `python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df`.
- Build installer: uv `0.12.0`, index digest `sha256:606e70c71c852d03f611b1e56a195d08648507018a7057fab82c4974c4eae105`.
- Runtime target: `runtime`, application service `axiom`, non-root UID/GID `10001:10001`, persistent `/data`.
- Test target: `test`, service `axiom-test` in profile `test`; isolated temporary `/data`, read-only fixture mount and no provider credential.

The fresh lock resolved 172 packages; Windows Python 3.12.13 installed 159 packages. Linux runtime/test images built with Python 3.12.16 and 151/156 installed packages respectively. These counts describe different dependency groups/platforms, not duplicate application runtimes. The running Linux image reports SQLite 3.40.1.

`uv.lock` SHA-256: `96FC68AE9E63EB63DD86592BA886EE545B5925F5F828CE0771A9FE1FFE963E32`.

Phase 0 application image index: `sha256:c5c193542a87759783ed6ed85ba900d7a24f7779c672d81b096edfa1ff05cddd`.

Phase 0 test image index: `sha256:9e9bd06698b90bd2d7abc8a5fb1a48e20d386403004abe28359b7dcda5a93fe2`.

| Core distribution | Resolved version |
|---|---|
| `deepagents` | `0.7.32` |
| `gradio` | `6.31.0` |
| `langchain` | `1.4.8` |
| `langchain-core` | `1.7.6` |
| `langchain-litellm` | `0.11.2` |
| `litellm` | `1.108.0` |
| `langgraph` | `1.2.20` |
| `langgraph-checkpoint` | `4.3.1` |
| `langgraph-checkpoint-sqlite` | `3.1.3` |
| `fastmcp` | `4.1.6` |
| `mcp` | `2.3.0` |

Optional LangMem/local embeddings remain a separate memory extra. The fresh lock's `langchain-core`/`langgraph` versions differ from the earlier research candidate; the fresh lock governs this implementation.

### Verification record

Status vocabulary: **passed** means the named check was executed successfully; **failed** retains an observed failure; **not run** means no result is claimed.

| Check | Status | Evidence / limit |
|---|---|---|
| Fresh Linux dependency lock and package imports | Passed | Locked runtime/test images built. Running diagnostics passed all required imports, including official store and maintained MCP adapter. |
| Compose configuration validation | Passed | `docker compose config --quiet`. |
| Application image build and non-root runtime | Passed | Runtime reports Python 3.12.16/Linux; UID/GID and `/data` owner `10001:10001`; read-only root filesystem; no Docker socket; `/app/.env` absent. |
| Diagnostic HTTP/process health | Passed | `/healthz` returned `status=ok`, `phase=0`; `/diagnostics` passed local checks; `/` returned HTTP 200 and AXIOM UI content. `docker compose exec -T axiom python -m axiom doctor --json` returned `status=ok`, exit 0. No provider call. |
| Native provider/message protocol fixtures | Passed | Real ChatLiteLLM with offline completion/stream fixtures: multiple native calls/results, reasoning metadata replay, streamed argument suffixes, invalid-call handling, truncation metadata and cancellation. No production message wrapper or version change was needed. |
| SDK/saver interrupt, close, reopen and resume | Passed | Actual SDK/SQLite continuation and approve/reject recovery cases passed within the isolated suites. |
| SQLite store import/lifecycle and FTS5 | Passed | Store persistence/scope/logical-deletion cases passed; Linux diagnostic FTS5 round trip passed on SQLite 3.40.1. Does not establish forensic erasure or multi-record cancellation atomicity. |
| Graceful shutdown and stop/start | Passed | Stop emitted Uvicorn shutdown-complete/process-finished logs; exit `143` after SIGTERM, `OOMKilled=false`; start succeeded. |
| Checkpoint/data retained across recreation | Passed | SDK checkpoint in `/data/phase0-acceptance.sqlite3`, thread `phase0-container-recreation`, retained its native sentinel and reasoning metadata after force-recreate. Container changed from `1194737c51b6...` to `635de7a62a31...`; named volume remained `axiom_axiom_data`; runtime UID remained `10001`. |
| Configured fixture project mount | Passed | Harmless read-only fixture mount check passed in the isolated Linux test service; appropriately skipped on Windows without the configured container mount. |
| Live Flash/Pro stream, tools, second turn and checkpoint replay | Not run in Phase 0 | No live provider call was made during 6 November verification. Later live results are recorded in the Phase 1 section above. |
| Windows-MCP, Playwright MCP and generated-code Docker execution | Not run | Later phases; application-container startup does not connect these capabilities. |

Executed final suites:

| Command/check | Observed result | Limit |
|---|---|---|
| `uv run pytest -q` on Windows | `21 passed, 3 skipped`, 4 upstream warnings, 28.97 seconds. | Skips: the Linux fixture mount and two live-provider cases. |
| `docker compose --profile test run --build --rm axiom-test` | `22 passed, 2 skipped`, 4 upstream warnings, 39.13 seconds. | Skips: the two live-provider cases only. Test `/data` is isolated from the application volume. |
| Ruff check and format check | Passed; 12 files checked/formatted. | Static checks do not replace the SDK/container or live-provider gates. |

The first synthetic stream fixture lost a tool-argument suffix because it bypassed LiteLLM's native chunk normalization. The fixture now yields actual `ModelResponseStream` objects, matching the real completion boundary. The original full-argument assertions pass on Windows and Linux. This was a test-fixture correction; no application serializer, adapter workaround or dependency-pin change was introduced.

All required local Phase 0 gates passed on 6 November. The application was left healthy/running then. Live provider acceptance was not run in that delivery; current chat/provider work is recorded separately in Phase 1 above.

## AARHA lessons adopted after read-only inspection

| Inspected local reference | Behaviour retained | Legacy mechanism avoided |
|---|---|---|
| [Native provider](../../aarha_local/src/aarha/providers/native_chat.py) and [provider tests](../../aarha_local/tests/unit/providers/test_native_chat.py) | Preserve tool-call/result IDs, provider reasoning continuation metadata, usage/error distinction, truncated-result handling and cancellation propagation. | The custom serializer, rejection of multiple valid tool calls, provider-wide short deadlines and policy/budget wrapper are not the AXIOM model boundary. |
| [Durable checkpoint test](../../aarha_local/tests/integration/test_durable_checkpoints.py) | Close the first persistence/runtime instance, reconstruct and resume the same paused thread. | AARHA's encrypted custom checkpoint factory, command envelope and inner/outer runtime are not copied. AXIOM starts with the official saver directly. |
| [Session continuity tests](../../aarha_local/tests/integration/test_session_continuity.py) | Failed/partial work remains recoverable; archive recovery is idempotent and does not invent an assistant response. | Repository/codec/embedding dependencies and old history quotas are not prerequisites for Phase 0. Full application continuity is a Phase 1 gate. |
| [SafePaw diagnosis](../../aarha_local/tmp/phase10c-md-audit-20261103/findings.md) | Test ordinary follow-up wording, actual pending state and observed file effects; distinguish a provider failure from a filesystem denial. | Keyword-controlled save availability, a Docker detour for ordinary Markdown and stale waiting-for-approval prose as state authority. These are later workflow regression scenarios, not Phase 0 passes. |

No AARHA runtime import, live database migration or modification to its source/configuration is required. Its passing historical tests do not count as AXIOM results.

## Remaining acceptance boundaries

- Offline fixtures cannot establish DeepSeek availability, advertised model capabilities, actual thinking/tool replay, provider errors or paid usage accounting.
- A successful saver test cannot establish exactly-once external effects. Interrupted writes/sends require target reconciliation in their owning phases.
- Store availability does not establish LangMem extraction quality, atomic multi-record publication or deletion correctness; those remain Phase 5 checks.
- Linux container filesystem access does not supply Windows desktop access. Explicit project mounts and a reachable host-side Windows-MCP transport are separate integrations.
- The application image has no Docker socket. Later generated-code execution requires an explicitly configured trusted executor, separate from the AXIOM application container.

## Reproduce live provider acceptance: explicit opt-in

`tests/test_live_provider.py` is marked `live` and skips unless both `AXIOM_RUN_LIVE=1` and a non-empty `DEEPSEEK_API_KEY` are present. The normal isolated test service supplies no key. Each configured Flash/Pro case performs a short reasoning task, streams a harmless tool round trip, closes/reopens the real saver, then checks the next turn and retained protocol state. This covers a useful provider seam; it is not complete live application/model-switching, compaction or image acceptance.

If provider acceptance is deliberately undertaken later, place the credential in the launching process environment and run:

```powershell
docker compose --profile test run --build --rm -e AXIOM_RUN_LIVE=1 -e DEEPSEEK_API_KEY axiom-test python -m pytest -q -m live tests/test_live_provider.py -o cache_dir=/tmp/pytest-cache
```

That command makes billable calls to the configured provider and deliberately enables both model cases. It does not copy the key into the image. Record its actual result separately; the individual Phase 1 results above do not imply that this exact combined command has passed.

## Primary interface references

- [DeepAgents customization](https://docs.langchain.com/oss/python/deepagents/customization).
- [ChatLiteLLM integration](https://docs.langchain.com/oss/python/integrations/chat/litellm).
- [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence) and [interrupt semantics](https://docs.langchain.com/oss/python/langgraph/interrupts).
- [Official SQLite package](https://pypi.org/project/langgraph-checkpoint-sqlite/) and [async store source](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-sqlite/langgraph/store/sqlite/aio.py).
- [SQLite FTS5](https://www.sqlite.org/fts5.html).

These are interface references; installed-release source and executed checks determine the actual AXIOM compatibility record.
