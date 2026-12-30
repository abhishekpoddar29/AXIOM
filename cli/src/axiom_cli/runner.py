"""Hardened Docker runtime and host sidecar orchestration for AXIOM CLI."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from axiom_cli import (
    DEFAULT_CONTAINER_NAME,
    DEFAULT_IMAGE_REPO,
    DEFAULT_VOLUME,
)
from axiom_cli.store import LocalStore

SANDBOX_PORT = 8789
WINDOWS_PORT = 8788
SANDBOX_PYTHON_LOCAL = "axiom-check-python"
SANDBOX_WEB_LOCAL = "axiom-check-web"
DIRECT_DEEPSEEK_BASE = "https://api.deepseek.com"

_SLUG_RE = re.compile(r"[^a-z0-9-]+")


class RunnerError(RuntimeError):
    """Raised when Docker or local sidecar orchestration fails."""


@dataclass(frozen=True, slots=True)
class ProjectBinding:
    id: str
    host_path: Path
    container_path: str


def runtime_image_ref(tag: str, repo: str = DEFAULT_IMAGE_REPO) -> str:
    return f"{repo}/axiom:{tag}"


def sandbox_python_ref(tag: str, repo: str = DEFAULT_IMAGE_REPO) -> str:
    return f"{repo}/axiom-check-python:{tag}"


def sandbox_web_ref(tag: str, repo: str = DEFAULT_IMAGE_REPO) -> str:
    return f"{repo}/axiom-check-web:{tag}"


def ensure_docker() -> str:
    """Verify Docker CLI is installed and the daemon is reachable."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        raise RunnerError(
            "Docker was not found on PATH. Install Docker Desktop (or Docker Engine) and try again."
        )
    proc = subprocess.run(
        [docker_bin, "info", "--format", "{{.ServerVersion}}"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        hint = detail[-1] if detail else "daemon is not running"
        raise RunnerError(
            f"Docker is installed, but the Docker daemon is not running ({hint}). "
            "Start Docker Desktop and run `axiom up` again."
        )
    return docker_bin


def _docker_image_exists(docker_bin: str, ref: str) -> bool:
    proc = subprocess.run(
        [docker_bin, "image", "inspect", ref],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
    )
    return proc.returncode == 0


def _docker_pull(docker_bin: str, ref: str) -> None:
    proc = subprocess.run([docker_bin, "pull", ref], check=False)
    if proc.returncode != 0:
        raise RunnerError(
            f"Could not pull Docker image `{ref}`. Check your internet connection or image tag."
        )


def _docker_tag(docker_bin: str, source: str, target: str) -> None:
    proc = subprocess.run(
        [docker_bin, "tag", source, target],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        raise RunnerError(
            f"Could not tag Docker image `{source}` as `{target}`: {proc.stderr.strip()}"
        )


def ensure_images(
    docker_bin: str,
    tag: str,
    *,
    with_web_sandbox: bool = False,
    pull_always: bool = False,
    on_status: Callable[[str], None] | None = None,
) -> dict[str, str]:
    """Ensure the runtime and sandbox check images exist locally and carry expected local tags."""
    runtime_ref = runtime_image_ref(tag)
    py_remote = sandbox_python_ref(tag)
    web_remote = sandbox_web_ref(tag)

    def _say(msg: str) -> None:
        if on_status:
            on_status(msg)

    if pull_always or not _docker_image_exists(docker_bin, runtime_ref):
        _say(f"Pulling AXIOM runtime image ({runtime_ref})...")
        _docker_pull(docker_bin, runtime_ref)

    if pull_always or not _docker_image_exists(docker_bin, py_remote):
        _say(f"Pulling Python sandbox check image ({py_remote})...")
        _docker_pull(docker_bin, py_remote)
    _docker_tag(docker_bin, py_remote, SANDBOX_PYTHON_LOCAL)

    result = {
        "runtime": runtime_ref,
        "python_sandbox": py_remote,
    }

    if with_web_sandbox:
        if pull_always or not _docker_image_exists(docker_bin, web_remote):
            _say(f"Pulling Web/Playwright sandbox check image ({web_remote})...")
            _docker_pull(docker_bin, web_remote)
        _docker_tag(docker_bin, web_remote, SANDBOX_WEB_LOCAL)
        result["web_sandbox"] = web_remote

    return result


def resolve_project_bindings(project_dirs: list[str] | None) -> list[ProjectBinding]:
    """Validate host project directories and produce deterministic unique container slugs."""
    if not project_dirs:
        return []
    bindings: list[ProjectBinding] = []
    used_ids: set[str] = set()
    for raw in project_dirs:
        host_path = Path(raw).expanduser().resolve()
        if not host_path.is_dir():
            raise RunnerError(f"Project folder does not exist or is not a directory: {raw}")
        base_slug = _SLUG_RE.sub("-", host_path.name.lower()).strip("-") or "project"
        if base_slug.startswith("windows"):
            base_slug = f"proj-{base_slug}"
        slug = base_slug[:40]
        suffix = 2
        while slug in used_ids:
            slug = f"{base_slug[:34]}-{suffix}"
            suffix += 1
        used_ids.add(slug)
        bindings.append(
            ProjectBinding(
                id=slug,
                host_path=host_path,
                container_path=f"/projects/{slug}",
            )
        )
    return bindings


def _toml_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def write_runtime_config(
    store: LocalStore,
    bindings: list[ProjectBinding],
    *,
    address_name: str | None = None,
    enable_public_web: bool = False,
) -> Path:
    """Write a clean, beta-ready config.toml for the runtime container."""
    lines = [
        "# Generated by axiom-workspace CLI. Safe to regenerate on `axiom up`.",
        "[app]",
        'name = "AXIOM"',
        'host = "0.0.0.0"',
        "port = 7860",
        'default_model = "flash"',
        "",
        "[personality]",
        "enabled = true",
        "adaptive = true",
    ]
    if address_name and len(address_name.strip()) <= 64 and address_name.strip().isprintable():
        lines.append(f'address_name = "{_toml_escape(address_name.strip())}"')
    lines.extend(
        [
            "",
            "[memory]",
            "enabled = true",
            'extraction_model = "run_default"',
            "semantic_index = false",
            "briefing_limit = 8",
            "",
            "[provider]",
            f'api_base = "{DIRECT_DEEPSEEK_BASE}"',
            'api_key_env = "DEEPSEEK_API_KEY"',
            "",
            "[models.flash]",
            'label = "DeepSeek Flash"',
            'model = "deepseek/deepseek-flash"',
            "supports_vision = true",
            'thinking = "enabled"',
            'reasoning_effort = "high"',
            "",
            "[models.pro]",
            'label = "DeepSeek Pro"',
            'model = "deepseek/deepseek-v4-pro"',
            "supports_vision = false",
            'thinking = "enabled"',
            'reasoning_effort = "high"',
            "",
            "[mcp.serper]",
            "enabled = false",
            'transport = "stdio"',
            'command = "python"',
            'args = ["-m", "axiom.web_connector", "serper"]',
            'tools = ["web_search_tool", "news_tool"]',
            "connect_timeout_seconds = 12",
            "",
            "[mcp.public-web]",
            f"enabled = {'true' if enable_public_web else 'false'}",
            'transport = "stdio"',
            'command = "python"',
            'args = ["-m", "axiom.web_connector", "public"]',
            'tools = ["web_scraper_tool", "weather_tool"]',
            "connect_timeout_seconds = 12",
            "",
            "[windows_connector]",
            f'url = "http://host.docker.internal:{WINDOWS_PORT}"',
            "",
            "[sandbox]",
            f'url = "http://host.docker.internal:{SANDBOX_PORT}"',
            f'python_image = "{SANDBOX_PYTHON_LOCAL}"',
            f'web_image = "{SANDBOX_WEB_LOCAL}"',
            "timeout_seconds = 120",
        ]
    )
    for item in bindings:
        lines.extend(
            [
                "",
                "[[projects]]",
                f'id = "{_toml_escape(item.id)}"',
                f'host_path = "{_toml_escape(str(item.host_path))}"',
                f'container_path = "{_toml_escape(item.container_path)}"',
            ]
        )

    config_path = store.home / "runtime-config.toml"
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return config_path


def _sidecar_health(port: int, token: str) -> bool:
    try:
        with httpx.Client(timeout=2.0) as client:
            resp = client.post(
                f"http://127.0.0.1:{port}/v1/health",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                content=b"{}",
            )
            return resp.status_code == 200
    except httpx.HTTPError:
        return False


def _runner_python_env(extra: dict[str, str]) -> dict[str, str]:
    env = dict(os.environ)
    env.update(extra)
    # In editable source checkouts (before wheel build), add AXIOM/src if needed so
    # `python -m axiom.sandbox_runner` and `axiom.windows_connector` resolve cleanly.
    repo_src = Path(__file__).resolve().parents[3] / "src"
    if (repo_src / "axiom" / "sandbox_runner.py").is_file():
        existing = env.get("PYTHONPATH", "")
        parts = [str(repo_src)] + ([existing] if existing else [])
        env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def _spawn_sidecar(
    module: str,
    port: int,
    token_env: str,
    token: str,
    log_path: Path,
) -> subprocess.Popen[bytes]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = log_path.open("ab")
    cmd = [sys.executable, "-m", module, "--host", "127.0.0.1", "--port", str(port)]
    env = _runner_python_env({token_env: token})
    base_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": log_file,
        "stderr": log_file,
        "close_fds": True,
        "env": env,
    }
    try:
        if os.name == "nt":
            # Do NOT combine DETACHED_PROCESS with CREATE_NO_WINDOW (MSDN marks them mutually exclusive).
            base_flags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
            breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
            try:
                return subprocess.Popen(cmd, creationflags=base_flags | breakaway, **base_kwargs)
            except OSError:
                return subprocess.Popen(cmd, creationflags=base_flags, **base_kwargs)
        return subprocess.Popen(cmd, start_new_session=True, **base_kwargs)
    finally:
        log_file.close()


def _wait_sidecar(
    port: int,
    token: str,
    *,
    proc: subprocess.Popen[bytes] | None = None,
    timeout: float = 25.0,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _sidecar_health(port, token):
            return True
        if proc is not None and proc.poll() is not None:
            return False
        time.sleep(0.35)
    return False


def start_sidecars(
    store: LocalStore,
    tokens: dict[str, str],
    *,
    is_windows: bool | None = None,
    on_status: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Ensure local loopback sidecars (sandbox runner + Windows connector on Windows) are running."""
    win = (os.name == "nt") if is_windows is None else is_windows
    logs_dir = store.home / "logs"
    state = store.load_sidecars()
    status: dict[str, Any] = {"sandbox": False, "windows": False if win else None}

    if _sidecar_health(SANDBOX_PORT, tokens["sandbox_token"]):
        status["sandbox"] = True
    else:
        if on_status:
            on_status("Starting local Docker sandbox runner (127.0.0.1:8789)...")
        proc = _spawn_sidecar(
            "axiom.sandbox_runner",
            SANDBOX_PORT,
            "AXIOM_SANDBOX_TOKEN",
            tokens["sandbox_token"],
            logs_dir / "sandbox_runner.log",
        )
        state["sandbox_pid"] = proc.pid
        if _wait_sidecar(SANDBOX_PORT, tokens["sandbox_token"], proc=proc, timeout=25.0):
            status["sandbox"] = True

    if win:
        if _sidecar_health(WINDOWS_PORT, tokens["windows_token"]):
            status["windows"] = True
        else:
            if on_status:
                on_status("Starting Windows folder connector (127.0.0.1:8788)...")
            proc = _spawn_sidecar(
                "axiom.windows_connector",
                WINDOWS_PORT,
                "AXIOM_WINDOWS_TOKEN",
                tokens["windows_token"],
                logs_dir / "windows_connector.log",
            )
            state["windows_pid"] = proc.pid
            if _wait_sidecar(WINDOWS_PORT, tokens["windows_token"], proc=proc, timeout=25.0):
                status["windows"] = True

    store.save_sidecars(state)
    return status


def _terminate_pid(pid: int) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def stop_sidecars(store: LocalStore) -> None:
    state = store.load_sidecars()
    for key in ("sandbox_pid", "windows_pid"):
        pid = state.get(key)
        if isinstance(pid, int):
            _terminate_pid(pid)
    store.save_sidecars({})


def build_docker_run_command(
    *,
    docker_bin: str,
    image_ref: str,
    port: int,
    config_path: Path,
    bindings: list[ProjectBinding],
    auth_mode: str,
    gateway_url: str,
    api_key: str,
    sandbox_token: str | None = None,
    windows_token: str | None = None,
    local_token: str | None = None,
    container_name: str = DEFAULT_CONTAINER_NAME,
    volume_name: str = DEFAULT_VOLUME,
    base_env: dict[str, str] | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Build hardened `docker run` argv + subprocess env without putting secrets on argv."""
    env = dict(os.environ if base_env is None else base_env)

    argv = [
        docker_bin,
        "run",
        "-d",
        "--name",
        container_name,
        "--init",
        "--user",
        "10001:10001",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,mode=1777",
        *(
            ["--add-host", "host.docker.internal:host-gateway"]
            if sys.platform.startswith("linux")
            else []
        ),
        "-p",
        f"127.0.0.1:{port}:7860",
        "-v",
        f"{volume_name}:/data",
        "-v",
        f"{config_path}:/app/config.toml:ro",
    ]

    for item in bindings:
        argv.extend(["-v", f"{item.host_path}:{item.container_path}:rw"])

    # Non-secret configuration flags
    argv.extend(
        [
            "-e",
            "AXIOM_CONFIG=/app/config.toml",
            "-e",
            "AXIOM_DATA_DIR=/data",
            "-e",
            "AXIOM_HOST=0.0.0.0",
            "-e",
            "AXIOM_PORT=7860",
            "-e",
            "AXIOM_MEMORY_ENABLED=true",
            "-e",
            f"AXIOM_AUTH_MODE={auth_mode}",
            "-e",
            "LANGSMITH_TRACING=false",
            "-e",
            "ANONYMIZED_TELEMETRY=false",
            "-e",
            "LITELLM_LOCAL_MODEL_COST_MAP=True",
            "-e",
            "DO_NOT_TRACK=1",
        ]
    )

    if auth_mode == "hosted":
        clean_gw = gateway_url.rstrip("/")
        argv.extend(
            [
                "-e",
                f"AXIOM_API_BASE={clean_gw}",
                "-e",
                f"AXIOM_GATEWAY_URL={clean_gw}",
                # Pass secret name only — Docker reads value from subprocess env (hidden from `ps`).
                "-e",
                "AXIOM_API_KEY",
            ]
        )
        env["AXIOM_API_KEY"] = api_key
    else:
        argv.extend(
            [
                "-e",
                f"AXIOM_API_BASE={DIRECT_DEEPSEEK_BASE}",
                "-e",
                "DEEPSEEK_API_KEY",
            ]
        )
        env["DEEPSEEK_API_KEY"] = api_key

    if sandbox_token:
        argv.extend(
            [
                "-e",
                f"AXIOM_SANDBOX_URL=http://host.docker.internal:{SANDBOX_PORT}",
                "-e",
                "AXIOM_SANDBOX_TOKEN",
            ]
        )
        env["AXIOM_SANDBOX_TOKEN"] = sandbox_token

    if windows_token:
        argv.extend(
            [
                "-e",
                f"AXIOM_WINDOWS_URL=http://host.docker.internal:{WINDOWS_PORT}",
                "-e",
                "AXIOM_WINDOWS_TOKEN",
            ]
        )
        env["AXIOM_WINDOWS_TOKEN"] = windows_token

    if local_token:
        argv.extend(["-e", "AXIOM_LOCAL_TOKEN"])
        env["AXIOM_LOCAL_TOKEN"] = local_token

    argv.append(image_ref)
    return argv, env


def _sidecar_cleanup_all(port: int, token: str) -> bool:
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                f"http://127.0.0.1:{port}/v1/cleanup_all",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                content=b"{}",
            )
            return resp.status_code == 200
    except httpx.HTTPError:
        return False


def _cleanup_managed_sandboxes(docker_bin: str) -> None:
    """Remove any orphaned AXIOM-managed sandbox check containers on shutdown."""
    proc = subprocess.run(
        [docker_bin, "ps", "-aq", "--filter", "label=io.axiom.managed=true"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc.returncode != 0:
        return
    ids = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if ids:
        subprocess.run(
            [docker_bin, "rm", "-f", *ids],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=False,
        )


def _remove_container_if_exists(docker_bin: str, container_name: str = DEFAULT_CONTAINER_NAME) -> None:
    subprocess.run(
        [docker_bin, "rm", "-f", container_name],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def _container_state(docker_bin: str, container_name: str = DEFAULT_CONTAINER_NAME) -> str | None:
    proc = subprocess.run(
        [docker_bin, "inspect", "-f", "{{.State.Status}}", container_name],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def _container_logs(docker_bin: str, container_name: str = DEFAULT_CONTAINER_NAME) -> str:
    proc = subprocess.run(
        [docker_bin, "logs", "--tail", "30", container_name],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return (proc.stdout + "\n" + proc.stderr).strip()


def wait_for_axiom_health(
    docker_bin: str,
    port: int,
    *,
    container_name: str = DEFAULT_CONTAINER_NAME,
    timeout: float = 45.0,
) -> None:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/healthz"
    with httpx.Client(timeout=2.0) as client:
        while time.monotonic() < deadline:
            try:
                resp = client.get(url)
                if resp.status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            state = _container_state(docker_bin, container_name)
            if state in {"exited", "dead"}:
                logs = _container_logs(docker_bin, container_name)
                raise RunnerError(f"AXIOM container exited unexpectedly.\n{logs}")
            time.sleep(0.5)
    logs = _container_logs(docker_bin, container_name)
    raise RunnerError(f"Timed out waiting for AXIOM on {url}.\n{logs}")


def start_runtime(
    store: LocalStore,
    *,
    port: int,
    tag: str,
    auth_mode: str,
    gateway_url: str,
    api_key: str,
    project_dirs: list[str] | None = None,
    with_web_sandbox: bool = False,
    enable_public_web: bool = False,
    enable_sidecars: bool = True,
    pull_always: bool = False,
    on_status: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Pull images if needed, launch host sidecars, start hardened AXIOM container, wait healthy."""
    docker_bin = ensure_docker()
    bindings = resolve_project_bindings(project_dirs)
    ensure_images(
        docker_bin,
        tag,
        with_web_sandbox=with_web_sandbox,
        pull_always=pull_always,
        on_status=on_status,
    )

    tokens = store.ensure_loopback_tokens()
    sidecars: dict[str, Any] = {"sandbox": False, "windows": None}
    if enable_sidecars:
        sidecars = start_sidecars(store, tokens, on_status=on_status)

    cfg = store.load_config()
    config_path = write_runtime_config(
        store,
        bindings,
        address_name=cfg.get("handle"),
        enable_public_web=enable_public_web,
    )

    _remove_container_if_exists(docker_bin)
    if not (sidecars.get("sandbox") and _sidecar_cleanup_all(SANDBOX_PORT, tokens["sandbox_token"])):
        _cleanup_managed_sandboxes(docker_bin)
    local_token = secrets.token_urlsafe(32)

    argv, env = build_docker_run_command(
        docker_bin=docker_bin,
        image_ref=runtime_image_ref(tag),
        port=port,
        config_path=config_path,
        bindings=bindings,
        auth_mode=auth_mode,
        gateway_url=gateway_url,
        api_key=api_key,
        sandbox_token=tokens["sandbox_token"] if enable_sidecars else None,
        windows_token=tokens["windows_token"] if (enable_sidecars and os.name == "nt") else None,
        local_token=local_token,
    )

    if on_status:
        on_status(f"Starting AXIOM container on http://127.0.0.1:{port} ...")
    proc = subprocess.run(argv, env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RunnerError(f"Failed to start AXIOM container:\n{(proc.stderr or proc.stdout).strip()}")

    wait_for_axiom_health(docker_bin, port)
    base_url = f"http://127.0.0.1:{port}"
    return {
        "url": base_url,
        "open_url": f"{base_url}/?token={local_token}",
        "container": DEFAULT_CONTAINER_NAME,
        "image": runtime_image_ref(tag),
        "sidecars": sidecars,
        "projects": [b.id for b in bindings],
    }


def stop_runtime(store: LocalStore) -> bool:
    """Stop AXIOM container (preserving data volume), orphan sandboxes, and host sidecars."""
    docker_bin = shutil.which("docker")
    stopped = False
    if docker_bin and _container_state(docker_bin) is not None:
        subprocess.run(
            [docker_bin, "stop", "-t", "15", DEFAULT_CONTAINER_NAME],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        _remove_container_if_exists(docker_bin)
        stopped = True
    if docker_bin:
        _cleanup_managed_sandboxes(docker_bin)
    stop_sidecars(store)
    return stopped


def runtime_status(store: LocalStore, port: int) -> dict[str, Any]:
    """Return live status of Docker daemon, AXIOM container, HTTP health, and local sidecars."""
    docker_bin = shutil.which("docker")
    container_state = _container_state(docker_bin) if docker_bin else None
    http_ok = False
    try:
        with httpx.Client(timeout=2.0) as client:
            http_ok = client.get(f"http://127.0.0.1:{port}/healthz").status_code == 200
    except httpx.HTTPError:
        http_ok = False

    tokens = store.ensure_loopback_tokens()
    sandbox_ok = _sidecar_health(SANDBOX_PORT, tokens["sandbox_token"])
    windows_ok = _sidecar_health(WINDOWS_PORT, tokens["windows_token"]) if os.name == "nt" else None
    return {
        "docker_installed": bool(docker_bin),
        "container_state": container_state or "stopped",
        "url": f"http://127.0.0.1:{port}",
        "healthy": http_ok,
        "sandbox_runner": sandbox_ok,
        "windows_connector": windows_ok,
    }
