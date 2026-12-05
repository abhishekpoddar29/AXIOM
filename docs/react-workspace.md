# React workspace

The React interface ports AARHA's conversation, composer, Markdown, approval and
trace presentation. AXIOM supplies its own project sidebar, burgundy theme and
connection to the existing runtime. The default container builds the UI with
Node and serves the compiled assets from FastAPI.

## Integration

1. The browser loads projects, chats, workspace access and the current chat
   from `/api/v1`. Each chat still uses its durable `?chat=...` URL.
2. HTTP commands submit messages, change project access, stop or resume a run,
   and send review decisions. Existing submission and review identities protect
   retries. The next-message model is captured when a message is submitted.
3. One server-sent event stream follows the selected chat. Opening or reconnecting
   sends a chat snapshot. During generation, the stream coalesces updates for
   the active turn. The final snapshot supplies the stored answer, review or
   failure. Browser navigation and disconnects leave execution with the runtime.
4. The review card displays the actual proposed SDK actions in order. Decisions
   go through the existing checkpoint, project revision and file freshness checks.

## Choose a project folder

In **New project**, choose **No folder** or **Browse Folder**. The Windows connector opens the native picker
at your signed-in account's Desktop. Navigate to a folder on a local drive or
use **New folder** in the dialog to create one. Creating the project records
that exact directory and starts in **Discussion only** mode. Use **Project access**
to change the folder or choose a read or write mode.

From the AXIOM directory in a Windows PowerShell terminal, create the shared
connector token once and start the connector:

```powershell
uv sync --locked
uv run python -c "import secrets; from dotenv import dotenv_values, set_key; p='.env'; set_key(p, 'AXIOM_WINDOWS_TOKEN', secrets.token_urlsafe(32), quote_mode='never') if not dotenv_values(p).get('AXIOM_WINDOWS_TOKEN') else None"
uv run python -m axiom.windows_connector
```

Keep that terminal running. In a second PowerShell terminal from the same
directory, rebuild the app. Use the override if you have older mounted projects:

```powershell
docker compose -f compose.yaml -f compose.projects.example.yaml up -d --build --wait axiom
```

For an installation with only connector-backed projects, the base
`docker compose up -d --build --wait axiom` is sufficient. The two processes
read the same private `.env` token. Docker Desktop reaches the connector on
`host.docker.internal:8788`; the Windows listener defaults to `127.0.0.1:8788`.
The project binding records a durable folder grant and identity. AXIOM keeps
the selected access mode, approval check, and file verification in its runtime.
The connector scopes operations to that local directory and supports individual
files up to 4 MiB. File operations need the connector running in the signed-in
Windows session.

## Delete a chat or project

Use the chat row menu and confirm **Delete chat**. Resolve queued, running,
paused or interrupted work first. Deletion hides the chat from active use as
soon as its durable marker commits. AXIOM then removes the transcript, retained
drafts and SDK checkpoint. A repeat request or process restart can finish
interrupted cleanup. Project file effects and reference bindings retain their
minimal verification metadata. Saved files belong to the project folder.

Select a project and use **Delete project** to remove it and every chat and SDK
checkpoint that belongs to it. Settle work in all of the project's chats first.
This also removes AXIOM's workspace binding, project references and file receipts
for that project. The Windows folder and its saved files are managed separately.
A repeated request or process restart can finish interrupted cleanup.

This update migrates the retained database to schema 4. To compare the interfaces
after updating, use the Gradio fallback from the **same image and schema**.

```powershell
$env:AXIOM_USE_GRADIO = '1'
docker compose -f compose.yaml -f compose.projects.example.yaml up -d --wait axiom
Remove-Item Env:AXIOM_USE_GRADIO
```

Repeat the Compose command with the override unset to return to React. Omit the
project override on installations that use the base Compose file only.

## Assistant voice

The `[personality]` block in `config.toml` controls the Jarvis-inspired delivery
style. Set `address_name` to the name AXIOM should use sparingly, `adaptive = false`
for a consistent baseline, or `enabled = false` for the baseline operational prompt
alone. Rebuild the container after editing the shipped config. Each accepted turn
captures its delivery instructions for queueing and resumption. Tone detection
runs locally and the same model request streams the answer and any provider-exposed
reasoning.

## Test the workspace

For the maintained app with the configured project mount:

```powershell
docker compose -f compose.yaml -f compose.projects.example.yaml up -d --build --wait axiom
```

Open [AXIOM](http://127.0.0.1:7860). Chat in the maintained app uses the configured
provider. For an isolated local preview with deterministic answers and separate data:

```powershell
uv sync --locked
npm.cmd --prefix ui ci
npm.cmd --prefix ui run build
uv run python tests/ui_preview.py --port 7861
```

Open [the offline preview](http://127.0.0.1:7861). Check the compact composer,
Enter and Shift+Enter, Markdown, scrolling and expanding the work trace. Resize
the window or zoom in and check that the composer and its send button remain visible.

In the running app, create a disposable project and check that **Browse Folder**
starts at Desktop. Use the dialog to create and select a test folder outside
the old mounts. Reload and confirm the selected path under **Project access**.
Choose **Review writes**, approve a disposable file save, and verify the file
appears in the selected subfolder. Choose **No folder** to revoke access.

In the maintained app, reopen an existing chat URL, switch chats during
streaming, queue a message, and verify Stop and Resume. In **Review writes**,
propose a disposable save, reload while it is paused, and check that the exact
proposal returns. Try Reject and Edit on separate proposals and check the file
and its receipt. Delete a disposable settled chat, reload its old URL, and
verify that the project file and reference still work.

To check project deletion, create a disposable project with two settled chats.
Keep their URLs, delete the project and reopen both URLs. Confirm unrelated chats
and the host folder are available. For voice, try a greeting, a debugging question
and a document review. Compare the delivery while checking that the work trace and
approval behavior still reflect the actual run.

Targeted offline Python checks:

```powershell
uv run pytest -q -m "not live" tests/test_windows_files.py tests/test_windows_connector.py tests/test_api.py tests/test_runtime.py tests/test_documents_and_coding.py
```
