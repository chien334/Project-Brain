"""Configuration management for the outbound-only Project-Brain client runner.

Security guarantees:
- Zero inbound / listening ports — outbound connections only.
- Tokens (``pb_cli_*``, ``pb_enr_*``, ``pblease.v1.*``) are NEVER placed in URL
  query strings (``INV-WF-12``) and NEVER exposed via ``__repr__`` or logs.
- POSIX config files are written atomically with ``0o600`` permissions inside a
  ``0o700`` parent directory; Windows defaults use ``%APPDATA%`` and
  ``%LOCALAPPDATA%``.
"""

from __future__ import annotations

import json
import os
import platform
import re
import secrets
import socket
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit, urlunsplit

DEFAULT_SERVER_URL = "http://192.168.80.70:8090"
DEFAULT_WS_PATH = "/ws/clients/connect"

VALID_TRANSPORT_MODES: frozenset[str] = frozenset({"auto", "ws", "poll"})

MIN_CONCURRENCY = 1
MAX_CONCURRENCY = 16
MIN_HEARTBEAT_SEC = 5
MAX_HEARTBEAT_SEC = 120
MIN_POLL_INTERVAL_SEC = 1
MAX_POLL_INTERVAL_SEC = 30
MIN_CDP_PORT = 1024
MAX_CDP_PORT = 65535

_CLIENT_ID_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_SENSITIVE_TOKEN_RE = re.compile(
    r"(?:pblease\.v1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|"
    r"\b(?:pb_cli|pb_enr)_[A-Za-z0-9_-]{6,}\b|"
    r"(?i:bearer)\s+[A-Za-z0-9._~+/=-]{8,})"
)


def is_windows() -> bool:
    """Return True when running on Windows."""
    return os.name == "nt" or sys.platform.startswith("win")


def detect_os_name() -> str:
    """Return canonical OS tag expected by workflow_clients.os_name."""
    if is_windows():
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def redact_token(token: str | None) -> str:
    """Mask a secret token so raw credentials are never logged or serialized in repr."""
    if not token:
        return ""
    raw = str(token).strip()
    if not raw:
        return ""
    for prefix in ("pb_cli_", "pb_enr_", "pblease.v1."):
        if raw.startswith(prefix):
            return f"{prefix}***"
    if len(raw) <= 6:
        return "***"
    return f"{raw[:4]}***"


def sanitize_log_text(text: str) -> str:
    """Scrub any accidental client/enrollment/lease tokens from log strings."""
    if not text:
        return ""
    return _SENSITIVE_TOKEN_RE.sub("[REDACTED:pb-token]", str(text))


def default_chrome_profile_dir() -> str:
    """Return platform-appropriate dedicated automation Chrome profile path.

    Windows default: ``%LOCALAPPDATA%\\PB-Chrome-Profile``
    POSIX default:   ``~/.local/share/pb-chrome-profile``
    """
    if is_windows():
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            return str(Path(local_app_data) / "PB-Chrome-Profile")
        return str(Path.home() / "AppData" / "Local" / "PB-Chrome-Profile")
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg_data:
        return str(Path(xdg_data) / "pb-chrome-profile")
    return str(Path.home() / ".local" / "share" / "pb-chrome-profile")


def default_config_path() -> Path:
    """Return platform-appropriate path to ``config.json``.

    Windows: ``%APPDATA%\\ProjectBrainRunner\\config.json``
    POSIX:   ``~/.config/projectbrain-runner/config.json``
    """
    if is_windows():
        app_data = os.environ.get("APPDATA", "").strip()
        base = Path(app_data) if app_data else (Path.home() / "AppData" / "Roaming")
        return base / "ProjectBrainRunner" / "config.json"
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_cfg) if xdg_cfg else (Path.home() / ".config")
    return base / "projectbrain-runner" / "config.json"


def generate_default_client_id(hostname: str | None = None) -> str:
    """Generate a deterministic-style safe client_id slug for first-run setup."""
    host = (hostname or socket.gethostname() or "host").lower()
    slug = _CLIENT_ID_SLUG_RE.sub("-", host).strip("-_")[:24] or "host"
    os_tag = "win" if is_windows() else ("mac" if sys.platform == "darwin" else "lin")
    suffix = secrets.token_hex(3)
    return f"cli_{os_tag}_{slug}_{suffix}"


