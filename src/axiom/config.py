"""Validate non-secret configuration; importing this module does not load files."""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import MappingProxyType
from urllib.parse import urlparse, urlsplit

from axiom._fs_guard import default_data_dir as _default_data_dir
from axiom.desktop import WINDOWS_TOOLS
from axiom.personality import PersonalityProfile

HOSTED_KEY_PREFIX = "axm_"
AUTH_MODES = frozenset({"local", "byok", "hosted"})


class ConfigError(ValueError):
    """A configuration value cannot be used safely or unambiguously."""


@dataclass(frozen=True)
class ModelConfig:
    key: str
    label: str
    model: str
    supports_vision: bool
    thinking: str = "enabled"
    reasoning_effort: str = "high"


@dataclass(frozen=True)
class MCPConfig:
    key: str
    enabled: bool
    transport: str
    url: str | None = None
    command: str | None = None
    args: tuple[str, ...] = ()
    cwd: str | None = None
    env: tuple[tuple[str, str], ...] = ()
    bearer_token_env: str | None = None
    tools: tuple[str, ...] = ()
    connect_timeout_seconds: float = 5.0
    call_timeout_seconds: float = 30.0

    def tool_name(self, upstream: str) -> str:
        return f"{self.namespace}_{upstream}"

    @property
    def namespace(self) -> str:
        return f"mcp-{self.key}"


@dataclass(frozen=True)
class ProjectMount:
    id: str
    host_path: str
    container_path: str


@dataclass(frozen=True)
class WindowsConnectorConfig:
    url: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class SandboxConfig:
    url: str
    token: str = field(repr=False)
    python_image: str = "axiom-check-python"
    web_image: str = "axiom-check-web"
    timeout_seconds: float = 120.0


@dataclass(frozen=True)
class MemoryConfig:
    enabled: bool = False
    extraction_model: str = "run_default"
    semantic_index: bool = False
    briefing_limit: int = 8


@dataclass(frozen=True)
class Settings:
    name: str
    host: str
    port: int
    data_dir: Path
    config_path: Path
    default_model: str
    api_base: str
    api_key_env: str
    models: Mapping[str, ModelConfig]
    mcp_servers: tuple[MCPConfig, ...] = ()
    project_mounts: tuple[ProjectMount, ...] = ()
    personality: PersonalityProfile = PersonalityProfile()
    windows_connector: WindowsConnectorConfig | None = None
    memory: MemoryConfig = MemoryConfig()
    sandbox: SandboxConfig | None = None
    gateway_url: str | None = None
    auth_mode: str = "local"
    direct_api_base: str = "https://api.deepseek.com"


def _table(value: object, name: str) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a TOML table.")
    return value


def _string(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name} must be a non-empty string.")
    return value.strip()


