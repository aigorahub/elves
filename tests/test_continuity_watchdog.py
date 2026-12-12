"""Tests for the continuity resume watchdog (v2.24 B6)."""

from __future__ import annotations

import os
import plistlib
from unittest import mock
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from cobbler_runtime import continuity as ct  # noqa: E402
from cobbler_runtime import full_run as full_run_module  # noqa: E402

sys.path.insert(0, str(SCRIPTS))
import resume_watchdog  # noqa: E402


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=60,
    )


def _feature_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "feat/x")
    _git(repo, "config", "user.email", "elves-tests@example.invalid")
    _git(repo, "config", "user.name", "Elves Tests")
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    return repo


def _staged_session(repo: Path, head: str) -> Path:
    """Minimal plan + session accepted by the production prepare gate."""

    plan = repo / "plan.md"
    if not plan.exists():
        plan.write_text(
            "# Plan: fixture\n\n## Batches\n\n### Batch 0 [B0]: Fixture\n\n"
            "**Acceptance criteria:**\n\n- [ ] [B0-A1] fixture criterion\n\n"
            "## Master Acceptance\n\n- [ ] [M-A1] fixture master\n",
            encoding="utf-8",
        )
    session = repo / ".elves-session.json"
    session.write_text(
        json.dumps(
            {
                "run_id": "cont-fixture",
                "session_id": "cont-fixture-host",
                "plan_path": "plan.md",
                "branch": "feat/x",
                "start_head": head,
                "mode": "finite",
                "driver_authorized": False,
                "batches": [],
                "master_acceptance": [],
                "continuation_guard": {"stop_allowed": False},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "acceptance_contract.py"),
            "sync-session",
            "--write",
            "--repo-root",
            str(repo),
            "--session",
            str(session),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=120,
        check=True,
    )
    return session


def _config_for(repo: Path, session_id: str = "cont-run") -> dict:
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        check=True,
        timeout=60,
    ).stdout.decode().strip()
    packet = repo / "packet.md"
    if not packet.exists():
        packet.write_text("fixture packet\n", encoding="utf-8")
    return {
        "repo_root": str(repo),
        "session_id": session_id,
        "branch": "feat/x",
        "start_head": head,
        "packet": str(packet),
    }


