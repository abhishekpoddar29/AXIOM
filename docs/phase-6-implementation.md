# Phase 6: Candidate Coding, Isolated Docker Checks & 3-Layer GUI Verification

Implemented 14 December 2026 against Section 12 of [AXIOM_Phase.md](../AXIOM_Phase.md) and Section 12 of [AXIOM_research.md](../AXIOM_research.md).

## Overview

Phase 6 adds a **private candidate workbench (`/workspace/`)**, a **narrow host-side Docker check runner (`axiom.sandbox_runner`)**, a **3-layer verification pipeline** (core build/logic checks, on-demand programmatic Playwright GUI/canvas harness, and optional visual preview inspection), and **freshness-checked, byte-verified application** back to `/project/`.

Key design invariants preserved across both Parts 6A and 6B:
- **Zero Docker socket in `axiom`:** The main AXIOM container never mounts `/var/run/docker.sock`. Isolated container execution is mediated through a narrow host loopback runner (`127.0.0.1:8789`, bearer auth via `AXIOM_SANDBOX_TOKEN`, matching the Phase 4B `windows_connector` trust pattern).
- **Zero host bind mounts & zero leaked secrets:** Snapshots transfer via deterministic tar streams verified by SHA-256 manifests (`src/axiom/snapshot.py`). Check containers run with `--pull never`, `--cap-drop ALL`, `--security-opt no-new-privileges=true`, `--read-only`, CPU/memory/PID caps, non-root user (`1000:1000`), `--tmpfs /workspace`, `--tmpfs /tmp`, `--tmpfs /dev/shm`, `--network none` by default, and zero inherited secrets (`DEEPSEEK_API_KEY`, OAuth tokens, and connector tokens are stripped).
- **On-demand Layer 2 GUI verification:** Programmatic Playwright GUI testing (`page.clock.install()` + `fastForward(ms)`, keyboard/mouse/blur input, console-error assertions, `<canvas>` pixel diffs, and keyframe PNG capture) is **only invoked when a project has GUI/web/interactive features to test**. CLI/library/backend projects stop at Layer 1 (`pytest`/`ruff`/`tsc`/unit checks).
- **No Windows-MCP in automated GUI QA:** Windows-MCP stays dedicated to human-speed signed-in desktop automation.
- **Graceful degradation & checkpoint compatibility:** When `AXIOM_SANDBOX_TOKEN` is unset or the host runner is offline, chat, exact FTS5 history, Phase 5 derived memory, MCP, and ordinary `save_document` saves continue working normally. Existing Phase 2–5 checkpoints and `axiom.sqlite3` databases upgrade seamlessly to `SCHEMA_VERSION = 9`.

## Architecture & Module Ownership

### Part 6A — Standalone Snapshot Engine, Host Docker Runner & Pre-Built Check Images

