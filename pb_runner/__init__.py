"""Project-Brain Outbound-Only Workflow Client Runner (Windows-First, Zero Inbound Ports)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .config import (
    DEFAULT_SERVER_URL,
    DEFAULT_WS_PATH,
    VALID_TRANSPORT_MODES,
    RunnerConfig,
    default_chrome_profile_dir,
    default_config_path,
    derive_http_base_url,
    derive_ws_url,
    detect_os_name,
    generate_default_client_id,
    load_config,
    redact_token,
    sanitize_log_text,
    save_config,
)
from .transport import (
    DEFAULT_AUTH_TIMEOUT_SEC,
    HAS_WEBSOCKETS,
    RUNNER_VERSION,
    LeaseError,
    RunnerTransport,
    TransportError,
    enroll_client,
)

if TYPE_CHECKING:
    from .runner import (
        MOCK_ECHO_CAPABILITY,
        LeaseValidationError,
        PBRunner,
        TaskCancelledError,
        TaskContext,
        mock_echo_executor,
        parse_and_validate_lease,
    )

__version__ = "0.1.0"

_RUNNER_EXPORTS: frozenset[str] = frozenset(
    {
        "MOCK_ECHO_CAPABILITY",
        "LeaseValidationError",
        "PBRunner",
        "TaskCancelledError",
        "TaskContext",
        "mock_echo_executor",
        "parse_and_validate_lease",
    }
)


def __getattr__(name: str) -> Any:
    """Lazy-export ``pb_runner.runner`` symbols so ``python -m pb_runner.runner`` emits no RuntimeWarning."""
    if name in _RUNNER_EXPORTS:
        from . import runner as _runner

        return getattr(_runner, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | _RUNNER_EXPORTS)


__all__ = [
    "__version__",
    "DEFAULT_AUTH_TIMEOUT_SEC",
    "DEFAULT_SERVER_URL",
    "DEFAULT_WS_PATH",
    "HAS_WEBSOCKETS",
    "MOCK_ECHO_CAPABILITY",
    "RUNNER_VERSION",
    "VALID_TRANSPORT_MODES",
    "LeaseError",
    "LeaseValidationError",
    "PBRunner",
    "RunnerConfig",
    "RunnerTransport",
    "TaskCancelledError",
    "TaskContext",
    "TransportError",
    "default_chrome_profile_dir",
    "default_config_path",
    "derive_http_base_url",
    "derive_ws_url",
    "detect_os_name",
    "enroll_client",
    "generate_default_client_id",
    "load_config",
    "mock_echo_executor",
    "parse_and_validate_lease",
    "redact_token",
    "sanitize_log_text",
    "save_config",
]