class ConfigAndTemplateTests(unittest.TestCase):
    def test_two_timer_targets_keep_distinct_claims_quoted_paths_and_latest_fire(self):
        with tempfile.TemporaryDirectory(prefix="elves a & <50%> $") as tmp:
            repo = _feature_repo(Path(tmp).resolve())
            first, second = "a b", "a&b"
            one = ct.install(repo, _config_for(repo, first))
            two = ct.install(repo, _config_for(repo, second))
            self.assertNotEqual(one["config"], two["config"])
            with self.assertRaises(ct.ContinuityError):
                ct.read_config(repo)
            for sid, result in ((first, one), (second, two)):
                self.assertEqual(ct.read_config(repo, sid)["session_id"], sid)
                argv = plistlib.loads(Path(result["templates"][0]).read_bytes())["ProgramArguments"]
                self.assertIn(str(repo), argv)
                self.assertIn(sid, argv)
                service = Path(result["templates"][1]).read_text()
                self.assertIn('"' + str(repo).replace("%", "%%") + '"', service)
                self.assertIn('"' + sid + '"', service)
            with ct.claim(repo, first) as held, ct.claim(repo, second) as other:
                self.assertTrue(held and other)
            with mock.patch.object(ct, "LOG_MAX_BYTES", 1):
                ct.append_log(repo, {"ts": 1}, first)
                ct.append_log(repo, {"ts": 2}, first)
            self.assertEqual(ct.status(repo, first)["last_fire"], {"ts": 2})
            self.assertIsNone(ct.status(repo, second)["last_fire"])
            ct.remove(repo, first)
            self.assertTrue(ct.status(repo, second)["installed"])
            self.assertFalse(ct.status(repo, first)["installed"])
            cfg = Path(two["config"])
            cfg.write_text(json.dumps({**json.loads(cfg.read_text()), "python": str(repo / "gone")}))
            self.assertIn("python", ct.status(repo, second)["missing_tools"])

    def test_legacy_watchdog_keeps_its_session_when_another_is_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _feature_repo(Path(tmp))
            cfg = _config_for(repo, "original")
            legacy = repo / ".elves/runtime/continuity/config.json"
            legacy.parent.mkdir(parents=True)
            legacy.write_text(json.dumps(cfg))
            self.assertEqual(ct.read_config(repo)["session_id"], "original")
            ct.install(repo, _config_for(repo, "other"))
            self.assertEqual(json.loads(legacy.read_bytes()), cfg)
            self.assertEqual(ct.read_config(repo, "original")["session_id"], "original")
            templates = legacy.parent / "templates"
            templates.mkdir()
            (templates / "legacy.plist").write_bytes(plistlib.dumps({
                "ProgramArguments": [sys.executable, str(repo / "moved/resume_watchdog.py")]}))
            self.assertIn("watchdog", ct.status(repo, "original")["missing_tools"])
            (templates / "legacy.plist").write_text("<plist><string>A&B</string></plist>")
            self.assertIn("watchdog", ct.status(repo, "original")["missing_tools"])
            legacy.write_text("{")
            self.assertTrue(ct.status(repo, "other")["installed"])
            ct.remove(repo, "other")
            self.assertFalse(ct.status(repo, "other")["installed"])
            self.assertEqual(legacy.read_text(), "{")

    def test_config_roundtrip_and_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _feature_repo(Path(tmp))
            ct.write_config(repo, _config_for(repo))
            stored = ct.read_config(repo)
            self.assertFalse(stored["auto_resume"])
            self.assertEqual(stored["interval_seconds"], 900)

    def test_invalid_config_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _feature_repo(Path(tmp))
            bad = _config_for(repo)
            bad["packet"] = ""
            with self.assertRaises(ct.ContinuityError) as ctx:
                ct.write_config(repo, bad)
            self.assertEqual(ctx.exception.code, "continuity_config_invalid")

    def test_templates_deterministic_and_complete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _feature_repo(Path(tmp))
            ct.write_config(repo, _config_for(repo))
            stored = ct.read_config(repo)
            plist_a = ct.render_launchd_plist(stored)
            plist_b = ct.render_launchd_plist(stored)
            self.assertEqual(plist_a, plist_b)
            self.assertIn("resume_watchdog.py", plist_a)
            self.assertIn("<integer>900</integer>", plist_a)
            self.assertIn("<false/>", plist_a)  # RunAtLoad off
            units = ct.render_systemd_units(stored)
            self.assertIn("OnUnitActiveSec=900s", units["timer"])
            self.assertIn("resume_watchdog.py", units["service"])
            self.assertIn("never resumes a terminal run", units["service"])
            self.assertIn("ExitType=cgroup", units["service"])
            self.assertIn("Type=exec", units["service"])

    def test_install_status_remove_idempotent_and_never_activate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _feature_repo(Path(tmp))
            first = ct.install(repo, _config_for(repo))
            second = ct.install(repo, _config_for(repo))
            self.assertEqual(first["templates"], second["templates"])
            self.assertIn("operator-owned", first["activation"]["note"])
            report = ct.status(repo)
            self.assertTrue(report["installed"])
            self.assertEqual(len(report["templates"]), 3)
            self.assertIn("operator-owned", report["activation_state"])
            removed = ct.remove(repo)
            self.assertEqual(len(removed["removed"]), 4)
            again = ct.remove(repo)
            self.assertEqual(again["removed"], [])
            self.assertFalse(ct.status(repo)["installed"])

    def test_module_never_invokes_os_managers(self) -> None:
        source = (SCRIPTS / "cobbler_runtime" / "continuity.py").read_text(encoding="utf-8")
        self.assertNotIn("subprocess", source)


class ClaimTests(unittest.TestCase):
    def test_single_flight_claim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _feature_repo(Path(tmp))
            with ct.claim(repo) as held:
                self.assertTrue(held)
                with ct.claim(repo) as second:
                    self.assertFalse(second)
            with ct.claim(repo) as third:
                self.assertTrue(third)


