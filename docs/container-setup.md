# AXIOM application container

Updated 9 November 2026, Asia/Kolkata. The base service runs durable project chat. Phase 2 adds opt-in project mounts and file reviews. See the [Phase 2 setup](phase-2-design.md) and [compatibility evidence](compatibility.md).

Run the following PowerShell commands from the AXIOM repository. Docker Desktop must be running with Linux containers and Docker Compose available.

## Build and start

```powershell
docker compose config --quiet
docker compose build axiom
docker compose up -d --wait axiom
docker compose ps
```

Open [AXIOM](http://127.0.0.1:7860/) for the Gradio chat and setup diagnostics. The application listens on `0.0.0.0:7860` inside its Linux container; Compose publishes it on the Windows host's `127.0.0.1` only. Gradio sharing, analytics and Gradio MCP-server exposure remain disabled.

Initial Gradio imports can be slow during simultaneous image builds/tests. The image allows a 180-second health startup grace; `--wait` returns once the service is healthy. Inspect logs if readiness does not arrive.

A provider key is unnecessary for startup diagnostics and offline tests. Live chat requires `DEEPSEEK_API_KEY` through the launching process environment or a private repository-root `.env` file based on `.env.example`; Compose passes that variable explicitly at runtime. Recreate the application container after changing its environment. Keep credentials out of build arguments, the image, source control and logs. Configuration validation must not print their values.

## Use and recover a chat

Create a project, or keep the chat projectless, then create a chat and submit text. To access a host folder, declare the mount and apply it in **Project access**. Flash/Pro applies to the next submitted message. Already queued, active and resumed runs retain their captured model/configuration.

Bookmark the `?chat=<id>` URL to reopen the conversation. Closing or reloading the page leaves an application-owned task running while Python stays up. Messages in one chat queue; separate chats can run concurrently.

Stop requests cancellation of the actual task and records unfinished work. Resume continues that interrupted run while later requests wait. Use the Phase 2 review controls for a pending SDK action. After restart, the runtime recovers checkpointed results and reconciles recorded effects. Uncertain in-flight work may need explicit continuation with the original runtime and model configuration.

The chat accepts text input. SDK scratch stays in checkpointed state. The separate `/project/` route reaches the declared folder under its selected access mode. See the [Phase 2 design](phase-2-design.md) for ownership and recovery rules.

## Health, diagnostics and logs

```powershell
Invoke-RestMethod http://127.0.0.1:7860/healthz
Invoke-RestMethod http://127.0.0.1:7860/diagnostics
docker compose exec -T axiom python -m axiom doctor --json
docker compose logs --tail 100 axiom
```

`/healthz` checks the local foundation and whether the runtime is open. `/diagnostics` exposes the sanitized startup snapshot. `doctor --json` reruns the local package, SQLite and data-directory probes. These checks report credential presence and make zero model requests.

For continuously followed logs, use `docker compose logs -f axiom`; press Ctrl+C to stop following them. Review output before sharing it, because later application logs may contain task information.

## Stop, restart and replace

Stop while retaining the container and data:

```powershell
docker compose stop axiom
docker compose start axiom
docker compose ps
```

Rebuild and recreate after code, dependencies or configuration change:

```powershell
docker compose build axiom
docker compose up -d --force-recreate --wait axiom
docker compose ps
Invoke-RestMethod http://127.0.0.1:7860/healthz
```

To remove the stopped service/network while retaining persistent data:

```powershell
docker compose down
```

The `axiom_data` named data volume is retained by these commands. Do not add the volume-removal option to an ordinary restart/update. Deleting that volume is a separate destructive reset and is not part of these instructions. Use one application writer for a data directory; do not run a second application instance against the live volume for testing.

The application holds an OS file lease before opening `axiom.sqlite3` and its official saver. A competing writer using that directory fails clearly. Rebuilding retains identities, sources and compatible checkpoints; it does not make an old unfinished run compatible with changed runtime code/configuration. Reconcile that work explicitly if Resume reports incompatibility.

## Runtime configuration and persistent data

| Setting | Container value / role |
|---|---|
| `AXIOM_CONFIG` | `/app/config.toml`, non-secret application defaults. |
| `AXIOM_DATA_DIR` | `/data`, the persistent named-volume mount. |
| `AXIOM_HOST` | `0.0.0.0`, the container listener. |
| `AXIOM_PORT` | `7860`, published only on host loopback by default. |
| `DEEPSEEK_API_KEY` | Optional for diagnostics; required only when invoking the configured provider. |

Persist the whole data directory, including SQLite databases and their WAL/SHM companions, managed artifacts and later candidates. Container replacement is not a database backup. A live raw copy of an individual SQLite file is not a consistent backup procedure; use an appropriate SQLite backup or stop the writer before copying the retained data.

Dependencies are installed from AXIOM's resolver-generated `uv.lock`. The application image targets Python 3.12 on Linux and runs as UID/GID `10001:10001`; a successful Windows dependency solve is not a Linux import test. Runtime data, credentials, local environments and unrelated project files must remain outside the image build context through `.dockerignore`.

## Host/container capability map

| Resource | Where it runs | Connection / boundary |
|---|---|---|
| AXIOM portable core | Linux application container | Gradio and health endpoints published on Windows loopback. |
| SQLite and managed artifacts | Named volume mounted at `/data` | Retained across ordinary replacement; one application writer. |
| Selected project files | Explicit Windows-host bind mount into Linux | Persist both host root and container mount path. Typing a Windows path in a UI does not grant a mount. |
| Windows-MCP, later Phase 4 | Signed-in Windows desktop host, own environment | Requires an explicitly configured reachable MCP transport. Linux cannot launch Windows desktop automation as its own stdio child. |
| Playwright MCP, later Phase 4 | Managed process/service with an owned browser profile | Use an address reachable from that process. A Compose service would use its service name and a separate profile volume. |
| Generated-code checks, later Phase 6 | Separate owned check containers | Require an explicit trusted Docker-control connector; the application has no Docker socket and no privileged Docker-in-Docker. |

For later host endpoints, Docker Desktop provides `host.docker.internal`; verify the actual listener binding, firewall and access controls before connecting. Container `localhost` points to that container, not the Windows desktop. A hostname in configuration is not proof of a working integration.

Configure the Windows source and Linux target in both the Compose override and `config.toml`, then rebuild and recreate the service. Keep application source, runtime data and the selected project in separate directories. Verify file identity, junction behavior and host readback using the [Phase 2 mount checklist](phase-2-design.md).

## Offline checks and verification status

Build and run the isolated test image:

```powershell
docker compose --profile test run --build --rm axiom-test
```

The `axiom-test` service builds the Dockerfile's `test` target, including development/test dependencies. It uses temporary `/data`, mounts only the harmless fixture project read-only at `/fixture-project`, and receives no provider key. It does not mount the live `axiom_data` volume. Observed results belong in [compatibility.md](compatibility.md); the presence of the test target is not a pass.

The 6 November Phase 0 verification passed build/startup, orderly stop/start, a harmless fixture mount and checkpoint readback after recreation (`22 passed, 2 skipped` in its Linux suite). Those image identities/results remain historical in [compatibility.md](compatibility.md#verification-record).

The Phase 1 image passed its final Linux suite (`60 passed, 4 skipped`), real-browser Flash chat, retained-record/checkpoint readback after container replacement and Pro continuation in the same chat. Windows reported `61 passed, 3 skipped`; Node-only projection checks ran there. The service was left healthy. Exact identities, live results and verification limits are in [the Phase 1 status](compatibility.md#phase-1-status--7-november-2026). Later browser/desktop, derived-memory and generated-code capabilities remain in their owning phases.
