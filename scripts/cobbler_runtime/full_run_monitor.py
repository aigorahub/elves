"""Full-run monitor and await entrypoints (extracted from full_run.py).

Host-facing lifecycle ops for parked full-run supervision. Shared state machines,
event parsing, and prepare/launch remain in ``full_run``.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

# Import the full_run module for private helpers and shared types. This module is
# loaded only after full_run has finished initializing (via full_run.__getattr__
# or an explicit import by the CLI after full_run is already loaded).
from . import full_run as _fr
import json


_KEEP = frozenset(
    {
        "_fr",
        "_bind",
        "_refresh_helpers",
        "_KEEP",
        "_TERMINAL_REPORT_STATUSES",
        "_TERMINAL_STATE_STATUSES",
        "monitor_full_run",
        "await_full_run",
        "Any",
        "Mapping",
        "Path",
        "Sequence",
        "annotations",
    }
)

# Worker-report terminal vocabulary, distinct from the state machine's: a state can
# also be `stopped` or `stale`, and neither is ever a worker report status.
_TERMINAL_REPORT_STATUSES = frozenset({"complete", "failed", "blocked"})
_TERMINAL_STATE_STATUSES = frozenset(
    {"complete", "failed", "blocked", "stopped", "stale"}
)


def _refresh_helpers() -> None:
    """Rebind helpers from full_run so unit-test patches on full_run apply here."""
    g = globals()
    for name, value in _fr.__dict__.items():
        if name.startswith("__") or name in _KEEP:
            continue
        g[name] = value


_refresh_helpers()


class _PollChanged(Exception):
    """An overlapping observer committed a newer state."""


def monitor_full_run(
    repo_root: Path,
    *,
    session_id: str,
    stale_after_seconds: int = DEFAULT_STALE_SECONDS,
    acknowledge_high_risk_checkpoint: str | None = None,
    acknowledge_remote_ref_delta: str | None = None,
    depth: str | None = None,
    force_full: bool = False,
) -> dict[str, Any]:
    """Classify health using fingerprint + branch head + validated events/report.

    ``depth`` may be ``incremental`` or ``full``. When omitted, healthy polls use
    incremental reconciliation (liveness + local refs + events) and terminal or
    safety wakes force full remote-audit + deep Git reconciliation.
    ``acknowledge_remote_ref_delta`` is the digest of the pending origin delta;
    it re-baselines exactly the refs in that delta.
    """
    from contextlib import ExitStack
    while True:
        with ExitStack() as locks:
            locks.enter_context(_full_run_lock(repo_root, session_id))

            def commit_ack(state):
                nonlocal acknowledge_high_risk_checkpoint, acknowledge_remote_ref_delta
                # Reconciliation reloads state after dropping this lock. Publish
                # both decisions with their replay markers before releasing it.
                persisted = load_state(repo_root, session_id)
                if acknowledge_high_risk_checkpoint is not None:
                    persisted.acknowledged_high_risk_checkpoints = state.acknowledged_high_risk_checkpoints
                    persisted.pending_high_risk_checkpoint = state.pending_high_risk_checkpoint
                    persisted.checkpoint_approvals = state.checkpoint_approvals
                    persisted.carried_checkpoints = state.carried_checkpoints
                if acknowledge_remote_ref_delta is not None:
                    persisted.protected_refs = state.protected_refs
                    persisted.pending_remote_ref_delta = None
                persisted.accepted_facts = list(state.accepted_facts)
                save_state(repo_root, persisted)
                # A later overlapping read can retry the observation, never the grant.
                acknowledge_high_risk_checkpoint = acknowledge_remote_ref_delta = None

            def observe(call, *args, **kwargs):
                # Network reads can outlast the writer lock budget. Compare the exact
                # durable state, including attempt and acknowledgements, on return.
                before = load_state(repo_root, session_id).to_dict()
                locks.close()
                try:
                    return call(*args, **kwargs)
                finally:
                    locks.enter_context(_full_run_lock(repo_root, session_id))
                    if before != load_state(repo_root, session_id).to_dict():
                        raise _PollChanged

            try:
                return _monitor_once(repo_root, session_id, stale_after_seconds,
                                     acknowledge_high_risk_checkpoint, acknowledge_remote_ref_delta,
                                     depth, force_full, observe, commit_ack)
            except _PollChanged:
                if acknowledge_high_risk_checkpoint or acknowledge_remote_ref_delta:
                    raise ValidationIssue("full_run_ack_changed", "Recheck the current pending fact")
                continue


def _monitor_once(repo_root, session_id, stale_after_seconds, acknowledge_high_risk_checkpoint,
                  acknowledge_remote_ref_delta, depth, force_full, observe, commit_ack):
    _refresh_helpers()
    state = load_state(repo_root, session_id)
    if state.resume_archive:
        return {"ok": False, "state": state.status, "session_id": session_id,
                "next_action": "driver_wake_resume_archive", "attempt": state.attempt,
                "material_transition": True, "merge_authority": False}
    initial_status = state.status
    initial_next_action = state.next_action
    initial_blocker = state.blocker
    initial_completed_at = state.completed_at
    initial_pending_checkpoint = state.pending_high_risk_checkpoint
    initial_pending_remote_ref_delta = state.pending_remote_ref_delta
    initial_acknowledged_checkpoints = tuple(
        state.acknowledged_high_risk_checkpoints
    )
    # Lazy on purpose: risk_policy imports full_run at module level (real cycle).
    from .risk_policy import monitor_depth_for_status  # noqa: PLC0415

    cache = dict(state.monitor_cache or {})
    remote_audit_due = True
    last_remote = cache.get("last_remote_audit_at")
    if last_remote and isinstance(last_remote, str):
        try:
            last_dt = datetime.fromisoformat(last_remote.replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - last_dt).total_seconds()
            # Bounded remote all-ref cadence: half the stale window, min 60s.
            cadence = max(60, max(0, stale_after_seconds) // 2)
            remote_audit_due = age >= cadence
        except ValueError:
            remote_audit_due = True
    if state.remote_ref_audit_deferred_at:
        remote_audit_due = True
    resolved_depth = depth or monitor_depth_for_status(
        status=state.status,
        next_action=state.next_action,
        force_full=force_full,
        remote_audit_due=remote_audit_due,
    )
    # Always full when already terminal/safety or ack is present.
    if (
        force_full
        or acknowledge_high_risk_checkpoint is not None
        or acknowledge_remote_ref_delta is not None
        or state.status in _TERMINAL_STATE_STATUSES
        or (state.next_action or "").startswith("driver_wake_")
    ):
        resolved_depth = "full"
    if (state.status == "stale" and not remote_audit_due and not force_full and depth is None
            and not acknowledge_high_risk_checkpoint and not acknowledge_remote_ref_delta):
        resolved_depth = "incremental"
    include_remote_audit = resolved_depth == "full"
    identity_retired = bool(
        state.closed_process_identity
        and state.pid is None
        and state.pgid is None
        and state.fingerprint is None
    )
    root = full_run_root(repo_root, session_id)

    # Devin CLI does not preallocate a session id; capture the exact provider
    # UUID using the isolated worker env. Capture is attempted even if a fast
    # worker has already exited, so long as an identity has not been retired.
    if (
        state.adapter == "omp-cli"
        and not state.provider_session_id
        and not identity_retired
    ):
        captured = _capture_omp_session_id(state, root, Path(repo_root))
        if captured:
            state.provider_session_id = captured
            cache["omp_capture_succeeded_at"] = time.monotonic()
            state.monitor_cache = cache
            save_state(repo_root, state)

    if (
        state.adapter == "devin-cli"
        and not state.provider_session_id
        and not identity_retired
    ):
        attempts = int(cache.get("devin_capture_attempts") or 0)
        last_attempt = cache.get("devin_capture_last_attempt")
        now = time.monotonic()
        # Space remote discovery reads to avoid throttling. Keep retries responsive to a late ID.
        backoff = min(5 + attempts * 2, 60)
        if last_attempt is None or (now - float(last_attempt)) >= backoff:
            launch_env = build_full_run_env(
                state=state,
                root=root,
                parent_env=os.environ,
            )
            captured = _capture_devin_session_id(
                state, root, Path(repo_root), launch_env
            )
            cache["devin_capture_attempts"] = attempts + 1
            cache["devin_capture_last_attempt"] = now
            if captured:
                state.provider_session_id = captured
                cache["devin_capture_succeeded_at"] = now
                state.monitor_cache = cache
                save_state(repo_root, state)

    grant_context_verified, exact_secret_values = _launch_evidence_context(state)
    events_path = root / "events.jsonl"
    events_reused = False
    event_signature: dict[str, Any] | None = None
    cached_event_summary = cache.get("event_summary")
    try:
        event_signature = _event_log_signature(Path(repo_root), events_path)
    except StorageError as exc:
        event_signature = None
        events, event_errors = [], [exc.message]
    else:
        events_reused = bool(
            resolved_depth == "incremental"
            and event_signature == cache.get("event_signature")
            and isinstance(cached_event_summary, Mapping)
        )
    partial_tail = []
    checkpoint_bindings = {}
    def _load_events() -> tuple[list[dict[str, Any]], list[str]]:
        return _read_events(
            events_path, partial_tail=partial_tail, checkpoint_bindings=checkpoint_bindings,
            expected_session_id=session_id,
            expected_branch=state.branch,
            expected_high_risk_checkpoints=state.planned_high_risk_checkpoints,
            exact_secret_values=exact_secret_values,
            credential_grant_state=state,
            shared_oauth_safe_projection=(
                state.grok_auth_strategy == "oauth_shared_file"
            ),
            allow_partial_final=state.exit_code == 0 or (not identity_retired and bool(state.pid or state.pgid)),
            repo_root=Path(repo_root),
        )

    if event_signature is not None and events_reused:
        events, event_errors = [], []
    elif event_signature is not None and grant_context_verified:
        events, event_errors = _load_events()
    elif event_signature is not None:
        events, event_errors = [], [
            "launch credential context cannot be verified for worker evidence"
        ]
    report_path = root / "report.json"
    report: dict[str, Any] = {}
    report_errors: list[str] = (
        []
        if grant_context_verified
        else ["launch credential context cannot be verified for worker report"]
    )
    try:
        report_exists = repo_regular_file_exists(Path(repo_root), report_path)
    except StorageError as exc:
        report_exists = False
        report_errors = [exc.message]
    if report_exists and grant_context_verified:
        try:
            report = _read_bounded_json_object(
                report_path,
                label="run report",
                repo_root=Path(repo_root),
            )
            report_errors = validate_run_report(
                report,
                expected_session_id=session_id,
                expected_branch=state.branch,
                expected_start_head=state.start_head,
                require_complete_acceptance=report.get("status") == "complete",
                expected_run_id=_expected_run_id(session_id),
                expected_attempt=state.attempt,
                expected_acceptance_criteria=(
                    state.acceptance_criteria
                    if state.adapter != "fixture"
                    else None
                ),
                exact_secret_values=exact_secret_values,
                credential_grant_state=state,
            )
            redacted_report = _redact_full_run_structure(
                _redact_persisted_credential_grants(report, state),
                exact_values=exact_secret_values,
            )
            if redacted_report != report:
                # The worker writes this private artifact directly. Replace any
                # detected credential material before surfacing a generic error.
                atomic_write_json(
                    report_path,
                    redacted_report,
                    repo_root=Path(repo_root),
                )
            if report_errors:
                report = {}
        except StorageError as exc:
            report_errors = [exc.message]
            report = {}

    # aigorahub/elves#242: `resolved_depth` is forced to full only when *state* is
    # already terminal. On the exact poll where a validated report first turns
    # terminal, state is still running, so an incremental poll can serve an event
    # summary cached from before the worker's final append — the parked driver then
    # sees the final advisory signal one poll late. The docstring already promises
    # that terminal paths re-read; honor it at this one boundary. The cached
    # signature was captured before this read, so a later poll re-reads rather than
    # trusting a summary newer than its own signature.
    # Once per event-log identity, not once per poll: a worker can write a valid
    # terminal report and stay alive for minutes finishing cleanup before its exit
    # record lands, and every one of those polls would otherwise re-read the same
    # unchanged log. Any later append changes the signature and takes the ordinary
    # read path, so this marker cannot mask new events.
    if (
        events_reused
        and grant_context_verified
        and report
        and not report_errors
        and report.get("status") in _TERMINAL_REPORT_STATUSES
        and initial_status not in _TERMINAL_STATE_STATUSES
        and cache.get("terminal_report_reread_signature") != event_signature
    ):
        events, event_errors = _load_events()
        events_reused = False
        cache["terminal_report_reread_signature"] = event_signature

    # Process fingerprint is primary liveness for long Grok turns. The process
    # group is tracked independently because a provider can leave descendants
    # behind after its direct parent exits.
    fp_ok = False
    fp_reason = "retired process identity" if identity_retired else "no fingerprint"
    alive = False
    if state.fingerprint and not identity_retired:
        fp_ok, fp_reason = verify_fingerprint(
            state.fingerprint, expected_session_id=session_id
        )
        alive = fp_ok
        if not fp_ok and state.pid:
            # In embedded/API use this process may still be the supervisor's
            # parent. Reap a dead exact child before probing its former process
            # group; otherwise a zombie can make killpg(..., 0) look live
            # indefinitely and strand lifecycle finalization.
            _reap_supervisor_if_child(state.pid)
    elif state.pid and not identity_retired:
        alive = _pid_alive(state.pid)
        fp_reason = "legacy pid without fingerprint"
    group_alive = False if identity_retired else _process_group_alive(state.pgid)
    supervised_pids: set[int] = set()
    supervision_scan_ok = bool(identity_retired)
    if not identity_retired:
        try:
            supervised_pids = _supervised_alive(state)
            if not alive:
                supervised_pids.update(_recorded_survivors(repo_root, state))
        except ValidationIssue as issue:
            exit_record_errors = [issue.message]
        else:
            exit_record_errors = []
            supervision_scan_ok = True
    else:
        exit_record_errors = []

    # Host-owned exit sidecar: actual child exit code + fingerprint after provider exits.
    exit_record: dict[str, Any] | None = None
    candidate_exit_record = None
    if not identity_retired:
        try:
            candidate_exit_record = read_exit_record(
                root,
                repo_root=Path(repo_root),
            )
        except StorageError as exc:
            exit_record_errors.append(exc.message)
    if candidate_exit_record is not None and not identity_retired:
        exit_record_errors.extend(_validate_exit_record(candidate_exit_record, state))
        if not exit_record_errors:
            pid_still_alive, group_alive = _settle_recorded_supervisor_exit(
                state.pid,
                state.pgid,
            )
            if not pid_still_alive and not group_alive:
                try:
                    supervised_pids = _supervised_alive(state) | _recorded_survivors(repo_root, state)
                except ValidationIssue as issue:
                    exit_record_errors.append(issue.message)
                    supervision_scan_ok = False
                else:
                    supervision_scan_ok = True
            if not supervision_scan_ok:
                fp_reason = "cannot confirm absence of descendants"
            elif pid_still_alive or group_alive or supervised_pids:
                exit_record_errors.append(
                    "premature exit record while supervised process identity remains alive"
                )
                fp_reason = "premature exit record"
            else:
                exit_record = candidate_exit_record
                state.exit_code = int(exit_record["exit_code"])
                alive = False
                fp_ok = False
                fp_reason = "validated exit record after full process-group exit"

    grok_terminal_failure: dict[str, str] | None = None
    if exit_record is not None and state.adapter == "grok-build" and grant_context_verified:
        try:
            grok_terminal_failure = _grok_terminal_failure(
                Path(repo_root),
                state,
                exact_values=exact_secret_values,
            )
        except ValidationIssue as issue:
            exit_record_errors.append(issue.message)

    # Observed feature-branch state. Process liveness is not a heartbeat: a hung
    # provider can remain fingerprint-valid indefinitely and must still wake the
    # parked driver when no meaningful worker/event activity is observed.
    observed_head = _git_head(Path(state.worktree))
    observed_branch = _git_branch(Path(state.worktree))
    if observed_head:
        state.head = observed_head

    last_type = (
        cached_event_summary.get("last_type")
        if events_reused and isinstance(cached_event_summary, Mapping)
        else None
    )
    saw_run_complete_event = bool(
        events_reused
        and isinstance(cached_event_summary, Mapping)
        and cached_event_summary.get("saw_run_complete")
    )
    observed_high_risk_checkpoints: list[str] = (
        [str(item) for item in cached_event_summary.get("high_risk_checkpoints", [])]
        if events_reused and isinstance(cached_event_summary, Mapping)
        else []
    )
    observed_material_change = bool(
        events_reused
        and isinstance(cached_event_summary, Mapping)
        and cached_event_summary.get("material_scope_or_assumption_change")
    )
    event_count = (
        int(cached_event_summary.get("count") or 0)
        if events_reused and isinstance(cached_event_summary, Mapping)
        else len(events)
    )
    # Three distinct states, and they must never conflate: None = no signal
    # captured, [] = the worker's positive asserted-clean answer, items = the
    # worker's reservations. A shared-OAuth run carries only the derived count.
    cached_signal = _project_confidence_signal(
        {
            "confidence": cached_event_summary.get("last_batch_confidence"),
            **(
                {
                    "unsure_about": cached_event_summary.get(
                        "last_batch_unsure_about"
                    )
                }
                if isinstance(
                    cached_event_summary.get("last_batch_unsure_about"), list
                )
                else {}
            ),
            "unsure_about_count": cached_event_summary.get(
                "last_batch_unsure_about_count"
            ),
        }
        if events_reused and isinstance(cached_event_summary, Mapping)
        else {}
    )
    last_batch_confidence: str | None = cached_signal["confidence"]
    last_batch_unsure_about: list[str] | None = cached_signal["unsure_about"]
    last_batch_unsure_about_count: int | None = cached_signal["unsure_about_count"]
    for ev in events:
        last_type = ev.get("type") or last_type
        if ev.get("type") == "batch_started":
            try:
                state.batch = int(ev.get("batch") or state.batch or 0)
            except (TypeError, ValueError):
                pass
        if ev.get("type") not in DEVIN_HOST_EVENT_TYPES:
            state.heartbeat_at = _latest_utc_iso8601(state.heartbeat_at, ev.get("timestamp"))
        if ev.get("type") == "blocked":
            state.status = "blocked"
            state.blocker = (
                "worker reported a blocked event"
                if state.grok_auth_strategy == "oauth_shared_file"
                else str(ev.get("summary") or "blocked")
            )
            state.next_action = "driver_wake_blocker"
        if ev.get("type") == "run_complete":
            # Lone run_complete never establishes completion — needs validated report
            # or clean provider exit with feature-branch progress.
            saw_run_complete_event = True
        if ev.get("type") == "high_risk_checkpoint":
            observed_high_risk_checkpoints.append(str(ev.get("checkpoint_id")))
        if ev.get("type") == "material_scope_or_assumption_change":
            observed_material_change = True
            observed_high_risk_checkpoints.clear()
        if ev.get("type") == "batch_complete":
            # Optional worker confidence signal: bounded review-triage metadata
            # only, never authority. Reset from every batch_complete so
            # "last_batch_*" is true to its name — a later batch without the
            # signal must not inherit an earlier batch's reservations. Under
            # shared OAuth the projection already replaced the free-text list
            # with a derived count; the enum survives the projection.
            event_signal = _project_confidence_signal(
                ev,
                transform=lambda item: _redact_full_run_text(
                    item, exact_values=exact_secret_values
                ),
            )
            last_batch_confidence = event_signal["confidence"]
            last_batch_unsure_about = event_signal["unsure_about"]
            last_batch_unsure_about_count = event_signal["unsure_about_count"]
            # Persist structured sidecar for native-lane review triage when the
            # batch event carries a confidence signal. Never raise into monitor.
            if event_signal["confidence"] is not None or event_signal[
                "unsure_about"
            ] is not None or event_signal["unsure_about_count"] is not None:
                try:
                    from .confidence_sidecar import (  # noqa: PLC0415
                        write_confidence_sidecar,
                    )

                    batch_value = ev.get("batch")
                    key = (
                        f"batch-{batch_value}"
                        if isinstance(batch_value, int)
                        and not isinstance(batch_value, bool)
                        else "batch-unknown"
                    )
                    write_confidence_sidecar(
                        Path(repo_root),
                        key=key,
                        payload={
                            "confidence": event_signal["confidence"],
                            "unsure_about": event_signal["unsure_about"],
                            "unsure_about_count": event_signal["unsure_about_count"],
                            "has_confidence": event_signal["confidence"] is not None,
                            "has_unsure_answer": (
                                event_signal["unsure_about"] is not None
                                or event_signal["unsure_about_count"] is not None
                            ),
                            "source": "event", "session_id": session_id, "head": ev.get("head"),
                        },
                    )
                except Exception:
                    pass

    if not event_errors and not events_reused and event_signature is not None:
        cache["event_signature"] = event_signature
        cache["event_evidence_partial"] = bool(partial_tail)
        cache["event_summary"] = {
            "count": len(events),
            "last_type": last_type,
            "saw_run_complete": saw_run_complete_event,
            "high_risk_checkpoints": list(observed_high_risk_checkpoints),
            "material_scope_or_assumption_change": observed_material_change,
            "last_batch_confidence": last_batch_confidence,
            "last_batch_unsure_about": (
                list(last_batch_unsure_about)
                if last_batch_unsure_about is not None
                else None
            ),
            "last_batch_unsure_about_count": last_batch_unsure_about_count,
        }

    if observed_material_change and not events_reused:
        # Only decisions for events after the latest change can survive a reread.
        state.carried_checkpoints.clear()
        state.checkpoint_approvals = {
            key: digest for key, digest in state.checkpoint_approvals.items()
            if checkpoint_bindings.get(key) == digest
        }
        state.acknowledged_high_risk_checkpoints = sorted(state.checkpoint_approvals)
        if state.pending_high_risk_checkpoint not in checkpoint_bindings:
            state.pending_high_risk_checkpoint = None
    for key, digest in checkpoint_bindings.items():
        existing = state.checkpoint_approvals.get(key, state.carried_checkpoints.get(key))
        if existing is not None and existing != digest:
            state.carried_checkpoints.pop(key, None)
            state.checkpoint_approvals.pop(key, None)
            if key in state.acknowledged_high_risk_checkpoints:
                state.acknowledged_high_risk_checkpoints.remove(key)
    observed_high_risk_checkpoints = list(dict.fromkeys(
        [*observed_high_risk_checkpoints, *state.carried_checkpoints]))
    if acknowledge_high_risk_checkpoint is not None:
        checkpoint_id = str(acknowledge_high_risk_checkpoint)
        if (
            event_errors
            or not _HIGH_RISK_CHECKPOINT_ID_RE.fullmatch(checkpoint_id)
            or state.pending_high_risk_checkpoint != checkpoint_id
            or checkpoint_id not in observed_high_risk_checkpoints
            or checkpoint_id in state.acknowledged_high_risk_checkpoints
        ):
            raise ValidationIssue(
                "full_run_checkpoint_ack_invalid",
                "Checkpoint acknowledgement must match the exact pending validated event",
            )
        binding = checkpoint_bindings.get(checkpoint_id)
        if not binding or binding != cache.get("pending_checkpoint_binding"):
            raise ValidationIssue("full_run_checkpoint_ack_changed", "Inspect the changed checkpoint before accepting")
        authorize_ack(state, "checkpoint", binding)
        state.checkpoint_approvals[checkpoint_id] = binding
        state.acknowledged_high_risk_checkpoints = sorted(
            {*state.acknowledged_high_risk_checkpoints, checkpoint_id}
        )
        state.pending_high_risk_checkpoint = None

    unacknowledged_high_risk_checkpoints = [
        checkpoint_id
        for checkpoint_id in observed_high_risk_checkpoints
        if checkpoint_id not in state.acknowledged_high_risk_checkpoints
    ]
    if (
        state.pending_high_risk_checkpoint is not None
        and state.pending_high_risk_checkpoint
        not in observed_high_risk_checkpoints
    ):
        event_errors.append("pending checkpoint is missing from the event log")

    # Report is evidence only after validation. Completion requires a fully
    # evidenced report, exact head/ancestry, and a clean exit accepted only after
    # the supervisor PID and its entire process group are dead.
    if report and not report_errors:
        if report.get("status") == "complete":
            final_head = str(report.get("final_head") or "")
            # Real adapters must prove feature-branch ancestry. Explicit fixture mode
            # may emit synthetic heads for multi-batch semantics without mutating git.
            if state.adapter != "fixture":
                if final_head and observed_head and final_head != observed_head:
                    report_errors.append(
                        "report final_head does not match observed feature branch head"
                    )
                elif final_head and not _is_ancestor(
                    Path(state.worktree), state.start_head, final_head
                ):
                    report_errors.append(
                        "report final_head is not a descendant of start_head"
                    )
        elif report.get("status") == "blocked":
            state.status = "blocked"
            state.blocker = state.blocker or "report status blocked"
            state.next_action = "driver_wake_blocker"
        elif report.get("status") == "failed":
            state.status = "failed"
            state.next_action = "driver_wake_error"

    report_errors.extend(
        _validate_git_bound_evidence(state, report, events, observed_head)
    )
    missing_high_risk_checkpoints = [
        checkpoint_id
        for checkpoint_id in state.planned_high_risk_checkpoints
        if checkpoint_id not in observed_high_risk_checkpoints
    ]
    if (
        exit_record is not None
        and state.exit_code == 0
        and report
        and report.get("status") == "complete"
        and missing_high_risk_checkpoints
    ):
        # A packet-declared checkpoint is part of the staged execution
        # contract. A worker cannot bypass the host wake gate by simply omitting
        # the event and racing directly to a complete report.
        report_errors.append(
            "complete run omitted one or more planned high-risk checkpoints"
        )

    # The poll that validates the worker's exit decides completion, so it reads
    # origin even inside the audit cadence: a completion is never judged, or
    # frozen, on a remote audit taken while the worker could still move refs.
    if exit_record is not None and not include_remote_audit:
        include_remote_audit = True
        resolved_depth = "full"

    # Protected refs (policy trust, not OS sandbox). Local movement fails the run.
    # Origin is read on a bounded cadence and always at terminal/safety depth,
    # until a validated completion freezes it. Anyone with push access can move
    # origin, so a remote change is a driver wake that holds readiness until the
    # driver acknowledges the digest of the exact delta; it is never a failure
    # and never a silent re-baseline.
    try:
        protected_errors = verify_protected_refs_unchanged(
            Path(repo_root),
            state.protected_refs or {},
            feature_branch=state.branch,
            include_remote=False,
            exclude_routine_local_refs=True,
        )
    except ValidationIssue as issue:
        protected_errors = [issue.message]
    audit_remote = include_remote_audit and state.remote_ref_audit_frozen_at is None
    remote_delta: dict[str, Any] | None = None
    remote_unavailable: str | None = None
    if audit_remote:
        try:
            remote_delta = observe(remote_protected_ref_delta,
                Path(repo_root),
                state.protected_refs or {},
                feature_branch=state.branch,
            )
        except ValidationIssue as issue:
            if issue.code == "full_run_remote_refs_unavailable":
                remote_unavailable = issue.message
            else:
                protected_errors.append(issue.message)
    if acknowledge_remote_ref_delta is not None:
        if not state.pending_remote_ref_delta:
            raise ValidationIssue(
                "full_run_rebaseline_ack_invalid",
                "No remote ref re-baseline is pending for this run",
            )
        if remote_delta is None:
            raise ValidationIssue(
                "full_run_rebaseline_ack_invalid",
                "Origin could not be read, so the re-baseline digest cannot be verified",
            )
        current_digest = remote_ref_delta_digest(remote_delta)
        if str(acknowledge_remote_ref_delta) != current_digest:
            raise ValidationIssue(
                "full_run_rebaseline_ack_stale",
                "The digest is not the digest of the current origin delta; inspect "
                "the current delta in the hint and acknowledge its digest",
                hint=json.dumps(
                    {
                        "remote_ref_delta": remote_delta,
                        "remote_ref_delta_digest": current_digest,
                    },
                    sort_keys=True,
                ),
            )
        if remote_ref_delta_digest(state.pending_remote_ref_delta) != current_digest:
            raise ValidationIssue("full_run_rebaseline_ack_stale", "Observe this changed delta before accepting it")
        authorize_ack(state, "remote", current_digest)
        rebaselined = dict(state.protected_refs or {})
        for ref, row in remote_delta.items():
            if row["after"] is None:
                rebaselined.pop(ref, None)
            else:
                rebaselined[ref] = row["after"]
        state.protected_refs = rebaselined
        remote_delta = {}
    if acknowledge_high_risk_checkpoint is not None or acknowledge_remote_ref_delta is not None:
        commit_ack(state)
    remote_read_ok = remote_delta is not None
    if remote_read_ok:
        cache["last_remote_audit_at"] = _utc_now()
        state.remote_ref_audit_deferred_at = None
        state.pending_remote_ref_delta = remote_delta or None
    elif remote_unavailable is not None:
        state.remote_ref_audit_deferred_at = (
            state.remote_ref_audit_deferred_at or _utc_now()
        )
    if state.adapter != "fixture":
        try:
            if (
                _canonical_origin_url(Path(repo_root)) != state.origin_url
                or _origin_config_digest(Path(repo_root)) != state.origin_config_digest
            ):
                protected_errors.append("origin URL/config changed after preparation")
        except ValidationIssue as issue:
            protected_errors.append(issue.message)
    if protected_errors:
        state.status = "failed"
        state.blocker = "; ".join(protected_errors)
        state.next_action = "driver_wake_safety_tripwire"

    # Invalid worker evidence is wake-worthy. Exit-record and event corruption
    # always fail hard. Report validation failures also fail hard unless the
    # report is entirely missing after a clean exit (host reconcilable path).
    if event_errors or exit_record_errors:
        state.status = "failed"
        evidence_errors = event_errors + exit_record_errors
        state.blocker = "; ".join(evidence_errors[:4]) or "untrusted worker evidence"
        state.next_action = "driver_wake_error"
    elif report_errors:
        # Checkpoint/head/ancestry/security report failures remain hard failures.
        state.status = "failed"
        state.blocker = "; ".join(report_errors[:4]) or "untrusted worker evidence"
        state.next_action = "driver_wake_error"

    # Branch mismatch is a safety signal.
    if observed_branch and observed_branch != state.branch:
        state.status = "failed"
        state.blocker = f"worktree branch `{observed_branch}` != staged `{state.branch}`"
        state.next_action = "driver_wake_safety_tripwire"

    # A validated nonzero provider exit is authoritative even if the worker wrote
    # a superficially complete report immediately before terminating.
    interrupted = bool(exit_record and exit_record.get("interrupted_signal")
                       and state.exit_code == 128 + exit_record["interrupted_signal"])
    if interrupted and state.status not in {"failed", "blocked", "complete"}:
        if saw_run_complete_event or report.get("status") == "complete":
            state.status, state.next_action = "blocked", "driver_wake_error"
            state.blocker = "Completion conflicts with supervisor interruption"
        else:
            state.status, state.next_action = "stopped", "stopped"
    elif exit_record is not None and state.exit_code != 0 and not interrupted:
        state.status = "failed"
        state.blocker = f"provider nonzero exit: {state.exit_code}"
        state.next_action = "driver_wake_error"
    elif exit_record is not None and grok_terminal_failure is not None:
        failure_code = grok_terminal_failure["code"]
        state.status = "failed"
        state.blocker = f"{failure_code}: Grok provider did not complete the run"
        state.next_action = (
            "driver_wake_provider_limit"
            if failure_code == "grok_max_turns_reached"
            else (
                "driver_wake_provider_cancelled"
                if failure_code == "grok_provider_cancelled"
                else "driver_wake_error"
            )
        )

    if state.status not in {"blocked", "failed", "stopped"} and not (
        identity_retired
        and initial_status in {"complete", "stopped", "failed", "blocked"}
    ):
        clean_exit = exit_record is not None and state.exit_code == 0
        complete_report = bool(
            report
            and not report_errors
            and report.get("status") == "complete"
        )
        if clean_exit and complete_report and not protected_errors:
            if state.adapter in {"devin-cli", "omp-cli"} and not (
                state.provider_session_id or ""
            ).strip():
                state.status = "blocked"
                state.blocker = (
                    f"{state.adapter} full-run cannot complete without a captured "
                    "provider session id"
                )
                state.next_action = "driver_wake_error"
            else:
                state.status = "complete"
                state.completed_at = state.completed_at or _utc_now()
                state.next_action = "final_readiness"
                state.head = str(
                    report.get("final_head") or observed_head or state.start_head
                )
        elif clean_exit and not protected_errors and (
            not report or report.get("status") != "complete"
        ):
            # Missing or incomplete machine report is host-reconcilable.
            # A present complete report that failed kernel validation already
            # failed hard above via report_errors.
            state.status = "blocked"
            state.blocker = (
                "provider exited cleanly without a validated complete report; "
                "host may reconstruct independently provable fields"
            )
            state.next_action = "driver_wake_reconcile"
        elif clean_exit:
            state.status = "failed"
            state.blocker = "provider exited cleanly without a validated complete report"
            state.next_action = "driver_wake_error"
        elif alive:
            state.status = "healthy"
            state.next_action = "parked_monitor"
            hb = state.heartbeat_at or state.launched_at
            if hb:
                try:
                    hb_dt = datetime.fromisoformat(hb.replace("Z", "+00:00"))
                    age = (datetime.now(timezone.utc) - hb_dt).total_seconds()
                    if age > max(0, stale_after_seconds):
                        if (event_signature is not None
                                and event_signature != _event_log_signature(Path(repo_root), events_path)):
                            raise _PollChanged
                        state.status = "stale"
                        state.next_action = "driver_wake_stale_heartbeat"
                except ValueError:
                    pass
        elif group_alive:
            state.status = "stale"
            state.blocker = "supervisor exited while its process group remains alive"
            state.next_action = "driver_wake_error"
        elif supervised_pids:
            state.status = "stale"
            state.blocker = f"supervisor exited with live descendants {sorted(supervised_pids)}"
            state.next_action = "driver_wake_error"
        elif state.launched_at:
            state.status = "failed"
            state.blocker = MISSING_SUPERVISOR_EXIT
            state.next_action = "driver_wake_error"
        elif last_type == "blocked":
            state.status = "blocked"
            state.next_action = "driver_wake_blocker"
        elif saw_run_complete_event:
            state.status = "failed"
            state.blocker = "run_complete event without validated complete report and exit"
            state.next_action = "driver_wake_error"
        else:
            # A genuinely prepared-but-not-launched session remains pending.
            state.status = "pending"
            state.next_action = "launch"

    # Planned checkpoints gate both an active run and a cleanly completed
    # provider. This closes the race where the worker emits a checkpoint and a
    # complete report before the driver's next poll. Error, blocker, stale, and
    # safety outcomes still outrank the checkpoint wake path.
    if (
        (state.status in {"healthy", "complete", "stale"}
         or (state.status == "blocked" and state.next_action == "driver_wake_reconcile"))
        and unacknowledged_high_risk_checkpoints
    ):
        pending = state.pending_high_risk_checkpoint
        if pending not in unacknowledged_high_risk_checkpoints:
            pending = unacknowledged_high_risk_checkpoints[0]
        state.pending_high_risk_checkpoint = pending
        if not events_reused:
            cache["pending_checkpoint_binding"] = checkpoint_bindings.get(pending)
        # Reconciliation still owns the wake. It needs a pending fact to
        # authenticate each checkpoint before reconstructing a missing report.
        if state.status in {"healthy", "complete"}:
            state.next_action = "driver_wake_high_risk_checkpoint"
    elif state.status == "complete":
        state.pending_high_risk_checkpoint = None
        if (
            state.next_action == "driver_wake_high_risk_checkpoint"
            or initial_next_action == "driver_wake_high_risk_checkpoint"
        ):
            state.next_action = "final_readiness"
    elif state.status != "healthy":
        state.pending_high_risk_checkpoint = None

    # A worker-discovered material contract change is an explicit hand-back,
    # not ordinary progress. Keep the process/result intact and wake the driver
    # so the changed scope or assumption can be resolved before readiness.
    if state.status in {"healthy", "complete"} and observed_material_change:
        state.next_action = "driver_wake_material_scope_or_assumption_change"

    if exit_record is not None and state.fingerprint is not None:
        closed = _retire_process_identity(
            state,
            reason="validated_provider_exit",
            evidence=exit_record,
        )
        if interrupted and state.status == "stopped":
            _record_interruption(state, closed_identity=closed, reason="supervisor confirmed interruption")
        identity_retired = True

    # Terminal states are monotonic across repeated monitor calls. A completed
    # run may still be demoted to failed by newly detected safety corruption,
    # but stopped/failed/blocked never regress to an active state.
    if initial_status in {"stopped", "failed", "blocked"} and not (
        initial_status == "failed" and initial_blocker == MISSING_SUPERVISOR_EXIT
        and state.status in {"failed", "blocked"} and state.blocker != initial_blocker
    ):
        state.status = initial_status
        state.next_action = initial_next_action
        state.blocker = initial_blocker
        state.completed_at = initial_completed_at
    elif initial_status == "complete" and state.status != "failed" and not observed_material_change:
        state.status = "complete"
        if unacknowledged_high_risk_checkpoints:
            state.next_action = "driver_wake_high_risk_checkpoint"
        elif initial_next_action == "driver_wake_high_risk_checkpoint" and not missing_high_risk_checkpoints:
            state.next_action = "final_readiness"
        else:
            state.next_action = initial_next_action or "final_readiness"
        state.completed_at = initial_completed_at or state.completed_at

    # Remote wakes hold a run at its resting action without changing its status:
    # a pending origin delta waits for the driver to acknowledge its digest, and
    # a deferred audit holds a completed run until one successful read.
    deferred_wake = "driver_wake_remote_audit_deferred"
    rebaseline_wake = "driver_wake_remote_ref_rebaseline"
    remote_wakes = {deferred_wake, rebaseline_wake}
    resting = {
        "pending": "launch",
        "healthy": "parked_monitor",
        "complete": "final_readiness",
    }.get(state.status)
    if resting is not None and state.next_action in {resting, *remote_wakes}:
        if state.pending_remote_ref_delta:
            changes = "; ".join(
                f"{ref} {row.get('change')}"
                for ref, row in state.pending_remote_ref_delta.items()
            )
            state.next_action = rebaseline_wake
            state.blocker = (
                f"origin refs changed outside the feature branch ({changes}); "
                "inspect remote_ref_delta, then acknowledge remote_ref_delta_digest "
                "or stop the run"
            )
        elif state.status == "complete" and state.remote_ref_audit_deferred_at:
            state.next_action = deferred_wake
            if remote_unavailable is not None:
                state.blocker = (
                    f"remote protected-ref audit deferred: {remote_unavailable}"
                )
        elif state.next_action in remote_wakes or initial_next_action in remote_wakes:
            state.next_action = resting
            state.blocker = None

    # Production finalization path: reconcile git + protected refs when complete.
    # Explicit fixture mode may use synthetic heads without mutating git.
    reconcile_payload: dict[str, Any] | None = None
    if (
        state.status == "complete"
        and state.next_action == "final_readiness"
        and state.adapter != "fixture"
    ):
        try:
            reconcile_payload = observe(reconcile_full_run_with_git,
                repo_root, session_id=session_id, _observed_exit=exit_record
            )
        except ValidationIssue as issue:
            reconcile_payload = {"ok": False, "error": issue.message}
            if issue.code == "full_run_remote_ref_rebaseline_pending":
                # Origin changed between this poll's read and reconcile's read;
                # the next poll reads the delta and shows its digest.
                state.next_action = rebaseline_wake
                state.blocker = issue.message
            elif issue.code != "full_run_remote_refs_unavailable":
                state.status = "failed"
                state.blocker = issue.message
                state.next_action = "driver_wake_error"
            elif state.remote_ref_audit_frozen_at is None:
                state.remote_ref_audit_deferred_at = (
                    state.remote_ref_audit_deferred_at or _utc_now()
                )
                state.next_action = deferred_wake
                state.blocker = f"remote protected-ref audit deferred: {issue.message}"
            # A frozen run's completion is already attested; an unreadable origin
            # only withholds this poll's review context, and the next poll retries.

    # The poll that confirms readiness with a successful remote read attests the
    # validated completion, and the remote audit freezes there.
    if (
        remote_read_ok
        and state.status == "complete"
        and state.next_action == "final_readiness"
    ):
        state.remote_ref_audit_frozen_at = _utc_now()

    if state.blocker:
        state.blocker = _redact_full_run_text(
            state.blocker, exact_values=exact_secret_values
        )
    # Lazy on purpose: behavior_policy imports full_run at module level (real cycle).
    from .behavior_policy import (  # noqa: PLC0415
        PARKED_MONITOR_UPDATE_POLICY,
        PARKED_MONITOR_USER_HEARTBEAT_SECONDS,
        PARKED_MONITOR_WAKE_CONDITIONS,
        parked_monitor_poll_after_seconds,
    )

    material_state_change = bool(
        state.status != initial_status
        or state.next_action != initial_next_action
        or state.blocker != initial_blocker
        or state.completed_at != initial_completed_at
        or state.pending_high_risk_checkpoint != initial_pending_checkpoint
        or state.pending_remote_ref_delta != initial_pending_remote_ref_delta
        or tuple(state.acknowledged_high_risk_checkpoints)
        != initial_acknowledged_checkpoints
    )
    unchanged_healthy_poll_silent = bool(
        state.status == "healthy"
        and state.next_action == "parked_monitor"
        and not material_state_change
    )
    # Healthy batch progress is silent; wakes and terminal transitions chat.
    chat_update_recommended = bool(
        material_state_change
        and not (
            state.status == "healthy" and state.next_action == "parked_monitor"
        )
    )
    state.monitor_cache = cache
    if include_remote_audit:
        cache["last_depth"] = "full"
    else:
        cache["last_depth"] = "incremental"
        cache["skipped_full_event_rescan"] = events_reused
        cache["skipped_deep_git_reconciliation"] = True
        cache["skipped_remote_all_ref_audit"] = True
    # Cross-run calibration is triage-only. Record once on settled terminal
    # outcomes; never raise into the monitor path. Skip intermediate
    # driver_wake_reconcile blocked so a later host reconstruction can record
    # complete honestly under the same run_id.
    settle_for_calibration = state.status in {
        "complete",
        "failed",
        "stopped",
    } or (
        state.status == "blocked"
        and state.next_action != "driver_wake_reconcile"
    )
    # A completion held by a remote wake is not settled yet.
    if state.next_action in remote_wakes:
        settle_for_calibration = False
    if settle_for_calibration:
        try:
            from .confidence_sidecar import (  # noqa: PLC0415
                latest_confidence_from_sidecars,
                record_terminal_calibration,
            )

            conf = last_batch_confidence
            if conf is None:
                conf = latest_confidence_from_sidecars(Path(repo_root))
            record_terminal_calibration(
                Path(repo_root),
                run_id=_expected_run_id(session_id),
                adapter=str(state.adapter or ""),
                model=str(state.model or ""),
                effort=str(state.effort or ""),
                status=str(state.status),
                blocker=state.blocker,
                confidence=conf,
            )
        except Exception:
            pass
    save_state(repo_root, state)

    status = {
        "ok": state.status in {"healthy", "complete", "pending"}
        and not (state.next_action or "").startswith("driver_wake_"),
        "session_id": session_id,
        "state": state.status,
        "batch": state.batch,
        "head": state.head or state.start_head,
        "branch": state.branch,
        "heartbeat_at": state.heartbeat_at,
        "pid": state.pid,
        "pgid": state.pgid,
        "next_action": state.next_action,
        "blocker": _driver_visible_blocker(state),
        "driver_contract": "parked_monitor",
        "driver_monitor_mode": "parked_monitor",
        "poll_after_seconds": parked_monitor_poll_after_seconds(stale_after_seconds),
        "user_heartbeat_seconds": PARKED_MONITOR_USER_HEARTBEAT_SECONDS,
        "chat_update_policy": PARKED_MONITOR_UPDATE_POLICY,
        "chat_update_recommended": chat_update_recommended,
        "unchanged_healthy_poll_silent": unchanged_healthy_poll_silent,
        "material_transition": material_state_change or state.status not in {"healthy", "stale"},
        "monitor_depth": resolved_depth,
        "remote_all_ref_audit": audit_remote,
        "remote_ref_delta": state.pending_remote_ref_delta,
        "remote_ref_delta_digest": (
            remote_ref_delta_digest(state.pending_remote_ref_delta)
            if state.pending_remote_ref_delta
            else None
        ),
        "goal_launch_mode": state.goal_launch_mode,
        "report_provenance": state.report_provenance,
        "wake_conditions": sorted(PARKED_MONITOR_WAKE_CONDITIONS),
        "planned_high_risk_checkpoints": list(
            state.planned_high_risk_checkpoints
        ),
        "pending_high_risk_checkpoint": state.pending_high_risk_checkpoint,
        "acknowledged_high_risk_checkpoints": list(
            state.acknowledged_high_risk_checkpoints
        ),
        "check_summary": {
            "events": event_count,
            "events_reused": events_reused,
            "event_evidence_partial": bool(cache.get("event_evidence_partial") if events_reused else partial_tail),
            "last_event_type": last_type,
            "alive": alive,
            "group_alive": group_alive,
            "fingerprint_reason": fp_reason,
            "report_status": report.get("status") if report else None,
            "event_errors": len(event_errors),
            "report_errors": len(report_errors),
            "exit_record_errors": len(exit_record_errors),
            "observed_branch": observed_branch,
            "exit_code": state.exit_code,
            "exit_record": bool(exit_record),
            "high_risk_checkpoints_observed": len(
                observed_high_risk_checkpoints
            ),
            "last_batch_confidence": last_batch_confidence,
            "last_batch_unsure_about": (
                list(last_batch_unsure_about)
                if last_batch_unsure_about is not None
                else None
            ),
            "last_batch_unsure_about_count": last_batch_unsure_about_count,
            "reconcile_ok": (
                None if reconcile_payload is None else bool(reconcile_payload.get("ok"))
            ),
        },
        "report_path": str(report_path),
        "events_path": str(root / "events.jsonl"),
        "transcript_private": True,
        "adapter": state.adapter,
        "fingerprint_ok": fp_ok,
        "review_context": (
            reconcile_payload.get("review_context")
            if reconcile_payload is not None and reconcile_payload.get("ok")
            else None
        ),
        "merge_authority": False,
    }
    assert "transcript" not in status
    assert "stdout" not in status
    assert set(status) <= STATUS_KEYS | {"ok"}
    _redact_full_run_mapping_in_place(status, exact_values=exact_secret_values)
    return status




def await_full_run(
    repo_root: Path,
    *,
    session_id: str,
    stale_after_seconds: int = DEFAULT_STALE_SECONDS,
    timeout_seconds: float | None = None,
    sleep_fn=None,
    monotonic_fn=None,
    acknowledge_high_risk_checkpoint: str | None = None,
    acknowledge_remote_ref_delta: str | None = None,
    follow: bool = True,
    quiet: bool = False,
    stream_writer=None,
) -> dict[str, Any]:
    """Block until a material monitor transition (or timeout).

    By default follows a sanitized human-readable worker stream (no model
    inference; replaces timed driver chat updates). Pass ``quiet=True`` or
    ``follow=False`` to opt out of stream emission while still parking.

    Returns the first monitor payload that is not an unchanged healthy park.
    Designed for one host tool call instead of model-turn polling.
    """
    # Do not rebind helpers here: unit tests patch this module's load_state /
    # _all_follow_events / monitor_full_run. monitor_full_run refreshes from
    # full_run for its own production path.
    import time as _time  # noqa: PLC0415

    sleep = sleep_fn or _time.sleep
    mono = monotonic_fn or _time.monotonic
    started = mono()
    follow_enabled = bool(follow) and not bool(quiet)
    seen_events = 0
    grok_transcript_cursor = GrokTranscriptCursor()
    grok_redaction_state = GrokStreamingRedactionState()
    seen_attempt: int | None = None
    stream_lines: list[str] = []
    write = stream_writer
    while True:
        # Call the local monitor by name so public API snapshot AST inspection
        # can resolve the output shape. Unit tests that need a double should
        # patch cobbler_runtime.full_run_monitor.monitor_full_run.
        observed = monitor_full_run(
            repo_root,
            session_id=session_id,
            stale_after_seconds=stale_after_seconds,
            acknowledge_high_risk_checkpoint=acknowledge_high_risk_checkpoint,
            acknowledge_remote_ref_delta=acknowledge_remote_ref_delta,
        )
        acknowledge_high_risk_checkpoint = acknowledge_remote_ref_delta = None
        if follow_enabled:
            try:
                state = load_state(repo_root, session_id)
                shared_oauth = state.grok_auth_strategy == "oauth_shared_file"
                if seen_attempt != state.attempt:
                    # A supervised resume archives and resets events.jsonl.
                    seen_events = 0
                    grok_transcript_cursor = GrokTranscriptCursor()
                    grok_redaction_state = GrokStreamingRedactionState()
                    seen_attempt = state.attempt
                events_tail = _all_follow_events(Path(repo_root), state)
                if not events_tail:
                    # Fixture/direct monitor callers may already provide a
                    # validated projection without a staged launch-evidence
                    # context. Preserve that supported path; production uses
                    # the complete absolute sequence above.
                    events_tail = observed.get("events_tail") or observed.get("events") or []
                new_lines, seen_events = follow_stream_lines(
                    events_tail if isinstance(events_tail, list) else [],
                    shared_oauth=shared_oauth,
                    already_seen=seen_events,
                )
                for line in new_lines:
                    stream_lines.append(line)
                    if write is not None:
                        write(line)
                if state.adapter == "grok-build":
                    launch_context_verified, exact_secret_values = (
                        _launch_evidence_context(state)
                    )
                    if not launch_context_verified:
                        raise ValidationIssue(
                            "grok_follow_redaction_context_unverified",
                            "Grok follow cannot verify persisted launch redaction evidence",
                        )
                    transcript_lines, grok_transcript_cursor = (
                        _read_grok_transcript_records(
                            Path(repo_root),
                            full_run_root(Path(repo_root), state.session_id)
                            / "transcript.log",
                            grok_transcript_cursor,
                        )
                    )
                    grok_lines, _decoded_count = grok_streaming_follow_lines(
                        transcript_lines,
                        shared_oauth=shared_oauth,
                        exact_values=tuple(exact_secret_values),
                        expected_session_id=state.session_id,
                        credential_grant_state=state,
                        redaction_state=grok_redaction_state,
                    )
                    for line in grok_lines:
                        stream_lines.append(line)
                        if write is not None:
                            write(line)
            except ValidationIssue as issue:
                if issue.code.startswith("grok_follow_") or issue.code.startswith(
                    "grok_stream_"
                ):
                    result = dict(observed)
                    result.update(
                        {
                            "ok": False,
                            "state": "failed",
                            "material_transition": True,
                            "unchanged_healthy_poll_silent": False,
                            "next_action": "driver_wake_safety_tripwire",
                            "blocker": f"Grok follow safety check failed ({issue.code})",
                            "awaited": True,
                            "follow": follow_enabled,
                            "follow_model_inference": FOLLOW_MODE_MODEL_INFERENCE,
                            "follow_replaces_timed_chat": FOLLOW_MODE_REPLACES_TIMED_CHAT,
                            "follow_stream_lines": list(stream_lines),
                            "merge_authority": False,
                        }
                    )
                    with _full_run_lock(repo_root, session_id):
                        current = load_state(repo_root, session_id)
                        if current.attempt != state.attempt:
                            continue
                        current.status = "failed"
                        current.next_action = result["next_action"]
                        current.blocker = result["blocker"]
                        save_state(repo_root, current)
                    return result
            except Exception:  # noqa: BLE001 — non-security display remains best-effort
                pass
        material = bool(observed.get("material_transition"))
        if material:
            result = dict(observed)
            result["awaited"] = True
            result["follow"] = follow_enabled
            result["follow_model_inference"] = FOLLOW_MODE_MODEL_INFERENCE
            result["follow_replaces_timed_chat"] = FOLLOW_MODE_REPLACES_TIMED_CHAT
            result["follow_stream_lines"] = list(stream_lines)
            result["merge_authority"] = False
            return result
        elapsed = mono() - started
        if timeout_seconds is not None and elapsed >= max(0.0, timeout_seconds):
            result = dict(observed)
            result["awaited"] = True
            result["await_timed_out"] = True
            result["follow"] = follow_enabled
            result["follow_model_inference"] = FOLLOW_MODE_MODEL_INFERENCE
            result["follow_replaces_timed_chat"] = FOLLOW_MODE_REPLACES_TIMED_CHAT
            result["follow_stream_lines"] = list(stream_lines)
            result["merge_authority"] = False
            return result
        delay = float(observed.get("poll_after_seconds") or 60)
        if timeout_seconds is not None:
            delay = min(delay, max(0.0, float(timeout_seconds) - elapsed))
        sleep(delay)


def _capture_omp_session_id(state, root, repo_root):
    """Parse provider_session_id from supervisor-owned OMP NDJSON only.

    Never trust worker-writable ``events.jsonl`` for provider identity. Prefer
    host/supervisor-owned transport files and require a concrete UUID.
    """
    import re
    from uuid import UUID
    from .storage import read_bounded_artifact_bytes

    candidates = [
        root / "omp.ndjson",
        root / "provider.stdout",
        root / "child.stdout",
        root / "stdout.log",
        root / "transcript.log",
    ]
    for path in candidates:
        try:
            if not path.is_file() or path.is_symlink():
                continue
            text = read_bounded_artifact_bytes(
                path, max_bytes=16 * 1024 * 1024,
            ).decode("utf-8", errors="replace")
        except ValueError:
            # Do not bind identity from a truncated prefix: conflicting sessions
            # may exist beyond the budget. Reject this discovery attempt.
            return None
        except OSError:
            continue
        session_id = None
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict) or event.get("type") != "session":
                continue
            sid = event.get("id")
            if not isinstance(sid, str) or not sid.strip():
                continue
            sid = sid.strip()
            try:
                UUID(sid)
            except (ValueError, TypeError, AttributeError):
                continue
            if session_id is None:
                session_id = sid
            elif session_id != sid:
                # Conflicting transport identities: refuse to bind either.
                return None
        if session_id:
            return session_id
    return None