class WatchdogSafetyTests(unittest.TestCase):
    def _terminal_fixture(self, tmp: Path) -> Path:
        repo = _feature_repo(tmp)
        worker = repo / "worker.py"
        worker.write_text("print('ok')\n", encoding="utf-8")
        (repo / "packet.md").write_text(
            "# Worker packet: fixture\n\n### Batch 0 [B0]: Fixture\n\n"
            "**Acceptance criteria:**\n\n- [ ] [B0-A1] fixture criterion\n\n"
            "## Master Acceptance\n\n- [ ] [M-A1] fixture master\n",
            encoding="utf-8",
        )
        (repo / "plan.md").write_text(
            "# Plan: fixture\n\n## Batches\n\n### Batch 0 [B0]: Fixture\n\n"
            "**Acceptance criteria:**\n\n- [ ] [B0-A1] fixture criterion\n\n"
            "## Master Acceptance\n\n- [ ] [M-A1] fixture master\n",
            encoding="utf-8",
        )
        # Production shape: run docs tracked, session + runtime state ignored,
        # start_head equal to the clean tip that carries the staged inputs.
        (repo / ".gitignore").write_text(
            ".elves/runtime/\n.elves-session.json\n", encoding="utf-8"
        )
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "fixture staging")
        bare = tmp / "origin.git"
        subprocess.run(
            ["git", "init", "-q", "--bare", str(bare)],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            timeout=60,
        )
        _git(repo, "remote", "add", "origin", str(bare))
        _git(repo, "push", "-q", "origin", "feat/x")
        config = _config_for(repo, session_id="cont-terminal")
        prep = full_run_module.prepare_full_run(
            repo,
            session_id="cont-terminal",
            branch="feat/x",
            start_head=config["start_head"],
            worktree=repo,
            packet_path=Path(config["packet"]),
            adapter="fixture",
            fixture_script=worker,
            effort="low",
            create=True,
        )
        state = full_run_module.load_state(repo, "cont-terminal")
        state.status = "complete"
        state.pid = None
        full_run_module.save_state(repo, state)
        events_path = Path(prep["events_path"])
        with events_path.open("ab") as handle:
            handle.write(
                (
                    json.dumps(
                        {
                            "timestamp": "2026-08-01T00:00:00Z",
                            "session_id": "cont-terminal",
                            "branch": "feat/x",
                            "head": state.head,
                            "batch": 0,
                            "type": "run_complete",
                            "summary": "done",
                        }
                    )
                    + "\n"
                ).encode("utf-8")
            )
        config["auto_resume"] = True
        config["python"] = sys.executable
        config["session"] = str(_staged_session(repo, config["start_head"]))
        ct.write_config(repo, config)
        return repo

    def _state_snapshot(self, repo: Path, session_id: str) -> dict[str, bytes]:
        root = full_run_module.full_run_root(repo, session_id)
        return {
            str(p.relative_to(root)): p.read_bytes()
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }

    def test_report_only_keeps_worker_bytes_and_auto_resume_binds_the_same_descendant(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._terminal_fixture(Path(tmp))
            sid = "cont-terminal"
            root = full_run_module.full_run_root(repo, sid)
            state = full_run_module.load_state(repo, sid)
            original_head = state.start_head
            events = root / "events.jsonl"
            events.write_bytes(events.read_bytes().splitlines(keepends=True)[0])
            state.status = "stopped"
            state.supervision_token = None
            full_run_module.save_state(repo, state)
            config = ct.read_config(repo)
            config["auto_resume"] = False
            ct.write_config(repo, config)
            (repo / "a.txt").write_text("two\n")
            _git(repo, "commit", "-am", "checkpoint")
            _git(repo, "push", "-q", "origin", "feat/x")
            tip = _config_for(repo)["start_head"]
            before = self._state_snapshot(repo, sid)
            refused = resume_watchdog.run_once(repo)
            self.assertEqual(self._state_snapshot(repo, sid), before)
            self.assertNotIn(refused["outcome"], {"resumable_report_only", "resumed"})
            closed = full_run_module._retire_process_identity(
                state, reason="host_authenticated_interruption",
                evidence={"observed_pid_dead": True, "observed_descendants_absent": True})
            full_run_module._record_interruption(state, closed_identity=closed, reason="fixture stop")
            full_run_module.save_state(repo, state)
            before = self._state_snapshot(repo, sid)
            sidecar = full_run_module.full_run_root(repo, sid) / "exit_record.json"
            sidecar.write_text('{"exit_code":0}')
            self.assertEqual(resume_watchdog.run_once(repo)["detail"], "full_run_stale_exit_artifact")
            sidecar.unlink()
            notices = Path(tmp) / "notices"
            with mock.patch.dict(os.environ, {"ELVES_NOTIFY_CMD": f'echo "$BODY" >> "{notices}"'}):
                outcome = resume_watchdog.run_once(repo)
                self.assertEqual(outcome["outcome"], "resumable_report_only", outcome)
                self.assertEqual(outcome["checkpoint"], tip)
                resume_watchdog.run_once(repo)
            self.assertEqual(len(notices.read_text().splitlines()), 1)
            self.assertEqual(self._state_snapshot(repo, sid), before)
            ct.write_config(repo, {**config, "auto_resume": True})
            def capture(**kwargs):
                self.assertEqual(kwargs["session_id"], sid)
                self.assertEqual(resume_watchdog.run_once(repo)["outcome"], "claim_busy")
                return full_run_module.ProcessFingerprint(
                    kwargs["pid"], kwargs["pgid"], "fixture", sys.executable, sid)

            # Exercise launch and its durable handoff with a local reader in place of the provider.
            with (mock.patch.object(full_run_module, "_provider_supervisor_script",
                                    return_value="import sys; sys.stdin.buffer.readline()") as program,
                  mock.patch.object(full_run_module, "capture_fingerprint", side_effect=capture)):
                outcome = resume_watchdog.run_once(repo)
                self.assertEqual(outcome["outcome"], "resumed", outcome)
                observed = full_run_module.load_state(repo, sid)
                self.assertEqual(os.waitpid(observed.pid, 0)[1], 0)
                self.assertEqual((observed.adapter, observed.effort, observed.start_head),
                                 ("fixture", "low", original_head))
                self.assertEqual(observed.packet_sha256, state.packet_sha256)
                self.assertEqual(observed.session_id, sid)
                self.assertEqual((observed.attempt, observed.head), (2, tip))
                self.assertFalse(observed.create_session)
                self.assertNotEqual(resume_watchdog.run_once(repo)["outcome"], "resumed")
                program.assert_called_once()

    def test_terminal_run_refused_byte_identical(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._terminal_fixture(Path(tmp))
            before = self._state_snapshot(repo, "cont-terminal")
            outcome = resume_watchdog.run_once(repo, now=0.0)
            self.assertEqual(outcome["outcome"], "terminal_refused")
            self.assertEqual(
                outcome["detail"], "full_run_resume_prepare_terminal"
            )
            after = self._state_snapshot(repo, "cont-terminal")
            self.assertEqual(before, after)
            log = (ct.continuity_dir(repo) / ct.LOG_FILE_NAME).read_text(encoding="utf-8")
            self.assertIn("terminal_refused", log)

    def test_string_auto_resume_fails_closed(self) -> None:
        # Adversarial-review W-3: a hand-edited '"auto_resume": "false"' is
        # truthy in Python; the read path must refuse rather than silently
        # invert the operator's intent.
        with tempfile.TemporaryDirectory() as tmp:
            repo = _feature_repo(Path(tmp))
            ct.write_config(repo, _config_for(repo))
            cfg = ct.config_path(repo)
            data = json.loads(cfg.read_text())
            data["auto_resume"] = "false"
            cfg.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ct.ContinuityError) as ctx:
                ct.read_config(repo)
            self.assertEqual(ctx.exception.code, "continuity_config_invalid")
            outcome = resume_watchdog.main(["--repo-root", str(repo)])
            self.assertEqual(outcome, 1)

    def test_watchdog_holds_no_authority_or_grants(self) -> None:
        watchdog_source = (SCRIPTS / "resume_watchdog.py").read_text(encoding="utf-8")
        continuity_source = (SCRIPTS / "cobbler_runtime" / "continuity.py").read_text(
            encoding="utf-8"
        )
        for source in (watchdog_source, continuity_source):
            self.assertNotIn("landing_authority", source)
            self.assertNotIn("driver_authorized", source)
            self.assertNotIn("--grant", source)


if __name__ == "__main__":
    unittest.main()
