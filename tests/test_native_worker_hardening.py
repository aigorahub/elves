"""Batch 1 runtime-hardening regression tests for the native worker.

Covers event-typed identity capture, transient-failure scoping, the shared
ambiguous-session-token set, supervisor git-timeout terminalization, torn
follow-log tolerance, stderr-tail preservation, and the prewalk failure-code
inventory (2026-07 audit follow-ups, Batch 1).
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from cobbler_runtime import adapters, implement, native_worker, schema  # noqa: E402
from cobbler_runtime.prewalk import PREWALK_FAILURE_CODES  # noqa: E402
from cobbler_runtime.schema import ValidationIssue  # noqa: E402


def _phase_worker(
    tmp: Path,
    *,
    script_body: str,
    preset_session_id: str | None = None,
) -> tuple[dict[str, object], native_worker._PhaseResult]:
    """Run one _run_worker_phase against a tiny deterministic child script."""
    script = tmp / "child.py"
    script.write_text(textwrap.dedent(script_body), encoding="utf-8")
    state_path, log_path = native_worker.native_worker_paths(tmp, "hardening-run")
    state: dict[str, object] = {
        "run_id": "hardening-run",
        "worktree": str(tmp),
        "status": "launching",
        "session_id": preset_session_id,
        "provider_event_count": 0,
        "stderr_tail": None,
    }
    native_worker._write_private_json(state_path, state)
    import os

    result = native_worker._run_worker_phase(
        state_path=state_path,
        log_path=log_path,
        state=state,
        phase="execution",
        argv=(sys.executable, str(script)),
        input_text="",
        child_env=dict(os.environ),
        expected_session_id=preset_session_id,
    )
    return state, result


class ProviderIdentityEventTypingTests(unittest.TestCase):
    """B1-A2: identity binds only from documented identity event types."""

    def test_log_event_with_session_id_key_is_not_identity(self) -> None:
        line = json.dumps({"type": "log", "session_id": "11111111-2222-3333-4444-555555555555"})
        self.assertIsNone(native_worker._provider_session_id(line))

    def test_untyped_and_unknown_typed_lines_are_not_identity(self) -> None:
        for payload in (
            {"session_id": "abc-123"},
            {"type": "message", "sessionId": "abc-123"},
            {"type": "item.completed", "thread_id": "abc-123"},
            {"type": "system", "subtype": "status", "session_id": "abc-123"},
        ):
            with self.subTest(payload=payload):
                self.assertIsNone(native_worker._provider_session_id(json.dumps(payload)))

    def test_codex_thread_started_still_binds(self) -> None:
        line = json.dumps({"type": "thread.started", "thread_id": "thread-1"})
        self.assertEqual(native_worker._provider_session_id(line), "thread-1")

    def test_claude_system_init_still_confirms_identity(self) -> None:
        line = json.dumps({"type": "system", "subtype": "init", "session_id": "claude-uuid-1"})
        self.assertEqual(native_worker._provider_session_id(line), "claude-uuid-1")

    def test_turn_events_still_carry_continuity_identity(self) -> None:
        line = json.dumps({"type": "turn.started", "session_id": "different-session"})
        self.assertEqual(native_worker._provider_session_id(line), "different-session")

    def test_foreign_log_session_id_neither_binds_nor_mismatches_in_phase(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            state, result = _phase_worker(
                Path(raw),
                script_body="""
                import json
                print(json.dumps({"type": "log", "session_id": "99999999-9999-9999-9999-999999999999"}), flush=True)
                """,
            )
        self.assertFalse(result.session_mismatch)
        self.assertEqual(result.observed_session_ids, ())
        self.assertIsNone(state["session_id"])
        self.assertEqual(result.provider_event_count, 1)

    def test_foreign_log_session_id_does_not_mismatch_preset_claude_identity(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            state, result = _phase_worker(
                Path(raw),
                preset_session_id="caller-preset-uuid",
                script_body="""
                import json
                print(json.dumps({"type": "log", "session_id": "foreign-uuid"}), flush=True)
                print(json.dumps({"type": "system", "subtype": "init", "session_id": "caller-preset-uuid"}), flush=True)
                """,
            )
        self.assertFalse(result.session_mismatch)
        self.assertEqual(result.observed_session_ids, ("caller-preset-uuid",))
        self.assertEqual(state["session_id"], "caller-preset-uuid")

    def test_codex_binding_from_stream_still_works_in_phase(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            state, result = _phase_worker(
                Path(raw),
                script_body="""
                import json
                print(json.dumps({"type": "thread.started", "thread_id": "bound-thread"}), flush=True)
                """,
            )
        self.assertEqual(state["session_id"], "bound-thread")
        self.assertFalse(result.session_mismatch)

    def test_turn_event_with_foreign_identity_still_mismatches(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            _state, result = _phase_worker(
                Path(raw),
                preset_session_id="exact-session",
                script_body="""
                import json
                print(json.dumps({"type": "turn.started", "session_id": "different-session"}), flush=True)
                """,
            )
        self.assertTrue(result.session_mismatch)


class TransientFailureScopingTests(unittest.TestCase):
    """B1-A3: transient markers apply to stderr and provider error events only."""

    def test_stdout_task_text_with_timeout_word_is_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            _state, result = _phase_worker(
                Path(raw),
                script_body="""
                print("investigating the request timeout bug in task code", flush=True)
                raise SystemExit(7)
                """,
            )
        self.assertEqual(result.exit_code, 7)
        self.assertFalse(result.transient_transport_failure)

    def test_quota_signal_belongs_to_the_active_provider(self):
        self.assertEqual(native_worker.provider_error_class(
            {"type": "error", "errorType": "rate_limit"}), "provider_quota")
        with tempfile.TemporaryDirectory() as raw:
            _, result = _phase_worker(
                Path(raw), preset_session_id="active",
                script_body="""
                print('{"type":"error","thread_id":"other","message":"quota exceeded"}')
                raise SystemExit(7)
                """)
            self.assertFalse(result.transient_transport_failure)

    def test_single_phase_retains_provider_stop_and_exact_session(self):
        for message, cause in [("weekly usage limit reached", "provider_quota"),
                               ("insufficient_quota", "provider_quota"),
                               ("connection reset", "provider_transport")]:
            with self.subTest(message=message), tempfile.TemporaryDirectory() as raw:
                repo = Path(raw)
                script = repo / "failure.py"
                script.write_text(
                    "import json\n"
                    "print(json.dumps(dict(type='thread.started', thread_id='local-session')))\n"
                    f"print(json.dumps(dict(type='error', message={message!r})))\n"
                    "raise SystemExit(7)\n")
                spec = native_worker.build_native_worker_spec(
                    host="fixture", worktree=repo, effort="low", requested_model="fixture",
                    fixture_script=script, session_id="local-session")
                native_worker.launch_native_worker(repo_root=repo, run_id="once", spec=spec, packet=script,
                                                   cli_path=SCRIPTS / "cobbler_agents.py")
                worker = native_worker.follow_native_worker(repo, "once", output=io.StringIO(), timeout_seconds=5)
                self.assertEqual(worker["status"], "failed")
                self.assertEqual(worker["failure_class"], cause)
                self.assertEqual(worker["session_id"], "local-session")
                self.assertTrue(worker["transient_transport_failure"])
                self.assertEqual(native_worker.native_worker_status(repo, "once")["failure_class"], cause)

    def test_stderr_transport_failure_is_still_transient(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            _state, result = _phase_worker(
                Path(raw),
                script_body="""
                import sys
                print("provider overloaded: 503 temporarily unavailable", file=sys.stderr, flush=True)
                raise SystemExit(7)
                """,
            )
        self.assertTrue(result.transient_transport_failure)

    def test_provider_error_event_is_still_transient(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            _state, result = _phase_worker(
                Path(raw),
                script_body="""
                import json
                print(json.dumps({"type": "error", "message": "429 too many requests"}), flush=True)
                raise SystemExit(7)
                """,
            )
        self.assertTrue(result.transient_transport_failure)

    def test_non_error_provider_event_with_marker_text_is_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            _state, result = _phase_worker(
                Path(raw),
                script_body="""
                import json
                print(json.dumps({"type": "log", "message": "user asked about rate limit handling"}), flush=True)
                raise SystemExit(7)
                """,
            )
        self.assertFalse(result.transient_transport_failure)


class SharedAmbiguousSessionTokenTests(unittest.TestCase):
    """B1-A4: one canonical forbidden set shared by every session validator."""

    def test_canonical_set_contains_required_tokens(self) -> None:
        self.assertLessEqual(
            {"latest", "last", "continue", "most-recent", "most_recent"},
            schema.AMBIGUOUS_SESSION_TOKENS,
        )

    def test_adapters_alias_is_the_shared_object(self) -> None:
        self.assertIs(adapters._AMBIGUOUS_SESSION_TOKENS, schema.AMBIGUOUS_SESSION_TOKENS)

    def test_native_worker_rejects_every_shared_token(self) -> None:
        for token in sorted(schema.AMBIGUOUS_SESSION_TOKENS):
            with self.subTest(token=token):
                with self.assertRaises(ValidationIssue) as caught:
                    native_worker._exact_session_id(token)
                self.assertEqual(caught.exception.code, "invalid_exact_session_id")
        with self.assertRaises(ValidationIssue):
            native_worker._exact_session_id("--last")

    def test_adapters_reject_every_shared_token(self) -> None:
        for token in sorted(schema.AMBIGUOUS_SESSION_TOKENS):
            with self.subTest(token=token):
                with self.assertRaises(ValidationIssue) as caught:
                    adapters.assert_exact_session_id(token, adapter="grok-build")
                self.assertEqual(caught.exception.code, "ambiguous_session_id")

    def test_implement_launch_rejects_shared_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            packet = tmp / "packet.md"
            packet.write_text("packet body\n", encoding="utf-8")
            for token in ("continue", "most-recent", "most_recent"):
                with self.subTest(token=token):
                    with self.assertRaises(ValidationIssue) as caught:
                        implement.build_launch_argv(
                            session_id=token, packet=packet, cwd=tmp
                        )
                    self.assertEqual(caught.exception.code, "ambiguous_session_id")


class SupervisorRobustnessTests(unittest.TestCase):
    """B1-A5: hung git, torn follow lines, and stderr-tail preservation."""

    def _state_file(self, tmp: Path, state: dict[str, object]) -> Path:
        state_path, _ = native_worker.native_worker_paths(tmp, str(state["run_id"]))
        native_worker._write_private_json(state_path, state)
        return state_path

    def test_launch_revalidates_caller_constructed_spec(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            packet = tmp / "packet.md"
            packet.write_text("packet body\n", encoding="utf-8")
            spec = native_worker.NativeWorkerSpec(
                host="fixture",
                profile="fixture",
                effort="low",
                model_policy="exact",
                requested_model="fixture-model",
                separate_session=True,
                cwd=str(tmp),
                argv=("claude-fugu",),
                stdin_packet=True,
                session_id_source="stream",
            )
            with self.assertRaises(ValidationIssue) as caught:
                native_worker.launch_native_worker(
                    repo_root=tmp,
                    run_id="blocked-fugu",
                    spec=spec,
                    packet=packet,
                    cli_path=REPO_ROOT / "scripts" / "cobbler_agents.py",
                )
            self.assertEqual(
                caught.exception.code,
                "fugu_implementation_route_blocked",
            )

    def test_single_phase_supervisor_revalidates_persisted_argv(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            packet = tmp / "packet.md"
            packet.write_text("packet body\n", encoding="utf-8")
            state = {
                "run_id": "persisted-fugu",
                "host": "fixture",
                "worktree": str(tmp),
                "argv": ["claude-fugu"],
                "requested_model": "fixture-model",
            }
            state_path = self._state_file(tmp, state)
            _, log_path = native_worker.native_worker_paths(tmp, "persisted-fugu")
            with self.assertRaises(ValidationIssue) as caught:
                native_worker._supervise_single_phase(
                    state_path=state_path,
                    log_path=log_path,
                    state=state,
                    packet=packet,
                    child_env={},
                )
            self.assertEqual(
                caught.exception.code,
                "fugu_implementation_route_blocked",
            )

    def test_prewalk_phase_revalidates_persisted_argv_before_launch(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            state_path, log_path = native_worker.native_worker_paths(
                tmp, "persisted-prewalk-fugu"
            )
            state = {
                "run_id": "persisted-prewalk-fugu",
                "host": "fixture",
                "mode": "prewalk",
                "worktree": str(tmp),
                "prewalk": {
                    "model": "fixture-model",
                    "paths": {
                        "todo": str(tmp / "todo.json"),
                        "checkpoint": str(tmp / "checkpoint.json"),
                        "session_identity": str(tmp / "session.json"),
                    },
                },
                "execution": {"model": "fixture-model"},
            }
            native_worker._write_private_json(state_path, state)
            with self.assertRaises(ValidationIssue) as caught:
                native_worker._run_worker_phase(
                    state_path=state_path,
                    log_path=log_path,
                    state=state,
                    phase="prewalk",
                    argv=("codex-fugu",),
                    input_text="packet body\n",
                    child_env={},
                    expected_session_id=None,
                )
            self.assertEqual(
                caught.exception.code,
                "fugu_implementation_route_blocked",
            )

    def test_status_persists_failure_but_retains_uncertain_child(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            path = self._state_file(repo, {"run_id": "lost", "status": "executing",
                "supervisor_pid": 999999999, "supervisor_pid_start": "gone",
                "pid": 999999998, "pid_start": "gone"})
            with mock.patch.object(native_worker, "_process_identity_matches", side_effect=[False, False]):
                self.assertEqual(native_worker.native_worker_status(repo, "lost")["status"], "failed")
            self.assertEqual(json.loads(path.read_text())["failure_reason"], "supervisor_and_child_identity_lost")
            self._state_file(repo, {"run_id": "orphan", "status": "running",
                                    "supervisor_pid": 999999999, "pid": 42})
            with mock.patch.object(native_worker, "_process_identity_matches", side_effect=[False, True]):
                live = native_worker.native_worker_status(repo, "orphan")
            self.assertTrue(live["outstanding_child"])
            self.assertEqual(live["status"], "running")
            uncertain = {"run_id": "unknown", "status": "running", "supervisor_pid": 999999999}
            self._state_file(repo, uncertain)
            self.assertEqual(native_worker.native_worker_status(repo, "unknown")["status"], "running")
            self._state_file(repo, {**uncertain, "run_id": "gated", "spawn_stage": "awaiting_release",
                                    "launch_id": "private-attempt"})
            gated = native_worker.native_worker_status(repo, "gated")
            self.assertEqual(gated["status"], "failed")
            self.assertEqual(gated["spawn_stage"], "not_started")

    def test_loss_before_pid_publication_does_not_start_provider(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            path, _ = native_worker.native_worker_paths(repo, "gate")
            state = {"run_id": "gate", "status": "running", "launch_id": "bound",
                     "supervisor_pid": 999999999}
            marker = repo / "ran"
            command = [sys.executable, "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()", str(marker)]
            with self.assertRaises(InterruptedError):
                with native_worker._bound_native_child(path, state, command):
                    raise InterruptedError("lost before publication")
            self.assertFalse(marker.exists())
            self.assertEqual(native_worker.native_worker_status(repo, "gate")["spawn_stage"], "not_started")

    def test_follow_deadline_and_stop_settle_a_silent_phase(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            script = repo / "quiet.py"
            script.write_text("import time\ntime.sleep(10)\n")
            spec = native_worker.build_native_worker_spec(
                host="fixture", worktree=repo, effort="low", requested_model="fixture", fixture_script=script)
            state = native_worker.launch_native_worker(
                repo_root=repo, run_id="silent", spec=spec, packet=script, cli_path=SCRIPTS / "cobbler_agents.py")
            self.assertTrue(state["pid"] and state["supervisor_pid"])
            seen = native_worker.follow_native_worker(repo, "silent", timeout_seconds=0, output=io.StringIO())
            self.assertTrue(seen["follow_timed_out"])
            self.assertTrue(native_worker.native_worker_status(repo, "silent", stale_after_seconds=0)["stale"])
            stopped = native_worker.stop_native_worker(repo, "silent")
            self.assertEqual(stopped["failure_reason"], "native_worker_stopped")
            self.assertEqual(stopped["status"], "failed")
            self.assertTrue(stopped["child_reaped"])
            self.assertEqual(native_worker.stop_native_worker(repo, "silent")["completed_at"], stopped["completed_at"])

    def test_startup_identity_deadline_settles_child_before_return(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            packet = repo / "packet"
            packet.write_text("input")
            spec = native_worker.NativeWorkerSpec(
                host="fixture", profile="fixture", effort="low", model_policy="exact",
                requested_model="fixture", separate_session=True, cwd=str(repo),
                argv=(sys.executable, "-c", "import time; time.sleep(10)"),
                stdin_packet=True, session_id_source="stream")
            path = native_worker.native_worker_paths(repo, "no-id")[0]
            def after_publication():
                # Expire the launch deadline only when there is a child to settle.
                bound = path.is_file() and json.loads(path.read_text()).get("pid")
                return time.monotonic() + (native_worker.NATIVE_IDENTITY_TIMEOUT_SECONDS if bound else 0)
            with mock.patch.object(native_worker, "time", wraps=time) as clock, \
                 mock.patch.object(native_worker, "host_profile_or_none",
                                   return_value=mock.Mock(identity_from_stream_required=True)):
                clock.monotonic.side_effect = after_publication
                with self.assertRaises(ValidationIssue) as caught:
                    native_worker.launch_native_worker(repo_root=repo, run_id="no-id", spec=spec,
                                                       packet=packet, cli_path=SCRIPTS / "cobbler_agents.py")
            self.assertEqual(caught.exception.code, "native_worker_identity_timeout")
            failed = json.loads(native_worker.native_worker_paths(repo, "no-id")[0].read_text())
            self.assertEqual(failed["status"], "failed")
            self.assertEqual(failed["failure_reason"], "native_worker_identity_timeout")
            self.assertTrue(failed["child_reaped"])

    def test_hung_git_timeout_writes_terminal_failed_state(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            state_path = self._state_file(
                tmp,
                {
                    "run_id": "timeout-run",
                    "host": "fixture",
                    "worktree": str(tmp),
                    "status": "running",
                    "git_authority_mode": "fixture",
                    "provider_event_count": 0,
                    "stderr_tail": None,
                    "supervisor_pid": 12345,
                },
            )
            with mock.patch.object(
                native_worker,
                "_supervise_single_phase",
                side_effect=subprocess.TimeoutExpired(cmd=["git", "status"], timeout=30),
            ):
                code = native_worker.supervise_native_worker(
                    repo_root=tmp, run_id="timeout-run", packet=state_path
                )
            self.assertEqual(code, 1)
            final = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(final["status"], "failed")
            self.assertEqual(final["failure_reason"], "native_worker_git_timeout")

    def test_terminalize_survives_hung_git_authority_check(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            state = {
                "run_id": "authority-timeout",
                "worktree": str(tmp),
                "status": "running",
                "git_authority_mode": "feature_only",
                "provider_event_count": 1,
            }
            state_path = self._state_file(tmp, state)
            with mock.patch.object(
                native_worker,
                "_verify_native_git_contract",
                side_effect=subprocess.TimeoutExpired(cmd=["git", "rev-parse"], timeout=30),
            ):
                code = native_worker._terminalize_native_worker(
                    state_path=state_path,
                    state=state,
                    worktree=tmp,
                    exit_code=0,
                )
            self.assertEqual(code, 1)
            final = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(final["status"], "failed")
            self.assertFalse(final["authority_verified"])
            self.assertIn("timed out", final["authority_errors"][0])

    def test_follow_drains_error_published_during_first_write(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            _, log = native_worker.native_worker_paths(repo, "race")
            state = {"run_id": "race", "status": "running", "follow_log": str(log)}
            self._state_file(repo, state)
            log.write_text(json.dumps(dict(stream="stdout", line="start")) + "\n")
            finish = lambda: self._state_file(repo, dict(state, status="failed"))

            class Sink(io.StringIO):
                def write(self, text):
                    if "start" in text:
                        with log.open("a") as stream:
                            stream.write(json.dumps(dict(stream="stderr", line="final")) + "\n")
                        finish()
                    return super().write(text)

            out = Sink()
            result = native_worker.follow_native_worker(repo, "race", output=out)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(out.getvalue(), "[stdout] start\n[stderr] final\n")

    def test_follow_deadline_bounds_an_undrained_pipe(self):
        import os
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            _, log = native_worker.native_worker_paths(repo, "blocked")
            self._state_file(repo, {"run_id": "blocked", "status": "complete", "follow_log": str(log)})
            log.write_text(json.dumps(dict(stream="stdout", line="a" * 1048576)) + "\n")
            reader, writer = os.pipe()
            with os.fdopen(reader, "rb"), os.fdopen(writer, "w") as output:
                result = native_worker.follow_native_worker(repo, "blocked", timeout_seconds=0.2, output=output)
                self.assertTrue(result["output_blocked"])
                self.assertTrue(os.get_blocking(writer))
            command = [sys.executable, str(SCRIPTS / "cobbler_agents.py"), "native-worker",
                       "follow", "--repo-root", str(repo), "--run-id", "blocked",
                       "--timeout", "0.2", "--json"]
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL) as proc:
                try:
                    self.assertEqual(proc.wait(timeout=10), 1)
                finally:
                    if proc.poll() is None:
                        proc.kill()

    def test_follower_skips_torn_log_lines(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            _, log_path = native_worker.native_worker_paths(tmp, "torn-run")
            log_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            log_path.write_text(
                json.dumps({"stream": "stdout", "line": "first good line"})
                + "\n"
                + '{"stream": "stdout", "line": "torn but newline-terminat'
                + "\n"
                + json.dumps({"stream": "stderr", "line": "second good line"})
                + "\n"
                + '{"stream": "stdout", "line": "torn tail without newline',
                encoding="utf-8",
            )
            self._state_file(
                tmp,
                {
                    "run_id": "torn-run",
                    "status": "complete",
                    "worktree": str(tmp),
                    "follow_log": str(log_path),
                    "pid": None,
                    "pid_start": None,
                },
            )
            output = io.StringIO()
            state = native_worker.follow_native_worker(
                tmp, "torn-run", wait=False, output=output
            )
            text = output.getvalue()
            self.assertEqual(state["status"], "complete")
            self.assertIn("first good line", text)
            self.assertIn("second good line", text)
            self.assertNotIn("torn", text)

    def test_stderr_tail_survives_when_provider_events_exist(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            state, result = _phase_worker(
                Path(raw),
                script_body="""
                import json, sys
                print(json.dumps({"type": "thread.started", "thread_id": "tail-thread"}), flush=True)
                print("late transport diagnostic on stderr", file=sys.stderr, flush=True)
                raise SystemExit(7)
                """,
            )
        self.assertEqual(result.exit_code, 7)
        self.assertGreaterEqual(result.provider_event_count, 1)
        self.assertIsNotNone(state["stderr_tail"])
        self.assertIn("late transport diagnostic on stderr", str(state["stderr_tail"]))


class PrewalkFailureCodeInventoryTests(unittest.TestCase):
    """B1-A6: every emitted prewalk_* failure reason is in the inventory."""

    _EMISSION_PATTERNS = (
        r'failure_reason="(prewalk_[a-z_]+)"',
        r'return "(prewalk_[a-z_]+)"',
        r'"fallback_reason": "(prewalk_[a-z_]+)"',
        r'ValidationIssue\(\s*"(prewalk_[a-z_]+)"',
        r'(?:missing_code|invalid_code)="(prewalk_[a-z_]+)"',
        r'code = "(prewalk_[a-z_]+)"',
    )

    def test_every_emitted_failure_reason_is_inventoried(self) -> None:
        emitted: set[str] = set()
        for module in ("native_worker.py", "prewalk.py"):
            source = (REPO_ROOT / "scripts" / "cobbler_runtime" / module).read_text(
                encoding="utf-8"
            )
            for pattern in self._EMISSION_PATTERNS:
                emitted.update(re.findall(pattern, source))
        self.assertGreaterEqual(len(emitted), 10, sorted(emitted))
        self.assertLessEqual(emitted, set(PREWALK_FAILURE_CODES), sorted(emitted - set(PREWALK_FAILURE_CODES)))

    def test_guide_recovery_reports_post_edit_code_when_head_moved(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "PATH": "/usr/bin:/bin"}
            def git(*args: str) -> str:
                return subprocess.run(
                    ["git", "-C", str(tmp), *args],
                    capture_output=True, text=True, check=True, env=env,
                ).stdout.strip()

            git("init", "-q", "-b", "feature/hardening")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            (tmp / "product.txt").write_text("base\n", encoding="utf-8")
            git("add", "product.txt")
            git("commit", "-qm", "base")
            start_head = git("rev-parse", "HEAD")
            (tmp / "product.txt").write_text("guide committed edit\n", encoding="utf-8")
            git("add", "product.txt")
            git("commit", "-qm", "guide edit")
            reason = native_worker._guide_recovery_failure_reason(
                {"start_head": start_head}, tmp
            )
            self.assertEqual(reason, "prewalk_post_edit_cold_fallback_forbidden")


if __name__ == "__main__":
    unittest.main()
