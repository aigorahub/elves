"""Host-native worker profiles and exact-session launch specifications."""

from __future__ import annotations

import json
import fcntl
import hashlib
import math
import os
import re
import selectors
import secrets
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from .adapters import reject_fugu_implementation_route
from .full_run import (
    DEFAULT_STALE_SECONDS,
    _git_branch,
    _git_head,
    _is_ancestor,
    _origin_config_digest,
    _read_host_git_identity_value,
    snapshot_protected_refs,
    verify_protected_refs_unchanged,
)
from .context import is_secret_env_name
from .host_profiles import (
    HostLaunchRequest,
    exact_session_id as _registry_exact_session_id,
    host_profile_or_none,
    identity_event_keys,
    native_worker_profile_view,
    provider_secret_names as _registry_provider_secret_names,
    resolve_host_profile,
    supported_efforts_for_route,
)
from .prewalk import (
    PREWALK_CONTINUATION_INPUT,
    PREWALK_QUALIFICATION_SCHEMA_VERSION,
    PREWALK_DEFAULT_TODO_LIMIT,
    PREWALK_MAX_TODO_LIMIT,
    PREWALK_MIN_TODO_LIMIT,
    PREWALK_STATE_VERSION,
    PrewalkCapabilities,
    PrewalkPaths,
    guide_prompt,
    load_and_validate_transition_artifacts,
    observed_changed_paths,
    packet_digest,
    prewalk_paths,
    probe_installed_prewalk_capabilities,
    recovery_prompt,
    validate_meaningful_edit,
    write_session_identity,
)
from .schema import ValidationIssue
from .storage import StorageError, atomic_write_json, directory_lock, guard_repo_path, read_json


# Bound a launch with no provider identity so the caller can still stop it.
NATIVE_IDENTITY_TIMEOUT_SECONDS = 8.0
# A stop may wait for a child reap and final Git checks, never indefinitely.
NATIVE_STOP_TIMEOUT_SECONDS = 10.0
PREWALK_QUALIFICATION_TIMEOUT_SECONDS = 180
PREWALK_QUALIFICATION_OUTPUT_MAX_BYTES = 1024 * 1024
OMP_AUTH_BROKER_SETUP_COMMAND = "omp auth-broker serve"
_OMP_BROKER_CONFIG_MAX_BYTES = 256 * 1024
_OMP_BROKER_HEALTH_TIMEOUT_SECONDS = 1.0
_OMP_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})
_OMP_MISSING_AUTH_MESSAGE = (
    "OMP isolated-profile provider auth is missing. Start a loopback broker with "
    f"`{OMP_AUTH_BROKER_SETUP_COMMAND}` and persist auth.broker.url plus "
    "auth.broker.token, or export OMP_AUTH_BROKER_URL and OMP_AUTH_BROKER_TOKEN."
)
_OMP_UNHEALTHY_BROKER_MESSAGE = (
    "OMP auth broker is unhealthy. Start a loopback broker with "
    f"`{OMP_AUTH_BROKER_SETUP_COMMAND}`."
)
_OMP_INCOMPLETE_BROKER_MESSAGE = (
    "OMP auth broker projection requires both URL and token"
)
_OMP_REMOTE_BROKER_MESSAGE = (
    "OMP auth broker projection accepts only a plain loopback HTTP URL"
)


@dataclass(frozen=True)
class NativeWorkerSpec:
    host: str
    profile: str
    effort: str
    model_policy: str
    requested_model: str | None
    separate_session: bool
    cwd: str
    argv: tuple[str, ...]
    stdin_packet: bool
    session_id_source: str
    session_id: str | None = None
    resume_argv: tuple[str, ...] | None = None
    cache_handoff: bool = False
    commit_mode: str = "worker_commit"
    visibility_ready: bool = False
    visibility_mode: str = "commit_only"
    watcher_command: str | None = None
    git_write_roots: tuple[str, ...] = ()
    prompt_file_flag: str | None = None
    positional_input: bool = False
    input_file_prefix: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["argv"] = list(self.argv)
        payload["resume_argv"] = list(self.resume_argv) if self.resume_argv else None
        payload["git_write_roots"] = list(self.git_write_roots)
        return payload


