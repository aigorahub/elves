"""Lane A (fast) implementer operator helpers.

Host-owned commands for prepare / launch argv / gate / resume-batch / status.
Launch and resume-batch print argv; the host starts the worker. Network is never
required for prepare/status.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping

from .acceptance import normalize_batch_id
from .adapters import reject_fugu_implementation_route
from .context import collect_secret_env_values, redact_text
from .executables import resolve_executable_for_launch
from .isolation import _managed_implement_env
from .schema import AMBIGUOUS_SESSION_TOKENS, ValidationIssue
from .storage import (
    StorageError,
    atomic_write_json,
    directory_lock,
    ensure_private_dir as ensure_storage_dir,
    list_repo_store_files,
    read_json,
)

DEFAULT_MODEL = "auto"
DEFAULT_PERMISSION_MODE = "auto"
DEFAULT_LANE = "fast"
DEFAULT_GIT_MODE = "branch_progress"
DEFAULT_EXECUTABLE = "grok"
# Generic/non-Grok adapters retain their existing balanced default. Grok Build
# delegation explicitly uses its highest supported effort by default.
DEFAULT_EFFORT = "medium"
GROK_DEFAULT_EFFORT = "high"
FORBIDDEN_DEFAULT_PERMISSION = "dontAsk"
# Required for unattended headless tool use. Grok Build 0.2.101 gives an explicit
# --permission-mode precedence over yolo, so trusted launches emit --always-approve alone.

GROK_LIVE_DEFAULT = DEFAULT_MODEL


def require_exact_grok_session_uuid(session_id: str) -> str:
    """Require the canonical UUID grammar accepted by installed Grok Build."""
    value = str(session_id or "").strip()
    try:
        parsed = uuid.UUID(value)
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValidationIssue(
            "invalid_grok_session_uuid",
            "Grok session identity must be an exact canonical UUID",
        ) from exc
    canonical = str(parsed)
    if value != canonical:
        raise ValidationIssue(
            "invalid_grok_session_uuid",
            "Grok session identity must use canonical lowercase UUID grammar",
        )
    return canonical


def _require_nonnegative_batch(batch: Any) -> int:
    normalized = normalize_batch_id(batch)
    if normalized is None:
        raise ValidationIssue(
            "implement_batch_invalid",
            "Batch must be B0, B1+, or an unambiguous non-negative integer",
        )
    return normalized

RUNTIME_REL = Path(".elves") / "runtime" / "implement"
STATE_NAME = "state.json"
GATES_DIRNAME = "gates"
DONE_DIRNAME = "done"
PACKETS_REL = Path(".elves") / "runtime" / "packets"
MAX_DONE_REPORT_BYTES = 256 * 1024
MAX_STATE_BYTES = 256 * 1024

_GATE_SECRET_FIELD_RE = re.compile(
    r"(?i)(?:api[_-]?key|[A-Za-z0-9_-]*token|jwt|bearer|authorization|auth|"
    r"password|passwd|secret|credentials?|cookie|private[_-]?key)"
    r"(?:_value|_header)?$"
)

_RAN_RE = re.compile(r"^Ran\s+(\d+)\s+tests?\b", re.MULTILINE)
_FAIL_RE = re.compile(
    r"FAILED\s*\((?:[^)]*failures=(\d+))?[^)]*(?:errors=(\d+))?[^)]*\)"
)
_SKIP_RE = re.compile(r"(?:skipped=(\d+)|OK\s*\([^)]*skipped=(\d+))", re.IGNORECASE)


@dataclass
class ImplementState:
    """Persisted implementer metadata under .elves/runtime/implement/."""

    lane: str = DEFAULT_LANE
    git_mode: str = DEFAULT_GIT_MODE
    adapter: str = "grok-build"
    model: str = DEFAULT_MODEL
    permission_mode: str = DEFAULT_PERMISSION_MODE
    worktree: str = ""
    branch: str | None = None
    session_id: str | None = None
    executable: str = DEFAULT_EXECUTABLE
    subagents: bool = True
    created_at: str = ""
    updated_at: str = ""
    last_batch: int | None = None
    last_packet: str | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ImplementState:
        known = set(cls.__dataclass_fields__)
        filtered = {k: v for k, v in data.items() if k in known}
        return cls(**filtered)


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def implement_root(repo_root: Path) -> Path:
    return Path(repo_root).resolve() / RUNTIME_REL


def state_path(repo_root: Path) -> Path:
    return implement_root(repo_root) / STATE_NAME


def gates_dir(repo_root: Path) -> Path:
    return implement_root(repo_root) / GATES_DIRNAME


def done_dir(repo_root: Path) -> Path:
    return implement_root(repo_root) / DONE_DIRNAME


def _runtime_directory_paths(repo_root: Path) -> tuple[Path, ...]:
    base = Path(repo_root).resolve()
    return (
        base / ".elves",
        base / ".elves" / "runtime",
        implement_root(base),
        gates_dir(base),
        done_dir(base),
    )


def _storage_issue(
    exc: StorageError,
    *,
    path: Path,
    operation: str,
) -> ValidationIssue:
    if exc.code in {"symlink_component", "symlink_leaf", "unsafe_store_leaf"}:
        code = "implement_runtime_symlink"
        message = "Implement runtime components must not be symbolic links"
    elif exc.code == "unsafe_link_count":
        code = "implement_runtime_hardlink"
        message = "Implement runtime files must have exactly one hard link"
    elif exc.code in {
        "non_directory_component",
        "unsafe_file_type",
        "unsafe_path_component",
    }:
        code = "implement_runtime_component_invalid"
        message = "Implement runtime component has an unexpected file type"
    else:
        code = "implement_runtime_storage_error"
        message = f"Unable to {operation} implement runtime storage ({exc.code})"
    return ValidationIssue(code, message, path=str(path))


def _write_private_json(
    repo_root: Path,
    path: Path,
    payload: Mapping[str, Any],
) -> None:
    """Atomically replace one JSON leaf through the repo-root descriptor boundary."""
    try:
        atomic_write_json(path, payload, repo_root=Path(repo_root))
    except StorageError as exc:
        raise _storage_issue(exc, path=path, operation="write") from exc


def ensure_implement_dirs(repo_root: Path) -> Path:
    """Create implement runtime tree with mode 0700. No network."""
    root = implement_root(repo_root)
    # Ensure parent .elves/runtime chain exists and is private when we create it.
    for part in _runtime_directory_paths(repo_root):
        try:
            ensure_storage_dir(part, repo_root=Path(repo_root), mode=0o700)
        except StorageError as exc:
            raise _storage_issue(exc, path=part, operation="create") from exc
    return root


def load_state(repo_root: Path) -> ImplementState | None:
    path = state_path(repo_root)
    try:
        data = read_json(
            path,
            repo_root=Path(repo_root),
            max_bytes=MAX_STATE_BYTES,
        )
    except StorageError as exc:
        if exc.code == "not_found":
            return None
        if exc.code == "record_too_large":
            raise ValidationIssue(
                "implement_state_invalid",
                f"Implement state exceeds {MAX_STATE_BYTES} bytes",
                path=str(path),
            ) from exc
        if exc.code == "invalid_utf8":
            raise ValidationIssue(
                "implement_state_invalid",
                "Implement state is not valid UTF-8",
                path=str(path),
            ) from exc
        if exc.code == "malformed_json":
            message = (
                f"Implement state is not a JSON object: {path}"
                if "JSON object required" in exc.message
                else f"Implement state is not valid JSON: {path}"
            )
            raise ValidationIssue(
                "implement_state_invalid",
                message,
                path=str(path),
            ) from exc
        raise _storage_issue(exc, path=path, operation="read") from exc
    try:
        return ImplementState.from_dict(data)
    except (TypeError, ValueError, KeyError) as exc:
        raise ValidationIssue(
            "implement_state_invalid",
            f"Implement state has invalid fields: {path} ({exc})",
            path=str(path),
        ) from exc


@contextmanager
def _locked_state(repo_root: Path) -> Iterator[ImplementState | None]:
    root = ensure_implement_dirs(repo_root)
    try:
        with directory_lock(root, name="state.lock", repo_root=Path(repo_root)):
            yield load_state(repo_root)
    except StorageError as exc:
        raise _storage_issue(exc, path=state_path(repo_root), operation="lock") from exc


def _write_state(repo_root: Path, state: ImplementState) -> Path:
    path = state_path(repo_root)
    state.updated_at = _utc_now()
    _write_private_json(repo_root, path, state.to_dict())
    return path


def save_state(repo_root: Path, state: ImplementState) -> Path:
    # Preparation and launch can span a capability probe. Only a gate may
    # advance existing progress. A newly reported provider ID keeps its history.
    with _locked_state(repo_root) as current:
        if current and current.session_id in (None, state.session_id):
            if current.last_batch is not None:
                state.last_batch = current.last_batch
        return _write_state(repo_root, state)


def _reject_legacy_omp(adapter: str) -> None:
    # omp support lives in the full-run and native-worker routes. The legacy
    # launch path has model handling for Grok, OpenCode, and Devin only.
    if adapter == "omp-cli":
        raise ValidationIssue(
            "implement_omp_use_full_run",
            "The legacy implement route does not support the omp-cli adapter",
            hint=(
                "Use `implement full-run-prepare --adapter omp-cli` or "
                "`native-worker --host omp`"
            ),
        )


def prepare_implement(
    repo_root: Path,
    *,
    worktree: str | Path | None = None,
    model: str | None = None,
    session_id: str | None = None,
    branch: str | None = None,
    lane: str | None = None,
    git_mode: str | None = None,
    permission_mode: str | None = None,
    executable: str | None = None,
    adapter: str | None = None,
) -> dict[str, Any]:
    """Record implementer metadata. Creates dirs mode 0700. No network.

    A rerun for the recorded session keeps every recorded value that the call
    omits. A different session id starts from the first-call defaults.
    """
    existing = load_state(repo_root)
    requested_sid = (session_id or "").strip() or None
    recorded_sid = existing.session_id if existing else None
    # A state saved before the provider reported its session id (OpenCode
    # captures it after the first turn) belongs to the session named next.
    prior = (
        existing
        if existing is not None
        and (requested_sid is None or recorded_sid is None or requested_sid == recorded_sid)
        else None
    )

    adapter_name = (
        (adapter or "").strip().lower()
        or (prior.adapter if prior else "")
        or "grok-build"
    )
    if adapter_name in {"opencode", "opencode-labor"}:
        adapter_name = "opencode-cli"
    # Model and executable belong to one provider, so a changed adapter must not
    # carry them across.
    route = prior if prior is not None and prior.adapter == adapter_name else None
    is_opencode = adapter_name == "opencode-cli"
    is_devin = adapter_name == "devin-cli"
    default_model = (
        "openrouter/qwen/qwen3-max" if is_opencode else
        "swe-1-7-lightning" if is_devin else
        GROK_LIVE_DEFAULT
    )
    default_exe = (
        "opencode" if is_opencode else
        "devin" if is_devin else
        DEFAULT_EXECUTABLE
    )
    raw_model = (model or "").strip() or (route.model if route else "") or default_model
    exe_value = (
        (executable or "").strip() or (route.executable if route else "") or default_exe
    )
    mode = (
        (permission_mode or "").strip()
        or (prior.permission_mode if prior else "")
        or DEFAULT_PERMISSION_MODE
    )
    reject_fugu_implementation_route(
        adapter_name,
        exe_value,
        requested_model=raw_model,
    )
    _reject_legacy_omp(adapter_name)
    if mode == FORBIDDEN_DEFAULT_PERMISSION and not is_opencode:
        # Explicit dontAsk is allowed only if the operator forces it; prepare still
        # warns by refusing to treat it as the lane default — block as product rule.
        raise ValidationIssue(
            "implement_dontask_forbidden",
            "permission_mode=dontAsk is forbidden for Lane A prepare (use auto or acceptEdits)",
            hint="Default is auto; never default headless to dontAsk",
        )

    now = _utc_now()
    resolved_model, _resolved_effort, alias_notes = resolve_implement_model(
        raw_model, adapter=adapter_name
    )
    if worktree:
        wt = str(Path(worktree).expanduser().resolve())
    elif prior is not None and prior.worktree:
        wt = prior.worktree
    else:
        wt = str(Path(repo_root).resolve())
    default_note = {
        "opencode-cli": "OpenCode implement labor (Claude Code–like agent; OpenRouter/other models)",
        "devin-cli": "Devin CLI implement labor (SWE-1.7 Lightning; exact --resume only)",
    }.get(adapter_name, "Lane A fast implementer (default for optional Grok Build)")
    session_note = {
        "opencode-cli": "OpenCode: exact --session preferred; never bare --continue; use --auto carefully",
        "devin-cli": "Devin: host captures provider session id; never bare --continue/-c; never --cwd",
    }.get(adapter_name, "Never pass --no-subagents; never default permission to dontAsk")
    state = ImplementState(
        lane=(lane or "").strip() or (prior.lane if prior else "") or DEFAULT_LANE,
        git_mode=(
            (git_mode or "").strip() or (prior.git_mode if prior else "") or DEFAULT_GIT_MODE
        ),
        adapter=adapter_name,
        model=resolved_model,
        permission_mode=mode,
        worktree=wt,
        branch=branch or (prior.branch if prior else None),
        session_id=(requested_sid or recorded_sid) if prior else requested_sid,
        executable=exe_value,
        subagents=True,
        created_at=prior.created_at if prior and prior.created_at else now,
        updated_at=now,
        last_batch=prior.last_batch if prior else None,
        last_packet=prior.last_packet if prior else None,
        notes=[
            default_note,
            "Host/human launches; CLI prints argv",
            session_note,
            *alias_notes,
        ],
    )
    path = save_state(repo_root, state)
    return {
        "ok": True,
        "action": "prepare",
        "repo_root": str(Path(repo_root).resolve()),
        "runtime_dir": str(implement_root(repo_root)),
        "state_path": str(path),
        "state": state.to_dict(),
        "mutated_repo": False,
        "model_calls_made": False,
        "network_required": False,
    }


def _normalize_permission(mode: str | None) -> str:
    value = (mode or DEFAULT_PERMISSION_MODE).strip() or DEFAULT_PERMISSION_MODE
    if value == FORBIDDEN_DEFAULT_PERMISSION:
        raise ValidationIssue(
            "implement_dontask_forbidden",
            "permission_mode=dontAsk is forbidden for Lane A launch defaults",
            hint="Use auto or acceptEdits; never default to dontAsk",
        )
    return value


def _normalize_devin_permission(mode: str | None) -> str:
    """Map Elves permission-mode vocabulary to Devin CLI modes.

    Devin CLI modes are ``auto``, ``accept-edits``, ``smart``, and ``dangerous``.
    Elves ``auto`` means unattended worker, so it normalizes to ``dangerous``
    (auto-approve all tools) for headless implement. ``acceptEdits`` maps to
    ``accept-edits``; ``bypass`` and ``dangerous`` map to ``dangerous``.
    ``normal`` is accepted as ``auto`` (read-only tools only) but will not
    complete unattended edits.
    """
    value = (mode or DEFAULT_PERMISSION_MODE).strip() or DEFAULT_PERMISSION_MODE
    if value == FORBIDDEN_DEFAULT_PERMISSION:
        raise ValidationIssue(
            "implement_dontask_forbidden",
            "permission_mode=dontAsk is forbidden for Devin CLI",
            hint="Use auto, acceptEdits, smart, or dangerous",
        )
    mapping = {
        "auto": "dangerous",
        "dangerous": "dangerous",
        "bypass": "dangerous",
        "acceptedits": "accept-edits",
        "accept-edits": "accept-edits",
        "smart": "smart",
        "normal": "auto",
    }
    normalized = mapping.get(value.lower())
    if normalized is None:
        raise ValidationIssue(
            "implement_devin_permission_unsupported",
            f"Devin CLI does not support permission-mode `{value}`",
            hint="Use auto, acceptEdits, smart, or dangerous",
        )
    return normalized


def resolve_implement_model(
    model: str | None,
    *,
    effort: str | None = None,
    adapter: str = "grok-build",
) -> tuple[str, str | None, list[str]]:
    """Resolve operator model input to (model_id, effort_or_None, notes).

    Grok values remain exact live-catalog identifiers (or ``auto`` for the
    parsed live default); no hardcoded alias may invent an unavailable model.
    OpenCode ids pass through unchanged. Devin defaults to
    ``swe-1-7-lightning``.
    """
    notes: list[str] = []
    adapter_name = (adapter or "grok-build").strip().lower() or "grok-build"
    explicit_effort = (effort or "").strip() or None
    raw = (model or "").strip()
    if not raw:
        if adapter_name == "devin-cli":
            return "swe-1-7-lightning", explicit_effort or DEFAULT_EFFORT, notes
        if adapter_name == "omp-cli":
            return "google/gemini-2.5-flash", explicit_effort or "high", notes
        if adapter_name in {"opencode-cli", "opencode-labor", "opencode"}:
            return "openrouter/qwen/qwen3-max", explicit_effort, notes
        return GROK_LIVE_DEFAULT, explicit_effort or GROK_DEFAULT_EFFORT, notes

    if adapter_name == "devin-cli":
        return raw, explicit_effort or DEFAULT_EFFORT, notes

    if adapter_name == "omp-cli":
        return raw, explicit_effort or "high", notes

    if adapter_name in {"opencode-cli", "opencode-labor", "opencode"}:
        return raw, explicit_effort, notes

    return raw, explicit_effort or GROK_DEFAULT_EFFORT, notes



def _map_omp_thinking(effort: str | None) -> str:
    """Map Elves effort vocabulary onto omp --thinking levels."""
    value = (effort or "high").strip().lower() or "high"
    allowed = {
        "off",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
        "auto",
    }
    if value in allowed:
        return value
    # common elves effort aliases
    aliases = {
        "extra-high": "xhigh",
        "extra_high": "xhigh",
        "ultrathink": "max",
        "ultra": "max",
    }
    return aliases.get(value, "high")


def _build_omp_launch_argv(
    *,
    session_id: str,
    packet_path: Path,
    cwd_path: Path,
    model: str | None,
    executable: str,
    create: bool,
    effort: str | None,
    yolo: bool,
    profile: str | None = None,
) -> list[str]:
    """Build Oh My Pi (omp) implement argv for trusted full-run.

    Create captures session id from NDJSON (no --session-id). Resume uses exact
    ``--resume <uuid>`` only. Never ``--continue`` / ``-c`` / omp ``--prewalk``.
    """
    exe_hint = (executable or "omp").strip() or "omp"
    exe = resolve_executable_for_launch(exe_hint) or exe_hint
    model_name, effort_name, _notes = resolve_implement_model(
        model, effort=effort, adapter="omp-cli"
    )
    thinking = _map_omp_thinking(effort_name)
    run_profile = (profile or "").strip() or "elves-omp-full-run"
    approval = "yolo" if yolo else "write"

    argv: list[str] = [
        exe,
        "--mode",
        "json",
        "--cwd",
        str(cwd_path),
        "--profile",
        run_profile,
        "--model",
        model_name,
        "--thinking",
        thinking,
        "--approval-mode",
        approval,
    ]
    if not create:
        if not session_id:
            raise ValidationIssue(
                "missing_session_id",
                "OMP resume requires an exact captured provider session uuid",
            )
        if session_id.strip().lower() in AMBIGUOUS_SESSION_TOKENS:
            raise ValidationIssue(
                "ambiguous_session_id",
                f"Session id `{session_id}` is ambiguous and forbidden for OMP resume",
            )
        argv.extend(["--resume", session_id.strip()])
    # Packet path must be a bare argv element so the full-run supervisor can
    # rebind the staged packet snapshot (count(path)==1). omp loads file
    # contents via --append-system-prompt <path>.
    argv.extend(["--append-system-prompt", str(packet_path)])
    argv.append(
        "Implement the Elves worker packet appended to the system prompt. "
        "Follow owned/forbidden surfaces; commit on the assigned feature branch only; "
        "never merge or open PRs."
    )

    if "-c" in argv or "--continue" in argv:
        raise ValidationIssue(
            "ambiguous_session_flag",
            "OMP implement launch must not use bare --continue/-c",
        )
    if "--prewalk" in argv:
        raise ValidationIssue(
            "omp_prewalk_forbidden",
            "omp --prewalk is not Elves prewalk and is forbidden on this lane",
        )
    if "--resume" in argv:
        idx = argv.index("--resume")
        if idx + 1 >= len(argv) or argv[idx + 1].startswith("-"):
            raise ValidationIssue(
                "ambiguous_session_flag",
                "OMP --resume requires an exact session id",
            )
    return argv


def _build_devin_launch_argv(
    *,
    session_id: str,
    packet_path: Path,
    cwd_path: Path,
    model: str | None,
    permission_mode: str,
    executable: str,
    create: bool,
    effort: str | None,
    export_path: str | None,
) -> list[str]:
    """Build Devin CLI implement argv for Lane A / full-run worker.

    The returned argv always includes ``--print`` so the real CLI runs in
    non-interactive mode and the background supervisor does not block on the TUI.
    """
    exe_hint = (executable or "devin").strip() or "devin"
    exe = resolve_executable_for_launch(exe_hint) or exe_hint
    model_name, _effort_name, _alias_notes = resolve_implement_model(
        model, effort=effort, adapter="devin-cli"
    )
    perm = _normalize_devin_permission(permission_mode)

    argv = [exe]
    if not create:
        if not session_id:
            raise ValidationIssue(
                "missing_session_id",
                "Devin resume requires an exact captured provider session id",
            )
        argv.extend(["--resume", session_id])
    # Devin does not accept a pre-allocated session id on create; the host captures
    # the provider UUID from `devin list --format json` after launch.
    argv.extend(["--prompt-file", str(packet_path)])
    # --print is the real non-interactive transport. Without it, devin starts its
    # interactive TUI and the background supervisor may hang.
    argv.append("--print")
    argv.extend(["--model", model_name])
    argv.extend(["--permission-mode", perm])
    if export_path:
        argv.extend(["--export", export_path])

    # Product invariants: no ambiguous session flags.
    if "-c" in argv or "--continue" in argv:
        raise ValidationIssue(
            "ambiguous_session_flag",
            "Devin implement launch must not use bare --continue/-c",
        )
    if "--resume" in argv:
        idx = argv.index("--resume")
        if idx + 1 >= len(argv) or argv[idx + 1].startswith("-"):
            raise ValidationIssue(
                "ambiguous_session_flag",
                "Devin --resume requires an exact session id",
            )
    # working directory is enforced via Popen cwd, not a --cwd flag.
    if "--cwd" in argv:
        raise ValidationIssue(
            "implement_devin_unsupported_flag",
            "Devin CLI does not support --cwd; use Popen cwd instead",
        )
    return argv


def detect_native_grok_goal(
    executable: str = "grok",
    *,
    help_text: str | None = None,
) -> dict[str, object]:
    """Detect advertised headless goal syntax without claiming behavioral qualification.

    Installed Grok may expose `/goal` as a TUI skill without a public headless
    ``--goal`` flag. Help output is advertisement evidence only; a separate
    recorded behavioral probe must qualify goal-mode execution.
    """
    import re
    import shutil
    import subprocess
    import tempfile

    text = help_text
    if text is None:
        resolved = shutil.which(executable) or executable
        try:
            with tempfile.TemporaryDirectory(prefix="elves-grok-goal-probe-") as tmp:
                probe_env = {
                    "HOME": tmp,
                    "GROK_HOME": str(Path(tmp) / "grok"),
                    "XDG_CONFIG_HOME": str(Path(tmp) / "config"),
                    "XDG_CACHE_HOME": str(Path(tmp) / "cache"),
                    "XDG_DATA_HOME": str(Path(tmp) / "data"),
                    "PATH": os.environ.get("PATH") or os.defpath,
                    "LANG": os.environ.get("LANG") or "C.UTF-8",
                }
                proc = subprocess.run(
                    [resolved, "--help"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=8,
                    check=False,
                    env=probe_env,
                )
            text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        except (OSError, subprocess.TimeoutExpired):
            text = ""
    lower = text.lower()
    # Public headless flag (preferred).
    has_goal_flag = bool(re.search(r"--goal\s+<[^>]+>", lower))
    # Explicit noninteractive goal subcommand (not TUI-only /goal mention).
    has_goal_subcommand = bool(
        re.search(r"(?m)^\s*goal\s+", text)
        and "noninteractive" in lower
    )
    # TUI skill mention alone is not headless native goal.
    tui_only = ("/goal" in lower or "goal mode" in lower) and not (
        has_goal_flag or has_goal_subcommand
    )
    if has_goal_flag:
        return {
            "advertised_headless_entrypoint": True,
            "goal_mode_behaviorally_verified": False,
            "native_goal": False,
            "mode": "advertised_headless_entrypoint",
            "fallback": "packet_prompt_headless",
            "detail": "Installed Grok advertises a headless goal entrypoint; behavior is unverified",
            "tui_goal_mentioned": "/goal" in lower or "goal mode" in lower,
        }
    return {
        "advertised_headless_entrypoint": has_goal_subcommand,
        "goal_mode_behaviorally_verified": False,
        "native_goal": False,
        "mode": "headless_compatible_fallback",
        "fallback": "packet_prompt_headless",
        "detail": (
            "No public headless --goal flag; use compatible headless prompt/packet "
            "launch without claiming native goal orchestration"
            + ("; TUI /goal is present but not a headless API" if tui_only else "")
            + (
                "; an advertised goal subcommand is not used without a packet-path contract"
                if has_goal_subcommand
                else ""
            )
        ),
        "tui_goal_mentioned": tui_only or ("/goal" in lower),
    }


def resolve_phase_route(
    *,
    phase: str,
    requested_model: str | None = None,
    requested_effort: str | None = None,
    capability_available: bool = True,
    host: str = "native",
) -> dict[str, object]:
    """Record requested/actual/fallback for phase model + reasoning effort."""
    requested = {
        "phase": phase,
        "model": requested_model,
        "effort": requested_effort,
        "host": host,
    }
    if capability_available and (requested_model or requested_effort):
        return {
            "requested_route": requested,
            "actual_route": {
                "phase": phase,
                "model": requested_model,
                "effort": requested_effort,
                "host": host,
            },
            "fallback_reason": None,
        }
    return {
        "requested_route": requested,
        "actual_route": {
            "phase": phase,
            "model": None,
            "effort": None,
            "host": "native",
            "route": "host-native",
        },
        "fallback_reason": "capability_missing_or_unconfigured; native fallback",
    }


def optional_media_capabilities(
    *,
    image_available: bool | None = None,
    video_available: bool | None = None,
) -> dict[str, object]:
    """Grok image/video are optional discoverable capabilities."""
    def _one(name: str, available: bool | None) -> dict[str, object]:
        if available is True:
            status = "available"
            detail = f"{name} generation capability present"
        elif available is False:
            status = "unavailable"
            detail = f"{name} unavailable on this tier; graceful no-op fallback"
        else:
            status = "unknown"
            detail = f"{name} not probed; treat as optional non-fatal"
        return {
            "name": name,
            "status": status,
            "required": False,
            "default_report_format": False,
            "bounded_ownership": "worker_artifact_host_review",
            "detail": detail,
        }

    return {
        "image": _one("image", image_available),
        "video": _one("video", video_available),
        "policy": "optional_non_fatal_unavailable_tier_fallback",
    }


def build_launch_argv(
    *,
    session_id: str | None = None,
    packet: str | Path,
    cwd: str | Path,
    model: str | None = None,
    permission_mode: str = DEFAULT_PERMISSION_MODE,
    executable: str | None = None,
    create: bool = False,
    effort: str | None = None,
    yolo: bool = True,
    max_turns: int | None = 80,
    output_format: str | None = "json",
    adapter: str = "grok-build",
    check: bool = False,
    native_goal: bool = False,
    export_path: str | None = None,
) -> list[str]:
    """Build headless implementer argv for Grok Build (Lane A), OpenCode, or Devin.

    Grok Build dogfood (0.2.93–0.2.101):
    - ``--prompt-file`` or ``-p`` both trigger headless multi-turn with tools.
    - ``--yolo`` / ``--always-approve`` alone is required for unattended edits;
      do not combine it with an explicit ``--permission-mode auto``.
    - Exact session id only; never bare continue.
    - Optional ``--check`` asks Grok to verify before returning (CLI flag).

    OpenCode (opencode.ai):
    - ``opencode run`` with packet contents as message; ``--auto`` for unattended tools.
    - Model format ``provider/model`` (often via OpenRouter).
    - Exact ``--session <id>`` only (never bare ``--continue``).

    Devin CLI:
    - ``--prompt-file`` for non-interactive initial prompt.
    - ``--print`` is required so the real CLI runs in non-interactive mode and
      the background supervisor does not block on the interactive TUI.
    - Exact ``--resume <id>`` only (never ``--continue`` / bare ``--resume``).
    - ``--model`` pins the model; default ``swe-1-7-lightning``.
    - ``--permission-mode`` is explicit; Elves ``auto`` maps to ``dangerous`` for
      unattended execution.
    - ``--export <path>`` is optional ATIF export.
    """
    packet_path = Path(packet).expanduser().resolve()
    if not packet_path.is_file():
        raise ValidationIssue(
            "packet_missing",
            f"Packet file not found: {packet_path}",
        )
    cwd_path = Path(cwd).expanduser().resolve()
    adapter_name = (adapter or "grok-build").strip().lower()
    reject_fugu_implementation_route(
        adapter_name,
        executable,
        requested_model=model,
    )
    sid = (session_id or "").strip()
    if sid.lower() in AMBIGUOUS_SESSION_TOKENS:
        raise ValidationIssue(
            "ambiguous_session_id",
            f"Session id `{sid}` is ambiguous and forbidden for implement launch",
            hint="Use an exact UUID/session id from the registry",
        )

    if adapter_name == "devin-cli":
        return _build_devin_launch_argv(
            session_id=sid,
            packet_path=packet_path,
            cwd_path=cwd_path,
            model=model,
            permission_mode=permission_mode,
            executable=executable,
            create=create,
            effort=effort,
            export_path=export_path,
        )

    if adapter_name == "omp-cli":
        return _build_omp_launch_argv(
            session_id=sid,
            packet_path=packet_path,
            cwd_path=cwd_path,
            model=model,
            executable=executable or "omp",
            create=create,
            effort=effort,
            yolo=yolo,
        )

    if adapter_name in {"opencode-cli", "opencode-labor", "opencode"}:
        # Attach packet via --file to avoid ARG_MAX (do not stuff full packet into argv).
        exe_hint = (executable or "opencode").strip() or "opencode"
        exe = resolve_executable_for_launch(exe_hint) or exe_hint
        model_name, _, _ = resolve_implement_model(model, adapter=adapter_name)
        message = (
            "Implement the attached task packet. Follow host packet constraints; "
            "prefer exact session continuity; do not invent secrets."
        )
        argv: list[str] = [
            exe,
            "run",
            # OpenCode parses the first positional after `run` as the message. Keep it
            # before --file flags; a trailing message can be consumed as another file.
            message,
            "--dir",
            str(cwd_path),
            "--file",
            str(packet_path),
        ]
        if sid:
            argv.extend(["--session", sid])
        if model_name:
            argv.extend(["--model", model_name])
        if yolo:
            argv.append("--auto")
        if "-c" in argv or "--continue" in argv:
            raise ValidationIssue(
                "ambiguous_session_flag",
                "OpenCode implement launch must not use bare --continue",
            )
        return argv

    # Default: Grok Build Lane A
    if sid:
        sid = require_exact_grok_session_uuid(sid)
    perm = _normalize_permission(permission_mode)
    exe_hint = (executable or DEFAULT_EXECUTABLE).strip() or DEFAULT_EXECUTABLE
    exe = resolve_executable_for_launch(exe_hint) or exe_hint
    model_name, effort_name, _alias_notes = resolve_implement_model(
        model, effort=effort, adapter="grok-build"
    )
    effort_name = (
        effort_name or GROK_DEFAULT_EFFORT
    ).strip() or GROK_DEFAULT_EFFORT

    argv = [exe]
    if create:
        if not sid:
            raise ValidationIssue(
                "missing_session_id",
                "create=True requires an exact new session UUID",
            )
        argv.extend(["--session-id", sid])
    elif sid:
        argv.extend(["--resume", sid])
    # Goal mode is a behaviorally-proven `/goal ...` slash command stored in a
    # private prompt file. The installed CLI has no public `--goal` flag.
    argv.extend(["--prompt-file", str(packet_path)])
    argv.extend(["--cwd", str(cwd_path), "--model", model_name])
    # Grok Build gives an explicit --permission-mode precedence over
    # --always-approve. In 0.2.101, combining `auto` with yolo disables both
    # unattended paths and the first headless permission prompt is cancelled.
    # Keep the explicit mode for non-yolo/restricted launches; the trusted
    # implementation lane uses the unambiguous --always-approve surface alone.
    if not (yolo and perm == DEFAULT_PERMISSION_MODE):
        argv.extend(["--permission-mode", perm])
    argv.extend(["--effort", effort_name])
    if yolo:
        argv.append("--always-approve")
    if check:
        # Grok CLI post-work verification flag (also used by community companions).
        argv.append("--check")
    if max_turns is not None and int(max_turns) > 0:
        argv.extend(["--max-turns", str(int(max_turns))])
    if output_format:
        argv.extend(["--output-format", str(output_format)])
    # Product invariants: no crippling flags.
    joined = " ".join(argv)
    if "--no-subagents" in argv or "--no-subagents" in joined:
        raise ValidationIssue(
            "implement_no_subagents_forbidden",
            "Lane A launch argv must not include --no-subagents",
        )
    if FORBIDDEN_DEFAULT_PERMISSION in argv:
        raise ValidationIssue(
            "implement_dontask_forbidden",
            "Lane A launch argv must not use permission-mode dontAsk",
        )
    if "-p" in argv or "--single" in argv:
        raise ValidationIssue(
            "implement_prompt_conflict",
            "Lane A launch uses --prompt-file only; do not also pass -p/--single",
        )
    return argv


def launch_payload(
    repo_root: Path,
    *,
    session_id: str | None = None,
    packet: str | Path,
    cwd: str | Path | None = None,
    model: str | None = None,
    permission_mode: str | None = None,
    executable: str | None = None,
    create: bool = False,
    batch: int | None = None,
    effort: str | None = None,
    check: bool = False,
) -> dict[str, Any]:
    """Build Lane A launch argv for the host to run. Never starts the worker."""
    normalized_batch = (
        _require_nonnegative_batch(batch) if batch is not None else None
    )
    state = load_state(repo_root)
    adapter_name = (state.adapter if state else "grok-build") or "grok-build"
    # A state saved by an older prepare can still name omp-cli.
    _reject_legacy_omp(adapter_name)
    sid = (session_id or (state.session_id if state else None) or "").strip()
    # OpenCode and Devin may start without a pre-allocated session id (host captures after first run).
    if not sid and adapter_name not in {
        "opencode-cli", "opencode-labor", "opencode", "devin-cli"
    }:
        raise ValidationIssue(
            "missing_session_id",
            "session_id required (pass --session-id or run prepare first)",
        )
    worktree = cwd or (state.worktree if state else None) or str(Path(repo_root).resolve())
    is_opencode = adapter_name in {"opencode-cli", "opencode-labor", "opencode"}
    is_devin = adapter_name == "devin-cli"
    raw_model = model or (state.model if state else None) or (
        "openrouter/qwen/qwen3-max" if is_opencode else
        "swe-1-7-lightning" if is_devin else
        GROK_LIVE_DEFAULT
    )
    if not is_opencode and not is_devin:
        from .worker_routing import (  # noqa: PLC0415
            GROK_RETIRED_COMPOSER_MODEL,
            probe_grok_capabilities,
            select_preferred_grok_worker_model,
        )

        probe_executable = (
            executable
            or (state.executable if state else None)
            or DEFAULT_EXECUTABLE
        )
        capabilities = probe_grok_capabilities(probe_executable)
        unavailable = capabilities.core_launch_unavailable_reason(
            create=bool(create),
            check=bool(check),
        )
        if unavailable:
            raise ValidationIssue(
                "grok_launch_capability_unavailable",
                "Installed Grok Build lacks a required bounded-launch capability",
                hint=unavailable,
            )
        if not capabilities.authenticated or not capabilities.models:
            catalog = capabilities.capability("model_catalog")
            raise ValidationIssue(
                "grok_live_catalog_unavailable",
                "Legacy Grok launch requires an authenticated live model catalog",
                hint=(catalog.reason if catalog else "model_catalog_not_probed"),
            )
        requested = str(raw_model).strip()
        if requested in {"", GROK_LIVE_DEFAULT, "auto"}:
            selected = select_preferred_grok_worker_model(capabilities)
            if not selected:
                if capabilities.default_model == GROK_RETIRED_COMPOSER_MODEL:
                    raise ValidationIssue(
                        "grok_model_retired",
                        f"Grok model `{GROK_RETIRED_COMPOSER_MODEL}` is retired; "
                        "use grok-4.7 when the live catalog offers it",
                    )
                raise ValidationIssue(
                    "grok_model_not_in_live_catalog",
                    "No usable Grok worker model in the authenticated live catalog",
                )
            requested = selected
        elif requested == GROK_RETIRED_COMPOSER_MODEL:
            raise ValidationIssue(
                "grok_model_retired",
                f"Grok model `{requested}` is retired; use grok-4.7",
            )
        elif requested not in capabilities.models:
            raise ValidationIssue(
                "grok_model_not_in_live_catalog",
                f"Requested Grok model `{requested or raw_model}` is absent from the authenticated live catalog",
            )
        raw_model = requested
    model_name, effort_name, alias_notes = resolve_implement_model(
        raw_model, effort=effort, adapter=adapter_name
    )
    perm = permission_mode or (state.permission_mode if state else None) or DEFAULT_PERMISSION_MODE
    exe = executable or (state.executable if state else None) or (
        "opencode" if is_opencode else
        "devin" if is_devin else
        DEFAULT_EXECUTABLE
    )

    argv = build_launch_argv(
        session_id=sid or None,
        packet=packet,
        cwd=worktree,
        # Pass raw model so aliases resolve once (deep → high effort).
        model=raw_model,
        permission_mode=perm,
        executable=exe,
        create=create,
        effort=effort,
        yolo=True,
        max_turns=80,
        output_format="json",
        adapter=adapter_name,
        check=bool(check) and not is_opencode,
    )

    # Persist last launch pointers for status/resume. Store resolved model id.
    persist_model = model_name if not is_opencode else (model or model_name)
    if state is None:
        state = ImplementState(
            worktree=str(Path(worktree).expanduser().resolve()),
            adapter=adapter_name,
            model=persist_model,
            permission_mode=perm if is_opencode else _normalize_permission(perm),
            session_id=sid or None,
            executable=exe,
            created_at=_utc_now(),
        )
    else:
        state.session_id = sid or state.session_id
        state.worktree = str(Path(worktree).expanduser().resolve())
        state.model = persist_model
        state.adapter = adapter_name
        state.permission_mode = perm if is_opencode else _normalize_permission(perm)
        state.executable = exe
    state.last_packet = str(Path(packet).expanduser().resolve())
    # Keep the initial launch hint for legacy status readers. After that,
    # printing argv cannot advance or undo the result of a completed gate.
    if state.last_batch is None and normalized_batch is not None:
        state.last_batch = normalized_batch
    save_state(repo_root, state)

    notes = [
        "Print-only: the host starts the worker from this argv",
        "Grok Lane A: never dontAsk / no --no-subagents",
        "OpenCode labor: opencode run --auto; exact --session preferred; OpenRouter provider/model",
    ]
    notes.extend(alias_notes)
    if check and not is_opencode:
        notes.append("Grok --check enabled (post-work verification; higher latency/cost)")

    payload: dict[str, Any] = {
        "ok": True,
        "action": "launch",
        "session_id": sid or None,
        "adapter": adapter_name,
        "argv": argv,
        "argv_joined": " ".join(argv),
        "cwd": str(Path(worktree).expanduser().resolve()),
        "packet": str(Path(packet).expanduser().resolve()),
        "model": model_name if not is_opencode else raw_model,
        "effort": effort_name if not is_opencode else None,
        "check": bool(check) and not is_opencode,
        "permission_mode": perm if is_opencode else _normalize_permission(perm),
        "create": create,
        "launched": False,
        "mutated_repo": False,
        "model_calls_made": False,
        "notes": notes,
    }

    return payload


def resume_batch_payload(
    repo_root: Path,
    *,
    batch: int,
    packet: str | Path,
    session_id: str | None = None,
    cwd: str | Path | None = None,
    model: str | None = None,
    permission_mode: str | None = None,
    executable: str | None = None,
    effort: str | None = None,
    check: bool = False,
) -> dict[str, Any]:
    """Print launch argv for the next batch packet (same session, resume)."""
    normalized_batch = _require_nonnegative_batch(batch)
    payload = launch_payload(
        repo_root,
        session_id=session_id,
        packet=packet,
        cwd=cwd,
        model=model,
        permission_mode=permission_mode,
        executable=executable,
        create=False,
        batch=None,
        effort=effort,
        check=check,
    )
    payload["action"] = "resume-batch"
    payload["batch"] = normalized_batch
    return payload


# SKILL.md:926-927 requires closed stdin and an explicit timeout for gate helper
# subprocesses. A local HEAD read returns at once unless git is stuck, for example
# on an unresponsive network filesystem, so a short bound is enough.
_GIT_REV_PARSE_TIMEOUT_SECONDS = 60.0


def _git_rev_parse(
    cwd: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(cwd),
            env=dict(env) if env is not None else None,
            stdin=subprocess.DEVNULL,
            check=False,
            capture_output=True,
            text=True,
            timeout=_GIT_REV_PARSE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    tip = (result.stdout or "").strip()
    return tip or None


def parse_unittest_output(text: str) -> dict[str, int]:
    """Parse `unittest` summary lines into counts."""
    ran_match = _RAN_RE.search(text or "")
    total = int(ran_match.group(1)) if ran_match else 0
    failures = 0
    errors = 0
    skipped = 0
    fail_match = _FAIL_RE.search(text or "")
    if fail_match:
        if fail_match.group(1):
            failures = int(fail_match.group(1))
        if fail_match.group(2):
            errors = int(fail_match.group(2))
    # Also handle "FAILED (failures=1)" without errors= and "OK (skipped=N)"
    alt_fail = re.search(r"failures=(\d+)", text or "")
    alt_err = re.search(r"errors=(\d+)", text or "")
    if alt_fail:
        failures = int(alt_fail.group(1))
    if alt_err:
        errors = int(alt_err.group(1))
    skip_match = re.search(r"skipped=(\d+)", text or "", re.IGNORECASE)
    if skip_match:
        skipped = int(skip_match.group(1))
    failed = failures + errors
    passed = max(total - failed - skipped, 0)
    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "failures": failures,
        "errors": errors,
        "skipped": skipped,
    }


def _read_done_report(
    repo_root: Path,
    path: Path,
) -> tuple[bool, dict[str, Any] | None, str | None]:
    """Read one optional done report through a bounded, no-symlink boundary."""
    try:
        payload = read_json(
            path,
            repo_root=Path(repo_root),
            max_bytes=MAX_DONE_REPORT_BYTES,
        )
    except StorageError as exc:
        if exc.code == "not_found":
            return False, None, None
        if exc.code == "record_too_large":
            return (
                True,
                None,
                f"done report exceeds {MAX_DONE_REPORT_BYTES} byte limit",
            )
        if exc.code == "invalid_utf8":
            return True, None, "done report is not valid UTF-8"
        if exc.code == "malformed_json":
            if "JSON object required" in exc.message:
                return True, None, "done report must be a JSON object"
            return True, None, "done report is not valid JSON"
        raise _storage_issue(exc, path=path, operation="read") from exc
    return True, payload, None


def _report_issues(report: Mapping[str, Any]) -> list[str]:
    """Report explicit negative evidence even when the test subprocess passed."""
    issues = []
    status = report.get("status")
    if status in ("blocked", "partial"):
        issues.append(f"done report status is {status}")
    elif status != "complete":
        issues.append("done report has missing or invalid status")
    if report.get("blockers"):
        issues.append("done report lists unresolved blockers")
    rows = report.get("acceptance")
    if not isinstance(rows, list) or not rows:
        issues.append("done report lacks acceptance rows")
    else:
        for index, row in enumerate(rows, 1):
            if not isinstance(row, dict) or row.get("met") is not True:
                issues.append(f"done report acceptance row {index} is unmet")
            elif any(not isinstance(row.get(key), str) or not row[key].strip()
                     for key in ("criterion", "evidence")):
                issues.append(f"done report acceptance row {index} lacks a criterion or evidence")
    return issues


def _done_report_confidence_warnings(report: Mapping[str, Any]) -> list[str]:
    """Validate the optional worker confidence signal on a legacy done report.

    Absent fields are valid; an empty `unsure_about` list is a valid, complete
    answer. Warnings match the legacy gate's non-fatal dogfood posture; the
    signal is review triage only, never authority.
    """
    from .provider_auth import (  # noqa: PLC0415 - keep gate import surface lazy
        CONFIDENCE_LEVELS,
        MAX_UNSURE_ABOUT_ITEM_CHARS,
        MAX_UNSURE_ABOUT_ITEMS,
    )

    warnings: list[str] = []
    if "confidence" in report and report.get("confidence") not in CONFIDENCE_LEVELS:
        warnings.append(
            "done report confidence must be one of high, medium, low"
        )
    if "unsure_about" not in report:
        return warnings
    unsure = report.get("unsure_about")
    if not isinstance(unsure, list):
        warnings.append("done report unsure_about must be a list")
        return warnings
    if len(unsure) > MAX_UNSURE_ABOUT_ITEMS:
        warnings.append(
            f"done report unsure_about exceeds {MAX_UNSURE_ABOUT_ITEMS} items"
        )
    if any(not isinstance(item, str) or not item.strip() for item in unsure):
        warnings.append(
            "done report unsure_about items must be non-empty strings"
        )
    if any(
        isinstance(item, str) and len(item) > MAX_UNSURE_ABOUT_ITEM_CHARS
        for item in unsure
    ):
        warnings.append(
            f"done report unsure_about item exceeds {MAX_UNSURE_ABOUT_ITEM_CHARS} chars"
        )
    return warnings


def _redact_gate_record_in_place(
    record: dict[str, Any],
    *,
    exact_secret_values: frozenset[str],
) -> None:
    def redact_gate_value(value: Any) -> Any:
        if isinstance(value, str):
            return redact_text(value, exact_values=exact_secret_values).text
        if isinstance(value, Mapping):
            redacted_mapping: dict[str, Any] = {}
            for index, (key, item) in enumerate(value.items()):
                raw_key = str(key)
                redacted_key = redact_text(
                    raw_key,
                    exact_values=exact_secret_values,
                ).text
                semantic_secret_field = bool(_GATE_SECRET_FIELD_RE.search(raw_key))
                key_contains_secret = redacted_key != raw_key
                if semantic_secret_field:
                    redacted_key = "[REDACTED:secret_field_name]"
                if redacted_key in redacted_mapping:
                    # Redaction must never collapse two source fields and silently
                    # discard one. Preserve cardinality without restoring the key.
                    base_key = redacted_key
                    suffix = index
                    while f"{base_key}#{suffix}" in redacted_mapping:
                        suffix += 1
                    redacted_key = f"{base_key}#{suffix}"
                redacted_mapping[redacted_key] = (
                    "[REDACTED:secret_field]"
                    if semantic_secret_field or key_contains_secret
                    else redact_gate_value(item)
                )
            return redacted_mapping
        if isinstance(value, list):
            return [redact_gate_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(redact_gate_value(item) for item in value)
        return value

    redacted = redact_gate_value(record)
    if not isinstance(redacted, dict):  # pragma: no cover - mapping contract
        raise ValidationIssue(
            "implement_gate_record_invalid",
            "Gate record redaction did not preserve object shape",
        )
    # Keep the public handler's literal output shape visible to the compatibility
    # analyzer while sanitizing every nested value before persistence or return.
    record.clear()
    record.update(redacted)


# SKILL.md:926-927 requires closed stdin and an explicit timeout for every gate,
# so an unattended run fails instead of hanging on a stuck test.
GATE_TIMEOUT_SECONDS = 60 * 60
# Time a test run gets to exit after SIGTERM before its process group is killed.
_GATE_TERM_GRACE_SECONDS = 5.0
# poll() takes its timeout in C int milliseconds (about 24.8 days), so a longer
# gate bound waits in slices instead of failing with OverflowError.
_GATE_WAIT_SLICE_SECONDS = 24 * 60 * 60


class _GateTerminated(BaseException):
    """SIGTERM reached the gate while its default action was to end the process."""


@contextmanager
def _gate_sigterm_scope() -> Iterator[None]:
    """Run the gate's cleanup on SIGTERM, then end the process by SIGTERM."""
    # Only the main thread may set handlers. A caller's own handler already
    # turns SIGTERM into an exception that reaches the gate cleanup, and
    # SIG_IGN means the caller chose to keep running.
    if (
        threading.current_thread() is not threading.main_thread()
        or signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL
    ):
        yield
        return

    def _on_sigterm(signum: int, frame: object) -> None:
        # A repeated SIGTERM must not interrupt the cleanup the first one started.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise _GateTerminated()

    previous = signal.signal(signal.SIGTERM, _on_sigterm)
    try:
        yield
    except _GateTerminated:
        # Callers enter this scope outside _managed_implement_env, so its
        # temporary HOME and TMP are gone before the default action ends the
        # process with the SIGTERM status the sender expects.
        signal.signal(signal.SIGTERM, previous)
        os.kill(os.getpid(), signal.SIGTERM)
        raise
    finally:
        signal.signal(signal.SIGTERM, previous)