| File | Responsibility |
| --- | --- |
| [`docker/Dockerfile.check-python`](../docker/Dockerfile.check-python) | Pre-built local non-root Python 3.12 + `pytest` + `ruff` check image (`axiom-check-python`) for `--pull never` / `--network none` execution. |
| [`docker/Dockerfile.check-web`](../docker/Dockerfile.check-web) | Pre-built local non-root Node 22 + Playwright + Chromium + TypeScript check image (`axiom-check-web`) for Layer 1 web builds and on-demand Layer 2 virtual-clock Playwright GUI verification offline. |
| [`src/axiom/snapshot.py`](../src/axiom/snapshot.py) | Pure-stdlib deterministic SHA-256 byte manifests (`SnapshotManifest`, `ManifestDiff`), normalized POSIX relative path checks, exclusion of caches/builds (`.git`, `node_modules`, `.venv`, `dist`, `__pycache__`) and secrets (`.env*`, `*.pem`, `*.key`, `id_rsa`), binary-safe tar pack/unpack, pre-exec exact tar verification (`verify_exact_tar`), and post-command source reconciliation (`reconcile_directory`). |
| [`src/axiom/sandbox_runner.py`](../src/axiom/sandbox_runner.py) | Loopback FastAPI host runner (`127.0.0.1:8789`, `AXIOM_SANDBOX_TOKEN`), bounded arg-array `DockerCLI` (no host shell, stripped env), image allowlist, container ownership verification (`io.axiom.managed=true`, `io.axiom.candidate=<id>`), and 7 narrow actions: `health`, `preflight`, `create`, `sync_and_exec`, `preview_start`, `preview_stop`, `cleanup`. |
| [`src/axiom/sandbox.py`](../src/axiom/sandbox.py) | Async `aiohttp` client (`SandboxClient`) used inside `axiom` to pack candidates, invoke `sync_and_exec`, reconcile command-mutated source files back into `/data/candidates/<id>/`, SHA-256 verify collected PNG keyframes, manage isolated loopback previews, and raise `SandboxUnavailableError` for graceful degradation. |
| [`tests/fixtures/coding_project/`](../tests/fixtures/coding_project/) | Synthetic project with Python module/tests (`app.py`, `test_app.py`), binary PNG asset (`logo.png`), interactive `<canvas>` HTML app (`index.html`), and Layer 2 Playwright virtual-clock GUI test (`verify_gui.mjs`). |
| [`tests/test_sandbox.py`](../tests/test_sandbox.py) | Offline unit tests for manifests, binary preservation, secret exclusions, unsafe tar rejection, source reconciliation, runner auth/hardening/ownership, HTTP client flow, plus opt-in live Docker tests (`AXIOM_DOCKER_TESTS=1`). |

### Part 6B — Candidate Workspace, SQLite Receipts, Runtime Tools & Verified Apply

| File | Responsibility |
| --- | --- |
| [`src/axiom/config.py`](../src/axiom/config.py), [`config.toml`](../config.toml), [`compose.yaml`](../compose.yaml), [`.env.example`](../.env.example) | Optional `SandboxConfig` (`url`, `token`, `python_image`, `web_image`, `timeout_seconds`) with `AXIOM_SANDBOX_URL` and `AXIOM_SANDBOX_TOKEN` overrides; strictly disabled when token is unset. |
| [`src/axiom/records.py`](../src/axiom/records.py) | `CandidateWorkspace` and `CandidateCheck` frozen records. |
| [`src/axiom/storage.py`](../src/axiom/storage.py) | Additive migration to `SCHEMA_VERSION = 9` adding `axiom_candidates` and `axiom_candidate_checks` tables and CRUD helpers. |
| [`src/axiom/workspace.py`](../src/axiom/workspace.py) | Durable candidate directory (`/data/candidates/<id>/`), `_CandidateFiles` mounted at `/workspace/` in `CompositeBackend` (keeping `/project/` read-only for direct edits during active candidate coding while preserving explicit `save_document`), automatic digest refresh on edits, freshness preflight (external host edits, baseline drift, expected-absence new-file collisions, delete-target drift), `review` HITL snapshotting for nested creates/updates/deletes, byte-exact verified apply + SHA-256/absence readback, per-path `apply_progress` persistence, and honest partial-failure recovery. |
| [`src/axiom/_checkpoint_compat.py`](../src/axiom/_checkpoint_compat.py) | Preserves Phase 5 runtime/workspace/memory SHA-256 compatibility constants so older paused checkpoints resume cleanly after upgrading to Phase 6. |
| [`src/axiom/runtime.py`](../src/axiom/runtime.py) | Wires `SandboxClient`, adds `CODING_PROMPT`, exposes the 5 narrow coding tools (`open_candidate`, `run_candidate_check`, `preview_candidate`, `apply_candidate`, `discard_candidate`), persists Layer 2 keyframe PNGs through existing `store.save_screenshot(...)` (rendered automatically in the React UI), and cleans up owned containers/candidates on apply, discard, or project deletion. |
| [`skills/project-work/SKILL.md`](../skills/project-work/SKILL.md) | Documents the candidate coding workflow, Layer 1 vs. on-demand Layer 2 GUI verification, and explicit exclusion of Windows-MCP for web/game GUI testing. |
| [`tests/test_candidate_coding.py`](../tests/test_candidate_coding.py) | End-to-end integration tests covering config validation, full `/workspace/` + Layer 1/2/3 + review HITL + binary/delete apply, command source-mutation recheck enforcement, host-edit and new-file collision blocking, partial apply failure & honest recovery, graceful offline degradation, and Phase 5 (`v8`) → Phase 6 (`v9`) database upgrade. |