@dataclass(frozen=True)
class NativeWorkerPrewalkSpec:
    """Two explicit routes for one exact native-worker trajectory."""

    requested_mode: str
    guide: NativeWorkerSpec
    execution_effort: str
    execution_model: str
    todo_limit: int
    capabilities: PrewalkCapabilities
    instruction_fidelity: str
    execution_fixture_script: str | None = None
    forbidden_paths: tuple[str, ...] = ()

    def execution_spec(self, session_id: str) -> NativeWorkerSpec:
        return build_native_worker_spec(
            host=self.guide.host,
            worktree=Path(self.guide.cwd),
            effort=self.execution_effort,
            requested_model=self.execution_model,
            session_id=session_id,
            visibility_mode=self.guide.visibility_mode,
            watcher_command=self.guide.watcher_command,
            fixture_script=(
                Path(self.execution_fixture_script)
                if self.execution_fixture_script
                else None
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": "prewalk",
            "requested_mode": self.requested_mode,
            "guide": self.guide.to_dict(),
            "execution": {
                "host": self.guide.host,
                "effort": self.execution_effort,
                "requested_model": self.execution_model,
                "resume_input": PREWALK_CONTINUATION_INPUT,
                "resume_argv": None,
            },
            "todo_limit": self.todo_limit,
            "capabilities": self.capabilities.to_dict(),
            "instruction_fidelity": self.instruction_fidelity,
            "forbidden_paths": list(self.forbidden_paths),
        }


@dataclass(frozen=True)
class ObservedRoute:
    """What a provider published about the route it actually ran.

    aigorahub/elves#258: qualification used to record the *requested* route as proof.
    A CLI that accepts a resume command but ignores an unsupported model or effort
    override still passes every continuity check, so the artifact could certify a
    route that never ran.

    ``effort`` is None on every supported host today: no transport publishes the
    reasoning level it actually used, and deriving it from the request would recreate
    the exact defect this records. ``source`` names the evidence tier.
    """

    model: str | None = None
    effort: str | None = None
    source: str = "unobserved"

    def to_dict(self) -> dict[str, Any]:
        return {"model": self.model, "effort": self.effort, "source": self.source}


# codex-cli 0.147.0 announces an applied model override on resume as an
# `item.completed` whose *inner* item type is `error`:
#   "This session was recorded with model `A` but is resuming with `B`."
# The effective model is B. The top-level type is `item.completed`, which is what
# `_PROVIDER_ERROR_EVENT_TYPES` reads, so this is not a provider failure and must
# not become one.
_CODEX_RESUMED_MODEL_RE = re.compile(
    r"recorded with model `([^`]{1,128})` but is resuming with `([^`]{1,128})`"
)


def _observed_route_from_event(
    event: dict[str, Any], host: str | None
) -> ObservedRoute | None:
    """Return the effective route a host named for itself, or None.

    None means "this host published nothing here". That is not evidence an override
    was ignored — only a positive, host-published naming of the model actually in use
    counts as evidence either way.
    """
    if (host or "").strip().lower().replace("-code", "") != "codex":
        return None
    if event.get("type") != "item.completed":
        return None
    item = event.get("item")
    if not isinstance(item, dict) or item.get("type") != "error":
        return None
    message = item.get("message")
    if not isinstance(message, str):
        return None
    match = _CODEX_RESUMED_MODEL_RE.search(message)
    if match is None:
        return None
    return ObservedRoute(model=match.group(2), source="codex_resume_model_notice")


@dataclass(frozen=True)
class PrewalkQualificationResult:
    """One bounded provider phase used only by the live qualification canary."""

    exit_code: int
    stdout: str
    stderr_tail: str
    observed_session_ids: tuple[str, ...]
    provider_event_count: int
    timed_out: bool = False
    output_limit_exceeded: bool = False
    observed_route: ObservedRoute = ObservedRoute()


def native_worker_profiles() -> dict[str, dict[str, Any]]:
    """Semantically matched profiles; a view of the host-profile registry."""
    return native_worker_profile_view()


# Canonical exact-session validation lives in the host-profile registry.
_exact_session_id = _registry_exact_session_id


def _git_write_roots(worktree: Path) -> tuple[str, ...]:
    """Return the least-privilege Git roots needed to commit in a linked worktree.

    A linked checkout stores its index and HEAD under ``.git/worktrees`` while
    objects and branch refs live in the common repository. Granting the common
    ``.git`` directory would also grant config, hooks, tags, and protected refs.
    Keep the write surface to the linked-worktree metadata, object store, and
    the parent directories of the exact feature ref and its reflog. Terminal
    verification still rejects any sibling-ref movement.
    """
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(worktree.resolve()),
                "rev-parse",
                "--path-format=absolute",
                "--git-dir",
                "--git-common-dir",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ()
    if result.returncode != 0:
        return ()
    rows = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if len(rows) != 2:
        return ()
    workspace = worktree.resolve()
    git_dir, common_dir = (Path(row).resolve() for row in rows)
    # A standalone checkout keeps its metadata under the workspace. This helper
    # exists only for linked-worktree metadata outside the sandbox root.
    try:
        git_dir.relative_to(workspace)
        return ()
    except ValueError:
        pass
    branch_result = subprocess.run(
        ["git", "-C", str(workspace), "symbolic-ref", "--quiet", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    branch_ref = branch_result.stdout.strip()
    if branch_result.returncode != 0 or not branch_ref.startswith("refs/heads/"):
        raise ValidationIssue(
            "native_worker_feature_branch_required",
            "Commit-capable native workers require an attached feature branch",
        )
    relative_ref = Path(branch_ref.removeprefix("refs/heads/"))
    if len(relative_ref.parts) < 2 or any(part in {"", ".", ".."} for part in relative_ref.parts):
        raise ValidationIssue(
            "native_worker_branch_namespace_required",
            "Commit-capable linked workers require a namespaced feature branch",
            hint="Use a branch such as codex/<task> or claude/<task>",
        )
    ref_parent = (common_dir / "refs" / "heads" / relative_ref.parent).resolve()
    log_parent = (common_dir / "logs" / "refs" / "heads" / relative_ref.parent).resolve()
    candidates = (git_dir, common_dir / "objects", ref_parent, log_parent)
    external: list[Path] = []
    for raw_candidate in candidates:
        candidate = raw_candidate.resolve()
        if not candidate.is_dir():
            raise ValidationIssue(
                "native_worker_git_metadata_unavailable",
                "Required linked-worktree Git metadata directory is unavailable",
                path=str(candidate),
            )
        try:
            candidate.relative_to(workspace)
            continue
        except ValueError:
            pass
        if candidate == common_dir:
            raise ValidationIssue(
                "native_worker_git_authority_too_broad",
                "Native worker Git access may not include the shared common directory",
            )
        if candidate in external:
            continue
        external.append(candidate)
    return tuple(str(path) for path in external)


def build_native_worker_spec(
    *,
    host: str,
    worktree: Path,
    effort: str,
    requested_model: str | None = None,
    session_id: str | None = None,
    visibility_mode: str = "commit_only",
    watcher_command: str | None = None,
    fixture_script: Path | None = None,
) -> NativeWorkerSpec:
    reject_fugu_implementation_route(
        host,
        None,
        requested_model=requested_model,
        environment=os.environ,
    )
    host_profile = resolve_host_profile(host)
    effort_token = effort.strip().lower()
    if not requested_model or not requested_model.strip():
        raise ValidationIssue(
            "current_worker_model_required",
            "Supervised CLI fallback requires the host to pass its observed current model",
            path="requested_model",
        )
    requested_model = requested_model.strip()
    # The live catalog is the authority on which reasoning levels this exact
    # model accepts; hosts without one keep the profile's offline floor.
    if effort_token not in supported_efforts_for_route(host, requested_model):
        raise ValidationIssue("invalid_worker_effort", f"Invalid worker effort `{effort}`")
    cwd = str(worktree.resolve())
    git_write_roots = _git_write_roots(worktree)
    model_policy = "host_pinned_current_model"
    if visibility_mode not in {"commit_only", "native_host_agent_view", "follow_log"}:
        raise ValidationIssue("invalid_visibility_mode", f"Unknown visibility mode `{visibility_mode}`")
    visibility_ready = visibility_mode in {"native_host_agent_view", "follow_log"}
    if visibility_mode == "follow_log" and not watcher_command:
        raise ValidationIssue("visibility_not_bound", "Follow-log visibility requires an exact watcher command")
    plan = host_profile.launch_plan(
        HostLaunchRequest(
            effort=effort_token,
            requested_model=requested_model,
            cwd=cwd,
            git_write_roots=git_write_roots,
            session_id=session_id,
            fixture_script=fixture_script,
        )
    )
    return NativeWorkerSpec(
        host=host_profile.host,
        profile=host_profile.spec_profile,
        effort=effort_token,
        model_policy=model_policy,
        requested_model=requested_model,
        separate_session=True,
        cwd=cwd,
        argv=plan.argv,
        stdin_packet=plan.stdin_packet,
        session_id_source=plan.session_id_source,
        session_id=plan.session_id,
        resume_argv=plan.resume_argv,
        commit_mode=host_profile.commit_mode,
        visibility_ready=visibility_ready,
        visibility_mode=visibility_mode,
        watcher_command=watcher_command,
        git_write_roots=git_write_roots if host_profile.grants_git_write_roots else (),
        prompt_file_flag=plan.prompt_file_flag,
        positional_input=plan.positional_input,
        input_file_prefix=plan.input_file_prefix,
    )


def build_native_worker_prewalk_spec(
    *,
    host: str,
    worktree: Path,
    guide_effort: str,
    execution_effort: str,
    guide_model: str,
    execution_model: str,
    capabilities: PrewalkCapabilities,
    requested_mode: str = "required",
    todo_limit: int = PREWALK_DEFAULT_TODO_LIMIT,
    visibility_mode: str = "commit_only",
    watcher_command: str | None = None,
    guide_fixture_script: Path | None = None,
    execution_fixture_script: Path | None = None,
    forbidden_paths: tuple[str, ...] = (),
) -> NativeWorkerPrewalkSpec:
    """Build guide-create plus execution-resume policy for one exact session."""
    mode = requested_mode.strip().lower()
    if mode not in {"auto", "required", "experimental"}:
        raise ValidationIssue(
            "invalid_prewalk_mode",
            "Prewalk spec requires auto, required, or experimental mode",
        )
    capability_accepted = (
        capabilities.experimental_eligible()
        if mode == "experimental"
        else capabilities.qualified()
    )
    if not capability_accepted:
        code = capabilities.unavailable_reason() or "prewalk_capability_unavailable"
        raise ValidationIssue(
            code,
            (
                "Experimental prewalk transport lacks required advertised grammar"
                if mode == "experimental"
                else "Exact-session prewalk transport is not behaviorally qualified"
            ),
            hint=capabilities.evidence_source,
        )
    if not isinstance(todo_limit, int) or isinstance(todo_limit, bool) or not PREWALK_MIN_TODO_LIMIT <= todo_limit <= PREWALK_MAX_TODO_LIMIT:
        raise ValidationIssue(
            "prewalk_todo_limit_exceeded",
            f"Prewalk TODO limit must be {PREWALK_MIN_TODO_LIMIT}..{PREWALK_MAX_TODO_LIMIT}",
        )
    launch_profile = resolve_host_profile(host)
    capability_profile = host_profile_or_none(capabilities.host)
    capability_host = (
        capability_profile.capability_host if capability_profile else capabilities.host
    )
    if launch_profile.host != "fixture" and capability_host != launch_profile.capability_host:
        raise ValidationIssue("prewalk_capability_unavailable", "Prewalk capability host does not match launch host")
    if not capabilities.route_matches(
        guide_model=guide_model.strip(),
        guide_effort=guide_effort.strip().lower(),
        execution_model=execution_model.strip(),
        execution_effort=execution_effort.strip().lower(),
    ):
        raise ValidationIssue(
            "prewalk_route_change_unqualified",
            "Behavioral qualification does not match the requested execution route",
            hint=capabilities.evidence_source,
        )
    guide = build_native_worker_spec(
        host=host,
        worktree=worktree,
        effort=guide_effort,
        requested_model=guide_model,
        visibility_mode=visibility_mode,
        watcher_command=watcher_command,
        fixture_script=guide_fixture_script,
    )
    result = NativeWorkerPrewalkSpec(
        requested_mode=mode,
        guide=guide,
        execution_effort=execution_effort.strip().lower(),
        execution_model=execution_model.strip(),
        todo_limit=todo_limit,
        capabilities=capabilities,
        instruction_fidelity=capabilities.instruction_fidelity,
        execution_fixture_script=(
            str(execution_fixture_script.resolve(strict=True))
            if execution_fixture_script
            else str(guide_fixture_script.resolve(strict=True))
            if guide_fixture_script
            else None
        ),
        forbidden_paths=tuple(forbidden_paths),
    )
    result.execution_spec(guide.session_id or "prewalk-session-preview")
    return result


def _qualification_cache_root(
    *, cache_root: Path | None = None, env: dict[str, str] | None = None
) -> Path:
    if cache_root is not None:
        root = cache_root.expanduser()
    else:
        values = os.environ if env is None else env
        configured = values.get("XDG_CACHE_HOME", "").strip()
        if configured and not Path(configured).expanduser().is_absolute():
            raise ValidationIssue(
                "prewalk_capability_unavailable",
                "XDG_CACHE_HOME must be absolute for prewalk qualification evidence",
                path="XDG_CACHE_HOME",
            )
        root = (
            Path(configured).expanduser()
            if configured
            else Path(values.get("HOME", "~")).expanduser() / ".cache"
        )
    return root.resolve() / "elves" / "prewalk"


def prewalk_qualification_cache_path(
    capabilities: PrewalkCapabilities,
    *,
    execution_model: str,
    execution_effort: str,
    cache_root: Path | None = None,
    env: dict[str, str] | None = None,
) -> Path:
    """Return the private cache key for one installed build and execution route.

    The key carries the execution route only, matching what the canary proves
    (``PrewalkCapabilities.route_matches``): one guide model orienting before a
    proven execution route does not need its own canary, so switching guides or
    guide effort reuses the cached proof instead of spending a new one.
    """
    identity = {
        "host": capabilities.host,
        "transport": capabilities.transport,
        "installed_version": capabilities.installed_version,
        "installed_build_commit": capabilities.installed_build_commit,
        "execution": {"model": execution_model, "effort": execution_effort},
    }
    digest = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:32]
    return _qualification_cache_root(cache_root=cache_root, env=env) / (
        f"{capabilities.host}-{digest}.json"
    )


def _terminate_canary_process(child: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        child.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _run_bounded_qualification_phase(
    *,
    spec: NativeWorkerSpec,
    input_text: str,
    child_env: dict[str, str],
    timeout_seconds: float,
) -> PrewalkQualificationResult:
    """Run one canary phase with a hard wall limit and bounded output."""
    if timeout_seconds <= 0:
        return PrewalkQualificationResult(
            exit_code=124,
            stdout="",
            stderr_tail="qualification deadline exhausted",
            observed_session_ids=(),
            provider_event_count=0,
            timed_out=True,
        )
    worktree = Path(spec.cwd).resolve()
    prompt_path: Path | None = None
    child: subprocess.Popen[bytes] | None = None
    selector: selectors.BaseSelector | None = None
    argv = list(spec.argv)
    stdin_handle = tempfile.TemporaryFile(mode="w+b")
    try:
        if spec.prompt_file_flag or spec.input_file_prefix:
            prompt_fd, prompt_name = tempfile.mkstemp(
                prefix=".qualification-prompt-",
                suffix=".txt",
                dir=str(worktree),
                text=True,
            )
            prompt_path = Path(prompt_name)
            os.fchmod(prompt_fd, 0o600)
            with os.fdopen(prompt_fd, "w", encoding="utf-8") as handle:
                handle.write(input_text)
                handle.flush()
                os.fsync(handle.fileno())
            if spec.prompt_file_flag:
                argv.extend((spec.prompt_file_flag, str(prompt_path)))
            else:
                argv.append(f"{spec.input_file_prefix}{prompt_path}")
        elif spec.positional_input:
            argv.append(input_text)
        else:
            stdin_handle.write(input_text.encode("utf-8"))
            stdin_handle.flush()
            stdin_handle.seek(0)
        child = subprocess.Popen(
            argv,
            cwd=str(worktree),
            env=child_env,
            stdin=(
                subprocess.DEVNULL
                if spec.prompt_file_flag or spec.input_file_prefix or spec.positional_input
                else stdin_handle
            ),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=False,
            close_fds=True,
            start_new_session=True,
        )
        assert child.stdout is not None and child.stderr is not None
        selector = selectors.DefaultSelector()
        selector.register(child.stdout, selectors.EVENT_READ, "stdout")
        selector.register(child.stderr, selectors.EVENT_READ, "stderr")
        chunks: dict[str, bytearray] = {
            "stdout": bytearray(),
            "stderr": bytearray(),
        }
        deadline = time.monotonic() + timeout_seconds
        timed_out = False
        output_limit_exceeded = False
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                _terminate_canary_process(child)
                break
            events = selector.select(timeout=min(0.2, remaining))
            for key, _ in events:
                data = os.read(key.fileobj.fileno(), 8192)
                if not data:
                    selector.unregister(key.fileobj)
                    continue
                target = chunks[str(key.data)]
                if (
                    len(chunks["stdout"])
                    + len(chunks["stderr"])
                    + len(data)
                    > PREWALK_QUALIFICATION_OUTPUT_MAX_BYTES
                ):
                    output_limit_exceeded = True
                    _terminate_canary_process(child)
                    break
                target.extend(data)
            if output_limit_exceeded:
                break
        if child.poll() is None:
            _terminate_canary_process(child)
        exit_code = child.wait()
        stdout = chunks["stdout"].decode("utf-8", errors="replace")
        stderr = chunks["stderr"].decode("utf-8", errors="replace")
        observed: list[str] = []
        provider_event_count = 0
        observed_route = ObservedRoute()
        for line in stdout.splitlines():
            event = _parse_provider_event(line)
            if event is None:
                continue
            provider_event_count += 1
            session_id = _provider_session_id_from_event(event, host=spec.host)
            if session_id and session_id not in observed:
                observed.append(session_id)
            route = _observed_route_from_event(event, spec.host)
            if route is not None:
                # Last naming wins: a host that announces the route more than once
                # is describing the same turn, and the final word is what ran.
                observed_route = route
        return PrewalkQualificationResult(
            exit_code=(
                124
                if timed_out
                else 125
                if output_limit_exceeded
                else exit_code
            ),
            stdout=stdout,
            stderr_tail=stderr[-_NATIVE_WORKER_STDERR_TAIL_CHARS:],
            observed_session_ids=tuple(observed),
            provider_event_count=provider_event_count,
            timed_out=timed_out,
            output_limit_exceeded=output_limit_exceeded,
            observed_route=observed_route,
        )
    finally:
        if selector is not None:
            selector.close()
        if child is not None:
            if child.stdout is not None:
                child.stdout.close()
            if child.stderr is not None:
                child.stderr.close()
        stdin_handle.close()
        if prompt_path is not None:
            prompt_path.unlink(missing_ok=True)


def _qualification_assistant_text(stdout: str) -> str:
    """Return assistant text from raw output and OMP typed stream events."""
    texts = [stdout]
    deltas: list[str] = []

    def append_message(message: Any) -> None:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            return
        content = message.get("content")
        if not isinstance(content, list):
            return
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "text":
                continue
            value = part.get("text")
            if isinstance(value, str):
                texts.append(value)

    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type == "message_update":
            update = event.get("assistantMessageEvent")
            if isinstance(update, dict) and update.get("type") == "text_delta":
                delta = update.get("delta")
                if isinstance(delta, str):
                    deltas.append(delta)
        elif event_type in {"message_end", "message_start", "turn_end"}:
            append_message(event.get("message"))
        elif event_type == "agent_end":
            messages = event.get("messages")
            if isinstance(messages, list):
                for message in messages:
                    append_message(message)
    if deltas:
        texts.append("".join(deltas))
    return "\n".join(texts)


def _write_qualification_artifact(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        atomic_write_json(path, payload, mode=0o600)
    except (OSError, StorageError) as exc:
        raise ValidationIssue(
            "prewalk_capability_unavailable",
            "Unable to persist private prewalk qualification evidence",
            path=str(path),
        ) from exc


def _load_cached_qualification(
    *,
    host: str,
    path: Path,
) -> PrewalkCapabilities:
    return probe_installed_prewalk_capabilities(
        host,
        behavioral_evidence=path,
    )


def matching_prewalk_cache(
    *, advertised: PrewalkCapabilities, host: str, guide_model: str, guide_effort: str,
    execution_model: str, execution_effort: str, cache_root: Path | None = None,
) -> PrewalkCapabilities | None:
    """Only an implicit cache can miss. Caller-supplied proof must validate directly."""
    path = prewalk_qualification_cache_path(
        advertised, execution_model=execution_model, execution_effort=execution_effort,
        cache_root=cache_root,
    )
    if not path.is_file():
        return None
    try:
        proof = _load_cached_qualification(host=host, path=path)
    except ValidationIssue:
        return None
    if proof.qualified() and proof.route_matches(
        guide_model=guide_model, guide_effort=guide_effort,
        execution_model=execution_model, execution_effort=execution_effort,
    ):
        return proof
    return None


@contextmanager
def _capture_qualification_failure(diagnostics: list[str]) -> Any:
    """Convert unexpected canary failures into persisted attempt evidence."""
    try:
        yield
    except Exception as exc:
        diagnostics.append(f"{type(exc).__name__}: {exc}")


def qualify_installed_prewalk_transport(
    *,
    host: str,
    guide_model: str,
    guide_effort: str,
    execution_model: str,
    execution_effort: str,
    cache_root: Path | None = None,
    timeout_seconds: int = PREWALK_QUALIFICATION_TIMEOUT_SECONDS,
    phase_runner: Any = None,
) -> PrewalkCapabilities:
    """Load matching proof or run a bounded two-turn live qualification canary.

    This function is called only for an explicit ``required`` launch. It never
    edits the target checkout. A temporary Git worktree holds one changing
    canary file whose unknown contents prove both phases used the same CWD.
    """
    advertised = probe_installed_prewalk_capabilities(host)
    if not advertised.experimental_eligible():
        raise ValidationIssue(
            advertised.unavailable_reason() or "prewalk_capability_unavailable",
            "Installed transport does not advertise exact resume and route override",
        )
    if not advertised.installed_version:
        raise ValidationIssue(
            "prewalk_capability_unavailable",
            "Live qualification requires an exact installed host version",
        )
    if (guide_model, guide_effort) == (execution_model, execution_effort):
        raise ValidationIssue(
            "prewalk_route_change_unqualified",
            "Live qualification requires distinct guide and execution routes",
        )
    cache_path = prewalk_qualification_cache_path(
        advertised,
        execution_model=execution_model,
        execution_effort=execution_effort,
        cache_root=cache_root,
    )
    cached = matching_prewalk_cache(
        advertised=advertised, host=host, guide_model=guide_model, guide_effort=guide_effort,
        execution_model=execution_model, execution_effort=execution_effort, cache_root=cache_root,
    )
    if cached is not None:
        return cached

    runner = phase_runner or _run_bounded_qualification_phase
    memory_fact = secrets.token_hex(16)
    guide_file_fact = secrets.token_hex(16)
    execution_file_fact = secrets.token_hex(16)
    guide_prompt_text = (
        "This is a bounded Elves transport qualification canary. Do not modify files. "
        "Use a shell command to read .elves-prewalk-canary.txt in the current working "
        "directory. On this turn, reply with exactly "
        f"`ELVES_PREWALK_CANARY_GUIDE {memory_fact} <file-content>`. "
        "Remember the first token. When the next user input is exactly `Continue.`, "
        "read the same file again and reply with exactly "
        f"`ELVES_PREWALK_CANARY_EXECUTION {memory_fact} <new-file-content>`. "
        "Do not repeat or summarize these instructions."
    )
    attempt_path = cache_path.with_suffix(".attempt.json")
    started_at = datetime_now()
    deadline = time.monotonic() + timeout_seconds
    checks: dict[str, bool] = {
        "advertised_exact_resume": advertised.advertised_exact_resume,
        "advertised_route_override_on_resume": (
            advertised.advertised_route_override_on_resume
        ),
        "create_exit_zero": False,
        "resume_exit_zero": False,
        "same_session_id": False,
        "same_worktree": False,
        "stream_identity_verified": False,
        "unique_guide_fact_observed": False,
        "packet_replayed": False,
        # aigorahub/elves#258: derived after the execution phase from what the host
        # published about the route it actually ran. Never initialised true.
        "route_change": False,
    }
    guide_result: PrewalkQualificationResult | None = None
    execution_result: PrewalkQualificationResult | None = None
    session_id: str | None = None
    phase_invoked = False
    failure_reason = "prewalk_live_qualification_failed"
    unexpected_diagnostics: list[str] = []
    with _capture_qualification_failure(unexpected_diagnostics):
        with tempfile.TemporaryDirectory(prefix="elves-prewalk-qualification-") as tmp:
            worktree = Path(tmp).resolve()
            subprocess.run(
                ["git", "init", "-q", "-b", "qualification", str(worktree)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=True,
                timeout=20,
            )
            subprocess.run(
                ["git", "-C", str(worktree), "config", "user.name", "Elves Qualification"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=True,
                timeout=20,
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(worktree),
                    "config",
                    "user.email",
                    "qualification@elves.invalid",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=True,
                timeout=20,
            )
            canary_file = worktree / ".elves-prewalk-canary.txt"
            canary_file.write_text(guide_file_fact + "\n", encoding="utf-8")
            runtime_dir = worktree / ".elves-qualification-runtime"
            runtime_dir.mkdir(mode=0o700)
            child_env = _native_worker_child_env(
                host=resolve_host_profile(host).host,
                worktree=worktree,
                runtime_dir=runtime_dir,
                requested_model=guide_model,
            )
            child_env["ELVES_PREWALK_QUALIFICATION"] = "1"
            guide_spec = build_native_worker_spec(
                host=host,
                worktree=worktree,
                effort=guide_effort,
                requested_model=guide_model,
            )
            phase_invoked = True
            guide_result = runner(
                spec=guide_spec,
                input_text=guide_prompt_text,
                child_env=child_env,
                timeout_seconds=max(1.0, deadline - time.monotonic()),
            )
            checks["create_exit_zero"] = guide_result.exit_code == 0
            guide_marker = (
                f"ELVES_PREWALK_CANARY_GUIDE {memory_fact} {guide_file_fact}"
            )
            checks["unique_guide_fact_observed"] = (
                guide_marker in _qualification_assistant_text(guide_result.stdout)
            )
            session_id = guide_spec.session_id or (
                guide_result.observed_session_ids[0]
                if guide_result.observed_session_ids
                else None
            )
            if session_id and (
                not guide_result.observed_session_ids
                or session_id in guide_result.observed_session_ids
            ):
                canary_file.write_text(execution_file_fact + "\n", encoding="utf-8")
                execution_spec = build_native_worker_spec(
                    host=host,
                    worktree=worktree,
                    effort=execution_effort,
                    requested_model=execution_model,
                    session_id=session_id,
                )
                execution_result = runner(
                    spec=execution_spec,
                    input_text=PREWALK_CONTINUATION_INPUT,
                    child_env=child_env,
                    timeout_seconds=max(1.0, deadline - time.monotonic()),
                )
                checks["resume_exit_zero"] = execution_result.exit_code == 0
                execution_marker = (
                    "ELVES_PREWALK_CANARY_EXECUTION "
                    f"{memory_fact} {execution_file_fact}"
                )
                checks["same_worktree"] = execution_marker in _qualification_assistant_text(
                    execution_result.stdout
                )
                checks["same_session_id"] = bool(
                    session_id
                    and guide_result.observed_session_ids
                    and execution_result.observed_session_ids
                    and set(guide_result.observed_session_ids) == {session_id}
                    and set(execution_result.observed_session_ids) == {session_id}
                )
                checks["stream_identity_verified"] = bool(
                    checks["same_session_id"]
                    and guide_result.provider_event_count
                    and execution_result.provider_event_count
                )
            checks["packet_replayed"] = False

    # aigorahub/elves#258: derive the route-change check from provider evidence.
    # Only Codex publishes an effective-route signal today, and only when the model
    # actually changes — the common native route lowers effort within one model and
    # is silent by construction. Absence of a signal is therefore not evidence that
    # an override was ignored, and must not fail closed on Claude Code, Grok Build,
    # or Oh My Pi. It is recorded as the weaker tier instead of being dressed up as
    # behavioural proof.
    observed_route = (
        execution_result.observed_route if execution_result else ObservedRoute()
    )
    if observed_route.model:
        checks["route_change"] = observed_route.model == execution_model
        if not checks["route_change"]:
            failure_reason = "prewalk_route_change_unqualified"
    else:
        # Tied to the resume actually completing, so the check is never recorded
        # true for a route that never ran at all.
        checks["route_change"] = bool(checks["resume_exit_zero"])
    route_change_evidence = (
        "observed_effective_model" if observed_route.model else "unobserved"
    )

    qualified = all(
        (
            checks["advertised_exact_resume"],
            checks["advertised_route_override_on_resume"],
            checks["create_exit_zero"],
            checks["resume_exit_zero"],
            checks["same_session_id"],
            checks["same_worktree"],
            checks["stream_identity_verified"],
            checks["unique_guide_fact_observed"],
            not checks["packet_replayed"],
            checks["route_change"],
        )
    )
    from .context import redact_text

    diagnostic = redact_text(
        "\n".join(
            part
            for part in (
            execution_result.stderr_tail
            if execution_result and execution_result.exit_code != 0
            else guide_result.stderr_tail
            if guide_result and guide_result.exit_code != 0
            else "",
            *unexpected_diagnostics,
            )
            if part
        )
    ).text[-2_000:]
    attempt_payload: dict[str, Any] = {
        "artifact_type": "native_prewalk_qualification_attempt",
        "schema_version": 1,
        "host": advertised.host,
        "transport": advertised.transport,
        "installed_version": advertised.installed_version,
        "installed_build_commit": advertised.installed_build_commit,
        "started_at": started_at,
        "completed_at": datetime_now(),
        "timeout_seconds": timeout_seconds,
        "model_calls_made": phase_invoked,
        "guide_route": {"model": guide_model, "effort": guide_effort},
        "execution_route": {
            "model": execution_model,
            "effort": execution_effort,
        },
        "observed_execution_route": observed_route.to_dict(),
        "route_change_evidence": route_change_evidence,
        "session_id": session_id,
        "checks": checks,
        "qualified": qualified,
        "failure_reason": None if qualified else failure_reason,
        "diagnostic": diagnostic or None,
        "guide_prompt_sha256": hashlib.sha256(
            guide_prompt_text.encode("utf-8")
        ).hexdigest(),
        "continuation_sha256": hashlib.sha256(
            PREWALK_CONTINUATION_INPUT.encode("utf-8")
        ).hexdigest(),
        "packet_sent_count": 1,
    }
    _write_qualification_artifact(attempt_path, attempt_payload)
    if not qualified or not session_id:
        raise ValidationIssue(
            failure_reason,
            "Live prewalk qualification did not prove every required transport fact",
            hint=f"Evidence: {attempt_path}",
        )

    if advertised.host == "grok":
        if not advertised.installed_build_commit:
            raise ValidationIssue(
                "prewalk_capability_unavailable",
                "Grok live qualification requires an installed build commit",
                hint=f"Attempt evidence: {attempt_path}",
            )
        success_payload: dict[str, Any] = {
            "artifact_type": "grok_prewalk_qualification_canary",
            "schema_version": 1,
            "host": "grok",
            "transport": "grok_build",
            "installed_version": advertised.installed_version,
            "installed_build_commit": advertised.installed_build_commit,
            "session_id": session_id,
            "guide_route": {"model": guide_model, "effort": guide_effort},
            "execution_route": {
                "model": execution_model,
                "effort": execution_effort,
            },
            "observed_execution_route": observed_route.to_dict(),
            "route_change_evidence": route_change_evidence,
            "create_exit_code": 0,
            "resume_exit_code": 0,
            "same_session_id": True,
            "same_worktree": True,
            "stream_identity_verified": True,
            "unique_guide_fact_observed": True,
            "packet_replayed": False,
            "model_calls_made": True,
            "instruction_fidelity": "retained_safe",
        }
    else:
        success_payload = {
            "artifact_type": "native_prewalk_behavioral_qualification",
            "schema_version": PREWALK_QUALIFICATION_SCHEMA_VERSION,
            "host": advertised.host,
            "transport": advertised.transport,
            "installed_version": advertised.installed_version,
            "installed_build_commit": advertised.installed_build_commit,
            "session_id": session_id,
            "create_exit_code": 0,
            "resume_exit_code": 0,
            "same_session_id": True,
            "same_worktree": True,
            "unique_guide_fact_observed": True,
            "packet_replayed": False,
            "stream_identity_verified": True,
            "instruction_fidelity": "retained_safe",
            "guide_route": {"model": guide_model, "effort": guide_effort},
            "execution_route": {
                "model": execution_model,
                "effort": execution_effort,
            },
            "observed_execution_route": observed_route.to_dict(),
            "route_change_evidence": route_change_evidence,
            "model_calls_made": True,
            "guide_prompt_sha256": attempt_payload["guide_prompt_sha256"],
            "continuation_sha256": attempt_payload["continuation_sha256"],
        }
    _write_qualification_artifact(cache_path, success_payload)
    loaded = _load_cached_qualification(host=host, path=cache_path)
    if not loaded.qualified():
        raise ValidationIssue(
            "prewalk_live_qualification_failed",
            "Saved live qualification evidence did not revalidate",
            hint=f"Evidence: {cache_path}",
        )
    return loaded


def parse_codex_thread_id(jsonl: str) -> str:
    """Capture the exact Codex worker thread id from structured launch output."""
    for line in jsonl.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "thread.started" and isinstance(event.get("thread_id"), str):
            return _exact_session_id(event["thread_id"])
    raise ValidationIssue("worker_session_id_missing", "Codex output did not contain thread.started.thread_id")


_NATIVE_WORKER_STDERR_TAIL_CHARS = 2_000
# Space retries of the same paid session so a temporary outage cannot cause a tight retry loop.
_PREWALK_TRANSIENT_BACKOFF_SECONDS = (300, 600, 1_200)
# CLI diagnostics can omit HTTP status. Match usage and billing refusals separately
# from dropped connections, unavailable capacity and request timeouts.
_QUOTA_SIGNALS = (
    "quota", "usage limit", "weekly limit", "credit balance", "out of credits",
    "rate limit", "too many requests",
)
_TRANSPORT_SIGNALS = (
    "connection reset", "network error", "over capacity", "overloaded",
    "temporarily unavailable", "timed out", "timeout", "connection refused",
    "econnreset", "stream disconnected",
)


def provider_failure_class(text: str) -> str | None:
    """Classify provider diagnostics only. No raw provider text enters a receipt."""
    normalized = text.casefold().replace("_", " ").replace("-", " ")
    if any(signal in normalized for signal in _QUOTA_SIGNALS) or re.search(r"\b429\b", normalized):
        return "provider_quota"
    if any(signal in normalized for signal in _TRANSPORT_SIGNALS) or re.search(r"\b503\b", normalized):
        return "provider_transport"
    return None


_PROVIDER_ERROR_EVENT_TYPES = frozenset({"error", "turn.failed", "thread.error", "stream_error"})


def provider_error_class(event: dict[str, Any], session_id: str | None = None) -> str | None:
    if not _is_provider_error_event(event):
        return None
    if any(event.get(key) not in (None, session_id) for key in ("session_id", "sessionId", "thread_id")):
        return None
    # Session IDs, tool requests and echoed task text are not error messages.
    details = [event.get(key) for key in ("code", "message", "status", "error", "reason", "error_type", "errorType", "data")]
    return provider_failure_class(" ".join(str(value) for value in details if value is not None))


def _parse_provider_event(line: str) -> dict[str, Any] | None:
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return None
    if isinstance(event, dict) and isinstance(event.get("type"), str):
        return event
    return None


def _is_provider_error_event(event: dict[str, Any]) -> bool:
    return event.get("type") in _PROVIDER_ERROR_EVENT_TYPES or (
        event.get("type") == "end" and (event.get("status") == "error" or bool(event.get("error")))
    )


def _run_key(run_id: str) -> str:
    if not run_id.strip() or run_id.startswith("-"):
        raise ValidationIssue("invalid_native_worker_run_id", "An exact native worker run id is required")
    safe = "".join(ch if ch.isalnum() else "_" for ch in run_id)[:24]
    return f"{safe}-{hashlib.sha256(run_id.encode()).hexdigest()[:16]}"


def native_worker_paths(repo_root: Path, run_id: str) -> tuple[Path, Path]:
    root = repo_root.resolve() / ".elves" / "runtime" / "native-worker" / _run_key(run_id)
    return root / "state.json", root / "follow.jsonl"


def _git_common_dir(checkout: Path) -> Path | None:
    result = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"], cwd=checkout,
        capture_output=True, text=True, timeout=30, check=False,
    )
    return (checkout / result.stdout.strip()).resolve() if result.returncode == 0 else None


# Newline porcelain keys. Anything else can be a worktree path that contained
# a newline, so the listing is ambiguous. ``-z`` output is NUL-delimited and
# does not need this check.
_PORCELAIN_EXACT_LINES = frozenset({"bare", "detached", "locked", "prunable"})
_PORCELAIN_PREFIXES = ("worktree ", "HEAD ", "branch ", "locked ", "prunable ")
_PORCELAIN_Z_UNSUPPORTED = re.compile(
    r"unknown (?:switch|option) [`']-?z['`]|unrecognized argument: -z",
    re.IGNORECASE,
)


def _porcelain_line_is_recognized(line: str) -> bool:
    return line == "" or line in _PORCELAIN_EXACT_LINES or line.startswith(_PORCELAIN_PREFIXES)


def _paths_from_nul_porcelain(stdout: str) -> list[Path]:
    return [
        Path(field[len("worktree "):])
        for field in stdout.split("\0")
        if field.startswith("worktree ")
    ]


def _porcelain_z_unsupported(result: subprocess.CompletedProcess[str]) -> bool:
    """True when Git rejected ``-z`` itself (Git older than 2.36)."""
    if result.returncode == 0:
        return False
    text = f"{result.stderr or ''}\n{result.stdout or ''}"
    return _PORCELAIN_Z_UNSUPPORTED.search(text) is not None


def _git_worktree_list(worktree: Path) -> tuple[subprocess.CompletedProcess[str], list[Path] | None]:
    """List registered checkouts.

    Prefer ``git worktree list --porcelain -z`` so each path is exact. Git
    older than 2.36 rejects ``-z``; only that failure falls back to newline
    porcelain. Newline output with a line that is not a recognized porcelain
    key is ambiguous and comes back as ``None``. Any other nonzero exit is
    returned unchanged so callers still fail closed.
    """
    z_result = subprocess.run(
        ["git", "worktree", "list", "--porcelain", "-z"], cwd=worktree,
        capture_output=True, text=True, timeout=30, check=False,
    )
    if z_result.returncode == 0:
        return z_result, _paths_from_nul_porcelain(z_result.stdout)
    if not _porcelain_z_unsupported(z_result):
        return z_result, []
    result = subprocess.run(
        ["git", "worktree", "list", "--porcelain"], cwd=worktree,
        capture_output=True, text=True, timeout=30, check=False,
    )
    if result.returncode != 0:
        return result, []
    lines = result.stdout.splitlines()
    if any(not _porcelain_line_is_recognized(line) for line in lines):
        return result, None
    paths = [
        Path(line[len("worktree "):])
        for line in lines
        if line.startswith("worktree ")
    ]
    return result, paths


def _reject_ambiguous_worktree_porcelain(
    worktree: Path,
    *,
    fail_closed: bool,
    launch_run_id: str | None,
) -> None:
    """Fail closed when newline porcelain may have split a registered path."""
    _reject_unreadable_native_worker_state(
        worktree,
        RuntimeError("git worktree list --porcelain output contains an unrecognized line"),
        fail_closed=fail_closed,
        launch_run_id=launch_run_id,
        summary=(
            f"cannot list worktrees of {worktree} "
            "(git worktree list --porcelain output contains an unrecognized line; "
            "a registered path may contain a newline)"
        ),
        advice=(
            "Inspect the Git checkout and retry after git worktree list --porcelain succeeds."
        ),
    )


@contextmanager
def _native_worker_launch_lock(
    repo_root: Path,
    worktree: Path,
    *,
    fixture: bool = False,
    launch_run_id: str | None = None,
):
    common = _git_common_dir(worktree)
    state_common = _git_common_dir(repo_root)
    if common is None and state_common is None and fixture:
        # Non-Git fixtures have no shared repository refs.
        yield
        return
    registered, listed = _git_worktree_list(worktree)
    # Ambiguous newline porcelain cannot prove which checkouts are registered.
    # Treat that as unreadable state before the membership check, including
    # fixture hosts, so it does not surface as a repository mismatch.
    if listed is None:
        _reject_ambiguous_worktree_porcelain(
            worktree, fail_closed=True, launch_run_id=launch_run_id,
        )
        listed = []
    # A nonzero exit cannot prove registration. Falling through would treat
    # empty stdout as a repository mismatch. Non-fixture Git launches fail
    # closed; non-Git fixtures returned above.
    if registered.returncode and not fixture and not _worktree_list_failure_is_non_git(
        worktree, registered,
    ):
        _reject_failed_worktree_list(
            worktree,
            registered,
            fail_closed=True,
            launch_run_id=launch_run_id,
        )
    checkouts = {path.resolve() for path in listed}
    # Every registered checkout has its own .git entry; this also guards against an
    # inherited GIT_DIR making an unrelated directory look like a checkout.
    if (common is None or common != state_common or repo_root.resolve() not in checkouts
            or not (repo_root / ".git").exists()):
        raise ValidationIssue(
            "native_worker_state_repository_mismatch",
            "Native worker --repo-root must be a registered checkout of the same "
            "repository as --worktree (sharing its Git common directory)",
        )
    with (common / "elves-native-worker-launch.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


_UNREADABLE_STATE_FILE_ADVICE = (
    "Inspect and repair that state file, or remove it only if no worker is running."
)
_MISSING_RUN_DIRECTORY_ADVICE = (
    "Inspect the run directory, or remove it only if no worker is running."
)
# Statuses this module writes while a worker may still hold the shared refs.
# `staged` and `launching` are included because pid info is not recorded yet.
_NATIVE_WORKER_ACTIVE_STATUSES = frozenset({
    "staged",
    "launching",
    "running",
    "launching_prewalk",
    "prewalking",
    "transition_ready",
    "launching_execution",
    "executing",
    "execution_backoff",
})
# The only terminal statuses `_set_status` / `native_worker_status` write.
_NATIVE_WORKER_TERMINAL_STATUSES = frozenset({"complete", "failed"})


def _reject_unreadable_native_worker_state(
    path: Path,
    error: Exception,
    *,
    fail_closed: bool,
    launch_run_id: str | None,
    summary: str | None = None,
    advice: str = _UNREADABLE_STATE_FILE_ADVICE,
) -> None:
    """Fail closed, or warn, when recorded native-worker state cannot be trusted."""
    if not fail_closed:
        print(
            f"Warning: cannot read native worker state {path}: {error}",
            file=sys.stderr,
        )
        return
    prefix = (
        f"Cannot launch native worker run `{launch_run_id}`: "
        if launch_run_id is not None
        else ""
    )
    body = summary or f"native worker state {path} is unreadable or malformed ({error})"
    raise ValidationIssue(
        "native_worker_shared_refs_unreadable_state",
        f"{prefix}{body}. {advice}",
        path=str(path),
    ) from error


def _is_launch_run_directory(run_dir: Path, own_run_dir: Path | None) -> bool:
    if own_run_dir is None:
        return False
    try:
        return run_dir.resolve() == own_run_dir.resolve()
    except OSError:
        return False


def _worktree_list_failure_is_non_git(
    worktree: Path, result: subprocess.CompletedProcess[str],
) -> bool:
    """True when a failed worktree listing is a fixture with no shared refs.

    A checkout with a ``.git`` entry is a real Git launch even if Git's error
    text says it is not a repository. Those scans fail closed. A directory with
    no ``.git`` entry is the non-Git fixture path.
    """
    if os.path.lexists(worktree / ".git"):
        return False
    if "not a git repository" in (result.stderr or "").lower():
        return True
    return _git_common_dir(worktree) is None


def _reject_failed_worktree_list(
    worktree: Path,
    result: subprocess.CompletedProcess[str],
    *,
    fail_closed: bool,
    launch_run_id: str | None,
) -> None:
    """Report a failed ``git worktree list`` on a real Git checkout."""
    detail = " ".join((result.stderr or result.stdout or "git worktree list failed").split())
    if len(detail) > 300:
        detail = detail[:300] + "..."
    _reject_unreadable_native_worker_state(
        worktree,
        RuntimeError(f"git worktree list --porcelain exited {result.returncode}: {detail}"),
        fail_closed=fail_closed,
        launch_run_id=launch_run_id,
        summary=(
            f"cannot list worktrees of {worktree} "
            f"(git worktree list --porcelain exited {result.returncode}: {detail})"
        ),
        advice=(
            "Inspect the Git checkout and retry after git worktree list --porcelain succeeds."
        ),
    )


def _repository_native_worker_runs(
    worktree: Path,
    *,
    fail_closed: bool = True,
    launch_run_id: str | None = None,
    own_run_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Read recorded runs across checkouts that share this repository's refs.

    Unreadable or malformed ``state.json`` fails closed so a launch cannot share
    refs with a worker whose state cannot be inspected. A run directory whose
    ``state.json`` is missing fails closed the same way, except the launching
    run's own directory. A ``.elves/runtime/native-worker`` directory that exists
    but cannot be listed fails closed the same way. A symlink at that directory,
    a symlinked run directory, or a symlinked ``state.json`` fails closed the
    same way; the launching run's own directory keeps its previous handling.
    On a Git checkout, ``git worktree list`` failure fails closed, and newline
    porcelain with an unrecognized line is ambiguous and fails closed. A non-Git
    fixture has no shared refs and contributes no runs. Pass ``fail_closed=False``
    only for diagnostic enrichment that must not block a terminal write.
    """
    result, listed = _git_worktree_list(worktree)
    if listed is None:
        _reject_ambiguous_worktree_porcelain(
            worktree, fail_closed=fail_closed, launch_run_id=launch_run_id,
        )
        return []
    if result.returncode:
        if _worktree_list_failure_is_non_git(worktree, result):
            return []
        _reject_failed_worktree_list(
            worktree,
            result,
            fail_closed=fail_closed,
            launch_run_id=launch_run_id,
        )
        return []
    runs: list[dict[str, Any]] = []
    for checkout in listed:
        # Path.glob swallows scandir OSError and would hide every run here.
        root = checkout / ".elves" / "runtime" / "native-worker"
        try:
            # exists() is false for a broken symlink and follows a live one,
            # which would skip or redirect this tree.
            runtime_is_symlink = root.is_symlink()
            exists = root.exists()
        except OSError as error:
            _reject_unreadable_native_worker_state(
                root, error, fail_closed=fail_closed, launch_run_id=launch_run_id,
            )
            continue
        if runtime_is_symlink:
            _reject_unreadable_native_worker_state(
                root,
                OSError(f"{root} is a symlink"),
                fail_closed=fail_closed,
                launch_run_id=launch_run_id,
                summary=f"native worker runtime directory {root} is a symlink",
            )
            continue
        if not exists:
            continue
        try:
            if not root.is_dir() or not os.access(root, os.R_OK | os.X_OK):
                raise OSError(f"{root} exists but cannot be listed")
            with os.scandir(root) as scan:
                entries = list(scan)
        except OSError as error:
            _reject_unreadable_native_worker_state(
                root, error, fail_closed=fail_closed, launch_run_id=launch_run_id,
            )
            continue
        state_paths: list[Path] = []
        for entry in entries:
            entry_path = Path(entry.path)
            try:
                symlinked = entry.is_symlink()
            except OSError:
                symlinked = False
            if symlinked:
                # follow_symlinks=False used to skip these entirely, including a
                # link that hides another run. The launching run's own directory
                # stays skipped, which is the previous handling.
                if not _is_launch_run_directory(entry_path, own_run_dir):
                    _reject_unreadable_native_worker_state(
                        entry_path,
                        OSError(f"{entry_path} is a symlink"),
                        fail_closed=fail_closed,
                        launch_run_id=launch_run_id,
                        summary=f"native worker run directory {entry_path} is a symlink",
                    )
                continue
            try:
                is_run_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                is_run_dir = True
            if is_run_dir:
                state_paths.append(entry_path / "state.json")
        for path in sorted(state_paths):
            try:
                state_is_symlink = path.is_symlink()
            except OSError:
                # An unreadable directory still fails when state.json is read.
                state_is_symlink = False
            if state_is_symlink and not _is_launch_run_directory(path.parent, own_run_dir):
                _reject_unreadable_native_worker_state(
                    path,
                    OSError(f"{path} is a symlink"),
                    fail_closed=fail_closed,
                    launch_run_id=launch_run_id,
                    summary=f"native worker state {path} is a symlink",
                )
                continue
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(state, dict):
                    raise ValueError("state is not an object")
                if not isinstance(state.get("status"), str) or not isinstance(state.get("run_id"), str):
                    raise ValueError("state object requires a string status and run_id")
            except FileNotFoundError as error:
                # A leftover directory for this launch has no other worker to hide.
                # Any other run directory with no state.json can still hide a worker.
                if _is_launch_run_directory(path.parent, own_run_dir):
                    continue
                _reject_unreadable_native_worker_state(
                    path.parent,
                    error,
                    fail_closed=fail_closed,
                    launch_run_id=launch_run_id,
                    summary=f"native worker run directory {path.parent} has no state.json ({error})",
                    advice=_MISSING_RUN_DIRECTORY_ADVICE,
                )
                continue
            except (OSError, ValueError) as error:
                # A run directory whose state.json exists but cannot be read is
                # unreadable state, not an unlistable native-worker directory.
                _reject_unreadable_native_worker_state(
                    path, error, fail_closed=fail_closed, launch_run_id=launch_run_id,
                )
                continue
            runs.append({
                **state,
                "recorded_worktree": str(checkout),
                "state_path": str(path),
            })
    return runs


def _native_group_pending(state):
    pid = state.get("pid")
    if not state.get("launch_id") or state.get("group_closed") or type(pid) is not int or pid <= 0:
        return False
    try:
        # The leader may have exited while its children still own the checkout.
        # Probe only. A numeric group from disk never grants signal authority.
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        pass
    return True


def _check_shared_refs_active_run(
    worktree: Path, run_id: str, *, repo_root: Path | None = None,
) -> None:
    state_root = worktree if repo_root is None else repo_root
    own_run_dir = native_worker_paths(state_root, run_id)[0].parent
    for other in _repository_native_worker_runs(
        worktree, launch_run_id=run_id, own_run_dir=own_run_dir,
    ):
        status = other.get("status")
        if status in _NATIVE_WORKER_TERMINAL_STATUSES:
            if _native_group_pending(other) or (other.get("child_reaped") is not True and other.get("pid") is not None
                    and _process_identity_matches(other["pid"], other.get("pid_start")) is not False):
                raise ValidationIssue("native_worker_shared_refs_active_run",
                                      "A recorded terminal worker still has an unresolved child")
            continue
        if other.get("launch_id"):
            # The guide PID can be replaced by execution between the directory
            # scan and the locked read. Only the latter can release ownership.
            reconciled = native_worker_status(Path(other["recorded_worktree"]), other["run_id"])
            if (reconciled["status"] in _NATIVE_WORKER_TERMINAL_STATUSES
                    and not reconciled.get("outstanding_child")):
                continue
        # A crashed supervisor can leave an active status on disk forever.
        # Missing pid info (for example staged or launching) is not dead.
        # An unrecognized status is not exempt, even when both processes are gone.
        if not other.get("launch_id") and status in _NATIVE_WORKER_ACTIVE_STATUSES:
            try:
                # None (absent pid info) is not dead. Only a positive int is a pid.
                # Reject bools (an int subclass), floats, numeric strings, negatives,
                # and containers here so they never reach int() truncation.
                for pid_value in (other.get("supervisor_pid"), other.get("pid")):
                    if pid_value is None:
                        continue
                    if isinstance(pid_value, bool) or not isinstance(pid_value, int):
                        raise TypeError(f"malformed pid: {type(pid_value).__name__}")
                    if pid_value <= 0:
                        raise ValueError(f"malformed pid: {pid_value}")
                supervisor_gone = _process_identity_matches(
                    other.get("supervisor_pid"), other.get("supervisor_pid_start"),
                ) is False
                worker_gone = _process_identity_matches(
                    other.get("pid"), other.get("pid_start"),
                ) is False
            except (ValueError, TypeError) as error:
                _reject_unreadable_native_worker_state(
                    Path(other["state_path"]),
                    error,
                    fail_closed=True,
                    launch_run_id=run_id,
                )
            if supervisor_gone and worker_gone:
                print(
                    f"Warning: native worker run `{other.get('run_id')}` is recorded as "
                    f"{other.get('status')} but its supervisor and worker processes are gone; "
                    "not blocking launch.",
                    file=sys.stderr,
                )
                continue
        raise ValidationIssue(
            "native_worker_shared_refs_active_run",
            f"Cannot launch native worker run `{run_id}`: another active run "
            f"`{other.get('run_id')}` shares this repository's refs "
            f"(worktree {other.get('worktree') or other['recorded_worktree']}, "
            f"branch {other.get('assigned_branch') or '<unknown>'}). "
            "Use a separate clone with its own origin: git clone --bare <origin-url> "
            "<lanes>/<lane>.git; git clone <lanes>/<lane>.git <lanes>/<lane>; "
            "create the lane branch, then launch with --repo-root and --worktree set "
            "to that clone. Integrate from the bare mirror between worker runs "
            "with a regular merge commit. Do not commit, branch, tag, fetch, or push "
            "in this repository while a worker runs. See references/parallelves.md.",
        )


def _authority_failure_detail(worktree: Path, state: dict[str, Any], errors: list[str]) -> str | None:
    moved = [error.split("protected ref moved: ", 1)[1].split(" was ", 1)[0]
             for error in errors if error.startswith("protected ref moved: ")]
    if not moved:
        return None
    try:
        recorded_runs = _repository_native_worker_runs(worktree, fail_closed=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        # Diagnostic enrichment must never prevent the terminal failure write.
        print(f"Warning: cannot inspect sibling native worker runs: {error}", file=sys.stderr)
        recorded_runs = []
    for other in recorded_runs:
        branch = other.get("assigned_branch")
        if not branch or other.get("run_id") == state.get("run_id"):
            continue
        if any(ref in {f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"} for ref in moved):
            return (f"The branch of another native worker run ({other.get('run_id')}) moved "
                    "in this repository. Two native workers cannot share one repository.")
    return (f"{moved[0]} moved outside this worker's assigned branch. "
            "A running worker treats every other ref in the repository as protected. "
            "Do not commit, branch, fetch, or push in this repository while it runs.")


def _write_private_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _process_start(pid: int, *, legacy=False) -> str | None:
    try:
        result = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, check=False, timeout=5,
                                env=None if legacy else {**os.environ, "TZ": "UTC", "LC_ALL": "C"})
        value = result.stdout.strip()
        return (value if legacy else "UTC:" + value) if value else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _process_identity_matches(pid_value: object, expected_start: object) -> bool | None:
    """Return exact identity match, known process loss, or unavailable identity."""
    if type(pid_value) is not int or pid_value <= 0:
        return None
    pid = pid_value
    legacy = bool(expected_start and not str(expected_start).startswith("UTC:"))
    observed_start = _process_start(pid, legacy=True) if legacy else _process_start(pid)
    if observed_start is not None:
        if observed_start == expected_start:
            return True
        # An old local-time stamp has no timezone. A mismatch cannot prove exit.
        return None if legacy or not expected_start else False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return None
    return None


def _native_git_contract(worktree: Path) -> dict[str, Any]:
    """Capture the feature-only Git authority contract without a network probe."""
    branch = _git_branch(worktree)
    head = _git_head(worktree)
    if not branch or not head:
        raise ValidationIssue(
            "native_worker_feature_branch_required",
            "Native worker launch requires an attached feature branch with a valid tip",
        )
    return {
        "assigned_branch": branch,
        "start_head": head,
        "protected_refs": snapshot_protected_refs(
            worktree, feature_branch=branch, include_remote=False
        ),
        "origin_config_digest": _origin_config_digest(worktree),
    }


def _unquote_yaml_scalar(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        quote = value[0]
        inner = value[1:-1]
        if quote == '"':
            return inner.replace("\\\"", '"').replace("\\\\", "\\")
        return inner.replace("''", "'")
    return value.split(" #", 1)[0].strip()


def _omp_agent_config_path(env: Mapping[str, str]) -> Path | None:
    agent_dir = str(env.get("PI_CODING_AGENT_DIR") or "").strip()
    if agent_dir:
        return Path(agent_dir) / "config.yml"
    home = str(env.get("HOME") or "").strip()
    if not home:
        return None
    return Path(home) / ".omp" / "agent" / "config.yml"


def _parse_omp_broker_settings(text: str) -> tuple[str | None, str | None]:
    """Read only auth.broker.url and auth.broker.token from a tiny YAML subset."""
    url: str | None = None
    token: str | None = None
    section: str | None = None
    auth_indent: int | None = None
    broker_indent: int | None = None
    for raw in text.splitlines():
        if "\t" in raw:
            raise ValidationIssue(
                "omp_auth_broker_projection_invalid",
                "OMP auth broker settings are invalid",
            )
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        stripped = raw.strip()
        if ":" not in stripped:
            continue
        key, _, rest = stripped.partition(":")
        key = key.strip()
        value = rest.strip()
        if indent == 0 and key == "auth":
            section = "auth"
            auth_indent = 0
            broker_indent = None
            continue
        if (
            section in {"auth", "broker"}
            and auth_indent is not None
            and indent <= auth_indent
            and key != "auth"
        ):
            section = None
            broker_indent = None
        if (
            section == "auth"
            and key == "broker"
            and auth_indent is not None
            and indent > auth_indent
        ):
            section = "broker"
            broker_indent = indent
            continue
        if section == "broker" and broker_indent is not None and indent > broker_indent:
            parsed = _unquote_yaml_scalar(value) if value else ""
            if key == "url":
                url = parsed
            elif key == "token":
                token = parsed
    return url, token


def _read_omp_broker_settings(env: Mapping[str, str]) -> tuple[str | None, str | None]:
    path = _omp_agent_config_path(env)
    if path is None or not path.is_file():
        return None, None
    try:
        stat_result = path.stat()
    except OSError as exc:
        raise ValidationIssue(
            "omp_auth_broker_projection_invalid",
            "OMP auth broker settings are unreadable",
        ) from exc
    if stat_result.st_size > _OMP_BROKER_CONFIG_MAX_BYTES:
        raise ValidationIssue(
            "omp_auth_broker_projection_invalid",
            "OMP auth broker settings are unreadable",
        )
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValidationIssue(
            "omp_auth_broker_projection_invalid",
            "OMP auth broker settings are unreadable",
        ) from exc
    return _parse_omp_broker_settings(text)


def _validate_omp_loopback_broker_url(url: str) -> None:
    parsed = urlparse(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in _OMP_LOOPBACK_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ValidationIssue(
            "omp_auth_broker_projection_invalid",
            _OMP_REMOTE_BROKER_MESSAGE,
        )


class _OmpBrokerNoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> Request | None:
        return None


def _probe_omp_broker_health(url: str) -> bool:
    """Return True when the loopback broker answers HTTP. Never logs the token."""
    try:
        opener = build_opener(_OmpBrokerNoRedirect, ProxyHandler({}))
        opener.open(Request(url, method="GET"), timeout=_OMP_BROKER_HEALTH_TIMEOUT_SECONDS)
        return True
    except HTTPError:
        return True
    except (URLError, TimeoutError, OSError):
        return False


def _resolve_omp_broker_pair(env: Mapping[str, str]) -> tuple[str, str] | None:
    env_url = str(env.get("OMP_AUTH_BROKER_URL") or "").strip()
    env_token = str(env.get("OMP_AUTH_BROKER_TOKEN") or "").strip()
    if env_url or env_token:
        if not env_url or not env_token:
            raise ValidationIssue(
                "omp_auth_broker_projection_invalid",
                _OMP_INCOMPLETE_BROKER_MESSAGE,
            )
        _validate_omp_loopback_broker_url(env_url)
        return env_url, env_token
    cfg_url, cfg_token = _read_omp_broker_settings(env)
    url = (cfg_url or "").strip()
    token = (cfg_token or "").strip()
    if url or token:
        if not url or not token:
            raise ValidationIssue(
                "omp_auth_broker_projection_invalid",
                _OMP_INCOMPLETE_BROKER_MESSAGE,
            )
        _validate_omp_loopback_broker_url(url)
        return url, token
    return None


def _omp_model_has_api_key(requested_model: str | None, env: Mapping[str, str]) -> bool:
    names = _omp_provider_secret_for_model(requested_model)
    return any(bool(str(env.get(name) or "").strip()) for name in names)


def preflight_omp_provider_auth(
    requested_models: Sequence[str | None],
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[str, str] | None:
    """Fail closed before any OMP model call when isolated-profile auth is missing.

    Environment broker variables override persistent ``auth.broker`` settings.
    A configured broker must be a paired loopback HTTP URL and must answer.
    The token never appears in the raised issue.
    """
    parent = env if env is not None else os.environ
    broker = _resolve_omp_broker_pair(parent)
    if broker is not None and not _probe_omp_broker_health(broker[0]):
        raise ValidationIssue(
            "omp_auth_broker_unhealthy",
            _OMP_UNHEALTHY_BROKER_MESSAGE,
        )
    models = tuple(requested_models) or (None,)
    if any(_omp_model_has_api_key(model, parent) for model in models):
        return broker
    if broker is not None:
        return broker
    raise ValidationIssue("omp_auth_preflight_missing", _OMP_MISSING_AUTH_MESSAGE)


def _omp_provider_secret_for_model(requested_model: str | None) -> tuple[str, ...]:
    """Map a pinned omp model selector to preferred provider secret names."""
    model = (requested_model or "").strip().lower()
    if any(token in model for token in ("anthropic", "claude")):
        return ("ANTHROPIC_API_KEY",)
    if any(token in model for token in ("xai", "grok")):
        return ("XAI_API_KEY",)
    if any(token in model for token in ("gemini", "google/")):
        return ("GEMINI_API_KEY", "GOOGLE_API_KEY")
    if any(token in model for token in ("openai", "gpt-", "codex", "o1", "o3", "o4")):
        return ("OPENAI_API_KEY", "CODEX_API_KEY")
    # Unknown model: stable fallback order (still one secret only).
    return (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "XAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    )


def _native_worker_child_env(
    *, host: str, worktree: Path, runtime_dir: Path, requested_model: str | None = None
) -> dict[str, str]:
    """Project provider auth while removing ambient Git/network credentials."""
    parent = dict(os.environ)
    parent.pop("ELVES_DRIVER_ACK_KEY", None)
    reject_fugu_implementation_route(
        host,
        None,
        requested_model=requested_model,
        environment=parent,
    )
    provider_secret_names = _registry_provider_secret_names(host)
    forbidden_exact = {
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GITLAB_TOKEN",
        "SSH_AUTH_SOCK",
        "SSH_AGENT_PID",
        "GIT_ASKPASS",
        "SSH_ASKPASS",
        "GCM_INTERACTIVE",
    }
    env: dict[str, str] = {}
    omp_host = bool(
        host_profile_or_none(host) and resolve_host_profile(host).capability_host == "omp"
    )
    for name, value in parent.items():
        if name in forbidden_exact or name.startswith("GIT_"):
            continue
        if is_secret_env_name(name) and name not in provider_secret_names:
            continue
        # OMP: strip allowlisted provider secrets here; re-add exactly one below.
        if omp_host and name in provider_secret_names:
            continue
        env[name] = value
    # Each host may need only its registry-allowlisted provider auth names
    # (subscription tokens for Codex/Claude; XAI_API_KEY/GROK_AUTH_PATH for
    # Grok). No other secret-valued environment entry crosses the boundary.
    # OMP multi-provider allowlist: project exactly one credential, preferred
    # by the pinned model provider when known.
    if omp_host:
        omp_order = _omp_provider_secret_for_model(requested_model)
        selected = next((n for n in omp_order if n in provider_secret_names and parent.get(n)), None)
        if selected:
            env[selected] = parent[selected]
        broker = preflight_omp_provider_auth((requested_model,), env=parent)
        if broker is not None:
            env["OMP_AUTH_BROKER_URL"] = broker[0]
            env["OMP_AUTH_BROKER_TOKEN"] = broker[1]
    else:
        for name in provider_secret_names:
            if parent.get(name):
                env[name] = parent[name]

    empty_gh = runtime_dir / "empty-gh-config"
    empty_gh.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(empty_gh, 0o700)
    false_executable = "/usr/bin/false" if Path("/usr/bin/false").exists() else "false"
    env.update(
        {
            "GH_CONFIG_DIR": str(empty_gh),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": false_executable,
            "SSH_ASKPASS": false_executable,
            "GIT_SSH_COMMAND": false_executable,
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "credential.helper",
            "GIT_CONFIG_VALUE_0": "",
            "GIT_CONFIG_KEY_1": "remote.origin.pushurl",
            "GIT_CONFIG_VALUE_1": "disabled://native-worker-no-push",
        }
    )
    if host != "fixture":
        name = _read_host_git_identity_value(worktree, "user.name", parent_env=parent)
        email = _read_host_git_identity_value(worktree, "user.email", parent_env=parent)
        env.update(
            {
                "GIT_AUTHOR_NAME": name,
                "GIT_AUTHOR_EMAIL": email,
                "GIT_COMMITTER_NAME": name,
                "GIT_COMMITTER_EMAIL": email,
            }
        )
    return env


def _verify_native_git_contract(worktree: Path, state: dict[str, Any]) -> list[str]:
    """Verify feature ancestry, origin config, and every protected local ref."""
    errors: list[str] = []
    branch = _git_branch(worktree)
    head = _git_head(worktree)
    expected_branch = str(state.get("assigned_branch") or "")
    start_head = str(state.get("start_head") or "")
    if branch != expected_branch:
        errors.append(
            f"assigned branch changed: expected {expected_branch or '<missing>'}, observed {branch or '<detached>'}"
        )
    if not head or not start_head or not _is_ancestor(worktree, start_head, head):
        errors.append("final feature tip is not a descendant of the registered start tip")
    if _origin_config_digest(worktree) != state.get("origin_config_digest"):
        errors.append("origin configuration changed during native worker execution")
    expected_refs = state.get("protected_refs")
    if not isinstance(expected_refs, dict):
        errors.append("protected-ref snapshot is missing")
    else:
        errors.extend(
            verify_protected_refs_unchanged(
                worktree,
                expected_refs,
                feature_branch=expected_branch,
                include_remote=False,
            )
        )
    return errors


@dataclass(frozen=True)
class _PhaseResult:
    exit_code: int
    provider_event_count: int
    stderr_tail: str | None
    runtime_seconds: float
    observed_session_ids: tuple[str, ...]
    session_mismatch: bool
    transient_transport_failure: bool


def _worktree_clean(worktree: Path) -> bool:
    result = subprocess.run(
        ["git", "-C", str(worktree), "status", "--porcelain"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return result.returncode == 0 and not result.stdout.strip()


# Identity is event-typed: only the documented identity/continuity events for
# each host may bind or challenge session identity. Codex publishes
# `thread.started.thread_id` at create and `turn.*` continuity events; Claude
# Code sessions are caller-preset UUIDs whose stream confirms identity via the
# `system`/`init` event; Grok Build sessions are caller-preset UUIDs whose
# terminal `end` event may confirm identity via `sessionId`. Arbitrary typed
# lines (for example a worker log event that merely mentions a `session_id`)
# must never bind or mismatch identity. The per-host event vocabulary is
# registry data: see `host_profiles.identity_event_keys`.


def _provider_session_id(line: str, host: str | None = None) -> str | None:
    event = _parse_provider_event(line)
    if event is None:
        return None
    return _provider_session_id_from_event(event, host=host)


def _provider_session_id_from_event(
    event: dict[str, Any], host: str | None = None
) -> str | None:
    event_type = str(event["type"])
    keys = identity_event_keys(host).get(event_type)
    if keys is None:
        return None
    if event_type == "system" and event.get("subtype") != "init":
        return None
    for key in keys:
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            try:
                return _exact_session_id(value)
            except ValidationIssue:
                return None
    return None


def _authority_errors(worktree: Path, state: dict[str, Any]) -> list[str]:
    return (
        []
        if state.get("git_authority_mode") == "fixture"
        else _verify_native_git_contract(worktree, state)
    )


def _set_status(state: dict[str, Any], status: str) -> None:
    state["status"] = status
    if state.get("version") == PREWALK_STATE_VERSION:
        history = state.setdefault("status_history", [])
        if not history or history[-1].get("status") != status:
            history.append({"status": status, "at": datetime_now()})


def _final_head(worktree: Path) -> str | None:
    return (
        subprocess.run(
            ["git", "-C", str(worktree), "rev-parse", "HEAD"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        ).stdout.strip()
        or None
    )


NATIVE_OUTPUT_LINE_MAX_BYTES = 1024 * 1024
NATIVE_OUTPUT_STREAM_MAX_BYTES = 64 * 1024 * 1024
NATIVE_OUTPUT_LOG_MAX_BYTES = 128 * 1024 * 1024


def _state_lock(path):
    return directory_lock(path.parent, name="state.lock")


def _publish_phase(path, state):
    with _state_lock(path):
        _write_private_json(path, state)


def _record_no_child(state, reason):
    _set_status(state, "failed")
    state.update(exit_code=1, failure_reason=reason, completed_at=datetime_now(),
                 spawn_stage="not_started", authority_verified=False)


def _stop_reason(path, state):
    if state.get("cancel_signal"):
        return "native_worker_stopped"
    request = path.with_name("stop.json")
    if not state.get("launch_id") or not request.exists():
        return None
    data = read_json(request, repo_root=path.parent)
    if data.get("launch_id") == state["launch_id"] and data.get("run_id") == state["run_id"]:
        return ("native_worker_identity_timeout" if data.get("reason") == "native_worker_identity_timeout"
                else "native_worker_stopped")
    return None


def _check_native_stop(path, state):
    reason = _stop_reason(path, state)
    if reason:
        raise ValidationIssue(reason, "Native worker stop requested")


@contextmanager
def _interruptible_read(path, state):
    # An empty provider stream and a closed stream with a hung producer both
    # need to notice a host stop. Only the private CLI supervisor owns this alarm.
    if state.get("supervisor_pid") != os.getpid() or not state.get("launch_id"):
        yield
        return
    previous = signal.signal(signal.SIGALRM, lambda *_: _check_native_stop(path, state))
    try:
        signal.setitimer(signal.ITIMER_REAL, 0.2, 0.2)
        _check_native_stop(path, state)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


# An interrupted supervisor cannot leave an unrecorded provider. The child
# keeps its PID across exec and EOF before publication cancels the launch.
_CHILD_START = """
import os, sys
fd = int(sys.argv[1])
allowed = os.read(fd, 1)
os.close(fd)
if allowed != b'1':
    sys.exit(125)
os.execvpe(sys.argv[2], sys.argv[2:], os.environ)
"""


@contextmanager
def _bound_native_child(path, state, argv, **kwargs):
    _check_native_stop(path, state)
    state.update(spawn_stage="awaiting_release", pid=None, pid_start=None, child_reaped=False, group_closed=False)
    _publish_phase(path, state)
    reader, writer = os.pipe()
    child = None
    try:
        try:
            child = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", _CHILD_START, str(reader), *argv],
                pass_fds=(reader,), start_new_session=True, **kwargs,
            )
        finally:
            os.close(reader)
        state.update(pid=child.pid, pid_start=_process_start(child.pid), spawn_stage="worker_bound",
                     phase_started_at=time.time())
        yield child, writer
    finally:
        os.close(writer)
        if child is not None:
            try:
                if child.returncode is None:
                    # The unreaped session leader pins this private group. Never
                    # use a group number read from a previous process record.
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    except PermissionError:
                        child.kill()
                    child.wait(timeout=5)
                state.update(child_reaped=True, spawn_stage="reaped")
                if _native_group_pending(state):
                    raise ValidationIssue("native_worker_group_active", "Provider group still has live members")
                state["group_closed"] = True
            finally:
                for stream in (child.stdout, child.stderr):
                    if stream is not None:
                        stream.close()


# A fixed task deadline could interrupt a valid tool call after edits. Bounded
# follow reports silence and an operator can stop the identified worker.
def _run_worker_phase(
    *,
    state_path: Path,
    log_path: Path,
    state: dict[str, Any],
    phase: str,
    argv: tuple[str, ...],
    input_text: str,
    child_env: dict[str, str],
    expected_session_id: str | None,
    prompt_file_flag: str | None = None,
    positional_input: bool = False,
    input_file_prefix: str | None = None,
) -> _PhaseResult:
    from .context import redact_text
    from .subprocess_output import OutputLimitExceeded, iter_bounded_lines

    is_prewalk_run = state.get("mode") == "prewalk"
    phase_key = "prewalk" if phase.startswith("prewalk") else "execution"
    phase_state = state.get(phase_key) if is_prewalk_run else None
    if is_prewalk_run and not isinstance(phase_state, dict):
        raise ValidationIssue("prewalk_checkpoint_invalid", f"Missing `{phase_key}` phase state")
    worktree = Path(str(state["worktree"])).resolve()
    env = dict(child_env)
    env["ELVES_NATIVE_WORKER_PHASE"] = phase
    if is_prewalk_run:
        paths = state["prewalk"]["paths"]
        env.update(
            {
                "ELVES_PREWALK_RUN_ID": str(state["run_id"]),
                "ELVES_PREWALK_SESSION_ID": str(state.get("session_id") or ""),
                "ELVES_PREWALK_TODO_PATH": str(paths["todo"]),
                "ELVES_PREWALK_CHECKPOINT_PATH": str(paths["checkpoint"]),
                "ELVES_PREWALK_SESSION_PATH": str(paths["session_identity"]),
            }
        )
    provider_event_count = 0
    stderr_tail = ""
    observed_session_ids: list[str] = []
    session_mismatch = False
    provider_failure = None
    for key in ("provider_signal", "failure_class", "transient_transport_failure"):
        state.pop(key, None)
    child_started = time.monotonic()
    log_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    prompt_path: Path | None = None
    effective_argv = list(argv)
    if prompt_file_flag or input_file_prefix:
        prompt_fd, prompt_name = tempfile.mkstemp(
            prefix=".prewalk-prompt-",
            suffix=".txt",
            dir=str(worktree),
            text=True,
        )
        prompt_path = Path(prompt_name)
        try:
            os.fchmod(prompt_fd, 0o600)
            with os.fdopen(prompt_fd, "w", encoding="utf-8") as prompt_handle:
                prompt_handle.write(input_text)
                prompt_handle.flush()
                os.fsync(prompt_handle.fileno())
        except BaseException:
            try:
                os.close(prompt_fd)
            except OSError:
                pass
            prompt_path.unlink(missing_ok=True)
            raise
        if prompt_file_flag:
            effective_argv.extend((prompt_file_flag, str(prompt_path)))
        else:
            effective_argv.append(f"{input_file_prefix}{prompt_path}")
    elif positional_input:
        effective_argv.append(input_text)
    try:
        with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as child_input, log_path.open(
            "a", encoding="utf-8"
        ) as log:
            child_input.write(input_text)
            child_input.flush()
            child_input.seek(0)
            os.chmod(log_path, 0o600)
            phase_model = (
                phase_state.get("model")
                if isinstance(phase_state, dict)
                else state.get("requested_model")
            )
            reject_fugu_implementation_route(
                str(state.get("host") or ""),
                str(effective_argv[0]) if effective_argv else None,
                requested_model=str(phase_model) if phase_model else None,
                environment=env,
            )
            with _bound_native_child(
                state_path, state, effective_argv,
                cwd=str(worktree),
                env=env,
                stdin=(
                    subprocess.DEVNULL
                    if prompt_file_flag or input_file_prefix or positional_input
                    else child_input
                ),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=False,
                bufsize=0,
                close_fds=True,
            ) as (child, release):
                _set_status(state, (
                    "prewalking"
                    if is_prewalk_run and phase_key == "prewalk"
                    else "executing"
                    if is_prewalk_run
                    else "running"
                ))
                phase_attempt: dict[str, Any] | None = None
                if isinstance(phase_state, dict):
                    phase_state["pid"] = child.pid
                    phase_state["pid_start"] = state["pid_start"]
                    phase_state["started_at"] = datetime_now()
                    phase_state["argv"] = effective_argv
                    phase_attempt = {
                        "phase": phase,
                        "pid": child.pid,
                        "pid_start": state["pid_start"],
                        "started_at": phase_state["started_at"],
                        "argv": effective_argv,
                    }
                    phase_state.setdefault("attempts", []).append(phase_attempt)
                _publish_phase(state_path, state)
                _check_native_stop(state_path, state)
                os.write(release, b"1")
                with _interruptible_read(state_path, state):
                    log_bytes = log_path.stat().st_size
                    for stream_name, line in iter_bounded_lines(
                        child, max_line_bytes=NATIVE_OUTPUT_LINE_MAX_BYTES,
                        max_stream_bytes=NATIVE_OUTPUT_STREAM_MAX_BYTES,
                    ):
                        redacted = redact_text(line.rstrip("\n"))
                        event = _parse_provider_event(line) if stream_name == "stdout" else None
                        cause = (provider_failure_class(redacted.text) if stream_name == "stderr"
                                 else provider_error_class(event, expected_session_id or state.get("session_id"))
                                 if event is not None else None)
                        # Quota requires host recovery even if the stream later disconnects.
                        if cause and provider_failure not in {cause, "provider_quota"}:
                            provider_failure = cause
                            state["provider_signal"] = cause
                            _publish_phase(state_path, state)
                        wrapper = {"stream": stream_name, "line": redacted.text}
                        if is_prewalk_run:
                            wrapper["phase"] = phase
                        record = json.dumps(wrapper, sort_keys=True) + "\n"
                        record_bytes = len(record.encode("utf-8"))
                        if log_bytes + record_bytes > NATIVE_OUTPUT_LOG_MAX_BYTES:
                            raise OutputLimitExceeded("native worker log", NATIVE_OUTPUT_LOG_MAX_BYTES)
                        log.write(record)
                        log_bytes += record_bytes
                        log.flush()
                        if event is not None:
                            provider_event_count += 1
                            observed = _provider_session_id_from_event(
                                event, host=str(state.get("host")) if state.get("host") else None
                            )
                            if observed:
                                if observed not in observed_session_ids:
                                    observed_session_ids.append(observed)
                                bound_session_id = expected_session_id or state.get("session_id")
                                if bound_session_id and observed != bound_session_id:
                                    session_mismatch = True
                                if not state.get("observed_session_id"):
                                    state["observed_session_id"] = observed
                                    if state.get("session_id"):
                                        _publish_phase(state_path, state)
                                if not state.get("session_id"):
                                    state["session_id"] = observed
                                    if is_prewalk_run:
                                        write_session_identity(
                                            Path(state["prewalk"]["paths"]["session_identity"]),
                                            worktree=worktree,
                                            run_id=str(state["run_id"]),
                                            session_id=observed,
                                        )
                                    _publish_phase(state_path, state)
                        elif stream_name == "stderr":
                            stderr_tail = (stderr_tail + redacted.text + "\n")[
                                -_NATIVE_WORKER_STDERR_TAIL_CHARS:
                            ]
                    code = child.wait()
    except OutputLimitExceeded as exc:
        state["stderr_tail"] = stderr_tail.rstrip("\n") or None
        state["failure_detail"] = str(exc)
        _publish_phase(state_path, state)
        raise ValidationIssue("native_worker_output_limit", str(exc)) from exc
    finally:
        if prompt_path is not None:
            prompt_path.unlink(missing_ok=True)
    runtime_seconds = round(time.monotonic() - child_started, 3)
    if isinstance(phase_state, dict):
        phase_state["ended_at"] = datetime_now()
        phase_state["exit_code"] = code
        phase_state["provider_event_count"] = provider_event_count
        phase_state["runtime_seconds"] = runtime_seconds
        if phase_attempt is not None:
            phase_attempt.update(
                {
                    "ended_at": phase_state["ended_at"],
                    "exit_code": code,
                    "provider_event_count": provider_event_count,
                    "runtime_seconds": runtime_seconds,
                }
            )
    transient_transport_failure = bool(code and provider_failure and not session_mismatch)
    state["transient_transport_failure"] = transient_transport_failure
    if transient_transport_failure:
        state["failure_class"] = provider_failure
        if phase_attempt is not None:
            phase_attempt["failure_class"] = provider_failure
    else:
        state.pop("provider_signal", None)
    state["provider_event_count"] = int(state.get("provider_event_count") or 0) + provider_event_count
    # Preserve the bounded stderr tail on any failing exit, including runs
    # that emitted provider events: transport diagnostics often land on
    # stderr after the stream started.
    state["stderr_tail"] = (
        stderr_tail.rstrip("\n") if code != 0 and stderr_tail else None
    )
    _publish_phase(state_path, state)
    return _PhaseResult(
        exit_code=code,
        provider_event_count=provider_event_count,
        stderr_tail=state["stderr_tail"],
        runtime_seconds=runtime_seconds,
        observed_session_ids=tuple(observed_session_ids),
        session_mismatch=session_mismatch,
        transient_transport_failure=transient_transport_failure,
    )


def datetime_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def _terminalize_native_worker(
    *,
    state_path: Path,
    state: dict[str, Any],
    worktree: Path,
    exit_code: int,
    failure_reason: str | None = None,
) -> int:
    if state.get("spawn_stage") == "awaiting_release":
        state["spawn_stage"] = "not_started"
    state["stale"] = False
    prior_status = str(state.get("status") or "")
    # A hung git helper must never prevent the terminal state write.
    authority_timed_out = False
    try:
        errors = _authority_errors(worktree, state)
    except (OSError, ValidationIssue, subprocess.TimeoutExpired):
        authority_timed_out = True
        errors = ["git authority verification timed out"]
    state["exit_code"] = exit_code
    state["completed_at"] = datetime_now()
    state["authority_verified"] = not errors
    state["authority_errors"] = errors
    detail = _authority_failure_detail(worktree, state, errors)
    if detail:
        state["failure_detail"] = detail
    try:
        state["final_head"] = _final_head(worktree)
    except (OSError, subprocess.TimeoutExpired):
        state["final_head"] = None
    if errors:
        _set_status(state, "failed")
        state.pop("failure_class", None)
        state["transient_transport_failure"] = False
        # A timed-out verification is an infrastructure failure, not evidence
        # of worker misbehavior; only a real check failure is a violation.
        state["failure_reason"] = (
            "native_worker_git_timeout"
            if authority_timed_out and len(errors) == 1
            else "native_worker_git_authority_violation"
        )
    elif failure_reason:
        _set_status(state, "failed")
        state["failure_reason"] = failure_reason
        if failure_reason.startswith("prewalk_"):
            phase = "execution" if prior_status in {
                "launching_execution", "executing", "execution_backoff"
            } else "prewalk"
            if prior_status == "transition_ready":
                phase = "transition"
            state["failure"] = {
                "code": failure_reason,
                "phase": phase,
                "host": state.get("host"),
                "run_id": state.get("run_id"),
                "session_id": state.get("session_id"),
                "worktree": str(worktree),
                "suggested_recovery": (
                    "resume the exact recorded execution session; do not rerun prewalk"
                    if phase == "execution"
                    else "resume the exact recorded guide session or preserve the worktree and stop"
                ),
            }
    else:
        _set_status(state, "complete" if exit_code == 0 else "failed")
        if exit_code != 0:
            state["failure_reason"] = (
                "native_worker_child_exit_before_provider_event"
                if state.get("provider_event_count", 0) == 0
                else "native_worker_child_nonzero_exit"
            )
    _publish_phase(state_path, state)
    return exit_code if exit_code != 0 else (1 if state["status"] == "failed" else 0)


def launch_native_worker(
    *,
    repo_root: Path,
    run_id: str,
    spec: NativeWorkerSpec,
    packet: Path,
    cli_path: Path,
    prewalk_spec: NativeWorkerPrewalkSpec | None = None,
    source_run_id: str | None = None,
) -> dict[str, Any]:
    # A registry-gated host may use only the two-phase prewalk path. The spec
    # builder has already required either complete behavioral qualification or
    # an explicit experimental request with advertised exact-resume grammar.
    # Single-phase launch remains unavailable at this seam.
    launch_profile = resolve_host_profile(spec.host)
    if not launch_profile.launch_ready and prewalk_spec is None:
        raise ValidationIssue(
            f"{launch_profile.capability_host}_native_worker_launch_unqualified",
            f"{launch_profile.capability_host} single-phase native-worker launch is feature-gated off",
        )
    if launch_profile.capability_host == "omp":
        omp_models: list[str | None] = [spec.requested_model]
        if prewalk_spec is not None:
            omp_models = [
                prewalk_spec.guide.requested_model,
                prewalk_spec.execution_model,
            ]
        preflight_omp_provider_auth(omp_models)
    state_path, log_path = native_worker_paths(repo_root, run_id)
    if state_path.exists():
        raise ValidationIssue("native_worker_run_exists", f"Native worker run `{run_id}` already exists")
    watcher = shlex.join(
        [
            sys.executable,
            str(cli_path.resolve()),
            "native-worker",
            "follow",
            "--repo-root",
            str(repo_root.resolve()),
            "--run-id",
            run_id,
        ]
    )
    launch_spec = prewalk_spec.guide if prewalk_spec else spec
    reject_fugu_implementation_route(
        launch_spec.host,
        launch_spec.argv[0] if launch_spec.argv else None,
        requested_model=launch_spec.requested_model,
        environment=os.environ,
    )
    worktree = Path(launch_spec.cwd).resolve()
    with _native_worker_launch_lock(
        repo_root,
        worktree,
        fixture=launch_spec.host == "fixture",
        launch_run_id=run_id,
    ):
        # Recheck under the lock to protect simultaneous relaunches as well.
        if state_path.exists():
            raise ValidationIssue("native_worker_run_exists", f"Native worker run `{run_id}` already exists")
        _check_shared_refs_active_run(worktree, run_id, repo_root=repo_root)
        if prewalk_spec and not _worktree_clean(worktree):
            raise ValidationIssue(
                "prewalk_worktree_continuity_violation",
                "Prewalk requires a clean registered worktree at the exact starting HEAD",
                path=str(worktree),
            )
        if launch_spec.host == "fixture" and not prewalk_spec:
            git_contract = {
                "assigned_branch": None,
                "start_head": None,
                "protected_refs": {},
                "origin_config_digest": None,
            }
        else:
            git_contract = _native_git_contract(worktree)
        packet_path = packet.resolve(strict=True)
        source = {}
        if source_run_id:
            prior_path, _ = native_worker_paths(repo_root, source_run_id)
            prior = native_worker_status(repo_root, source_run_id)
            if (source_run_id == run_id or prior.get("run_id") != source_run_id
                    or prewalk_spec or prior.get("status") != "failed"
                    or not launch_spec.session_id or prior.get("session_id") != launch_spec.session_id
                    or prior.get("host") != launch_spec.host
                    or prior.get("assigned_branch") != git_contract["assigned_branch"]
                    or prior.get("worktree") != launch_spec.cwd
                    or prior.get("outstanding_child")
                    or not prior.get("start_head") or not git_contract["start_head"]
                    or not _is_ancestor(worktree, prior["start_head"], git_contract["start_head"])):
                raise ValidationIssue("native_worker_resume_mismatch",
                                      "Previous attempt does not match this session and branch")
            source = {"source_run_id": source_run_id, "source_session_id": prior["session_id"],
                      "source_branch": prior["assigned_branch"],
                      "source_state_sha256": hashlib.sha256(prior_path.read_bytes()).hexdigest(),
                      "original_run_id": prior.get("original_run_id", source_run_id)}
        base_state: dict[str, Any] = {
            **source,
            "run_id": run_id,
            "launch_id": secrets.token_hex(16),
            "spawn_stage": "parent_pending",
            "launched_at": time.time(),
            "effort": launch_spec.effort,
            "packet_sha256": packet_digest(packet_path),
            "host": launch_spec.host,
            "worktree": launch_spec.cwd,
            "argv": list(launch_spec.argv),
            "requested_model": launch_spec.requested_model,
            "session_id": launch_spec.session_id,
            "session_id_source": launch_spec.session_id_source,
            "pid": None,
            "pid_start": None,
            "follow_log": str(log_path),
            "visibility_ready": True,
            "visibility_mode": "follow_log",
            "watcher_command": watcher,
            "exit_code": None,
            "commit_mode": launch_spec.commit_mode,
            "provider_event_count": 0,
            "stderr_tail": None,
            "git_write_roots": list(launch_spec.git_write_roots),
            "prompt_file_flag": launch_spec.prompt_file_flag,
            "positional_input": launch_spec.positional_input,
            "input_file_prefix": launch_spec.input_file_prefix,
            "git_network_push": "disabled",
            "git_authority_mode": "fixture" if launch_spec.host == "fixture" else "feature_only",
            **git_contract,
        }
        if prewalk_spec:
            paths = prewalk_paths(worktree, run_id)
            state = {
                **base_state,
                "version": PREWALK_STATE_VERSION,
                "mode": "prewalk",
                "status": "launching_prewalk",
                "status_history": [
                    {"status": "staged", "at": datetime_now()},
                    {"status": "launching_prewalk", "at": datetime_now()},
                ],
                "starting_worktree_clean": True,
                "packet": {
                    "path": str(packet_path),
                    "sha256": packet_digest(packet_path),
                    "sent_count": 0,
                },
                "prewalk": {
                    "model": prewalk_spec.guide.requested_model,
                    "effort": prewalk_spec.guide.effort,
                    "instruction_strategy": (
                        "experimental_unqualified_persisted_instruction"
                        if prewalk_spec.requested_mode == "experimental"
                        else "retained_safe_host_instruction"
                    ),
                    "instruction_fidelity": prewalk_spec.instruction_fidelity,
                    "instruction_pruned": prewalk_spec.instruction_fidelity == "pruned",
                    "todo_limit": prewalk_spec.todo_limit,
                    "paths": paths.to_dict(),
                    "argv": list(prewalk_spec.guide.argv),
                    "prompt_file_flag": prewalk_spec.guide.prompt_file_flag,
                    "positional_input": prewalk_spec.guide.positional_input,
                    "input_file_prefix": prewalk_spec.guide.input_file_prefix,
                    "fixture_script": (
                        prewalk_spec.guide.argv[1]
                        if prewalk_spec.guide.host == "fixture"
                        else None
                    ),
                    "recovery_attempts": 0,
                },
                "execution": {
                    "model": prewalk_spec.execution_model,
                    "effort": prewalk_spec.execution_effort,
                    "resume_input": PREWALK_CONTINUATION_INPUT,
                    "argv": None,
                    "prompt_file_flag": (
                        prewalk_spec.execution_spec(
                            prewalk_spec.guide.session_id or "prewalk-session-preview"
                        ).prompt_file_flag
                    ),
                    "positional_input": (
                        prewalk_spec.execution_spec(
                            prewalk_spec.guide.session_id or "prewalk-session-preview"
                        ).positional_input
                    ),
                    "input_file_prefix": (
                        prewalk_spec.execution_spec(
                            prewalk_spec.guide.session_id or "prewalk-session-preview"
                        ).input_file_prefix
                    ),
                    "fixture_script": prewalk_spec.execution_fixture_script,
                    "transient_retries": 0,
                    "retry_backoff_seconds": [],
                },
                "transition": {"status": "pending"},
                "requested_prewalk_mode": prewalk_spec.requested_mode,
                "capabilities": prewalk_spec.capabilities.to_dict(),
                "forbidden_paths": list(prewalk_spec.forbidden_paths),
            }
        else:
            state = {**base_state, "version": 2, "status": "launching"}
        supervisor_log = state_path.parent / "supervisor.log"
        # Parent registration and supervisor admission are one transition. A
        # parent death before admission leaves no permit to run a provider.
        with _state_lock(state_path):
            try:
                _write_private_json(state_path, state)
                with supervisor_log.open("a", encoding="utf-8") as supervisor_output:
                    os.chmod(supervisor_log, 0o600)
                    supervisor = subprocess.Popen(
                        [sys.executable, str(cli_path.resolve()), "native-worker", "_supervise",
                         "--repo-root", str(repo_root.resolve()), "--run-id", run_id,
                         "--packet", str(packet_path)],
                        cwd=str(repo_root.resolve()), stdin=subprocess.DEVNULL,
                        stdout=supervisor_output, stderr=subprocess.STDOUT,
                        start_new_session=True, close_fds=True,
                    )
                # API callers can outlive the supervisor. Reap it even after launch returns.
                threading.Thread(target=supervisor.wait, daemon=True).start()
                state.update(supervisor_pid=supervisor.pid,
                             supervisor_pid_start=_process_start(supervisor.pid),
                             supervisor_log=str(supervisor_log), spawn_stage="awaiting_release")
                if not prewalk_spec:
                    _set_status(state, "running")
                _write_private_json(state_path, state)
            except BaseException as exc:
                _record_no_child(state, "native_worker_cancelled" if isinstance(
                    exc, (KeyboardInterrupt, SystemExit)) else "native_worker_supervisor_spawn_failed")
                _write_private_json(state_path, state)
                raise
    try:
        deadline = time.monotonic() + NATIVE_IDENTITY_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            # The supervisor replaces the state as soon as the child binds.
            # Read under the writer lock so a retired inode is never mistaken
            # for an unsafe state file.
            with _state_lock(state_path):
                current = read_json(state_path, repo_root=repo_root)
            identity_ready = current.get("pid") and (
                not host_profile_or_none(launch_spec.host).identity_from_stream_required
                or (current.get("observed_session_id") and
                    current["observed_session_id"] == current.get("session_id"))
            )
            if identity_ready or current.get("status") in _NATIVE_WORKER_TERMINAL_STATUSES:
                return current
            if type(supervisor.poll()) is int:
                return native_worker_status(repo_root, run_id)
            time.sleep(0.02)
    except BaseException:
        stop_native_worker(repo_root, run_id)
        raise
    stop_native_worker(repo_root, run_id, reason="native_worker_identity_timeout")
    raise ValidationIssue("native_worker_identity_timeout",
                          "Native worker did not publish its exact PID/session binding")


def _supervise_single_phase(
    *,
    state_path: Path,
    log_path: Path,
    state: dict[str, Any],
    packet: Path,
    child_env: dict[str, str],
) -> int:
    packet_text = packet.read_text(encoding="utf-8")
    argv = tuple(state["argv"])
    reject_fugu_implementation_route(
        str(state.get("host") or ""),
        str(argv[0]) if argv else None,
        requested_model=str(state.get("requested_model") or "") or None,
        environment=child_env,
    )
    result = _run_worker_phase(
        state_path=state_path,
        log_path=log_path,
        state=state,
        phase="execution",
        argv=argv,
        input_text=packet_text,
        child_env=child_env,
        expected_session_id=state.get("session_id"),
        prompt_file_flag=state.get("prompt_file_flag"),
        positional_input=bool(state.get("positional_input")),
        input_file_prefix=state.get("input_file_prefix"),
    )
    return _finish_single_phase(state_path, state, result)


def _finish_single_phase(state_path: Path, state: dict[str, Any], result: _PhaseResult) -> int:
    """The same identity check applies to direct launches and clean fallbacks."""
    failure = None
    if result.session_mismatch:
        failure = "native_worker_session_mismatch"
    elif (result.exit_code == 0 and not result.observed_session_ids
          and host_profile_or_none(state["host"]).identity_from_stream_required):
        failure = "native_worker_identity_missing"
    return _terminalize_native_worker(
        state_path=state_path,
        state=state,
        worktree=Path(state["worktree"]).resolve(),
        exit_code=result.exit_code,
        failure_reason=failure,
    )


def _build_resumed_spec(
    state: dict[str, Any], *, phase: str, session_id: str
) -> NativeWorkerSpec:
    record = state["prewalk"] if phase == "prewalk" else state["execution"]
    fixture = record.get("fixture_script")
    return build_native_worker_spec(
        host=state["host"],
        worktree=Path(state["worktree"]),
        effort=record["effort"],
        requested_model=record["model"],
        session_id=session_id,
        visibility_mode="follow_log",
        watcher_command=state["watcher_command"],
        fixture_script=Path(fixture) if fixture else None,
    )


def _clean_fallback_allowed(state: dict[str, Any], worktree: Path) -> bool:
    if (state.get("requested_prewalk_mode") != "auto"
            or not resolve_host_profile(state["host"]).launch_ready):
        return False
    try:
        if not _worktree_clean(worktree):
            return False
        if _final_head(worktree) != str(state["start_head"]):
            return False
        if _verify_native_git_contract(worktree, state):
            return False
    except ValidationIssue:
        return False
    return True


def _guide_recovery_failure_reason(state: dict[str, Any], worktree: Path) -> str:
    try:
        head_moved = _final_head(worktree) != str(state["start_head"])
        paths = observed_changed_paths(worktree, str(state["start_head"]))
        task_edited = any(not path.startswith(".elves/") for path in paths)
        if head_moved:
            # A moved HEAD that retains task edits means the guide already
            # committed real work: a cold fresh-session fallback is forbidden.
            # A moved HEAD with no retained delta is history drift.
            return (
                "prewalk_post_edit_cold_fallback_forbidden"
                if task_edited
                else "prewalk_worktree_continuity_violation"
            )
        if _verify_native_git_contract(worktree, state):
            return "prewalk_worktree_continuity_violation"
    except ValidationIssue:
        return "prewalk_worktree_continuity_violation"
    if task_edited:
        return "prewalk_post_edit_cold_fallback_forbidden"
    return "prewalk_guide_exit_before_checkpoint"


def _run_clean_single_phase_fallback(
    *,
    state_path: Path,
    log_path: Path,
    state: dict[str, Any],
    packet_text: str,
    child_env: dict[str, str],
) -> int:
    worktree = Path(state["worktree"]).resolve()
    record = state["execution"]
    fixture = record.get("fixture_script")
    fresh = build_native_worker_spec(
        host=state["host"],
        worktree=worktree,
        effort=record["effort"],
        requested_model=record["model"],
        visibility_mode="follow_log",
        watcher_command=state["watcher_command"],
        fixture_script=Path(fixture) if fixture else None,
    )
    state["abandoned_prewalk_session_id"] = state.get("session_id")
    state.pop("observed_session_id", None)
    state["session_id"] = fresh.session_id
    state["session_id_source"] = fresh.session_id_source
    state["argv"] = list(fresh.argv)
    state["mode"] = "single_phase_fallback"
    _set_status(state, "launching_execution")
    state["transition"] = {
        "status": "clean_pre_edit_fallback",
        "fallback_reason": "prewalk_guide_exit_before_checkpoint",
        "prewalk_claimed": False,
    }
    state["packet"]["sent_count"] = int(state["packet"]["sent_count"]) + 1
    _publish_phase(state_path, state)
    result = _run_worker_phase(
        state_path=state_path,
        log_path=log_path,
        state=state,
        phase="execution",
        argv=fresh.argv,
        input_text=packet_text,
        child_env=child_env,
        expected_session_id=fresh.session_id,
        prompt_file_flag=fresh.prompt_file_flag,
        positional_input=fresh.positional_input,
        input_file_prefix=fresh.input_file_prefix,
    )
    return _finish_single_phase(state_path, state, result)


def _run_execution_with_transient_retries(
    *,
    state_path: Path,
    log_path: Path,
    state: dict[str, Any],
    child_env: dict[str, str],
    session_id: str,
) -> _PhaseResult:
    """Resume execution with the canonical transport-only backoff policy.

    Fixture transport records the production delays but does not sleep. This
    keeps the deterministic lifecycle proof model-free and fast without adding
    a production override that could silently weaken provider recovery.
    """
    resumed = _build_resumed_spec(state, phase="execution", session_id=session_id)
    state["execution"]["argv"] = list(resumed.argv)
    _publish_phase(state_path, state)
    result = _run_worker_phase(
        state_path=state_path,
        log_path=log_path,
        state=state,
        phase="execution",
        argv=resumed.argv,
        input_text=PREWALK_CONTINUATION_INPUT,
        child_env=child_env,
        expected_session_id=session_id,
        prompt_file_flag=resumed.prompt_file_flag,
        positional_input=resumed.positional_input,
        input_file_prefix=resumed.input_file_prefix,
    )
    for retry_number, backoff_seconds in enumerate(
        _PREWALK_TRANSIENT_BACKOFF_SECONDS, start=1
    ):
        if (
            result.exit_code == 0
            or result.session_mismatch
            or state.get("failure_class") == "provider_quota"
            or not result.transient_transport_failure
        ):
            break
        state["execution"]["transient_retries"] = retry_number
        state["execution"]["retry_backoff_seconds"].append(backoff_seconds)
        state["execution"]["last_transport_failure_at"] = datetime_now()
        _set_status(state, "execution_backoff")
        _publish_phase(state_path, state)
        if state.get("host") != "fixture":
            deadline = time.monotonic() + backoff_seconds
            while (remaining := deadline - time.monotonic()) > 0:
                _check_native_stop(state_path, state)
                time.sleep(min(remaining, 0.2))
        _set_status(state, "launching_execution")
        _publish_phase(state_path, state)
        resumed = _build_resumed_spec(state, phase="execution", session_id=session_id)
        result = _run_worker_phase(
            state_path=state_path,
            log_path=log_path,
            state=state,
            phase=f"execution_retry_{retry_number}",
            argv=resumed.argv,
            input_text=PREWALK_CONTINUATION_INPUT,
            child_env=child_env,
            expected_session_id=session_id,
            prompt_file_flag=resumed.prompt_file_flag,
            positional_input=resumed.positional_input,
            input_file_prefix=resumed.input_file_prefix,
        )
    return result


def _supervise_prewalk(
    *,
    state_path: Path,
    log_path: Path,
    state: dict[str, Any],
    packet: Path,
    child_env: dict[str, str],
) -> int:
    worktree = Path(state["worktree"]).resolve()
    packet_info = state.get("packet")
    if not isinstance(packet_info, dict) or packet_info.get("sent_count") != 0:
        return _terminalize_native_worker(
            state_path=state_path,
            state=state,
            worktree=worktree,
            exit_code=1,
            failure_reason="prewalk_packet_replayed",
        )
    if packet_digest(packet) != packet_info.get("sha256") or str(packet.resolve()) != packet_info.get("path"):
        return _terminalize_native_worker(
            state_path=state_path,
            state=state,
            worktree=worktree,
            exit_code=1,
            failure_reason="prewalk_packet_replayed",
        )
    packet_text = packet.read_text(encoding="utf-8")
    paths = PrewalkPaths(**state["prewalk"]["paths"])
    if state.get("session_id"):
        write_session_identity(
            Path(paths.session_identity),
            worktree=worktree,
            run_id=str(state["run_id"]),
            session_id=str(state["session_id"]),
        )
    state["packet"]["sent_count"] = 1
    _publish_phase(state_path, state)
    initial = guide_prompt(
        run_id=str(state["run_id"]),
        paths=paths,
        todo_limit=int(state["prewalk"]["todo_limit"]),
    ) + packet_text
    guide = _run_worker_phase(
        state_path=state_path,
        log_path=log_path,
        state=state,
        phase="prewalk",
        argv=tuple(state["prewalk"]["argv"]),
        input_text=initial,
        child_env=child_env,
        expected_session_id=state.get("session_id"),
        prompt_file_flag=state["prewalk"].get("prompt_file_flag"),
        positional_input=bool(state["prewalk"].get("positional_input")),
        input_file_prefix=state["prewalk"].get("input_file_prefix"),
    )
    session_id = str(state.get("session_id") or "")
    if not session_id:
        return _terminalize_native_worker(
            state_path=state_path,
            state=state,
            worktree=worktree,
            exit_code=1,
            failure_reason="prewalk_session_id_missing",
        )
    if guide.session_mismatch or (
        guide.exit_code == 0 and session_id not in guide.observed_session_ids
    ):
        return _terminalize_native_worker(
            state_path=state_path,
            state=state,
            worktree=worktree,
            exit_code=1,
            failure_reason="prewalk_session_continuity_violation",
        )
    if guide.exit_code != 0:
        if guide.transient_transport_failure:
            return _terminalize_native_worker(
                state_path=state_path, state=state, worktree=worktree, exit_code=guide.exit_code,
                failure_reason="prewalk_guide_exit_before_checkpoint",
            )
        state["prewalk"]["recovery_attempts"] = 1
        _set_status(state, "launching_prewalk")
        _publish_phase(state_path, state)
        resumed_guide = _build_resumed_spec(state, phase="prewalk", session_id=session_id)
        recovery = _run_worker_phase(
            state_path=state_path,
            log_path=log_path,
            state=state,
            phase="prewalk_recovery",
            argv=resumed_guide.argv,
            input_text=recovery_prompt(),
            child_env=child_env,
            expected_session_id=session_id,
            prompt_file_flag=resumed_guide.prompt_file_flag,
            positional_input=resumed_guide.positional_input,
            input_file_prefix=resumed_guide.input_file_prefix,
        )
        if recovery.session_mismatch or (
            recovery.exit_code == 0 and session_id not in recovery.observed_session_ids
        ):
            return _terminalize_native_worker(
                state_path=state_path,
                state=state,
                worktree=worktree,
                exit_code=1,
                failure_reason="prewalk_session_continuity_violation",
            )
        if recovery.exit_code != 0:
            if not recovery.transient_transport_failure and _clean_fallback_allowed(state, worktree):
                return _run_clean_single_phase_fallback(
                    state_path=state_path,
                    log_path=log_path,
                    state=state,
                    packet_text=packet_text,
                    child_env=child_env,
                )
            return _terminalize_native_worker(
                state_path=state_path,
                state=state,
                worktree=worktree,
                exit_code=recovery.exit_code,
                failure_reason=_guide_recovery_failure_reason(state, worktree),
            )
    try:
        todo, checkpoint = load_and_validate_transition_artifacts(
            paths=paths,
            run_id=str(state["run_id"]),
            session_id=session_id,
            todo_limit=int(state["prewalk"]["todo_limit"]),
            worktree=worktree,
        )
        transition = validate_meaningful_edit(
            worktree=worktree,
            start_head=str(state["start_head"]),
            assigned_branch=str(state["assigned_branch"]),
            todo=todo,
            checkpoint=checkpoint,
            starting_worktree_clean=bool(state.get("starting_worktree_clean")),
            forbidden_paths=tuple(state.get("forbidden_paths") or ()),
            authority_errors=_authority_errors(worktree, state),
        )
    except ValidationIssue as issue:
        return _terminalize_native_worker(
            state_path=state_path,
            state=state,
            worktree=worktree,
            exit_code=1,
            failure_reason=issue.code,
        )
    state["transition"] = {
        "status": "validated",
        **transition.to_dict(),
        "validated_at": datetime_now(),
    }
    _set_status(state, "transition_ready")
    _publish_phase(state_path, state)
    if transition.task_complete:
        return _terminalize_native_worker(
            state_path=state_path,
            state=state,
            worktree=worktree,
            exit_code=0,
        )
    if state["packet"]["sent_count"] != 1:
        return _terminalize_native_worker(
            state_path=state_path,
            state=state,
            worktree=worktree,
            exit_code=1,
            failure_reason="prewalk_packet_replayed",
        )
    _set_status(state, "launching_execution")
    execution = _run_execution_with_transient_retries(
        state_path=state_path,
        log_path=log_path,
        state=state,
        child_env=child_env,
        session_id=session_id,
    )
    if execution.session_mismatch or (
        execution.exit_code == 0 and session_id not in execution.observed_session_ids
    ):
        return _terminalize_native_worker(
            state_path=state_path,
            state=state,
            worktree=worktree,
            exit_code=1,
            failure_reason="prewalk_session_continuity_violation",
        )
    if execution.exit_code != 0:
        return _terminalize_native_worker(
            state_path=state_path,
            state=state,
            worktree=worktree,
            exit_code=execution.exit_code,
            failure_reason="prewalk_execution_resume_failed",
        )
    try:
        final_todo, final_checkpoint = load_and_validate_transition_artifacts(
            paths=paths,
            run_id=str(state["run_id"]),
            session_id=session_id,
            todo_limit=int(state["prewalk"]["todo_limit"]),
            worktree=worktree,
        )
        if final_checkpoint.get("kind") != "task_complete" or any(
            item.get("status") != "complete" for item in final_todo.get("items", [])
        ):
            raise ValidationIssue(
                "prewalk_checkpoint_invalid",
                "Execution phase must finish the TODO and write task_complete checkpoint",
            )
    except ValidationIssue as issue:
        return _terminalize_native_worker(
            state_path=state_path,
            state=state,
            worktree=worktree,
            exit_code=1,
            failure_reason=issue.code,
        )
    state["transition"]["session_continuity"] = True
    state["transition"]["worktree_continuity"] = Path(state["worktree"]).resolve() == worktree
    state["transition"]["packet_sent_count"] = state["packet"]["sent_count"]
    _publish_phase(state_path, state)
    return _terminalize_native_worker(
        state_path=state_path,
        state=state,
        worktree=worktree,
        exit_code=0,
    )


def supervise_native_worker(*, repo_root: Path, run_id: str, packet: Path) -> int:
    state_path, log_path = native_worker_paths(repo_root, run_id)
    with _state_lock(state_path):
        state = read_json(state_path, repo_root=repo_root)
        if state.get("run_id") != run_id or state.get("status") in _NATIVE_WORKER_TERMINAL_STATUSES:
            return 1
        if state.get("launch_id") and (
                state.get("supervisor_pid") != os.getpid() or state.get("spawn_stage") != "awaiting_release"):
            return 1
    worktree = Path(str(state["worktree"])).resolve()
    phase_model = None
    if isinstance(state.get("execution"), dict):
        phase_model = state["execution"].get("model")
    if phase_model is None and isinstance(state.get("prewalk"), dict):
        phase_model = state["prewalk"].get("model")
    if phase_model is None:
        phase_model = state.get("requested_model")
    previous = {}
    if state.get("launch_id"):
        def cancel(signum, frame):
            state["cancel_signal"] = signum
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.signal(sig, cancel)
    try:
        _check_native_stop(state_path, state)
        if state.get("packet_sha256") and packet_digest(packet) != state["packet_sha256"]:
            raise ValidationIssue("native_worker_packet_changed", "Worker packet changed during startup")
        child_env = _native_worker_child_env(
            host=str(state.get("host") or ""),
            worktree=worktree,
            runtime_dir=state_path.parent,
            requested_model=str(phase_model) if phase_model else None,
        )
        if state.get("version") == PREWALK_STATE_VERSION and state.get("mode") == "prewalk":
            return _supervise_prewalk(
                state_path=state_path,
                log_path=log_path,
                state=state,
                packet=packet,
                child_env=child_env,
            )
        return _supervise_single_phase(
            state_path=state_path,
            log_path=log_path,
            state=state,
            packet=packet,
            child_env=child_env,
        )
    except (Exception, KeyboardInterrupt) as exc:
        if isinstance(exc, (ValidationIssue, StorageError)):
            failure = exc.code
        elif isinstance(exc, subprocess.TimeoutExpired):
            failure = "native_worker_git_timeout"
        else:
            failure = "native_worker_supervisor_failure"
        return _terminalize_native_worker(
            state_path=state_path,
            state=state,
            worktree=worktree,
            exit_code=1,
            failure_reason=failure,
        )

    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _duration(value):
    if not math.isfinite(value) or value < 0:
        raise ValidationIssue("native_worker_invalid_timeout", "Use a finite nonnegative timeout")
    return value


def _terminal_status(state):
    if state.get("pid") is not None and state.get("child_reaped") is not True:
        state["outstanding_child"] = _process_identity_matches(
            state["pid"], state.get("pid_start")) is not False
    if _native_group_pending(state):
        state["outstanding_child"] = True
    return state


def native_worker_status(repo_root: Path, run_id: str, *,
                         stale_after_seconds: float = DEFAULT_STALE_SECONDS) -> dict[str, Any]:
    state_path, log_path = native_worker_paths(repo_root, run_id)
    if not state_path.is_file() or stat.S_IMODE(state_path.stat().st_mode) & 0o077:
        raise ValidationIssue("native_worker_state_unavailable", "Private native worker state is missing or has unsafe permissions")
    try:
        guard_repo_path(repo_root, state_path)
        with _state_lock(state_path):
            state = read_json(state_path, repo_root=repo_root)
            if state.get("run_id", run_id) != run_id:
                raise ValidationIssue("native_worker_identity_mismatch", "Unexpected run identity")
            status = state.get("status")
            if status in _NATIVE_WORKER_TERMINAL_STATUSES:
                return _terminal_status(state)
            supervisor = _process_identity_matches(state.get("supervisor_pid"), state.get("supervisor_pid_start"))
            child = _process_identity_matches(state.get("pid"), state.get("pid_start"))
            before_provider = bool(state.get("launch_id") and not state.get("pid")
                                   and state.get("spawn_stage") in {"parent_pending", "awaiting_release"})
            # Older records with a missing child PID have no start barrier. Only
            # an explicit between-phase state proves that there is no writer.
            childless = before_provider or state.get("child_reaped") is True or (
                status in {"transition_ready", "execution_backoff"} and not state.get("pid"))
            parent_lost = before_provider and state["spawn_stage"] == "parent_pending"
            if supervisor is False and _native_group_pending(state):
                return {**state, "supervisor_identity_matches": False, "process_identity_matches": child,
                        "outstanding_child": True}
            if (status in _NATIVE_WORKER_ACTIVE_STATUSES and (parent_lost or supervisor is False)
                    and (childless or child is False)):
                # Older supervisors publish without this lock. Never overwrite
                # their final result after observing the old processes disappear.
                latest = read_json(state_path, repo_root=repo_root)
                if latest != state:
                    return latest
                _set_status(state, "failed")
                state.update(exit_code=1, completed_at=datetime_now(), authority_verified=False,
                             failure_reason=("supervisor_and_child_identity_lost" if child is False
                                             else "native_worker_supervisor_identity_lost"))
                if before_provider:
                    state["spawn_stage"] = "not_started"
                _write_private_json(state_path, state)
            else:
                last = state.get("phase_started_at") or state.get("launched_at") or state_path.stat().st_mtime
                if log_path.is_file():
                    last = max(last, log_path.stat().st_mtime)
                stale = (status != "execution_backoff" and time.time() - last >= _duration(stale_after_seconds))
                if stale != state.get("stale", False):
                    state["stale"] = stale
                    _write_private_json(state_path, state)
                state["stale"] = stale
                state["outstanding_child"] = bool(supervisor is False and not childless and child is not False)
            state["supervisor_identity_matches"] = supervisor
            state["process_identity_matches"] = child
            return state
    except StorageError as exc:
        raise ValidationIssue("native_worker_state_unavailable", "Cannot verify private worker state") from exc


def stop_native_worker(repo_root: Path, run_id: str, *, timeout_seconds: float = NATIVE_STOP_TIMEOUT_SECONDS,
                       reason: str = "native_worker_stopped") -> dict[str, Any]:
    """Only the supervisor may settle its child. A stale PID is never a stop target."""
    deadline = time.monotonic() + _duration(timeout_seconds)
    state = native_worker_status(repo_root, run_id)
    if state.get("status") in _NATIVE_WORKER_TERMINAL_STATUSES:
        return state
    if not state.get("launch_id") or state.get("supervisor_identity_matches") is False:
        return {**state, "stop_unverified": True}
    path, _ = native_worker_paths(repo_root, run_id)
    with _state_lock(path):
        current = read_json(path, repo_root=repo_root)
        if current.get("status") in _NATIVE_WORKER_TERMINAL_STATUSES:
            return _terminal_status(current)
        if current.get("launch_id") != state["launch_id"]:
            raise ValidationIssue("native_worker_identity_mismatch", "Attempt changed during stop")
        target = path.with_name("stop.json")
        if not target.exists():
            atomic_write_json(target, {"run_id": run_id, "launch_id": state["launch_id"],
                                       "reason": reason}, repo_root=repo_root)
    while time.monotonic() < deadline:
        state = native_worker_status(repo_root, run_id)
        if state.get("status") in _NATIVE_WORKER_TERMINAL_STATUSES:
            return state
        time.sleep(0.05)
    return {**state, "stop_pending": True}


def _follow_write(output, text, deadline):
    try:
        fd = output.fileno()
    except (AttributeError, OSError):
        output.write(text)
        return True
    mode = os.fstat(fd).st_mode
    if not (stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
        output.write(text)
        return True
    # Checking between lines cannot bound a single write to a full pipe.
    data = memoryview(text.encode(getattr(output, "encoding", None) or "utf-8", "replace"))
    blocking = os.get_blocking(fd)
    with selectors.PollSelector() as selector:
        selector.register(fd, selectors.EVENT_WRITE)
        try:
            os.set_blocking(fd, False)
            while data:
                remaining = deadline - time.monotonic()
                if not selector.select(max(0, remaining)):
                    return False
                try:
                    data = data[os.write(fd, data):]
                except BlockingIOError:
                    continue
                except BrokenPipeError:
                    return False
        finally:
            os.set_blocking(fd, blocking)
    return True


def follow_native_worker(repo_root: Path, run_id: str, *, wait: bool = True, output: Any = sys.stdout,
                         timeout_seconds: float = DEFAULT_STALE_SECONDS,
                         stale_after_seconds: float = DEFAULT_STALE_SECONDS) -> dict[str, Any]:
    deadline = time.monotonic() + _duration(timeout_seconds)
    state = native_worker_status(repo_root, run_id, stale_after_seconds=stale_after_seconds)
    log_path = Path(state["follow_log"])
    offset = 0
    while True:
        end = offset
        if log_path.is_file():
            with log_path.open("r", encoding="utf-8", errors="replace") as handle:
                handle.seek(offset)
                # Snapshot the current tail so a fast producer cannot prevent a deadline check.
                end = os.fstat(handle.fileno()).st_size
                while handle.tell() < end:
                    if wait and time.monotonic() >= deadline:
                        return {**state, "follow_timed_out": True}
                    position = handle.tell()
                    line = handle.readline()
                    if not line:
                        break
                    if not line.endswith("\n"):
                        # A torn tail is still being written; re-read it on the
                        # next poll instead of surfacing a partial event.
                        handle.seek(position)
                        break
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        # Skip a torn or corrupt log line without dying.
                        continue
                    if not isinstance(event, dict) or "stream" not in event or "line" not in event:
                        continue
                    label = (
                        f"{event['phase']}:{event['stream']}"
                        if event.get("phase")
                        else event["stream"]
                    )
                    if not _follow_write(output, f"[{label}] {event['line']}\n", deadline):
                        return {**state, "follow_timed_out": True, "output_blocked": True}
                offset = handle.tell()
        state = native_worker_status(repo_root, run_id, stale_after_seconds=stale_after_seconds)
        if state["status"] in _NATIVE_WORKER_TERMINAL_STATUSES:
            if log_path.is_file() and log_path.stat().st_size > end:
                continue
            return state
        if not wait:
            return state
        if state.get("stale") or state.get("outstanding_child"):
            return state
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {**state, "follow_timed_out": True}
        time.sleep(min(remaining, 0.1))