def _signal_gate_group(pgid: int, signum: int) -> None:
    try:
        os.killpg(pgid, signum)
    except (ProcessLookupError, PermissionError):
        # ESRCH: the group is gone. Darwin reports EPERM instead when only the
        # unreaped leader remains.
        pass


def _decoded_output(value: str | bytes | None) -> str:
    # TimeoutExpired carries raw bytes even when the pipes are in text mode.
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def _stop_gate_child(proc: subprocess.Popen[str]) -> tuple[str, str]:
    """End the gate child's process group, reap the child, and return its output."""
    stdout = stderr = ""
    try:
        _signal_gate_group(proc.pid, signal.SIGTERM)
        # communicate() keeps draining the pipes, so a test that writes while
        # it exits cannot block on a full pipe during the grace period.
        stdout, stderr = proc.communicate(timeout=_GATE_TERM_GRACE_SECONDS)
    except subprocess.TimeoutExpired as exc:
        stdout, stderr = _decoded_output(exc.stdout), _decoded_output(exc.stderr)
    finally:
        _signal_gate_group(proc.pid, signal.SIGKILL)
        # A process that left the group can still hold a pipe open. Closing our
        # ends keeps the final wait() from depending on it.
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()
        proc.wait()
    return stdout, stderr


def _wait_for_gate_child(
    proc: subprocess.Popen[str],
    *,
    timeout_seconds: float,
) -> tuple[str, str, bool]:
    """Return stdout, stderr, and whether the gate bound stopped the child."""
    deadline = time.monotonic() + timeout_seconds
    try:
        while True:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                stdout, stderr = proc.communicate(
                    timeout=min(remaining, _GATE_WAIT_SLICE_SECONDS)
                )
                return stdout, stderr, False
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    break
    except BaseException:
        # Includes KeyboardInterrupt and SIGTERM. The child runs in its own
        # session, so nothing else stops it when the gate dies.
        _stop_gate_child(proc)
        raise
    stdout, stderr = _stop_gate_child(proc)
    return stdout, stderr, True


