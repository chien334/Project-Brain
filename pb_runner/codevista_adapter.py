"""CodeVista IDE client adapter for ``pb_runner`` (Phase 4).

Executes ``codevista.ide_task`` and ``codevista.open_and_query`` capabilities
received over the outbound-only Project-Brain WS/Long-Poll + Scoped Lease
protocol with strict workstation-side safety invariants:

- **MANDATORY Local Developer Confirmation Gate**:
  Before executing ANY ``codevista.ide_task`` (or mutating action), the adapter
  MUST invoke ``confirm_callback(summary_dict)`` and receive strict ``True``.
  When ``confirm_callback`` is ``None`` (non-interactive / headless mode), the
  gate **fails closed** with ``CodeVistaConfirmationDeniedError``
  (``code="local_dev_confirmation_denied"``) — NEVER silently executing IDE or
  code mutations on a developer's workstation without local human approval.
- **No Shell / Argv Injection**:
  Always executes via ``asyncio.create_subprocess_exec`` (``shell=False``,
  strict argv list only) and rejects shell metacharacters, NUL bytes, and
  leading CLI flag injection in untrusted workflow inputs.
- **Strict Relative Workspace Containment**:
  Rejects ``..`` traversal, absolute paths, Windows drive/UNC paths, tilde
  expansion, and symlinks escaping the configured ``workspace_root``.
- **Deterministic CI Mock Mode & ``< 500ms`` Cancel SLA**:
  Supports ``mock_mode=True`` for offline/Linux CI testing and honours
  ``abort_event`` within ``< 500ms``.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import os
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

try:
    from .config import sanitize_log_text
except ImportError:  # pragma: no cover - direct script execution fallback
    from config import sanitize_log_text  # type: ignore[no-redef]

try:
    from projectbrain.workflows.codevista_capability import (
        CODEVISTA_CAPABILITY_VERSION,
        CODEVISTA_IDE_TASK_CAPABILITY,
        CODEVISTA_IDE_TASK_ID,
        CODEVISTA_MODES,
        CODEVISTA_OPEN_QUERY_CAPABILITY,
        CODEVISTA_OPEN_QUERY_ID,
        DEFAULT_IDE_TASK_MAX_DURATION_SEC,
        DEFAULT_OPEN_QUERY_MAX_DURATION_SEC,
        get_codevista_capability_descriptors,
    )
except ImportError:  # pragma: no cover - standalone Windows pb_runner without server package
    CODEVISTA_CAPABILITY_VERSION = "1.0.0"
    CODEVISTA_IDE_TASK_ID = "codevista.ide_task"
    CODEVISTA_OPEN_QUERY_ID = "codevista.open_and_query"
    CODEVISTA_MODES = ("analyze", "propose_patch", "run_tests")
    DEFAULT_IDE_TASK_MAX_DURATION_SEC = 300
    DEFAULT_OPEN_QUERY_MAX_DURATION_SEC = 120
    _DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"

    CODEVISTA_IDE_TASK_CAPABILITY: dict[str, Any] = {
        "$schema": _DRAFT_2020_12,
        "capability_id": CODEVISTA_IDE_TASK_ID,
        "version": CODEVISTA_CAPABILITY_VERSION,
        "title": "CodeVista IDE Task",
        "display_name": "CodeVista IDE Task",
        "description": (
            "Dispatch a scoped coding-agent task (analyze, propose_patch, or run_tests) "
            "to a developer's local CodeVista IDE runner. Requires server approval and "
            "mandatory local developer confirmation on the workstation before execution."
        ),
        "category": "coding_agent",
        "node_type": "client_action",
        "platform_tags": ["windows", "macos", "linux", "ide", "codevista"],
        "risk_level": "high",
        "requires_approval": True,
        "requires_approval_default": True,
        "idempotent": False,
        "max_duration_sec": DEFAULT_IDE_TASK_MAX_DURATION_SEC,
        "input_schema": {
            "$schema": _DRAFT_2020_12,
            "type": "object",
            "required": ["task_prompt"],
            "additionalProperties": False,
            "properties": {
                "task_prompt": {"type": "string", "minLength": 1, "maxLength": 8192},
                "workspace_rel_path": {"type": "string", "maxLength": 512, "default": "."},
                "mode": {
                    "type": "string",
                    "enum": list(CODEVISTA_MODES),
                    "default": "analyze",
                },
                "max_duration_sec": {
                    "type": "integer",
                    "minimum": 5,
                    "maximum": 1800,
                    "default": DEFAULT_IDE_TASK_MAX_DURATION_SEC,
                },
                "require_local_confirm": {"type": "boolean", "default": True},
            },
        },
        "output_schema": {
            "$schema": _DRAFT_2020_12,
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "capability_id": {"type": "string"},
                "mode": {"type": "string"},
                "workspace_rel_path": {"type": "string"},
                "confirmed_locally": {"type": "boolean"},
                "exit_code": {"type": ["integer", "null"]},
                "summary": {"type": "string"},
                "stdout": {"type": "string"},
                "stderr": {"type": "string"},
                "patch_preview": {"type": ["string", "null"]},
                "duration_ms": {"type": "integer"},
                "mock": {"type": "boolean"},
            },
        },
    }

    CODEVISTA_OPEN_QUERY_CAPABILITY: dict[str, Any] = {
        "$schema": _DRAFT_2020_12,
        "capability_id": CODEVISTA_OPEN_QUERY_ID,
        "version": CODEVISTA_CAPABILITY_VERSION,
        "title": "CodeVista Open & Query",
        "display_name": "CodeVista Open & Query",
        "description": (
            "Open a scoped relative workspace context in the developer's local CodeVista "
            "IDE and run a read-only codebase query with local workstation safety guards."
        ),
        "category": "coding_agent",
        "node_type": "client_action",
        "platform_tags": ["windows", "macos", "linux", "ide", "codevista"],
        "risk_level": "medium",
        "requires_approval": False,
        "requires_approval_default": False,
        "idempotent": True,
        "max_duration_sec": 180,
        "input_schema": {
            "$schema": _DRAFT_2020_12,
            "type": "object",
            "required": ["query"],
            "additionalProperties": False,
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 4096},
                "workspace_rel_path": {"type": "string", "maxLength": 512, "default": "."},
                "max_duration_sec": {
                    "type": "integer",
                    "minimum": 5,
                    "maximum": 900,
                    "default": DEFAULT_OPEN_QUERY_MAX_DURATION_SEC,
                },
            },
        },
        "output_schema": {
            "$schema": _DRAFT_2020_12,
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "capability_id": {"type": "string"},
                "workspace_rel_path": {"type": "string"},
                "confirmed_locally": {"type": "boolean"},
                "exit_code": {"type": ["integer", "null"]},
                "answer": {"type": "string"},
                "stdout": {"type": "string"},
                "stderr": {"type": "string"},
                "duration_ms": {"type": "integer"},
                "mock": {"type": "boolean"},
            },
        },
    }

    def get_codevista_capability_descriptors() -> list[dict[str, Any]]:
        return [
            copy.deepcopy(CODEVISTA_IDE_TASK_CAPABILITY),
            copy.deepcopy(CODEVISTA_OPEN_QUERY_CAPABILITY),
        ]


DEFAULT_CODEVISTA_BIN: str = "codevista"
MAX_TASK_PROMPT_CHARS: int = 8192
MAX_QUERY_CHARS: int = 4096
MAX_WORKSPACE_REL_PATH_CHARS: int = 512
MAX_OUTPUT_BYTES: int = 262_144  # 256 KiB cap for stdout/stderr
ABORT_TERM_GRACE_SEC: float = 0.15
ABORT_KILL_WAIT_SEC: float = 0.15

_VALID_MODES_SET: frozenset[str] = frozenset(CODEVISTA_MODES)
_MUTATING_MODES: frozenset[str] = frozenset({"propose_patch", "run_tests"})

# Shell metacharacters forbidden in prompts, queries, paths, and binary names.
_SHELL_META_RE = re.compile(r"[;&|`$<>\x00]")
# Additional strict metacharacter check for workspace paths & binary names.
_PATH_FORBIDDEN_RE = re.compile(r"[;&|`$<>\"'*?\[\]{}()!\r\n\t\x00]")
# Prevent leading CLI option/flag injection (e.g. "--exec=...", "-c ...").
_LEADING_FLAG_RE = re.compile(r"^\s*-+[A-Za-z0-9]")
# Windows drive-letter prefix (e.g. "C:", "C:/foo", "C:\foo").
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
# Safe bare executable or path basename.
_SAFE_BIN_BASENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

ConfirmCallback = Callable[[dict[str, Any]], bool | Awaitable[bool]]
LogCallback = Callable[[str, str], Awaitable[None] | None]


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class CodeVistaConfirmationDeniedError(PermissionError):
    """Raised when local developer confirmation is absent, denied, or errors out."""

    def __init__(
        self,
        message: str = (
            "Local developer confirmation is required and was denied (fail-closed) "
            "before executing CodeVista action."
        ),
        *,
        code: str = "local_dev_confirmation_denied",
        summary: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(sanitize_log_text(message))
        self.code = code
        self.error_code = code
        self.summary: dict[str, Any] = copy.deepcopy(summary) if summary else {}


class CodeVistaSecurityError(ValueError):
    """Raised when CodeVista inputs violate path containment or shell/argv safety."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "unsafe_codevista_input",
    ) -> None:
        super().__init__(sanitize_log_text(message))
        self.code = code
        self.error_code = code


