# AXIOM Phase 0–7 Consolidated Acceptance Evidence

**Date:** 17 December 2026  
**Scope:** Full Local-First AXIOM Core (Phases 0–7 Complete & Verified)

---

## 1. Phase-by-Phase Acceptance Matrix

| Phase | Capability | Key Implementation Modules | Verification Evidence | Status |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 0** | Bootstrap, config validation, diagnostics, Docker non-root packaging | `config.py`, `diagnostics.py`, `Dockerfile`, `compose.yaml` | `tests/test_bootstrap.py`, `axiom doctor --json`, non-root container (`10001:10001`), zero secret exposure | **Verified** |
| **Phase 1** | Durable chat runtime, DeepAgents + LiteLLM streaming, cancellation, restart recovery | `runtime.py`, `storage.py`, `models.py`, `records.py` | `tests/test_runtime.py`, `tests/test_model_protocol.py` (native DeepSeek thinking/reasoning/usage replay) | **Verified** |
| **Phase 2** | Guarded project files, Windows Folder Connector (Win32 handle pinning + nested dir creation), native HITL review, verified readback & reference binding | `workspace.py`, `windows_files.py`, `windows_connector.py`, `windows_client.py` | `tests/test_documents_and_coding.py`, `tests/test_tool_lifecycle.py`, `tests/test_windows_files.py`, `tests/test_windows_connector.py` | **Verified** |
| **Phase 3** | Scoped SQLite FTS5 exact archive, paged reads, timeline, corrections & tombstones | `memory.py`, `storage.py` | `tests/test_project_continuity.py` (**~3 ms** exact search + read on 30-turn fixture; zero cross-project leakage) | **Verified** |
| **Phase 4** | MCP lifecycle, Playwright browser observation/interaction, Windows-MCP, web search/news/weather, read-only Gmail/Calendar | `mcp.py`, `browser.py`, `desktop.py`, `windows_tools.py`, `web_connector.py`, `google_connector.py` | `tests/test_mcp_integration.py`, `tests/test_browser_desktop.py`, `tests/test_web_and_google.py`, live acceptance in `docs/Phase-4_initial_discussion.md` | **Verified** |
| **Phase 5** | Async LangMem derived project knowledge (`decision`/`preference`/`outcome`), citation integrity, user-evidence commit guards, cross-chat continuity | `memory.py`, `memory_worker.py` | `tests/test_memory_worker.py` (**~48 ms** validated search across 15 records with 5 invalidated) + live multi-chat Tetris D-1..D-12 acceptance | **Verified** |
| **Phase 6** | Isolated Docker candidate execution (`axiom-check-python`, `axiom-check-web`), SHA-256 tar snapshots, 3-layer verification (L1 logic/build, L2 headless Playwright + keyframes, L3 HTTP-verified Live Preview), Live Sandbox Inspector UI | `snapshot.py`, `sandbox_runner.py`, `sandbox.py`, `ui/src/SandboxDrawer.tsx` | `tests/test_sandbox.py`, `tests/test_candidate_coding.py` (offline + live Docker `AXIOM_DOCKER_TESTS=1`) + full live Tier-2 & Tier-3 Tetris builds (16/16 unit tests, 23/23 Playwright assertions, 7 keyframes, 19 files verified & applied) | **Verified** |
| **Phase 7** | Full Gradio removal, model-level image/text attachments, `#0b1114` Liquid Glass Obsidian IDE UI with single-line agent work streaming buffer, Memory & System Inspectors, WAL-safe backup/restore CLI, Windows Startup Tray, daily-use stress suite | `app.py`, `attachments.py`, `backup.py`, `desktop_host.py`, `ui/src/*` | `tests/test_app.py`, `tests/test_attachments_and_status.py`, `tests/test_daily_use.py`, live Vision attachment test (`DeepSeek Flash · Vision`), `tsc --noEmit && vite build` | **Verified** |

---

## 2. Measured Baseline Performance (Local Workstation)

| Metric | Observed Measurement | Source |
| :--- | :--- | :--- |
| SQLite FTS5 search + exact source read (30-turn fixture) | **2.9 – 3.1 ms** | `tests/test_project_continuity.py` |
| Phase 5 validated LangMem knowledge search (15 records, 5 invalidated) | **~47.8 ms** | `tests/test_memory_worker.py` |
| Layer 1 Docker build + TypeScript typecheck (`axiom-check-web`, native `esbuild`) | **4.6 – 9.2 s** | Live Tetris Tier-2/Tier-3 runs |
| Layer 2 Headless Playwright GUI verification (`page.clock.runFor`, 23–29 assertions + keyframes) | **8.1 – 8.4 s** | Live Tetris Tier-2/Tier-3 runs |
| React production build (`tsc --noEmit && vite build`) | **~2.0 s** (`416 KB` JS, `36 KB` CSS) | `npm --prefix ui run build` |
| Dependency footprint reduction from Phase 7A Gradio removal | **13 packages removed** (`gradio`, `pandas`, `pydub`, `typer`, etc.); `app.py` reduced from **1,305 → 136 lines** | `uv.lock`, `src/axiom/app.py` |

---

## 3. Explicit Scope Boundaries & Deferred Work

* **Single-user local-first boundary:** AXIOM v0.1.0 is built and hardened for local loopback (`127.0.0.1`) single-user operation. Multi-user cloud hosting is explicitly planned as **Phase 8 (Option-A Cloud Beta)** in [Axiom_deployment_beta.md](../Axiom_deployment_beta.md).
* **Optional extensions deferred cleanly:** Voice input/output, unattended cron schedules, remote Gmail/Calendar commit mutations, and AARHA encrypted-DB migration remain explicitly deferred until requested.
* **Vision model compatibility:** Image attachments are accepted only when the selected model declares `supports_vision = true` (e.g. `DeepSeek Flash`) and fail cleanly with HTTP `422` on text-only models (`DeepSeek Pro`).