def run_gate(
    repo_root: Path,
    *,
    batch: int,
    focused: bool = False,
    test_command: list[str] | None = None,
    cwd: str | Path | None = None,
    timeout_seconds: float = GATE_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Run tests, record tip + counts under gates/batch-N.json. Non-zero on fail."""
    batch = _require_nonnegative_batch(batch)
    ensure_implement_dirs(repo_root)
    prepared = load_state(repo_root)
    if cwd:
        work_cwd = Path(cwd).expanduser().resolve()
    else:
        # The gate must test the checkout `implement prepare` recorded, because
        # the worker commits there and not in the repository root.
        work_cwd = (
            Path(prepared.worktree).resolve()
            if prepared is not None and prepared.worktree
            else Path(repo_root).resolve()
        )
    # Exact parent secrets for output redaction only — never child inheritance.
    exact_secret_values = collect_secret_env_values()

    if test_command:
        cmd = list(test_command)
    elif focused:
        cmd = [
            sys.executable,
            "-m",
            "unittest",
            "discover",
            "-s",
            "tests",
            "-p",
            "test_cobbler_agents_implement.py",
        ]
    else:
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests"]

    with _gate_sigterm_scope(), _managed_implement_env(
        adapter="gate",
        worktree=work_cwd,
    ) as gate_env:
        # Read HEAD before the run: the record must name the commit the tests
        # started on, not whatever the test command left behind.
        tested_tip = _git_rev_parse(work_cwd, env=gate_env)
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(work_cwd),
                env=gate_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                # Its own process group lets cleanup stop every process the
                # test run started, not only the direct child.
                start_new_session=True,
            )
        except OSError as exc:
            message = redact_text(
                f"Unable to run gate command {cmd!r} in {work_cwd}: {exc}",
                exact_values=exact_secret_values,
            ).text
            raise ValidationIssue(
                "implement_gate_spawn_failed",
                message,
                path=redact_text(
                    str(work_cwd), exact_values=exact_secret_values
                ).text,
            ) from exc
        stdout, stderr, timed_out = _wait_for_gate_child(
            proc, timeout_seconds=timeout_seconds
        )
        tip_after = _git_rev_parse(work_cwd, env=gate_env)
    combined = (stdout or "") + ("\n" + stderr if stderr else "")
    counts = parse_unittest_output(combined)

    # Redact before truncation so a tail boundary cannot retain a partial exact
    # secret that no longer matches the complete value.
    stdout_redacted = redact_text(
        stdout or "", exact_values=exact_secret_values
    ).text
    stderr_redacted = redact_text(
        stderr or "", exact_values=exact_secret_values
    ).text

    warnings: list[str] = []
    if timed_out:
        warnings.append(
            f"gate test command ran longer than {timeout_seconds:g} s and was stopped"
        )
    if tested_tip is None:
        warnings.append(
            f"gate could not read HEAD in {work_cwd}, so no tested commit is recorded"
        )
    elif tip_after != tested_tip:
        warnings.append(
            f"HEAD changed during the gate from {tested_tip} to "
            f"{tip_after or 'an unreadable HEAD'}, so the result is not tied to one commit"
        )
    done_path = done_dir(repo_root) / f"batch-{int(batch)}.json"
    done_present, done_report, done_warning = _read_done_report(
        repo_root,
        done_path,
    )
    if done_warning:
        warnings.append(done_warning)
    report_issues = _report_issues(done_report) if done_report is not None else []
    if done_report is not None:
        warnings.extend(report_issues)
        warnings.extend(_done_report_confidence_warnings(done_report))
    if not done_present:
        warnings.append(
            f"done report missing (non-fatal for dogfood): {done_path}"
        )

    gate_path = gates_dir(repo_root) / f"batch-{int(batch)}.json"
    tests_ok = (
        proc.returncode == 0
        and counts["failed"] == 0
        and not timed_out
        and tested_tip is not None
        and tip_after == tested_tip
    )
    # Legacy reports can be absent. A passing test alone cannot mark a batch
    # complete, and a receipt for another commit cannot establish progress.
    report_complete = (
        done_report is not None and not report_issues
        and type(done_report.get("batch")) is int and done_report["batch"] == batch
        and tested_tip is not None and done_report.get("head") == tested_tip
    )
    if done_report is not None and not report_issues and not report_complete:
        warnings.append("done report does not match the tested batch and tip")
    record = {
        "ok": tests_ok and not report_issues,
        "tests_ok": tests_ok,
        "report_complete": report_complete,
        "action": "gate",
        "batch": int(batch),
        "tip": tested_tip,
        "tests": counts,
        "exit_code": int(proc.returncode),
        "command": cmd,
        "focused": focused,
        "cwd": str(work_cwd),
        "done_report_path": str(done_path),
        "done_report_present": done_present,
        "done_report": done_report,
        "warnings": warnings,
        "stdout_tail": stdout_redacted[-2000:],
        "stderr_tail": stderr_redacted[-2000:],
        "recorded_at": _utc_now(),
        "mutated_repo": False,
        "model_calls_made": False,
        "gate_path": str(gate_path),
    }
    _redact_gate_record_in_place(
        record,
        exact_secret_values=exact_secret_values,
    )
    try:
        _write_private_json(repo_root, gate_path, record)
    except ValidationIssue as exc:
        if exc.code in {
            "implement_runtime_symlink",
            "implement_runtime_hardlink",
            "implement_runtime_component_invalid",
        }:
            raise
        message = redact_text(
            f"Unable to persist gate record: {exc.code}",
            exact_values=exact_secret_values,
        ).text
        raise ValidationIssue(
            "implement_gate_write_failed",
            message,
            path=redact_text(
                str(gate_path), exact_values=exact_secret_values
            ).text,
        ) from exc

    # Do not hold the lock across tests or credit a replacement session.
    if prepared is not None and tests_ok and report_complete:
        with _locked_state(repo_root) as state:
            if (state is not None and state.session_id == prepared.session_id
                    and state.worktree == prepared.worktree
                    and (state.last_batch is None or batch > state.last_batch)):
                state.last_batch = batch
                _write_state(repo_root, state)

    return record


def status_payload(repo_root: Path) -> dict[str, Any]:
    """Show implement runtime state if present."""
    root = implement_root(repo_root)
    state = load_state(repo_root)
    try:
        gate_files = [
            path
            for path in list_repo_store_files(
                Path(repo_root),
                gates_dir(repo_root),
                suffix=".json",
            )
            if path.name.startswith("batch-")
        ]
        done_files = [
            path
            for path in list_repo_store_files(
                Path(repo_root),
                done_dir(repo_root),
                suffix=".json",
            )
            if path.name.startswith("batch-")
        ]
    except StorageError as exc:
        raise _storage_issue(exc, path=root, operation="list") from exc
    return {
        "ok": True,
        "action": "status",
        "present": state is not None,
        "repo_root": str(Path(repo_root).resolve()),
        "runtime_dir": str(root),
        "state": state.to_dict() if state else None,
        "gates": [str(p) for p in gate_files],
        "done_reports": [str(p) for p in done_files],
        "mutated_repo": False,
        "model_calls_made": False,
    }