## Build & Run Commands

### 1. Build the Pre-Built Local Check Images (one-time, with Docker Desktop running)

```powershell
docker build -f docker/Dockerfile.check-python -t axiom-check-python .
docker build -f docker/Dockerfile.check-web -t axiom-check-web .
```

### 2. Start the Host Sandbox Runner (Windows PowerShell)

Generate a 32–256 character secret token (no spaces) and set `AXIOM_SANDBOX_TOKEN` in `.env`, then launch the runner on host loopback:

```powershell
uv run --no-sync python -m axiom.sandbox_runner --host 127.0.0.1 --port 8789
```

`compose.yaml` automatically forwards `AXIOM_SANDBOX_URL=http://host.docker.internal:8789` and `AXIOM_SANDBOX_TOKEN` into the `axiom` service.

### 3. Run Verification Tests

```powershell
# Lint
.venv\Scripts\ruff.exe check src tests

# Offline Phase 6 + regression suite
uv run --no-sync pytest -v tests/test_sandbox.py tests/test_candidate_coding.py tests/test_documents_and_coding.py tests/test_tool_lifecycle.py tests/test_memory_recovery.py tests/test_project_continuity.py tests/test_api.py tests/test_storage.py tests/test_bootstrap.py

# Opt-in live Docker acceptance (requires Docker Desktop + pre-built check images above)
$env:AXIOM_DOCKER_TESTS="1"; uv run --no-sync pytest -v tests/test_sandbox.py -k test_live_docker
```

## Verification Summary (14 December 2026)

- `ruff check src tests`: **All checks passed** (`0` warnings/errors).
- Offline verification suite (`test_sandbox.py`, `test_candidate_coding.py`, `test_documents_and_coding.py`, `test_tool_lifecycle.py`, `test_memory_recovery.py`, `test_project_continuity.py`, `test_api.py`, `test_storage.py`, `test_bootstrap.py`): **114 passed, 2 skipped, 0 failed** (`79.90s`; opt-in live Docker test and container-only mount test cleanly skipped while Docker Desktop is stopped on host).
- Live Docker acceptance test (`AXIOM_DOCKER_TESTS=1`, `tests/test_sandbox.py::test_live_docker_layer1_python_and_layer2_playwright_gui`): **1 passed** — verified real `--pull never` / `--network none` / `--read-only` / `--cap-drop ALL` execution across both `axiom-check-python` (Layer 1 `pytest`) and `axiom-check-web` (native `exec` on `/workspace` tmpfs + Layer 2 virtual-clock Playwright `<canvas>` input/blur/pixel-diff + 3 SHA-256 verified PNG keyframes + owned container cleanup).
- Post-Tetris live-run polish applied:
  1. Explicit `exec` on `--tmpfs /workspace` (keeping `/tmp` `noexec`) so native `esbuild`/`rollup`/`vite` binaries run natively without wasm shims.
  2. Raised `MAX_KEYFRAMES` from `6` to `12` and attached Layer 2 keyframe PNGs inline as multimodal `{"type": "image", ...}` blocks on `run_candidate_check` for vision-capable models (`supports_vision=True`), stripping raw base64 from `axiom_sources` since PNG blobs live in `axiom_browser_screenshots`.
  3. Documented `page.clock.runFor(ms)` over `fastForward(ms)` for `requestAnimationFrame` loops in `CODING_PROMPT` and `skills/project-work/SKILL.md`.
