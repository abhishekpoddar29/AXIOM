# Phase 2: project files, ordinary saves and approvals

Prepared 9 November 2026. The final Phase 2 revision awaits your native tests, browser acceptance and Docker Desktop mount checks. AXIOM made no provider calls during implementation.

## What Phase 2 adds

AXIOM can associate a project with a folder you have explicitly configured. A chat can discuss a draft, read files, edit supported text files, or pause for review according to that project's access setting. An ordinary Markdown save uses the same agent and checkpoint as chat. The saved bytes must be read back before AXIOM can report verification, and binding those bytes as the project reference is a separate result.

| Module | Responsibility |
| --- | --- |
| [`config.py`](../src/axiom/config.py) | Validate declared mount IDs and their host/container paths. A chat message cannot create a declaration. |
| [`workspace.py`](../src/axiom/workspace.py) | Route `/project/` to the selected folder, keep SDK scratch separate, enforce access and current target identity, and implement verified saves and reference binding. |
| [`storage.py`](../src/axiom/storage.py) and [`records.py`](../src/axiom/records.py) | Own binding revisions, operation intents and receipts, and the project reference. The SDK retains its own checkpoints. |
| [`runtime.py`](../src/axiom/runtime.py) | Capture model and access per run, project native SDK interrupts, validate decisions and resume the recorded checkpoint. |
| [`app.py`](../src/axiom/app.py) | Apply a configured project binding and show the real pending SDK actions and the run's captured scope. |
| [`skills/project-work/SKILL.md`](../skills/project-work/SKILL.md) | Tell the model how to discuss, save, retry and bind a document using current scope and operation evidence. |

Project files use the native SDK filesystem tools over a guarded backend; `save_document` and `bind_project_reference` cover the app-specific receipt and binding workflow. Scratch lives in SDK state, and the bundled skill is read-only. AXIOM does not need a shell, generated-code sandbox or a second agent for an ordinary save.

## Access modes

| Sidebar setting | What it permits |
| --- | --- |
| **Discussion only** | Discuss or draft in chat. No project-file reads or mutations. Chat/checkpoint persistence and private SDK scratch still work. |
| **Read files** | Read, list and search the selected project. Project writes and reference changes are denied. |
| **Edit files** | Read and perform supported project mutations, including document saves and reference binding, under the current workspace revision and target checks. |
| **Review writes** | Read as above. Project mutations and reference binding wait on an actual SDK interrupt, with approve, edit or reject decisions for the recorded actions. |

Personal chats and unbound projects have no project folder access. To revoke a binding in the UI, select **No folder** and **Discussion only**, then apply. The project access revision changes when the binding is updated; changing access can invalidate unfinished work using the previous revision. Changing **Next message** does not change the model captured by a pending run.

## Configure a Windows project for the Linux container

