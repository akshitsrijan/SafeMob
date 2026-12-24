"""Settings from environment variables. Values are never logged."""

import ipaddress
import os
from collections.abc import Mapping
from dataclasses import dataclass, field

LLM_PROVIDERS = ("none", "openai_compatible", "anthropic")
MIN_TOKEN_LENGTH = 24
_PRIVATE_BIND_NETWORKS = [
    ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128", "100.64.0.0/10", "fd7a:115c:a1e0::/48")
]


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    mcp_token: str = field(repr=False)
    backend_token: str = field(repr=False)
    backend_url: str = "http://127.0.0.1:8000"
    host: str = "127.0.0.1"
    port: int = 8090
    allowed_hosts: tuple[str, ...] = ()
    reporter_enabled: bool = True
    reporter_interval_s: float = 60.0
    summary_interval_s: int = 3600  # 0 turns automatic summary reports off
    summary_include_test: bool = False
    device_heartbeats: bool = False  # by default cars upload only when they detect a hazard, so silence is normal
    llm_provider: str = "none"
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = field(default="", repr=False)
    llm_timeout_s: float = 30.0
    llm_cooldown_s: float = 300.0
    llm_max_tokens: int = 4000
    llm_max_tokens_param: str = "max_tokens"
    backlog_high: int = 500
    backlog_growth_samples: int = 3
    disagreement_min_count: int = 3
    disagreement_min_vision: float = 0.6


def _token(env: Mapping[str, str], name: str, default: str = "") -> str:
    value = env.get(name, "").strip() or default
    if len(value) < MIN_TOKEN_LENGTH or value.startswith("<"):
        raise ConfigError(f"{name} must be set to a random value of at least {MIN_TOKEN_LENGTH} characters")
    return value


def _number(env: Mapping[str, str], name: str, default: float, minimum: float) -> float:
    raw = env.get(name, "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        raise ConfigError(f"{name} must be a number") from None
    if not value >= minimum:
        raise ConfigError(f"{name} must be at least {minimum:g}")
    return value


def _flag(env: Mapping[str, str], name: str, default: str) -> bool:
    value = env.get(name, "").strip().lower() or default
    if value not in ("true", "false"):
        raise ConfigError(f"{name} must be true or false")
    return value == "true"


def check_published_address(value: str) -> None:
    """Refuse to serve when Compose was told to publish on anything but Tailscale or loopback."""
    try:
        address = ipaddress.ip_address(value.strip().strip("[]"))
    except ValueError:
        raise ConfigError("TAILSCALE_BIND_ADDR must be an IP address, not a name") from None
    if not any(address in network for network in _PRIVATE_BIND_NETWORKS):
        raise ConfigError("TAILSCALE_BIND_ADDR must be a Tailscale or loopback address, never a public or wildcard one")


def load(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    if "PUBLISHED_ADDRESS" in env:
        check_published_address(env["PUBLISHED_ADDRESS"])
    mcp_token = _token(env, "MCP_TOKEN")
    provider = env.get("LLM_PROVIDER", "").strip().lower() or "none"
    if provider not in LLM_PROVIDERS:
        raise ConfigError(f"LLM_PROVIDER must be one of: {', '.join(LLM_PROVIDERS)}")
    model = env.get("LLM_MODEL", "").strip()
    base_url = env.get("LLM_BASE_URL", "").strip().rstrip("/")
    if provider == "openai_compatible" and not (model and base_url):
        raise ConfigError("LLM_PROVIDER=openai_compatible needs LLM_BASE_URL and LLM_MODEL")
    if provider == "anthropic" and not model:
        model = "claude-opus-5-6"
    backend_url = env.get("BACKEND_URL", "").strip().rstrip("/")
    if not backend_url.startswith(("http://", "https://")):
        raise ConfigError("BACKEND_URL must be an http:// or https:// URL")
    summary_interval = _number(env, "SUMMARY_INTERVAL_S", 3600, 0)
    if summary_interval != 0 and not (summary_interval.is_integer() and 60 <= summary_interval <= 31 * 86400):
        raise ConfigError("SUMMARY_INTERVAL_S must be 0 (off) or whole seconds from 60 to 2678400")
    return Settings(
        mcp_token=mcp_token,
        backend_token=_token(env, "BACKEND_TOKEN", mcp_token),
        backend_url=backend_url,
        host=env.get("MCP_HOST", "").strip() or "127.0.0.1",
        port=int(_number(env, "MCP_PORT", 8090, 1)),
        allowed_hosts=tuple(h.strip() for h in env.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()),
        reporter_enabled=_flag(env, "REPORTER_ENABLED", "true"),
        reporter_interval_s=_number(env, "REPORTER_INTERVAL_S", 60, 1),
        summary_interval_s=int(summary_interval),
        summary_include_test=_flag(env, "SUMMARY_INCLUDE_TEST", "false"),
        device_heartbeats=_flag(env, "DEVICE_HEARTBEATS", "false"),
        llm_provider=provider,
        llm_base_url=base_url,
        llm_model=model,
        llm_api_key=env.get("LLM_API_KEY", "").strip(),
        llm_timeout_s=_number(env, "LLM_TIMEOUT_S", 30, 1),
        llm_cooldown_s=_number(env, "LLM_COOLDOWN_S", 300, 0),
        llm_max_tokens=int(_number(env, "LLM_MAX_TOKENS", 4000, 50)),
        llm_max_tokens_param=env.get("LLM_MAX_TOKENS_PARAM", "").strip() or "max_tokens",
        backlog_high=int(_number(env, "BACKLOG_HIGH", 500, 1)),
        backlog_growth_samples=int(_number(env, "BACKLOG_GROWTH_SAMPLES", 3, 2)),
        disagreement_min_count=int(_number(env, "DISAGREEMENT_MIN_COUNT", 3, 2)),
        disagreement_min_vision=_number(env, "DISAGREEMENT_MIN_VISION", 0.6, 0),
    )