def derive_http_base_url(server_url: str) -> str:
    """Validate and normalize an outbound HTTP(S) base URL.

    Rejects userinfo (``user:pass@``), non-HTTP(S) schemes, and strips any
    query string or fragment so tokens can never be smuggled in URLs.
    """
    if not isinstance(server_url, str) or not server_url.strip():
        raise ValueError("server_url must be a non-empty string.")
    parsed = urlsplit(server_url.strip())
    scheme = parsed.scheme.lower()
    if scheme == "ws":
        scheme = "http"
    elif scheme == "wss":
        scheme = "https"
    if scheme not in ("http", "https"):
        raise ValueError(
            f"Unsupported server_url scheme {parsed.scheme!r}; expected http:// or https://."
        )
    if not parsed.hostname:
        raise ValueError("server_url must include a valid hostname.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("server_url must not contain embedded userinfo credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError(
            "server_url must not contain query parameters or fragments (INV-WF-12)."
        )
    path = parsed.path.rstrip("/")
    return urlunsplit((scheme, parsed.netloc, path, "", ""))


def derive_ws_url(server_url: str, ws_path: str = DEFAULT_WS_PATH) -> str:
    """Derive a clean outbound WebSocket URL without any query string or token.

    Maps ``http://`` -> ``ws://`` and ``https://`` -> ``wss://`` and appends
    ``/ws/clients/connect`` (preserving any server subpath prefix). Strictly
    enforces ``INV-WF-12``: query parameters and fragments are forbidden.
    """
    http_base = derive_http_base_url(server_url)
    parsed = urlsplit(http_base)
    ws_scheme = "wss" if parsed.scheme == "https" else "ws"

    clean_ws_path = "/" + ws_path.lstrip("/")
    if "?" in clean_ws_path or "#" in clean_ws_path:
        raise ValueError("ws_path must not contain query parameters or fragments.")

    base_path = parsed.path.rstrip("/")
    if base_path.endswith(clean_ws_path):
        full_path = base_path
    else:
        full_path = f"{base_path}{clean_ws_path}" if base_path else clean_ws_path

    ws_url = urlunsplit((ws_scheme, parsed.netloc, full_path, "", ""))
    if "?" in ws_url or "#" in ws_url:
        raise ValueError("Derived WebSocket URL must not contain query or fragment.")
    return ws_url


def _clamp_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _normalize_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
        seen: set[str] = set()
        for item in value:
            cleaned = str(item).strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
        return out
    return []


@dataclass
class RunnerConfig:
    """Runtime configuration for ``PBRunner`` (outbound-only client)."""

    server_url: str = DEFAULT_SERVER_URL
    client_id: str = ""
    display_name: str = ""
    client_token: str = ""
    enrollment_token: str | None = None
    project_ids: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    max_concurrency: int = 2
    heartbeat_interval_sec: int = 20
    poll_interval_sec: int = 3
    chrome_profile_dir: str = field(default_factory=default_chrome_profile_dir)
    cdp_port: int | None = None
    ca_bundle_path: str | None = None
    transport_mode: str = "auto"

    def __post_init__(self) -> None:
        self.server_url = (self.server_url or DEFAULT_SERVER_URL).strip()
        self.client_id = str(self.client_id or "").strip()
        self.display_name = str(self.display_name or "").strip()
        self.client_token = str(self.client_token or "").strip()
        if self.enrollment_token is not None:
            cleaned_enr = str(self.enrollment_token).strip()
            self.enrollment_token = cleaned_enr or None
        self.project_ids = _normalize_str_list(self.project_ids)
        self.tags = _normalize_str_list(self.tags)
        self.max_concurrency = _clamp_int(
            self.max_concurrency, 2, MIN_CONCURRENCY, MAX_CONCURRENCY
        )
        self.heartbeat_interval_sec = _clamp_int(
            self.heartbeat_interval_sec, 20, MIN_HEARTBEAT_SEC, MAX_HEARTBEAT_SEC
        )
        self.poll_interval_sec = _clamp_int(
            self.poll_interval_sec, 3, MIN_POLL_INTERVAL_SEC, MAX_POLL_INTERVAL_SEC
        )
        self.chrome_profile_dir = (
            os.path.expandvars(os.path.expanduser(str(self.chrome_profile_dir).strip()))
            if self.chrome_profile_dir
            else default_chrome_profile_dir()
        )
        if self.cdp_port is not None and str(self.cdp_port).strip() != "":
            port = int(self.cdp_port)
            if not (MIN_CDP_PORT <= port <= MAX_CDP_PORT):
                raise ValueError(
                    f"cdp_port must be in {MIN_CDP_PORT}..{MAX_CDP_PORT}, got {port}."
                )
            self.cdp_port = port
        else:
            self.cdp_port = None

        if self.ca_bundle_path is not None:
            cleaned_ca = os.path.expandvars(
                os.path.expanduser(str(self.ca_bundle_path).strip())
            )
            self.ca_bundle_path = cleaned_ca or None

        mode = str(self.transport_mode or "auto").strip().lower()
        if mode not in VALID_TRANSPORT_MODES:
            raise ValueError(
                f"transport_mode must be one of {sorted(VALID_TRANSPORT_MODES)}, got {mode!r}."
            )
        self.transport_mode = mode

        if not self.display_name:
            self.display_name = self.client_id or socket.gethostname() or "PB-Runner"

    @property
    def http_base_url(self) -> str:
        """Normalized outbound HTTP(S) base URL (no query/fragment)."""
        return derive_http_base_url(self.server_url)

    @property
    def ws_url(self) -> str:
        """Normalized outbound WebSocket URL ``/ws/clients/connect`` (no token/query)."""
        return derive_ws_url(self.server_url)

    def validate(self) -> "RunnerConfig":
        """Validate URLs, transport mode, and optional CA bundle path."""
        _ = self.http_base_url
        _ = self.ws_url
        if self.transport_mode not in VALID_TRANSPORT_MODES:
            raise ValueError(f"Invalid transport_mode: {self.transport_mode!r}")
        if self.ca_bundle_path and not Path(self.ca_bundle_path).is_file():
            raise ValueError(
                f"Configured ca_bundle_path does not exist: {self.ca_bundle_path}"
            )
        return self

    def to_safe_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with secret tokens redacted for logging."""
        return {
            "server_url": self.server_url,
            "client_id": self.client_id,
            "display_name": self.display_name,
            "client_token": redact_token(self.client_token),
            "enrollment_token": redact_token(self.enrollment_token),
            "project_ids": list(self.project_ids),
            "tags": list(self.tags),
            "max_concurrency": self.max_concurrency,
            "heartbeat_interval_sec": self.heartbeat_interval_sec,
            "poll_interval_sec": self.poll_interval_sec,
            "chrome_profile_dir": self.chrome_profile_dir,
            "cdp_port": self.cdp_port,
            "ca_bundle_path": self.ca_bundle_path,
            "transport_mode": self.transport_mode,
        }

    def __repr__(self) -> str:
        safe = self.to_safe_dict()
        parts = ", ".join(f"{k}={v!r}" for k, v in safe.items())
        return f"RunnerConfig({parts})"


def load_config(
    path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> RunnerConfig:
    """Load ``RunnerConfig`` from JSON file (if present) and overlay env vars.

    Environment variables take precedence over the JSON file, notably
    ``PB_RUNNER_TOKEN`` for ``client_token`` and ``PB_RUNNER_ENROLLMENT_TOKEN``
    for first-run ``enrollment_token``.
    """
    cfg_path = Path(path) if path is not None else default_config_path()
    data: dict[str, Any] = {}

    if cfg_path.is_file():
        raw_text = cfg_path.read_text(encoding="utf-8")
        if raw_text.strip():
            loaded = json.loads(raw_text)
            if not isinstance(loaded, dict):
                raise ValueError(f"Runner config file must be a JSON object: {cfg_path}")
            data.update(loaded)

    source_env = os.environ if env is None else env

    def _env_str(name: str) -> str | None:
        val = source_env.get(name)
        if val is None:
            return None
        cleaned = str(val).strip()
        return cleaned if cleaned else None

    if (val := _env_str("PB_RUNNER_SERVER_URL")) is not None:
        data["server_url"] = val
    if (val := _env_str("PB_RUNNER_CLIENT_ID")) is not None:
        data["client_id"] = val
    if (val := _env_str("PB_RUNNER_DISPLAY_NAME")) is not None:
        data["display_name"] = val
    if (val := _env_str("PB_RUNNER_TOKEN")) is not None:
        data["client_token"] = val
    if (val := _env_str("PB_RUNNER_ENROLLMENT_TOKEN")) is not None:
        data["enrollment_token"] = val
    if (val := _env_str("PB_RUNNER_PROJECT_IDS")) is not None:
        data["project_ids"] = _normalize_str_list(val)
    if (val := _env_str("PB_RUNNER_TAGS")) is not None:
        data["tags"] = _normalize_str_list(val)
    if (val := _env_str("PB_RUNNER_MAX_CONCURRENCY")) is not None:
        data["max_concurrency"] = int(val)
    if (val := _env_str("PB_RUNNER_HEARTBEAT_INTERVAL_SEC")) is not None:
        data["heartbeat_interval_sec"] = int(val)
    if (val := _env_str("PB_RUNNER_POLL_INTERVAL_SEC")) is not None:
        data["poll_interval_sec"] = int(val)
    if (val := _env_str("PB_RUNNER_CHROME_PROFILE_DIR")) is not None:
        data["chrome_profile_dir"] = val
    if (val := _env_str("PB_RUNNER_CDP_PORT")) is not None:
        data["cdp_port"] = int(val)
    if (val := _env_str("PB_RUNNER_CA_BUNDLE")) is not None:
        data["ca_bundle_path"] = val
    if (val := _env_str("PB_RUNNER_TRANSPORT_MODE")) is not None:
        data["transport_mode"] = val

    known_fields = {
        "server_url",
        "client_id",
        "display_name",
        "client_token",
        "enrollment_token",
        "project_ids",
        "tags",
        "max_concurrency",
        "heartbeat_interval_sec",
        "poll_interval_sec",
        "chrome_profile_dir",
        "cdp_port",
        "ca_bundle_path",
        "transport_mode",
    }
    filtered = {k: v for k, v in data.items() if k in known_fields}
    cfg = RunnerConfig(**filtered)
    return cfg


def save_config(
    config: RunnerConfig,
    path: str | Path | None = None,
    *,
    include_enrollment_token: bool = False,
) -> Path:
    """Persist ``RunnerConfig`` atomically to JSON with restricted permissions.

    On POSIX systems, parent directory is set to ``0o700`` and the config file
    is created with ``0o600`` before replacing the target path so raw
    ``client_token`` is never world-readable. One-time ``enrollment_token`` is
    omitted by default.
    """
    cfg_path = Path(path) if path is not None else default_config_path()
    parent = cfg_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    if not is_windows():
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass

    payload: dict[str, Any] = {
        "server_url": config.server_url,
        "client_id": config.client_id,
        "display_name": config.display_name,
        "client_token": config.client_token,
        "project_ids": list(config.project_ids),
        "tags": list(config.tags),
        "max_concurrency": config.max_concurrency,
        "heartbeat_interval_sec": config.heartbeat_interval_sec,
        "poll_interval_sec": config.poll_interval_sec,
        "chrome_profile_dir": config.chrome_profile_dir,
        "cdp_port": config.cdp_port,
        "ca_bundle_path": config.ca_bundle_path,
        "transport_mode": config.transport_mode,
    }
    if include_enrollment_token and config.enrollment_token:
        payload["enrollment_token"] = config.enrollment_token

    serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"

    fd, tmp_name = tempfile.mkstemp(
        prefix=".pb_runner_cfg_",
        suffix=".tmp",
        dir=str(parent),
    )
    tmp_path = Path(tmp_name)
    try:
        if not is_windows():
            os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, cfg_path)
        if not is_windows():
            os.chmod(cfg_path, 0o600)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return cfg_path


def runtime_host_metadata() -> dict[str, str]:
    """Return safe, non-sensitive host metadata for WS hello/auth frames."""
    return {
        "os": detect_os_name(),
        "os_release": platform.release(),
        "hostname": socket.gethostname() or "unknown-host",
    }