For new projects in React, use the
[Windows connector setup](react-workspace.md#choose-a-project-folder) and pick
a disposable folder in the native dialog. The mount instructions below are for
legacy bindings and the Gradio workspace. The same file review checklist applies
to either backend.

1. Choose one existing, disposable folder for acceptance, such as `C:/Users/your-name/Desktop/projects/axiom-phase2-demo`. Keep it separate from AARHA, important projects, and AXIOM's application data. Use only the selected folder as the bind source.
2. In [`compose.projects.example.yaml`](../compose.projects.example.yaml), add a bind mount with that absolute Windows `source` and the `container_path` below as its `target`. The opt-in mount is writable so saves can work. `create_host_path: false` means Compose cannot silently make a missing source directory. The base Compose file has no project bind mounts.
3. Add the following declaration to [`config.toml`](../config.toml), replacing the host path with the same value as the override. `id` is the folder choice shown in the sidebar; the app separately owns the project's durable UUID.

   ```toml
   [[projects]]
   id = "axiom-phase2-demo"
   host_path = "C:/Users/your-name/Desktop/projects/axiom-phase2-demo"
   container_path = "/projects/axiom-phase2-demo"
   ```

4. From the AXIOM project folder in PowerShell, with Docker Desktop in Linux-container mode, run:

   ```powershell
   docker compose -f compose.yaml -f compose.projects.example.yaml up -d --build --wait axiom
   ```

   The application image copies `config.toml`, so rebuild when changing declarations. The override applies only to `axiom`; its existing `/data` volume and read-only root filesystem stay in place. Use the same two Compose files for subsequent starts that need the mount. A missing declaration, missing mount or changed root cannot be fixed by typing a host path into chat.
5. Open [AXIOM](http://127.0.0.1:7860), create or select a project, and open **Project access** in the sidebar. Select the configured folder, choose a mode, and click **Apply project access**. Confirm the displayed host path, container path, mode and binding revision before opening a chat. In chat, file destinations are `/project/...` relative to that one folder; the container path is deployment configuration.

A native Windows AXIOM process reads `host_path` directly. The Linux container reads `container_path` through the declared bind. The service runs as UID 10001 and needs actual read/write permission on the chosen folder for write modes. **Read files** is enforced in AXIOM; it does not change the Docker mount's filesystem permissions. A health response is a startup check; it does not verify the actual mount's permissions or a provider round trip.

## What counts as evidence

- **Proposed or approved:** the review panel is derived from the SDK checkpoint. A decision is bound to its run, thread, checkpoint, interrupt and captured action. An approval may be recorded before any file effect happens. Identical delivery is handled as a repeat; a conflicting or stale decision must not execute a different action.
- **Written or verified:** the workspace records the intended path, scope and expected bytes. It rechecks current authority and target state, then reads the result back and compares its digest. A create collision must leave the existing file unchanged. A final chat answer is never the filesystem receipt.
- **Bound:** a verified file can be bound using the current expected reference revision. The binding records the path, digest, identity and authorizing user source. If binding fails after a successful save, the operation remains verified and the binding unfinished. Reconciliation can reuse matching bytes rather than writing them again. A conflicting reference revision requires inspection and an explicit current decision. Readback verifies the draft supplied to the tool. Exact retrieval and export of arbitrary earlier messages belongs to Phase 3.
- **Retry or recovery:** an unfinished document operation retains the destination, draft, scope and binding intent. A short follow-up can use that record and the conversation. A finished save should not come back as pending. When an earlier effect is uncertain, matching evidence can reconcile it; changed or unknown bytes require inspection. Review decisions already committed before a restart can resume only the same compatible interrupt after authority and target checks.

Reference content remains project data. A reference with changed bytes or file identity is stale; binding it does not grant permissions. The guard checks observable root, parent and target identity, redirects, protected or ambiguous paths and byte freshness. This is portable filesystem guarding, without AARHA's Win32 handle locks or a guarantee against races with unrelated host writers. Actual case, junction, identity and replacement behavior across Docker Desktop mounts still needs acceptance. Ordinary text edits support UTF-8, including existing BOM and supported newline styles; binary and mixed-newline edits are outside this path.

## Checks for you to run

Run the targeted native suite from the AXIOM folder in PowerShell. These tests use local fixtures and exclude live provider cases:

```powershell
uv sync --locked
uv run pytest -q -m "not live" tests/test_documents_and_coding.py tests/test_tool_lifecycle.py tests/test_storage.py tests/test_app.py
```

For broader offline regression and the isolated Linux test service:

```powershell
uv run pytest -q -m "not live"
uv run ruff check src tests
uv run ruff format --check src tests
docker compose --profile test run --build --rm axiom-test python -m pytest -q -m "not live" -o cache_dir=/tmp/pytest-cache
```

The test service does not use the writable project override or the app's data volume. Its suite is separate from proving real Docker Desktop project mount behavior with the maintained app.

### Manual SafePaw acceptance

Use the disposable mounted folder and a fresh chat. Sending messages through the maintained app uses the configured provider. Treat the results below as expectations to check against the UI **and** the host filesystem.

1. **Discuss only.** Apply **Discussion only**. Send: `Discuss only. Draft a Markdown reference with heading SafePaw and the line "Keep pets visible at night." Do not save or bind anything yet.` Confirm the draft appears in chat and `safePaw.md` is absent. In **Read files**, try reading a harmless fixture you placed in the folder, then ask to save the draft. Reading should work and the save must have no effect.
2. **Save and review.** Apply **Review writes** and send: `Save the draft as safePaw.md and use it as the reference for the project. Do not overwrite an existing file.` Before deciding, check that **Review pending actions** shows the actual action and `/project/safePaw.md`, the complete proposed draft, captured model and binding revision. Confirm the host file is still absent. Change **Next message** before deciding if you want to verify the pending run retains its original model.
3. **Reject and retry.** Reject that proposed save and confirm the file is still absent. After the run finishes, send `retry the previous step` in the same chat. Confirm a fresh review proposes the same destination, draft and reference intent. Approve it once. When it finishes, select the run under **Activity → Work** and compare its file status and SHA-256 with the actual host file. Check the reported reference revision. If a reply says approval is still pending, compare it with the panel and current operation state. The panel and receipts are the acceptance evidence.
4. **Short follow-ups and reference.** In another fresh chat, repeat a draft-and-save proposal with a new disposable filename. Reject once and follow with `save the file`. Verify it proposes that exact prior file and draft without assuming a different destination. After a save without reference binding, say `use it as the reference` or `save the .md file as a reference for the project`. Check for a separate binding action and unchanged file hash. In a different chat under the same project, ask AXIOM to identify and read the current reference. It should use the current verified project reference and distinguish a later external edit from the bound bytes.
5. **Duplicate, stale and edited decisions.** For an unused path, open the same pending chat URL in two tabs. Approve in one; replay the old decision in the other if it still has the old panel. There should be no second write or binding revision from that decision. In a separate chat, pause a save to a missing target, create that target on the host with different contents, and then try approving the old action. Confirm the host file is unchanged. Repeat with access revoked instead of changing the target; the old approval must not grant access back. **Reject all** should still allow you to dismiss a stale action. Request a fresh operation and review if you want to continue. For a fresh review, try **Edit decisions** with an edited argument while keeping the same tool name and action order. Verify only the newly reviewed arguments take effect.
6. **Existing-file collision.** In a separate chat, place a different `safePaw.md` in a fresh disposable project folder before requesting a create-only save, or use another existing test filename in the same folder. Record its SHA-256. Review the requested save if prompted. Confirm the original hash is unchanged and that AXIOM reports the collision instead of claiming success or silently overwriting it.
7. **Restart and inspect.** Pause a fresh save at review and keep its chat URL. Recreate the application with the same config, bind mount and data volume using `docker compose -f compose.yaml -f compose.projects.example.yaml up -d --build --force-recreate --wait axiom`. Reopen the URL. Confirm the same pending action returns before any write, then decide once. After a completed save, repeat the recreation and check the host hash, chat and reference. A graceful container recreation alone does not simulate a crash precisely between writing and recording a receipt; the targeted suite includes cases for that gap.

For an independent host readback, replace the sample path and run after a save:

```powershell
$Phase2SavedFile = "C:/Users/your-name/Desktop/projects/axiom-phase2-demo/safePaw.md"
Get-Content -LiteralPath $Phase2SavedFile -Raw
Get-FileHash -LiteralPath $Phase2SavedFile -Algorithm SHA256
```

## Read-only AARHA references

The AARHA sources are design references and regression examples. AXIOM does not import or update that code or its data.

| AARHA reference | Lesson retained in AXIOM |
| --- | --- |
| [Document save node](../../aarha_local/src/aarha/brain/nodes/save_document.py) | Use an ordinary document path that performs and verifies the authorized save, then handles optional binding. |
| [Retained project context](../../aarha_local/src/aarha/brain/project_context.py) | Resolve short follow-ups against the unfinished draft and destination; do not revive completed work as pending. |
| [Project binding repository](../../aarha_local/src/aarha/persistence/project_repository.py) | A reference has project scope and an expected revision. It is not a new grant. |
| [Windows guard](../../aarha_local/src/aarha/workspace/guard.py) | Check path identity, redirects, ambiguous names and target freshness. The Win32 handle implementation does not carry into a Linux container. |
| [Filesystem effects and readback](../../aarha_local/src/aarha/workspace/effects.py) | Distinguish prepared intent, observed effect and verified bytes; reconcile uncertainty before another write. |
| [Document integration tests](../../aarha_local/tests/integration/test_project_documents.py) | Exercise exact save/bind flows, readback failure, reference revision conflicts and partial binding recovery. |
| [Document resume tests](../../aarha_local/tests/unit/brain/test_coordinator_document_resume.py) | A retry retains context and gets an appropriate fresh decision after a collision, without reusing the previous grant. |
| [Workspace effects tests](../../aarha_local/tests/integration/test_workspace_effects.py) | Test changed targets, collisions, BOM/newlines, links, root identity and crash gaps separately from conversational success. |
| [SafePaw diagnosis](../../aarha_local/tmp/phase10c-md-audit-20261103/findings.md) | Approvals were consumed, but no write was recorded. The retries went down a generic coding path and chat output claimed waiting. Preserve the original intent and require verified file and reference evidence. |
