# AXIOM UI acceptance: checks for the user

Prepared 8 November 2026. These checks are intentionally left for you. The agent checks only the coded regression cases for this change; it does not complete browser or visual acceptance on your behalf.

## Start the offline fixture

From the AXIOM folder, run:

```powershell
uv run python tests/ui_preview.py --port 7861
```

Open [the offline workspace](http://127.0.0.1:7861). The fixture never loads `.env`, removes the provider key from its own process and injects a deterministic model. It emits reasoning, uses the SDK's private checkpointed scratch tool and returns a fixture answer. Its usage numbers are test data. Data is isolated under `.data/ui-preview`, separate from the maintained application's volume. Stop it with Ctrl+C when done.

## Visual and interaction checklist

| Check | Steps | Expected result |
|---|---|---|
| Burgundy theme | Open the fixture at a desktop window size. | Dark warm surfaces, primary accent `#7A1C1C`, readable text, visible keyboard focus and no orbital loading animation. |
| Workspace | Create a project, expand New chat, create a chat and reopen it from the left list. Also try No project. | Chat title/project share a thin header; the compact composer sits at the bottom and the conversation occupies the remaining height. Activity starts closed. |
| First request | Send any text. | An accepted request gets a work row promptly. Queued/Working status is visible. Provider-exposed reasoning appears inside the expandable row as the fixture emits chunks. |
| Trace/answer separation | Allow the fixture to finish; expand Worked for. | Reasoning and observed tool events stay inside the trace; the answer is separate. Duration reflects execution, not a percentage. |
| Collapse preference | During a new request, expand/collapse the trace and wait through several updates. | Updates respect your choice. Closing the trace does not stop the run. Untouched pending rows may close on completion through native Gradio behavior. |
| Queue stability | While reasoning is streaming, send another request and collapse its queued trace. | The second request waits. Its trace does not reset when the first answer starts appearing or tools finish. |
| Stop and Resume | Stop a running fixture, then Resume when offered. | Work stops; Resume is unavailable while cancellation drains. Resume continues the original run; later queued work waits. |
| Captured model | Start with Flash, then change Next message to Pro during execution. Submit another message. | The current work keeps Flash. The next request captures Pro. Activity shows the captured model of the selected run. |
| Activity inspection | Open the right sidebar and select different work entries. | State, safe outcome details and recorded usage match the selected run. The selection is preserved across polling; diagnostics stay collapsed. |
| Draft and navigation | Type a draft, switch chats quickly and send another request. Reload a saved chat URL. | Delayed replies do not repaint another chat. An acknowledgement does not erase a newer draft. The durable URL opens the correct conversation. Per-chat draft persistence is not promised. |
| Reading and scrolling | Generate multiple requests, scroll upward while a later answer streams and expand an older trace. | Reading older content is not repeatedly pulled to the bottom; the composer stays available. |
| Keyboard | Type a message and press Enter. Then type a draft using Shift+Enter. Navigate with Tab/Shift+Tab and operate disclosure controls. | Enter submits once; Shift+Enter adds a line without submitting. Longer drafts grow up to four lines. Focus is visible and essential actions are reachable. |
| Compact controls | Inspect the bottom row while idle, running and interrupted. | Model selection stays compact instead of filling the row; Send/Stop/Resume remain reachable. No unused upload buttons appear yet. |
| Narrow layout | Use browser responsive mode at 390 and 320 pixels, or the fixture-only links below. | Sidebars remain operable, text wraps and the message field/actions remain reachable without horizontal clipping. |
| Untrusted text | Use a project/chat title such as `<b>plain title</b>` and a message containing `<script>alert(1)</script>`. | Titles remain plain text; message text cannot execute script. The fixture does not echo arbitrary input as reasoning; native sanitizer configuration is covered by coded tests. |

Fixture-only narrow-view links: [390 pixels](http://127.0.0.1:7861/_preview/narrow?width=390) and [320 pixels](http://127.0.0.1:7861/_preview/narrow?width=320). To inspect a specific chat, append `&chat=<its-chat-id>` to either URL. These helper routes exist only in `tests/ui_preview.py`, not the production application.

## Restart persistence

1. Complete a fixture request and copy its chat URL.
2. Stop the fixture process with Ctrl+C.
3. Run the same fixture command again and reopen that URL.
4. Confirm the same completed answer and expandable trace return without waiting for generation or creating a second run.

Also try stopping the process during an active request, restarting and using Resume. An uncheckpointed partial trace can be missing after abrupt process failure; the application should identify unfinished work accurately rather than claim completion.

## Broader coded tests and Docker checks

These are supplied for you to run; live/provider tests are explicitly excluded:

```powershell
$env:AXIOM_RUN_LIVE = "0"
uv run pytest -q -m "not live"
uv run ruff check src tests
uv run ruff format --check src tests
docker compose --profile test run --build --rm axiom-test python -m pytest -q -m "not live" -o cache_dir=/tmp/pytest-cache
```

Docker Desktop must be running in Linux-container mode for the last command. The isolated test service has an empty provider key and its own temporary data. The application lifecycle test checks that packaged `ui.css` can be loaded in the container.

After acceptance, rebuild/start the maintained application when you want the new interface there:

```powershell
docker compose up -d --build --wait axiom
```

The maintained application uses your existing configuration, volume and provider credentials. Use the offline fixture above for no-cost UI acceptance; sending messages in the maintained application uses its configured provider.

## Result record

- [ ] Desktop appearance and composer placement accepted.
- [ ] Work-trace streaming, expansion and final-answer separation accepted.
- [ ] Queue, Stop/Resume and model-capture behavior accepted in the browser.
- [ ] Activity, navigation, drafts and durable chat URLs accepted.
- [ ] Keyboard, scrolling, 390-pixel and 320-pixel layouts accepted.
- [ ] Restart persistence accepted.
- [ ] Broader coded suite/container checks completed.