def _boolean(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise ConfigError(f"{name} must be true or false.")
    return value


def google_token_file(data_dir: Path) -> Path:
    return data_dir / "google" / "credentials.json"


def byok_key_file(data_dir: Path) -> Path:
    return data_dir / "credentials" / "byok.key"


def read_byok_key(data_dir: Path) -> str:
    try:
        raw = byok_key_file(data_dir).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return raw if raw and raw.isprintable() and not any(c.isspace() for c in raw) else ""


def mask_api_key(key: str) -> str:
    if len(key) <= 6:
        return "••••"
    prefix = key[:3] if "-" in key[:5] else ""
    return f"{prefix}••••{key[-4:]}"


def resolve_api_key(
    settings: Settings, *, environ: Mapping[str, str] | None = None
) -> tuple[str, str]:
    """Resolve active credential: local UI BYOK file > AXIOM_API_KEY > provider.api_key_env."""
    if byok := read_byok_key(settings.data_dir):
        return byok, "BYOK_LOCAL"
    env = os.environ if environ is None else environ
    override = env.get("AXIOM_API_KEY", "").strip()
    if override:
        return override, "AXIOM_API_KEY"
    return env.get(settings.api_key_env, "").strip(), settings.api_key_env


def _http_base_url(value: object, name: str) -> str:
    url = _string(value, name)
    parsed = urlparse(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ConfigError(f"{name} must be an HTTP(S) URL without credentials.")
    return url.rstrip("/")


def _env_name(value: object, name: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ConfigError(f"{name} must be an environment variable name.")
    return value


def _mcp_server(key: str, value: object, config_dir: Path) -> MCPConfig:
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", key):
        raise ConfigError(
            "MCP server IDs must start with a lowercase letter and use lowercase letters, digits or hyphens."
        )
    name = f"mcp.{key}"
    item = _table(value, name)
    enabled = _boolean(item.get("enabled", False), f"{name}.enabled")
    transport = _string(item.get("transport"), f"{name}.transport")
    fields = {
        "streamable_http": {"url", "bearer_token_env"},
        "stdio": {"command", "args", "cwd", "env"},
    }
    if transport not in fields:
        raise ConfigError(f"{name}.transport must be streamable_http or stdio.")
    common = {"enabled", "transport", "tools", "connect_timeout_seconds", "call_timeout_seconds"}
    if set(item) - common - fields[transport]:
        raise ConfigError(f"{name} has unsupported settings for its transport.")

    tools = item.get("tools", [])
    if not isinstance(tools, list) or any(
        not isinstance(tool, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]+", tool)
        or len(f"mcp-{key}_{tool}") > 64
        for tool in tools
    ):
        raise ConfigError(
            f"{name}.tools must list valid MCP tool names that fit the model namespace."
        )
    if len(tools) != len(set(tools)) or (enabled and not tools):
        raise ConfigError(
            f"{name}.tools must be unique and include at least one tool when enabled."
        )

    options = {}
    for field_name, default in (("connect_timeout_seconds", 5.0), ("call_timeout_seconds", 30.0)):
        timeout = item.get(field_name, default)
        if type(timeout) not in {int, float} or not 0 < timeout <= 3600:
            raise ConfigError(
                f"{name}.{field_name} must be between 0 and 3600 seconds, excluding 0."
            )
        options[field_name] = float(timeout)

    if transport == "streamable_http":
        url = _string(item.get("url"), f"{name}.url")
        try:
            parsed = urlsplit(url)
            valid = (
                parsed.scheme in {"http", "https"}
                and parsed.hostname
                and parsed.username is None
                and parsed.port != 0
                and not any(char.isspace() or ord(char) < 32 for char in url)
                and not any(char in url for char in "?#\\")
            )
        except ValueError:
            valid = False
        if not valid:
            raise ConfigError(
                f"{name}.url must be an HTTP(S) endpoint without credentials, query or fragment."
            )
        options["url"] = parsed.geturl()
        if "bearer_token_env" in item:
            options["bearer_token_env"] = _env_name(
                item["bearer_token_env"], f"{name}.bearer_token_env"
            )
    else:
        command = _string(item.get("command"), f"{name}.command")
        args = item.get("args", [])
        if (
            not command.isprintable()
            or not isinstance(args, list)
            or any(not isinstance(arg, str) or "\0" in arg for arg in args)
        ):
            raise ConfigError(
                f"{name} must give an executable command and an array of string arguments."
            )
        options.update(command=command, args=tuple(args))
        if "cwd" in item:
            cwd = _string(item["cwd"], f"{name}.cwd")
            if not cwd.isprintable():
                raise ConfigError(f"{name}.cwd must be a directory path.")
            options["cwd"] = str(config_dir / cwd)
        env = _table(item.get("env", {}), f"{name}.env")
        options["env"] = tuple(
            sorted(
                (_env_name(child, f"{name}.env key"), _env_name(parent, f"{name}.env value"))
                for child, parent in env.items()
            )
        )
    if key == "windows" and enabled:
        if (
            transport != "streamable_http"
            or options.get("bearer_token_env") != "AXIOM_WINDOWS_MCP_TOKEN"
        ):
            raise ConfigError(f"{name} requires Streamable HTTP and AXIOM_WINDOWS_MCP_TOKEN.")
        if not WINDOWS_TOOLS.issuperset(tools):
            raise ConfigError(f"{name}.tools is limited to AXIOM's scoped Windows host tools.")
    return MCPConfig(key, enabled, transport, tools=tuple(sorted(tools)), **options)


def load_settings(
    config_path: str | Path | None = None, *, environ: Mapping[str, str] | None = None
) -> Settings:
    """Load TOML plus explicit environment overrides, without creating paths/connections."""
    env = os.environ if environ is None else environ
    path = Path(config_path or env.get("AXIOM_CONFIG", "config.toml")).expanduser().resolve()
    try:
        with path.open("rb") as stream:
            raw = tomllib.load(stream)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Cannot load configuration at {path}: {type(exc).__name__}.") from exc
    unknown = set(raw) - {
        "app",
        "provider",
        "models",
        "mcp",
        "projects",
        "personality",
        "windows_connector",
        "memory",
        "sandbox",
    }
    if unknown:
        raise ConfigError(f"Unknown configuration sections: {', '.join(sorted(unknown))}.")
    app = _table(raw.get("app", {}), "app")
    provider = _table(raw.get("provider", {}), "provider")
    model_tables = _table(raw.get("models", {}), "models")
    if not model_tables:
        raise ConfigError("At least one model must be configured.")
    models = {}
    for key, value in model_tables.items():
        item = _table(value, f"models.{key}")
        thinking = _string(item.get("thinking", "enabled"), f"models.{key}.thinking")
        effort = _string(item.get("reasoning_effort", "high"), f"models.{key}.reasoning_effort")
        if thinking not in {"enabled", "disabled"} or effort not in {"low", "high", "max"}:
            raise ConfigError(f"models.{key} has an unsupported thinking/effort setting.")
        models[key] = ModelConfig(
            key=key,
            label=_string(item.get("label"), f"models.{key}.label"),
            model=_string(item.get("model"), f"models.{key}.model"),
            supports_vision=_boolean(
                item.get("supports_vision", False), f"models.{key}.supports_vision"
            ),
            thinking=thinking,
            reasoning_effort=effort,
        )
    default_model = _string(app.get("default_model", "flash"), "app.default_model")
    if default_model not in models:
        raise ConfigError("app.default_model must name a configured model.")
    host = _string(env.get("AXIOM_HOST", app.get("host", "127.0.0.1")), "app.host")
    if host not in {"127.0.0.1", "localhost", "0.0.0.0"}:
        raise ConfigError("app.host must be localhost, 127.0.0.1 or the container bind 0.0.0.0.")
    raw_port = env.get("AXIOM_PORT", app.get("port", 7860))
    if type(raw_port) not in {int, str}:
        raise ConfigError("app.port must be an integer.")
    try:
        app_port = int(raw_port)
    except (TypeError, ValueError) as exc:
        raise ConfigError("app.port must be an integer.") from exc
    if isinstance(raw_port, bool) or not 1 <= app_port <= 65535:
        raise ConfigError("app.port must be between 1 and 65535.")
    direct_api_base = _http_base_url(
        provider.get("api_base", "https://api.deepseek.com"),
        "provider.api_base",
    )
    api_base = _http_base_url(
        env.get("AXIOM_API_BASE") or direct_api_base,
        "provider.api_base",
    )
    api_key_env = _string(provider.get("api_key_env", "DEEPSEEK_API_KEY"), "provider.api_key_env")
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", api_key_env):
        raise ConfigError("provider.api_key_env must be an uppercase environment variable name.")
    raw_gateway = env.get("AXIOM_GATEWAY_URL", "").strip()
    gateway_url = _http_base_url(raw_gateway, "AXIOM_GATEWAY_URL") if raw_gateway else None
    raw_auth_mode = env.get("AXIOM_AUTH_MODE", "").strip().lower()
    if raw_auth_mode:
        if raw_auth_mode not in AUTH_MODES:
            raise ConfigError("AXIOM_AUTH_MODE must be local, byok, or hosted.")
        auth_mode = raw_auth_mode
    else:
        override_key = env.get("AXIOM_API_KEY", "").strip()
        auth_mode = "hosted" if override_key.startswith(HOSTED_KEY_PREFIX) else "local"
    if gateway_url is None and auth_mode == "hosted":
        gateway_url = api_base
    mcp_tables = _table(raw.get("mcp", {}), "mcp")
    for key, variable in (
        ("browser", "AXIOM_BROWSER_ENABLED"),
        ("wikipedia", "AXIOM_WIKIPEDIA_ENABLED"),
        ("windows", "AXIOM_WINDOWS_MCP_ENABLED"),
        ("serper", "AXIOM_WEB_ENABLED"),
        ("public-web", "AXIOM_WEB_ENABLED"),
        ("google", "AXIOM_GOOGLE_ENABLED"),
    ):
        if variable in env:
            enabled = env[variable].lower()
            if enabled not in {"true", "false"} or key not in mcp_tables:
                raise ConfigError(f"{variable} requires true or false and an mcp.{key} table.")
            table = _table(mcp_tables[key], f"mcp.{key}")
            mcp_tables = {**mcp_tables, key: {**table, "enabled": enabled == "true"}}
    mcp_servers = tuple(_mcp_server(key, value, path.parent) for key, value in mcp_tables.items())
    projects = raw.get("projects", [])
    if not isinstance(projects, list):
        raise ConfigError("projects must be an array of tables.")
    project_mounts = []
    for value in projects:
        item = _table(value, "projects entry")
        host_path = _string(item.get("host_path"), "projects.host_path")
        if not (PureWindowsPath(host_path).is_absolute() or PurePosixPath(host_path).is_absolute()):
            raise ConfigError("projects.host_path must identify an absolute host directory.")
        target = _string(item.get("container_path"), "projects.container_path")
        if not PurePosixPath(target).is_absolute() or ".." in PurePosixPath(target).parts:
            raise ConfigError(
                "projects.container_path must be an absolute normalized container path."
            )
        project_mounts.append(
            ProjectMount(
                id=_string(item.get("id"), "projects.id"),
                host_path=host_path,
                container_path=target,
            )
        )
    if len({p.id for p in project_mounts}) != len(project_mounts):
        raise ConfigError("Configured project IDs must be unique.")
    if any(mount.id.startswith("windows:") for mount in project_mounts):
        raise ConfigError("The windows: mount prefix is reserved for the native folder picker.")
    profile = _table(raw.get("personality", {}), "personality")
    unknown_profile = set(profile) - {"enabled", "adaptive", "address_name"}
    if unknown_profile:
        raise ConfigError(f"Unknown personality settings: {', '.join(sorted(unknown_profile))}.")
    address_name = None
    if "address_name" in profile:
        address_name = _string(profile["address_name"], "personality.address_name")
        if len(address_name) > 64 or not address_name.isprintable():
            raise ConfigError("personality.address_name must be a short, printable name.")
    personality = PersonalityProfile(
        enabled=_boolean(profile.get("enabled", True), "personality.enabled"),
        adaptive=_boolean(profile.get("adaptive", True), "personality.adaptive"),
        address_name=address_name,
    )
    connector = _table(raw.get("windows_connector", {}), "windows_connector")
    if set(connector) - {"url"}:
        raise ConfigError("Unknown windows_connector setting.")
    windows_url = _string(
        env.get("AXIOM_WINDOWS_URL") or connector.get("url", "http://127.0.0.1:8788"),
        "windows_connector.url",
    )
    try:
        endpoint = urlparse(windows_url)
        connector_port = endpoint.port
    except ValueError as exc:
        raise ConfigError("The Windows connector URL is invalid.") from exc
    if (
        endpoint.scheme != "http"
        or endpoint.hostname not in {"127.0.0.1", "::1", "localhost", "host.docker.internal"}
        or not connector_port
        or endpoint.username is not None
        or endpoint.path not in {"", "/"}
        or endpoint.params
        or endpoint.query
        or endpoint.fragment
    ):
        raise ConfigError("Use a local Windows connector HTTP address with an explicit port.")
    token = env.get("AXIOM_WINDOWS_TOKEN", "")
    if token and (
        not 32 <= len(token) <= 256 or not token.isascii() or not token.isprintable() or " " in token
    ):
        raise ConfigError("AXIOM_WINDOWS_TOKEN must be 32–256 printable ASCII characters without spaces.")
    memory_table = _table(raw.get("memory", {}), "memory")
    unknown_memory = set(memory_table) - {
        "enabled",
        "extraction_model",
        "semantic_index",
        "briefing_limit",
    }
    if unknown_memory:
        raise ConfigError(f"Unknown memory settings: {', '.join(sorted(unknown_memory))}.")
    memory_enabled = _boolean(memory_table.get("enabled", False), "memory.enabled")
    if "AXIOM_MEMORY_ENABLED" in env:
        flag = env["AXIOM_MEMORY_ENABLED"].strip().lower()
        if flag not in {"true", "false"}:
            raise ConfigError("AXIOM_MEMORY_ENABLED must be true or false.")
        memory_enabled = flag == "true"
    extraction_model = _string(
        env.get("AXIOM_MEMORY_MODEL") or memory_table.get("extraction_model", "run_default"),
        "memory.extraction_model",
    )
    if extraction_model != "run_default" and extraction_model not in models:
        raise ConfigError("memory.extraction_model must be 'run_default' or a configured model.")
    semantic_index = _boolean(memory_table.get("semantic_index", False), "memory.semantic_index")
    briefing_limit = memory_table.get("briefing_limit", 8)
    if type(briefing_limit) is not int or not 0 <= briefing_limit <= 24:
        raise ConfigError("memory.briefing_limit must be an integer between 0 and 24.")
    memory = MemoryConfig(
        enabled=memory_enabled,
        extraction_model=extraction_model,
        semantic_index=semantic_index,
        briefing_limit=briefing_limit,
    )
    sandbox_table = _table(raw.get("sandbox", {}), "sandbox")
    unknown_sandbox = set(sandbox_table) - {
        "url",
        "python_image",
        "web_image",
        "timeout_seconds",
    }
    if unknown_sandbox:
        raise ConfigError(f"Unknown sandbox settings: {', '.join(sorted(unknown_sandbox))}.")
    sandbox_url = _string(
        env.get("AXIOM_SANDBOX_URL") or sandbox_table.get("url", "http://127.0.0.1:8789"),
        "sandbox.url",
    )
    try:
        sb_endpoint = urlparse(sandbox_url)
        sb_port = sb_endpoint.port
    except ValueError as exc:
        raise ConfigError("The sandbox runner URL is invalid.") from exc
    if (
        sb_endpoint.scheme != "http"
        or sb_endpoint.hostname not in {"127.0.0.1", "::1", "localhost", "host.docker.internal"}
        or not sb_port
        or sb_endpoint.username is not None
        or sb_endpoint.path not in {"", "/"}
        or sb_endpoint.params
        or sb_endpoint.query
        or sb_endpoint.fragment
    ):
        raise ConfigError("Use a local sandbox runner HTTP address with an explicit port.")
    sandbox_token = env.get("AXIOM_SANDBOX_TOKEN", "")
    if sandbox_token and (
        not 32 <= len(sandbox_token) <= 256
        or not sandbox_token.isascii()
        or not sandbox_token.isprintable()
        or " " in sandbox_token
    ):
        raise ConfigError(
            "AXIOM_SANDBOX_TOKEN must be 32–256 printable ASCII characters without spaces."
        )
    python_image = _string(
        env.get("AXIOM_SANDBOX_PYTHON_IMAGE")
        or sandbox_table.get("python_image", "axiom-check-python"),
        "sandbox.python_image",
    )
    web_image = _string(
        env.get("AXIOM_SANDBOX_WEB_IMAGE") or sandbox_table.get("web_image", "axiom-check-web"),
        "sandbox.web_image",
    )
    sb_timeout = sandbox_table.get("timeout_seconds", 120.0)
    if type(sb_timeout) not in {int, float} or not 1 <= sb_timeout <= 600:
        raise ConfigError("sandbox.timeout_seconds must be between 1 and 600 seconds.")
    sandbox = (
        SandboxConfig(
            url=sandbox_url,
            token=sandbox_token,
            python_image=python_image,
            web_image=web_image,
            timeout_seconds=float(sb_timeout),
        )
        if sandbox_token
        else None
    )
    raw_data_dir = env.get("AXIOM_DATA_DIR")
    data_dir = Path(raw_data_dir).expanduser().resolve() if raw_data_dir else _default_data_dir(env)
    mcp_servers = tuple(_local_mcp_settings(server, data_dir, env) for server in mcp_servers)
    return Settings(
        name=_string(app.get("name", "AXIOM"), "app.name"),
        host=host,
        port=app_port,
        data_dir=data_dir,
        config_path=path,
        default_model=default_model,
        api_base=api_base,
        api_key_env=api_key_env,
        models=MappingProxyType(models),
        mcp_servers=mcp_servers,
        project_mounts=tuple(project_mounts),
        personality=personality,
        windows_connector=WindowsConnectorConfig(windows_url, token) if token else None,
        memory=memory,
        sandbox=sandbox,
        gateway_url=gateway_url,
        auth_mode=auth_mode,
        direct_api_base=direct_api_base,
    )


def _local_mcp_settings(server: MCPConfig, data_dir: Path, env: Mapping[str, str]) -> MCPConfig:
    if server.transport != "stdio":
        return server
    if (server.key, server.args) == ("google", ("-m", "axiom.google_connector")):
        return replace(server, args=(*server.args, "--token-file", str(google_token_file(data_dir))))
    if not server.enabled or server.args[:2] != ("-m", "axiom.web_connector"):
        return server
    if (server.key, server.args) == ("serper", ("-m", "axiom.web_connector", "serper")):
        variables = ("SERPER_API_KEY", "ELICIT_API_KEY")
        tools = tuple(
            name for name in server.tools
            if name != "news_tool" or env.get("SERPER_API_KEY", "").strip()
        )
        return replace(
            server, tools=tools, args=(*server.args, "--data-dir", str(data_dir)),
            env=server.env + tuple((name, name) for name in variables if env.get(name, "").strip()),
        )
    if (server.key, server.args) == ("public-web", ("-m", "axiom.web_connector", "public")):
        if env.get("AXIOM_SEC_USER_AGENT", "").strip():
            return replace(server, env=(*server.env, ("AXIOM_SEC_USER_AGENT", "AXIOM_SEC_USER_AGENT")))
    return server