class CodeVistaExecutionError(RuntimeError):
    """Raised when the local CodeVista CLI fails, times out, or is unavailable."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "codevista_execution_failed",
        exit_code: int | None = None,
    ) -> None:
        super().__init__(sanitize_log_text(message))
        self.code = code
        self.error_code = code
        self.exit_code = exit_code


# ---------------------------------------------------------------------------
# Validation Helpers (Fail-Closed)
# ---------------------------------------------------------------------------


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_codevista_bin(codevista_bin: Any) -> str:
    """Validate the configured CodeVista binary name or path (no shell metacharacters)."""
    if not isinstance(codevista_bin, str) or not codevista_bin.strip():
        raise CodeVistaSecurityError(
            "codevista_bin must be a non-empty string.",
            code="invalid_codevista_bin",
        )
    raw = codevista_bin.strip()
    if len(raw) > 260:
        raise CodeVistaSecurityError(
            "codevista_bin exceeds maximum length of 260 characters.",
            code="invalid_codevista_bin",
        )
    if _PATH_FORBIDDEN_RE.search(raw):
        raise CodeVistaSecurityError(
            "codevista_bin contains forbidden shell metacharacters or control characters.",
            code="invalid_codevista_bin",
        )
    normalized = raw.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p]
    if not parts or ".." in parts:
        raise CodeVistaSecurityError(
            "codevista_bin must not contain '..' path traversal segments.",
            code="invalid_codevista_bin",
        )
    basename = parts[-1]
    if not _SAFE_BIN_BASENAME_RE.fullmatch(basename):
        raise CodeVistaSecurityError(
            f"codevista_bin basename {basename!r} contains unsupported characters.",
            code="invalid_codevista_bin",
        )
    # Disallow batch/cmd wrappers that implicitly invoke cmd.exe shell parsing
    if basename.lower().endswith((".bat", ".cmd", ".sh", ".ps1")):
        raise CodeVistaSecurityError(
            "Shell script wrappers (.bat/.cmd/.sh/.ps1) are forbidden for codevista_bin.",
            code="invalid_codevista_bin",
        )
    return raw


def validate_safe_text_arg(
    value: Any,
    *,
    field_name: str,
    max_length: int,
) -> str:
    """Validate prompt/query text against shell metacharacters & argv flag injection."""
    if not isinstance(value, str):
        raise CodeVistaSecurityError(
            f"{field_name} must be a non-empty string.",
            code="invalid_codevista_input",
        )
    if "\x00" in value or "\r" in value:
        raise CodeVistaSecurityError(
            f"{field_name} contains forbidden NUL or CR control characters.",
            code="unsafe_shell_metacharacter",
        )
    text = value.strip()
    if not text:
        raise CodeVistaSecurityError(
            f"{field_name} must not be empty.",
            code="invalid_codevista_input",
        )
    if len(text) > max_length:
        raise CodeVistaSecurityError(
            f"{field_name} exceeds maximum length of {max_length} characters.",
            code="invalid_codevista_input",
        )
    if _SHELL_META_RE.search(text):
        raise CodeVistaSecurityError(
            f"{field_name} contains forbidden shell metacharacters.",
            code="unsafe_shell_metacharacter",
        )
    if _LEADING_FLAG_RE.match(text):
        raise CodeVistaSecurityError(
            f"{field_name} must not start with CLI option flags (argv injection blocked).",
            code="unsafe_argv_injection",
        )
    return text


def resolve_workspace_rel_path(
    workspace_rel_path: Any,
    *,
    workspace_root: str | Path,
    must_exist: bool = False,
) -> tuple[str, Path]:
    """Validate and resolve a relative path strictly inside ``workspace_root``.

    Rejects:
    - ``..`` traversal segments (POSIX or Windows separators)
    - Absolute paths (``/...``, ``\\...``), Windows drive prefixes (``C:...``),
      UNC paths (``\\\\server\\share``), and tilde expansion (``~``)
    - Shell metacharacters, NUL bytes, CR/LF, and control characters
    - Symlink segments escaping ``workspace_root``
    """
    root_path = Path(workspace_root).resolve()

    if workspace_rel_path is None:
        raw = "."
    elif isinstance(workspace_rel_path, str):
        raw = workspace_rel_path.strip() or "."
    else:
        raise CodeVistaSecurityError(
            "workspace_rel_path must be a string.",
            code="workspace_path_traversal",
        )

    if len(raw) > MAX_WORKSPACE_REL_PATH_CHARS:
        raise CodeVistaSecurityError(
            f"workspace_rel_path exceeds maximum length of {MAX_WORKSPACE_REL_PATH_CHARS} chars.",
            code="workspace_path_traversal",
        )
    if any(ord(ch) < 32 for ch in raw) or _PATH_FORBIDDEN_RE.search(raw):
        raise CodeVistaSecurityError(
            "workspace_rel_path contains forbidden control or shell characters.",
            code="workspace_path_traversal",
        )
    if raw.startswith(("/", "\\")) or _WINDOWS_DRIVE_RE.match(raw):
        raise CodeVistaSecurityError(
            "workspace_rel_path must be a relative path (absolute or drive paths forbidden).",
            code="workspace_path_traversal",
        )
    if os.path.isabs(raw):
        raise CodeVistaSecurityError(
            "workspace_rel_path must be relative to the configured workspace.",
            code="workspace_path_traversal",
        )

    normalized_slashes = raw.replace("\\", "/")
    raw_segments = normalized_slashes.split("/")
    clean_segments: list[str] = []
    for seg in raw_segments:
        if seg == "" or seg == ".":
            continue
        if seg == ".." or seg.startswith("~") or ":" in seg:
            raise CodeVistaSecurityError(
                f"workspace_rel_path segment {seg!r} is forbidden (path traversal blocked).",
                code="workspace_path_traversal",
            )
        if _LEADING_FLAG_RE.match(seg):
            raise CodeVistaSecurityError(
                f"workspace_rel_path segment {seg!r} must not start with CLI option flags.",
                code="unsafe_argv_injection",
            )
        clean_segments.append(seg)

    canonical_rel = "/".join(clean_segments) if clean_segments else "."

    # Walk existing segments to detect symlink escape before final resolution.
    cursor = root_path
    for seg in clean_segments:
        cursor = cursor / seg
        if cursor.is_symlink():
            target = cursor.resolve()
            if not target.is_relative_to(root_path):
                raise CodeVistaSecurityError(
                    "workspace_rel_path contains a symlink escaping the configured workspace.",
                    code="workspace_path_traversal",
                )

    candidate = (root_path.joinpath(*clean_segments) if clean_segments else root_path).resolve()
    if not candidate.is_relative_to(root_path):
        raise CodeVistaSecurityError(
            "workspace_rel_path resolves outside the configured workspace root.",
            code="workspace_path_traversal",
        )

    if must_exist and not candidate.is_dir():
        raise CodeVistaSecurityError(
            f"Resolved workspace path {canonical_rel!r} does not exist or is not a directory.",
            code="workspace_path_not_found",
        )

    return canonical_rel, candidate


async def _emit_log(on_log: LogCallback | None, level: str, message: str) -> None:
    if on_log is None:
        return
    try:
        res = on_log(level, sanitize_log_text(message))
        if inspect.isawaitable(res):
            await res
    except Exception:
        pass


def _decode_bounded(raw: bytes | None) -> str:
    if not raw:
        return ""
    truncated = len(raw) > MAX_OUTPUT_BYTES
    chunk = raw[:MAX_OUTPUT_BYTES]
    text = sanitize_log_text(chunk.decode("utf-8", errors="replace"))
    if truncated:
        text += "\n...[truncated]"
    return text


async def _terminate_subprocess_fast(proc: asyncio.subprocess.Process) -> None:
    """Terminate and reap a child process within the < 500ms kill-switch budget."""
    if proc.returncode is not None:
        return
    try:
        proc.terminate()
    except ProcessLookupError:
        return
    except Exception:
        pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=ABORT_TERM_GRACE_SEC)
        return
    except asyncio.TimeoutError:
        pass
    try:
        proc.kill()
    except ProcessLookupError:
        return
    except Exception:
        pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=ABORT_KILL_WAIT_SEC)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# CodeVista Adapter
# ---------------------------------------------------------------------------


class CodeVistaAdapter:
    """Workstation-side CodeVista capability executor with mandatory local confirmation."""

    def __init__(
        self,
        *,
        confirm_callback: ConfirmCallback | None = None,
        mock_mode: bool = False,
        codevista_bin: str = DEFAULT_CODEVISTA_BIN,
        workspace_root: str | Path | None = None,
        mock_delay_sec: float = 0.0,
        require_confirm_for_query: bool = True,
    ) -> None:
        self.confirm_callback: ConfirmCallback | None = confirm_callback
        self.mock_mode: bool = bool(mock_mode)
        self.codevista_bin: str = validate_codevista_bin(codevista_bin)
        self.workspace_root: Path = (
            Path(workspace_root).resolve() if workspace_root is not None else Path.cwd().resolve()
        )
        self.mock_delay_sec: float = max(0.0, float(mock_delay_sec))
        self.require_confirm_for_query: bool = bool(require_confirm_for_query)

    def validate_workspace_path(self, workspace_rel_path: Any) -> tuple[str, Path]:
        """Validate and resolve a relative workspace path under ``self.workspace_root``."""
        return resolve_workspace_rel_path(
            workspace_rel_path,
            workspace_root=self.workspace_root,
            must_exist=not self.mock_mode,
        )

    def build_ide_task_argv(
        self,
        *,
        mode: str,
        workspace_path: Path,
        task_prompt: str,
    ) -> list[str]:
        """Construct a strict ``shell=False`` argv list for ``codevista.ide_task``."""
        if mode not in _VALID_MODES_SET:
            raise CodeVistaSecurityError(
                f"Unsupported CodeVista mode {mode!r}; expected one of {sorted(_VALID_MODES_SET)}.",
                code="invalid_mode",
            )
        safe_bin = validate_codevista_bin(self.codevista_bin)
        safe_prompt = validate_safe_text_arg(
            task_prompt,
            field_name="task_prompt",
            max_length=MAX_TASK_PROMPT_CHARS,
        )
        return [
            safe_bin,
            "ide-task",
            "--mode",
            mode,
            "--workspace",
            str(workspace_path),
            "--prompt",
            safe_prompt,
        ]

    def build_open_query_argv(
        self,
        *,
        workspace_path: Path,
        query: str,
    ) -> list[str]:
        """Construct a strict ``shell=False`` argv list for ``codevista.open_and_query``."""
        safe_bin = validate_codevista_bin(self.codevista_bin)
        safe_query = validate_safe_text_arg(
            query,
            field_name="query",
            max_length=MAX_QUERY_CHARS,
        )
        return [
            safe_bin,
            "query",
            "--workspace",
            str(workspace_path),
            "--query",
            safe_query,
        ]

    async def _require_local_confirmation(
        self,
        summary: dict[str, Any],
        *,
        mandatory: bool,
        abort_event: asyncio.Event | None,
        on_log: LogCallback | None,
    ) -> bool:
        """Enforce the fail-closed local developer confirmation gate.

        Returns ``True`` if confirmed, ``False`` only when ``mandatory=False``
        and no callback is configured. Raises ``CodeVistaConfirmationDeniedError``
        whenever confirmation is missing (when mandatory), denied, or errors.
        """
        if abort_event is not None and abort_event.is_set():
            return False

        if self.confirm_callback is None:
            if mandatory:
                await _emit_log(
                    on_log,
                    "warn",
                    f"Blocked {summary.get('capability_id')}: no local confirm_callback configured (fail-closed).",
                )
                raise CodeVistaConfirmationDeniedError(
                    "Local developer confirmation denied (fail-closed: no confirm_callback configured).",
                    code="local_dev_confirmation_denied",
                    summary=summary,
                )
            return False

        await _emit_log(
            on_log,
            "info",
            f"Requesting local developer confirmation for {summary.get('capability_id')} "
            f"(mode={summary.get('mode')}, workspace={summary.get('workspace_rel_path')}).",
        )

        try:
            raw_decision = self.confirm_callback(copy.deepcopy(summary))
            if inspect.isawaitable(raw_decision):
                if abort_event is not None:
                    confirm_task = asyncio.ensure_future(raw_decision)
                    abort_task = asyncio.create_task(abort_event.wait())
                    done, pending = await asyncio.wait(
                        {confirm_task, abort_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                    if abort_task in done and abort_event.is_set():
                        return False
                    decision = confirm_task.result()
                else:
                    decision = await raw_decision
            else:
                decision = raw_decision
        except CodeVistaConfirmationDeniedError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await _emit_log(
                on_log,
                "warn",
                f"Local developer confirmation callback failed (fail-closed): {exc}",
            )
            raise CodeVistaConfirmationDeniedError(
                f"Local developer confirmation callback failed (fail-closed): {exc}",
                code="local_dev_confirmation_denied",
                summary=summary,
            ) from exc

        if decision is not True:
            await _emit_log(
                on_log,
                "warn",
                f"Local developer denied confirmation for {summary.get('capability_id')}.",
            )
            raise CodeVistaConfirmationDeniedError(
                f"Local developer denied confirmation for {summary.get('capability_id')}.",
                code="local_dev_confirmation_denied",
                summary=summary,
            )

        await _emit_log(
            on_log,
            "info",
            f"Local developer approved {summary.get('capability_id')}.",
        )
        return True

    async def _run_subprocess(
        self,
        argv: list[str],
        *,
        cwd: Path,
        timeout_sec: int,
        abort_event: asyncio.Event | None,
    ) -> tuple[str, int | None, str, str]:
        """Run ``argv`` with ``shell=False`` and ``< 500ms`` abort handling.

        Returns ``(outcome, exit_code, stdout, stderr)`` where ``outcome`` is
        ``"ok"`` or ``"aborted"``.
        """
        if abort_event is not None and abort_event.is_set():
            return ("aborted", None, "", "")

        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(cwd),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise CodeVistaExecutionError(
                f"CodeVista CLI binary {argv[0]!r} was not found on this workstation.",
                code="codevista_not_found",
            ) from exc

        comm_task = asyncio.create_task(proc.communicate())
        abort_task: asyncio.Task[bool] | None = (
            asyncio.create_task(abort_event.wait()) if abort_event is not None else None
        )
        wait_set: set[asyncio.Task[Any]] = {comm_task}
        if abort_task is not None:
            wait_set.add(abort_task)

        try:
            done, pending = await asyncio.wait(
                wait_set,
                timeout=float(timeout_sec),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                for p in pending:
                    p.cancel()
                await _terminate_subprocess_fast(proc)
                raise CodeVistaExecutionError(
                    f"CodeVista command exceeded timeout ({timeout_sec}s).",
                    code="codevista_timeout",
                )

            if abort_task is not None and abort_task in done and abort_event is not None and abort_event.is_set():
                if not comm_task.done():
                    comm_task.cancel()
                await _terminate_subprocess_fast(proc)
                return ("aborted", None, "", "")

            if abort_task is not None and not abort_task.done():
                abort_task.cancel()

            stdout_bytes, stderr_bytes = comm_task.result()
            return (
                "ok",
                int(proc.returncode if proc.returncode is not None else 0),
                _decode_bounded(stdout_bytes),
                _decode_bounded(stderr_bytes),
            )
        except asyncio.CancelledError:
            if not comm_task.done():
                comm_task.cancel()
            if abort_task is not None and not abort_task.done():
                abort_task.cancel()
            await _terminate_subprocess_fast(proc)
            raise

    async def _sleep_mock_cancellable(
        self,
        abort_event: asyncio.Event | None,
    ) -> bool:
        """Sleep for ``self.mock_delay_sec`` while aborting immediately on ``abort_event``.

        Returns ``True`` if aborted, ``False`` if completed normally.
        """
        if abort_event is not None and abort_event.is_set():
            return True
        if self.mock_delay_sec <= 0:
            return False
        if abort_event is None:
            await asyncio.sleep(self.mock_delay_sec)
            return False
        try:
            await asyncio.wait_for(abort_event.wait(), timeout=self.mock_delay_sec)
            return abort_event.is_set()
        except asyncio.TimeoutError:
            return abort_event.is_set()

    def _clamp_timeout(
        self,
        raw_timeout: Any,
        *,
        default_sec: int,
        max_sec: int,
        ctx: Any,
    ) -> int:
        if raw_timeout is None:
            effective = default_sec
        elif _is_strict_int(raw_timeout) and 5 <= raw_timeout <= max_sec:
            effective = raw_timeout
        else:
            raise CodeVistaSecurityError(
                f"max_duration_sec must be an integer between 5 and {max_sec}.",
                code="invalid_codevista_input",
            )
        lease_max = getattr(ctx, "max_duration_sec", None) if ctx is not None else None
        if _is_strict_int(lease_max) and lease_max > 0:
            effective = min(effective, int(lease_max))
        return max(1, effective)

    async def execute_ide_task(
        self,
        task_input: Mapping[str, Any],
        *,
        ctx: Any = None,
        abort_event: asyncio.Event | None = None,
        on_log: LogCallback | None = None,
    ) -> dict[str, Any]:
        """Execute ``codevista.ide_task`` with mandatory local developer confirmation."""
        started = time.monotonic()
        eff_abort = abort_event if abort_event is not None else getattr(ctx, "abort_event", None)

        if eff_abort is not None and eff_abort.is_set():
            return {
                "status": "aborted",
                "error_code": "task_aborted",
                "capability_id": CODEVISTA_IDE_TASK_ID,
                "message": "Task aborted before execution.",
                "confirmed_locally": False,
                "duration_ms": 0,
                "mock": self.mock_mode,
            }

        if not isinstance(task_input, Mapping):
            raise CodeVistaSecurityError(
                "task_input must be a JSON object.",
                code="invalid_codevista_input",
            )

        # 1. Validate inputs & workspace containment BEFORE prompting the developer.
        task_prompt = validate_safe_text_arg(
            task_input.get("task_prompt"),
            field_name="task_prompt",
            max_length=MAX_TASK_PROMPT_CHARS,
        )
        mode = str(task_input.get("mode") or "analyze").strip()
        if mode not in _VALID_MODES_SET:
            raise CodeVistaSecurityError(
                f"Invalid mode {mode!r}; expected one of {sorted(_VALID_MODES_SET)}.",
                code="invalid_mode",
            )
        rel_path, resolved_ws = self.validate_workspace_path(task_input.get("workspace_rel_path"))
        timeout_sec = self._clamp_timeout(
            task_input.get("max_duration_sec"),
            default_sec=DEFAULT_IDE_TASK_MAX_DURATION_SEC,
            max_sec=1800,
            ctx=ctx,
        )

        # 2. Construct strict shell=False argv list.
        argv = self.build_ide_task_argv(
            mode=mode,
            workspace_path=resolved_ws,
            task_prompt=task_prompt,
        )

        # 3. MANDATORY Local Developer Confirmation Gate (cannot be disabled by payload!).
        summary: dict[str, Any] = {
            "capability_id": CODEVISTA_IDE_TASK_ID,
            "action": "ide_task",
            "mode": mode,
            "mutating": mode in _MUTATING_MODES,
            "workspace_rel_path": rel_path,
            "workspace_resolved_path": str(resolved_ws),
            "prompt_preview": sanitize_log_text(task_prompt[:240]),
            "max_duration_sec": timeout_sec,
            "require_local_confirm": True,
            "run_id": str(getattr(ctx, "run_id", "") or ""),
            "step_run_id": str(getattr(ctx, "step_run_id", "") or ""),
            "project_id": str(getattr(ctx, "project_id", "") or ""),
        }
        confirmed = await self._require_local_confirmation(
            summary,
            mandatory=True,
            abort_event=eff_abort,
            on_log=on_log,
        )

        if eff_abort is not None and eff_abort.is_set():
            return {
                "status": "aborted",
                "error_code": "task_aborted",
                "capability_id": CODEVISTA_IDE_TASK_ID,
                "mode": mode,
                "workspace_rel_path": rel_path,
                "confirmed_locally": confirmed,
                "message": "Task aborted by kill switch or user stop.",
                "duration_ms": int((time.monotonic() - started) * 1000),
                "mock": self.mock_mode,
            }

        # 4. Execute (Mock or Real shell=False Subprocess).
        if self.mock_mode:
            await _emit_log(
                on_log,
                "info",
                f"[mock] Executing codevista.ide_task mode={mode} workspace={rel_path}",
            )
            aborted = await self._sleep_mock_cancellable(eff_abort)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            if aborted:
                return {
                    "status": "aborted",
                    "error_code": "task_aborted",
                    "capability_id": CODEVISTA_IDE_TASK_ID,
                    "mode": mode,
                    "workspace_rel_path": rel_path,
                    "confirmed_locally": confirmed,
                    "message": "Task aborted by kill switch or user stop.",
                    "duration_ms": elapsed_ms,
                    "mock": True,
                }
            patch_preview = (
                f"--- a/{rel_path}/README.md\n+++ b/{rel_path}/README.md\n@@ -1 +1 @@\n+# mock patch\n"
                if mode == "propose_patch"
                else None
            )
            return {
                "status": "succeeded",
                "capability_id": CODEVISTA_IDE_TASK_ID,
                "mode": mode,
                "workspace_rel_path": rel_path,
                "confirmed_locally": confirmed,
                "exit_code": 0,
                "summary": f"[mock] CodeVista {mode} completed in {rel_path}",
                "stdout": f"mock-codevista ide-task ({mode}) ok",
                "stderr": "",
                "patch_preview": patch_preview,
                "duration_ms": elapsed_ms,
                "mock": True,
            }

        await _emit_log(
            on_log,
            "info",
            f"Executing codevista.ide_task mode={mode} workspace={rel_path}",
        )
        outcome, exit_code, stdout, stderr = await self._run_subprocess(
            argv,
            cwd=resolved_ws,
            timeout_sec=timeout_sec,
            abort_event=eff_abort,
        )
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if outcome == "aborted":
            return {
                "status": "aborted",
                "error_code": "task_aborted",
                "capability_id": CODEVISTA_IDE_TASK_ID,
                "mode": mode,
                "workspace_rel_path": rel_path,
                "confirmed_locally": confirmed,
                "exit_code": None,
                "message": "Task aborted by kill switch or user stop.",
                "duration_ms": elapsed_ms,
                "mock": False,
            }
        if exit_code != 0:
            raise CodeVistaExecutionError(
                f"CodeVista ide_task exited with code {exit_code}: {stderr[:240]}",
                code="codevista_execution_failed",
                exit_code=exit_code,
            )

        summary_line = stdout.splitlines()[0] if stdout.strip() else f"CodeVista {mode} completed."
        return {
            "status": "succeeded",
            "capability_id": CODEVISTA_IDE_TASK_ID,
            "mode": mode,
            "workspace_rel_path": rel_path,
            "confirmed_locally": confirmed,
            "exit_code": exit_code,
            "summary": summary_line[:512],
            "stdout": stdout,
            "stderr": stderr,
            "patch_preview": stdout if mode == "propose_patch" else None,
            "duration_ms": elapsed_ms,
            "mock": False,
        }

    async def execute_open_and_query(
        self,
        task_input: Mapping[str, Any],
        *,
        ctx: Any = None,
        abort_event: asyncio.Event | None = None,
        on_log: LogCallback | None = None,
    ) -> dict[str, Any]:
        """Execute ``codevista.open_and_query`` (read-only IDE context query)."""
        started = time.monotonic()
        eff_abort = abort_event if abort_event is not None else getattr(ctx, "abort_event", None)

        if eff_abort is not None and eff_abort.is_set():
            return {
                "status": "aborted",
                "error_code": "task_aborted",
                "capability_id": CODEVISTA_OPEN_QUERY_ID,
                "message": "Task aborted before execution.",
                "confirmed_locally": False,
                "duration_ms": 0,
                "mock": self.mock_mode,
            }

        if not isinstance(task_input, Mapping):
            raise CodeVistaSecurityError(
                "task_input must be a JSON object.",
                code="invalid_codevista_input",
            )

        # 1. Validate inputs & workspace containment.
        query = validate_safe_text_arg(
            task_input.get("query"),
            field_name="query",
            max_length=MAX_QUERY_CHARS,
        )
        rel_path, resolved_ws = self.validate_workspace_path(task_input.get("workspace_rel_path"))
        timeout_sec = self._clamp_timeout(
            task_input.get("max_duration_sec"),
            default_sec=DEFAULT_OPEN_QUERY_MAX_DURATION_SEC,
            max_sec=900,
            ctx=ctx,
        )

        # 2. Construct strict shell=False argv list.
        argv = self.build_open_query_argv(
            workspace_path=resolved_ws,
            query=query,
        )

        # 3. Local developer confirmation gate (fail-closed by default on dev workstation).
        summary: dict[str, Any] = {
            "capability_id": CODEVISTA_OPEN_QUERY_ID,
            "action": "open_and_query",
            "mode": "query",
            "mutating": False,
            "workspace_rel_path": rel_path,
            "workspace_resolved_path": str(resolved_ws),
            "prompt_preview": sanitize_log_text(query[:240]),
            "max_duration_sec": timeout_sec,
            "require_local_confirm": self.require_confirm_for_query,
            "run_id": str(getattr(ctx, "run_id", "") or ""),
            "step_run_id": str(getattr(ctx, "step_run_id", "") or ""),
            "project_id": str(getattr(ctx, "project_id", "") or ""),
        }
        confirmed = await self._require_local_confirmation(
            summary,
            mandatory=self.require_confirm_for_query,
            abort_event=eff_abort,
            on_log=on_log,
        )

        if eff_abort is not None and eff_abort.is_set():
            return {
                "status": "aborted",
                "error_code": "task_aborted",
                "capability_id": CODEVISTA_OPEN_QUERY_ID,
                "workspace_rel_path": rel_path,
                "confirmed_locally": confirmed,
                "message": "Task aborted by kill switch or user stop.",
                "duration_ms": int((time.monotonic() - started) * 1000),
                "mock": self.mock_mode,
            }

        # 4. Execute (Mock or Real shell=False Subprocess).
        if self.mock_mode:
            await _emit_log(
                on_log,
                "info",
                f"[mock] Executing codevista.open_and_query workspace={rel_path}",
            )
            aborted = await self._sleep_mock_cancellable(eff_abort)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            if aborted:
                return {
                    "status": "aborted",
                    "error_code": "task_aborted",
                    "capability_id": CODEVISTA_OPEN_QUERY_ID,
                    "workspace_rel_path": rel_path,
                    "confirmed_locally": confirmed,
                    "message": "Task aborted by kill switch or user stop.",
                    "duration_ms": elapsed_ms,
                    "mock": True,
                }
            return {
                "status": "succeeded",
                "capability_id": CODEVISTA_OPEN_QUERY_ID,
                "workspace_rel_path": rel_path,
                "confirmed_locally": confirmed,
                "exit_code": 0,
                "answer": f"[mock] Query answered for {rel_path}: {query[:120]}",
                "stdout": "mock-codevista query ok",
                "stderr": "",
                "duration_ms": elapsed_ms,
                "mock": True,
            }

        await _emit_log(
            on_log,
            "info",
            f"Executing codevista.open_and_query workspace={rel_path}",
        )
        outcome, exit_code, stdout, stderr = await self._run_subprocess(
            argv,
            cwd=resolved_ws,
            timeout_sec=timeout_sec,
            abort_event=eff_abort,
        )
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if outcome == "aborted":
            return {
                "status": "aborted",
                "error_code": "task_aborted",
                "capability_id": CODEVISTA_OPEN_QUERY_ID,
                "workspace_rel_path": rel_path,
                "confirmed_locally": confirmed,
                "exit_code": None,
                "message": "Task aborted by kill switch or user stop.",
                "duration_ms": elapsed_ms,
                "mock": False,
            }
        if exit_code != 0:
            raise CodeVistaExecutionError(
                f"CodeVista open_and_query exited with code {exit_code}: {stderr[:240]}",
                code="codevista_execution_failed",
                exit_code=exit_code,
            )

        return {
            "status": "succeeded",
            "capability_id": CODEVISTA_OPEN_QUERY_ID,
            "workspace_rel_path": rel_path,
            "confirmed_locally": confirmed,
            "exit_code": exit_code,
            "answer": stdout.strip(),
            "stdout": stdout,
            "stderr": stderr,
            "duration_ms": elapsed_ms,
            "mock": False,
        }

    async def execute(
        self,
        capability_id: str,
        task_input: Mapping[str, Any],
        *,
        ctx: Any = None,
        abort_event: asyncio.Event | None = None,
        on_log: LogCallback | None = None,
    ) -> dict[str, Any]:
        """Dispatch either ``codevista.ide_task`` or ``codevista.open_and_query``."""
        if capability_id == CODEVISTA_IDE_TASK_ID:
            return await self.execute_ide_task(
                task_input,
                ctx=ctx,
                abort_event=abort_event,
                on_log=on_log,
            )
        if capability_id == CODEVISTA_OPEN_QUERY_ID:
            return await self.execute_open_and_query(
                task_input,
                ctx=ctx,
                abort_event=abort_event,
                on_log=on_log,
            )
        raise CodeVistaSecurityError(
            f"Unsupported CodeVista capability_id {capability_id!r}.",
            code="unsupported_capability",
        )


def register_codevista_executors(
    runner: Any,
    *,
    confirm_callback: ConfirmCallback | None = None,
    mock_mode: bool = False,
    codevista_bin: str = DEFAULT_CODEVISTA_BIN,
    workspace_root: str | Path | None = None,
    mock_delay_sec: float = 0.0,
    require_confirm_for_query: bool = True,
) -> CodeVistaAdapter:
    """Register ``codevista.ide_task`` and ``codevista.open_and_query`` on a ``PBRunner``."""
    adapter = CodeVistaAdapter(
        confirm_callback=confirm_callback,
        mock_mode=mock_mode,
        codevista_bin=codevista_bin,
        workspace_root=workspace_root,
        mock_delay_sec=mock_delay_sec,
        require_confirm_for_query=require_confirm_for_query,
    )

    async def _ide_task_handler(ctx: Any, task_input: dict[str, Any]) -> dict[str, Any]:
        async def _on_log(level: str, message: str) -> None:
            await ctx.log(message, level=level)

        return await adapter.execute_ide_task(
            task_input,
            ctx=ctx,
            abort_event=getattr(ctx, "abort_event", None),
            on_log=_on_log,
        )

    async def _open_query_handler(ctx: Any, task_input: dict[str, Any]) -> dict[str, Any]:
        async def _on_log(level: str, message: str) -> None:
            await ctx.log(message, level=level)

        return await adapter.execute_open_and_query(
            task_input,
            ctx=ctx,
            abort_event=getattr(ctx, "abort_event", None),
            on_log=_on_log,
        )

    runner.register_executor(CODEVISTA_IDE_TASK_CAPABILITY, _ide_task_handler)
    runner.register_executor(CODEVISTA_OPEN_QUERY_CAPABILITY, _open_query_handler)
    return adapter


__all__ = [
    "CODEVISTA_CAPABILITY_VERSION",
    "CODEVISTA_IDE_TASK_CAPABILITY",
    "CODEVISTA_IDE_TASK_ID",
    "CODEVISTA_MODES",
    "CODEVISTA_OPEN_QUERY_CAPABILITY",
    "CODEVISTA_OPEN_QUERY_ID",
    "CodeVistaAdapter",
    "CodeVistaConfirmationDeniedError",
    "CodeVistaExecutionError",
    "CodeVistaSecurityError",
    "DEFAULT_CODEVISTA_BIN",
    "get_codevista_capability_descriptors",
    "register_codevista_executors",
    "resolve_workspace_rel_path",
    "validate_codevista_bin",
    "validate_safe_text_arg",
]
