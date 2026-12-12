"""Real Git worktrees exercise persistent writer lifecycle and integration."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from cobbler_runtime.schema import ValidationIssue
from cobbler_runtime import team_lanes as tl


class WriterLanesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git(self.repo, "init", "-b", "feature/team")
        self.git(self.repo, "config", "user.name", "Test")
        self.git(self.repo, "config", "user.email", "test@example.com")
        self.git(self.repo, "config", "commit.gpgsign", "false")
        self.commit(self.repo, "README.md", "base\n")
        self.actor = tl.identity("driver-session", "codex", "model-a")
        self.worker = tl.identity("writer-session", "claude", "model-b")
        self.path = self.root / "lanes.sqlite"
        self.store = tl.LaneStore(self.path)
        self.store.initialize(repo=self.repo, run_id="run-one", driver=self.actor)

    def git(self, path, *args):
        result = subprocess.run(["git", "-C", str(path), *args], text=True,
                                capture_output=True, check=True)
        return result.stdout.strip()

    def commit(self, path, name, content):
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self.git(path, "add", "--", name)
        self.git(path, "commit", "-m", "Change " + name)
        return self.git(path, "rev-parse", "HEAD")

    def register(self, lid="L1", owns=None, deps=None):
        worker = dict(self.worker, session="writer-" + lid)
        path = self.root / lid
        branch = "writer/" + lid
        self.git(self.repo, "worktree", "add", "-b", branch, str(path))
        self.store.register(actor=self.actor, lane_id=lid, worktree=path, branch=branch,
                            worker=worker, owns=owns or [lid + "/"], depends_on=deps)
        return path, worker

    def completed(self, lid="L1", owns=None, deps=None):
        path, worker = self.register(lid, owns, deps)
        self.store.start(actor=self.actor, lane_id=lid, worker=worker)
        head = self.commit(path, lid + "/result.txt", lid + " done\n")
        self.store.complete(actor=self.actor, lane_id=lid, worker=worker, result_head=head)
        return path, worker, head

    def write_session(self, run_id="run-one"):
        exclude = self.repo / ".git/info/exclude"
        if ".elves/" not in exclude.read_text():
            exclude.write_text(exclude.read_text() + "\n.elves/\n")
        self.session_path = self.repo / ".elves/session.json"
        self.session_path.parent.mkdir(exist_ok=True)
        driver = {"session_id": self.actor["session"], "kind": self.actor["kind"], "model": self.actor["model"]}
        session = {"run_id": run_id, "worktree_path": str(self.repo),
                   "team": {"version": 1, "driver": driver, "contributors": [{**driver, "role": "lead"}], "helpers": {}}}
        self.session_path.write_text(json.dumps(session))

    def link_session(self):
        self.write_session()
        self.path = self.root / "linked.sqlite"
        self.store = tl.LaneStore(self.path)
        self.store.initialize(repo=self.repo, run_id="run-one", driver=self.actor, session_path=self.session_path)
        return json.loads(self.session_path.read_text())

    def assertIssue(self, code, function, **kwargs):
        with self.assertRaises(ValidationIssue) as caught:
            function(**kwargs)
        self.assertEqual(caught.exception.code, code)

    def reserve(self, lid="L1"):
        original = tl._git

        def interrupted(path, *args, **kwargs):
            if args[0] == "merge":
                raise RuntimeError("Simulated process interruption")
            return original(path, *args, **kwargs)

        with patch.object(tl, "_git", side_effect=interrupted):
            with self.assertRaisesRegex(RuntimeError, "interruption"):
                self.store.integrate(actor=self.actor, lane_id=lid)

    def test_pending_survives_restart_and_keeps_run_active(self):
        self.register()
        state = tl.LaneStore(self.path).status()
        self.assertEqual(state["pending"], ["L1"])
        self.assertFalse(state["all_terminal"])
        self.assertFalse(state["all_integrated"])
        self.assertFalse(state["launch_authorized"])
        self.assertEqual(state["lanes"]["L1"]["identity"]["model"], "model-b")

    def test_exact_session_kind_model_required_for_restart(self):
        _, worker = self.register()
        self.store.start(actor=self.actor, lane_id="L1", worker=worker)
        restarted = tl.LaneStore(self.path)
        for key in worker:
            self.assertIssue("team_lanes_identity_mismatch", restarted.start,
                             actor=self.actor, lane_id="L1", worker={**worker, key: "different"})
        resumed = restarted.start(actor=self.actor, lane_id="L1", worker=worker)
        self.assertTrue(resumed["resume_only"])
        self.assertFalse(resumed["launch_authorized"])

    def test_helper_cannot_register_recursive_helper(self):
        _, worker = self.register()
        self.assertIssue("team_lanes_driver_required", self.store.register,
                         actor=worker, lane_id="L2", worktree=self.repo, branch="any",
                         worker=tl.identity("third", "other", "model-c"), owns=["b/"])

    def test_overlap_and_unknown_dependencies_rejected(self):
        self.register(owns=["src/"])
        with self.assertRaises(ValidationIssue) as caught:
            self.register("L2", owns=["src/nested/"])
        self.assertEqual(caught.exception.code, "parallel_lanes_surface_overlap")
        with self.assertRaises(ValidationIssue) as caught:
            self.register("L3", deps=["L999"])
        self.assertEqual(caught.exception.code, "team_lanes_dependency_unknown")

    def test_register_refuses_a_new_dependency_on_a_closed_lane(self):
        self.register("L1")
        self.register("L2")
        _, dependant = self.register("L3", deps=["L1"])
        self.store.stop(actor=self.actor, lane_id="L1", reason="Writer died", cancelled=True)
        self.store.stop(actor=self.actor, lane_id="L2", reason="Worker failed")
        for new, closed in (("L5", "L1"), ("L6", "L2")):
            with self.subTest(dependency=closed):
                with self.assertRaises(ValidationIssue) as caught:
                    self.register(new, deps=[closed])
                self.assertEqual(caught.exception.code, "team_lanes_dependency_closed")
        self.register("L4")
        self.assertIssue("team_lanes_dependency_unmet", self.store.start,
                         actor=self.actor, lane_id="L3", worker=dependant)

    def test_cancelled_lane_releases_its_surfaces_to_a_fresh_replacement(self):
        self.register("L1", owns=["src/"])
        self.register("L2", owns=["docs/"], deps=["L1"])
        self.store.stop(actor=self.actor, lane_id="L1", reason="Writer died", cancelled=True)
        old = self.root / "L1"
        self.git(old, "switch", "-q", "-c", "writer/moved")
        self.git(self.repo, "worktree", "add", "-q", str(self.root / "R1"), "writer/L1")
        self.git(self.repo, "worktree", "add", "-q", "-b", "writer/R2", str(self.root / "R2"))
        reuse = {"worktree": (old, "writer/moved", "writer-new"),
                 "branch": (self.root / "R1", "writer/L1", "writer-new"),
                 "session": (self.root / "R2", "writer/R2", "writer-L1")}
        for reused, (worktree, branch, session) in reuse.items():
            with self.subTest(reused=reused):
                self.assertIssue("team_lanes_identity_reused", self.store.register, actor=self.actor,
                                 lane_id="L9", worktree=worktree, branch=branch,
                                 worker=dict(self.worker, session=session), owns=["free/"])
        self.register("L3", owns=["src/"])
        self.assertEqual(self.store.status()["pending"], ["L2", "L3"])
        with self.assertRaises(ValidationIssue) as caught:
            self.register("L4", owns=["src/nested/"])
        self.assertEqual(caught.exception.code, "parallel_lanes_surface_overlap")

    def test_dependant_of_a_cancelled_lane_is_replaced_and_starts_after_the_replacement(self):
        self.register("L1", owns=["src/"])
        _, blocked = self.register("L2", owns=["docs/"], deps=["L1"])
        self.store.stop(actor=self.actor, lane_id="L1", reason="Writer died", cancelled=True)
        with self.assertRaises(ValidationIssue) as caught:
            self.store.start(actor=self.actor, lane_id="L2", worker=blocked)
        self.assertEqual(caught.exception.code, "team_lanes_dependency_unmet")
        self.assertIn("L1 is cancelled", caught.exception.message)
        self.store.stop(actor=self.actor, lane_id="L2", reason="Its dependency was cancelled", cancelled=True)
        path, worker = self.register("L3", owns=["src/"])
        replacement, replacement_worker = self.register("L4", owns=["docs/"], deps=["L3"])
        self.store.start(actor=self.actor, lane_id="L3", worker=worker)
        head = self.commit(path, "src/work.txt", "replacement\n")
        self.store.complete(actor=self.actor, lane_id="L3", worker=worker, result_head=head)
        self.store.integrate(actor=self.actor, lane_id="L3")
        self.git(replacement, "merge", "-q", "--ff-only", "feature/team")
        state = self.store.start(actor=self.actor, lane_id="L4", worker=replacement_worker)
        self.assertEqual(state["running"], ["L4"])

    def test_sequential_dependencies_require_integrated_base(self):
        self.completed()
        path, worker = self.register("L2", deps=["L1"])
        self.assertIssue("team_lanes_dependency_unmet", self.store.start,
                         actor=self.actor, lane_id="L2", worker=worker)
        self.store.integrate(actor=self.actor, lane_id="L1")
        self.assertIssue("team_lanes_dependency_unmet", self.store.start,
                         actor=self.actor, lane_id="L2", worker=worker)
        self.git(path, "merge", "--ff-only", "feature/team")
        self.store.start(actor=self.actor, lane_id="L2", worker=worker)
        head = self.commit(path, "L2/next.txt", "next\n")
        self.store.complete(actor=self.actor, lane_id="L2", worker=worker, result_head=head)
        state = self.store.integrate(actor=self.actor, lane_id="L2")
        self.assertTrue(state["all_integrated"])

    def test_completed_result_is_not_terminal_until_integration(self):
        self.completed()
        state = self.store.status()
        self.assertEqual(state["completed"], ["L1"])
        self.assertFalse(state["all_terminal"])
        result = self.store.integrate(actor=self.actor, lane_id="L1")
        self.assertTrue(result["all_terminal"])
        self.assertTrue(result["all_integrated"])
        self.assertEqual((self.repo / "L1/result.txt").read_text(), "L1 done\n")
        self.assertEqual(len(self.git(self.repo, "show", "-s", "--format=%P").split()), 2)

    def test_concurrent_results_integrate_with_disjoint_paths(self):
        self.completed()
        self.completed("L2")
        self.store.integrate(actor=self.actor, lane_id="L1")
        state = self.store.integrate(actor=self.actor, lane_id="L2")
        self.assertTrue(state["all_integrated"])

    def test_duplicate_integration_is_rejected(self):
        self.completed()
        self.store.integrate(actor=self.actor, lane_id="L1")
        self.assertIssue("team_lanes_integration_state", self.store.integrate,
                         actor=self.actor, lane_id="L1")

    def test_actual_ancestry_detects_unrecorded_integration(self):
        _, _, head = self.completed()
        self.git(self.repo, "merge", "--no-ff", "--no-edit", head)
        self.assertIssue("team_lanes_already_integrated", self.store.gate,
                         actor=self.actor, lane_id="L1")

    def test_branch_drift_after_completion_blocks_gate(self):
        path, _, _ = self.completed()
        self.commit(path, "L1/extra.txt", "drift\n")
        self.assertIssue("team_lanes_branch_drift", self.store.gate,
                         actor=self.actor, lane_id="L1")

    def test_changed_branch_binding_blocks_gate(self):
        path, _, _ = self.completed()
        self.git(path, "switch", "-c", "other-branch")
        self.assertIssue("team_lanes_branch_drift", self.store.gate,
                         actor=self.actor, lane_id="L1")

    def test_actual_driver_overlap_blocks_gate(self):
        self.completed()
        self.commit(self.repo, "L1/driver.txt", "overlap\n")
        self.assertIssue("team_lanes_integration_overlap", self.store.gate,
                         actor=self.actor, lane_id="L1")

    def test_staged_and_untracked_files_block_integration(self):
        path, _, _ = self.completed()
        for target in (path, self.repo):
            with self.subTest(target=target):
                dirty = target / "untracked.txt"
                dirty.write_text("dirty\n")
                self.assertIssue("team_lanes_dirty_worktree", self.store.gate,
                                 actor=self.actor, lane_id="L1")
                self.git(target, "add", "untracked.txt")
                self.assertIssue("team_lanes_dirty_worktree", self.store.gate,
                                 actor=self.actor, lane_id="L1")
                self.git(target, "reset", "HEAD", "--", "untracked.txt")
                dirty.unlink()

    def test_ownership_checks_history_even_when_outside_edit_is_reverted(self):
        path, worker = self.register()
        self.store.start(actor=self.actor, lane_id="L1", worker=worker)
        self.commit(path, "README.md", "outside\n")
        self.commit(path, "README.md", "base\n")
        head = self.commit(path, "L1/result.txt", "owned\n")
        self.assertIssue("team_lanes_ownership_violation", self.store.complete,
                         actor=self.actor, lane_id="L1", worker=worker, result_head=head)

    def test_reservation_survives_restart_and_requires_explicit_reconciliation(self):
        self.completed()
        self.reserve()
        restarted = tl.LaneStore(self.path)
        self.assertEqual(restarted.status()["integrating"], ["L1"])
        self.assertFalse(restarted.status()["all_terminal"])
        self.assertIssue("team_lanes_integration_state", restarted.integrate,
                         actor=self.actor, lane_id="L1")
        state = restarted.reconcile(actor=self.actor, lane_id="L1", outcome="not-applied")
        self.assertEqual(state["completed"], ["L1"])
        self.assertTrue(restarted.integrate(actor=self.actor, lane_id="L1")["all_integrated"])

    def test_unrelated_driver_commit_after_reservation_can_retry_once(self):
        _, _, head = self.completed()
        self.reserve()
        tip = self.commit(self.repo, "elsewhere.txt", "independent\n")
        store = tl.LaneStore(self.path)
        result = store.reconcile(actor=self.actor, lane_id="L1", outcome="not-applied")
        self.assertEqual(result["completed"], ["L1"])
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), tip)
        store.integrate(actor=self.actor, lane_id="L1")
        self.assertEqual(self.git(self.repo, "show", "-s", "--format=%P"), tip + " " + head)
        self.assertIssue("team_lanes_integration_state", store.integrate, actor=self.actor, lane_id="L1")

    def interrupt_merge(self, check_pending=False):
        self.completed()
        tip = self.git(self.repo, "rev-parse", "HEAD")
        original_log = self.git(self.repo, "reflog", "show", "--format=%H", "feature/team")
        run = subprocess.run
        children = []

        def lose_parent(command, **kwargs):
            if command[3:4] != ["merge"]:
                return run(command, **kwargs)
            # Hold the child before Git takes an index lock. The caller drops
            # its SQLite connection while this process still owns the merge.
            child = subprocess.Popen(
                [sys.executable, "-c", "import os,sys; sys.stdin.read(1); os.execvp('git',sys.argv[1:])",
                 *command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            children.append(child)
            raise RuntimeError("launcher exited")

        with patch.object(subprocess, "run", lose_parent), self.assertRaisesRegex(RuntimeError, "launcher"):
            self.store.integrate(actor=self.actor, lane_id="L1")
        store = tl.LaneStore(self.path)
        child, = children
        try:
            if check_pending:
                self.assertIsNone(child.poll())
                self.assertIssue("team_lanes_reconcile_ambiguous", store.reconcile,
                                 actor=self.actor, lane_id="L1", outcome="not-applied")
        finally:
            _, error = child.communicate(b"x", timeout=30)
            self.assertEqual(child.returncode, 0, error)
        return store, tip, original_log

    def test_pending_merge_child_keeps_reservation_until_exact_integration(self):
        store, _, _ = self.interrupt_merge(check_pending=True)
        self.assertTrue(store.reconcile(actor=self.actor, lane_id="L1", outcome="integrated")["all_integrated"])

    def test_reset_and_expiry_after_merge_do_not_authorize_replay(self):
        store, tip, original_log = self.interrupt_merge()
        self.git(self.repo, "reset", "--hard", tip)
        self.git(self.repo, "reflog", "expire", "--expire-unreachable=now", "refs/heads/feature/team")
        self.assertEqual(self.git(self.repo, "reflog", "show", "--format=%H", "feature/team"), original_log)
        self.commit(self.repo, "other", "separate change\n")
        self.assertIssue("team_lanes_reconcile_ambiguous", store.reconcile,
                         actor=self.actor, lane_id="L1", outcome="not-applied")
        self.assertEqual(store.status()["integrating"], ["L1"])

    def test_reservation_keeps_ambiguous_reflog_and_overlapping_history_blocked(self):
        _, _, head = self.completed()
        self.reserve()
        before = self.git(self.repo, "rev-parse", "HEAD")
        self.commit(self.repo, "L1/driver.txt", "owned\n")
        self.git(self.repo, "revert", "--no-edit", "HEAD")
        self.assertIssue("team_lanes_reconcile_ambiguous", self.store.reconcile,
                         actor=self.actor, lane_id="L1", outcome="not-applied")
        self.git(self.repo, "merge", "--no-ff", "--no-edit", head)
        self.git(self.repo, "reset", "--hard", before)
        self.assertIssue("team_lanes_reconcile_ambiguous", self.store.reconcile,
                         actor=self.actor, lane_id="L1", outcome="not-applied")
        self.assertEqual(self.store.status()["integrating"], ["L1"])

    def test_unlinked_writer_and_host_lease_cannot_review_their_own_run(self):
        from cobbler_runtime.leases import LeaseStore, WriterLease, LeaseState
        from cobbler_runtime.teams import reviewer_check

        self.write_session()
        path, worker = self.register()
        state = json.loads(self.session_path.read_text())
        writer = {"session_id": worker["session"], "kind": worker["kind"], "model": worker["model"]}
        lease = WriterLease(lease_id="lease", session_id="lease-writer", adapter="grok-build",
                            host_checkout=str(self.repo), worker_checkout=str(path),
                            base_head=self.git(self.repo, "rev-parse", "HEAD"),
                            profile="grok-build-write", state=LeaseState.CLOSED)
        LeaseStore(self.repo).save(lease)
        for sid in (worker["session"], lease.session_id):
            with self.subTest(sid=sid):
                self.assertIssue("team_reviewer_contributor", reviewer_check,
                                 session=state, reviewer=dict(writer, session_id=sid))
        self.assertTrue(reviewer_check(state, dict(writer, session_id="fresh"))["independent"])

        from cobbler_runtime.landing_receipts import checked_review
        solo = {k: v for k, v in state.items() if k != "team"}
        head = self.git(self.repo, "rev-parse", "HEAD")
        artifact = self.root / "review.md"
        artifact.write_text(f"PASS @ {head}\n")
        review = {"head": head, "artifact": str(artifact), "clean": True,
                  "identity": dict(writer, session_id="fresh")}
        receipt = checked_review(solo, review, head, new=True)
        self.assertEqual(checked_review(solo, receipt, head), receipt)
        for sid in (worker["session"], lease.session_id):
            with self.subTest(solo_writer=sid):
                self.assertIssue("team_reviewer_contributor", checked_review, session=solo, head=head,
                                 review=dict(review, identity=dict(writer, session_id=sid)), new=True)

    def test_reservation_blocks_other_integrations(self):
        self.completed()
        self.completed("L2")
        self.reserve()
        self.assertIssue("team_lanes_integration_pending", self.store.integrate,
                         actor=self.actor, lane_id="L2")

    def test_driver_branch_is_rechecked_after_reservation(self):
        self.completed()
        original = self.store._save

        def change_branch(db, state):
            original(db, state)
            if state["lanes"]["L1"]["status"] == "integrating":
                self.git(self.repo, "switch", "-c", "wrong-branch")

        with patch.object(self.store, "_save", side_effect=change_branch):
            self.assertIssue("team_lanes_branch_drift", self.store.integrate,
                             actor=self.actor, lane_id="L1")
        self.assertEqual(self.store.status()["integrating"], ["L1"])
        self.assertFalse((self.repo / "L1/result.txt").exists())

    def test_reconcile_adopts_only_reserved_parents_and_tree(self):
        _, _, head = self.completed()
        self.reserve()
        self.git(self.repo, "merge", "--no-ff", "--no-edit", head)
        state = tl.LaneStore(self.path).reconcile(actor=self.actor, lane_id="L1", outcome="integrated")
        self.assertTrue(state["all_integrated"])

    def test_reconcile_rejects_ambiguous_modified_merge(self):
        _, _, head = self.completed()
        self.reserve()
        self.git(self.repo, "merge", "--no-ff", "--no-edit", head)
        self.commit(self.repo, "unrelated.txt", "later\n")
        for outcome in ("integrated", "not-applied"):
            self.assertIssue("team_lanes_reconcile_ambiguous", self.store.reconcile,
                             actor=self.actor, lane_id="L1", outcome=outcome)
        self.assertEqual(self.store.status()["integrating"], ["L1"])

    def test_reconcile_proves_the_result_without_the_writer_worktree(self):
        changes = {
            "removed": lambda path: self.git(self.repo, "worktree", "remove", "--force", str(path)),
            "dirty": lambda path: (path / "scratch.txt").write_text("scratch\n"),
            "switched": lambda path: self.git(path, "switch", "-q", "-c", "next/" + path.name),
        }
        expected = {"integrated": "integrated", "not-applied": "completed"}
        cases = [(outcome, change) for outcome in expected for change in changes]
        for number, (outcome, change) in enumerate(cases, start=1):
            lid = f"L{number}"
            with self.subTest(outcome=outcome, writer=change):
                # One ledger per case, so a stuck reservation cannot block the next case.
                self.store = tl.LaneStore(self.root / (lid + ".sqlite"))
                self.store.initialize(repo=self.repo, run_id=lid, driver=self.actor)
                path, _, head = self.completed(lid)
                self.reserve(lid)
                if outcome == "integrated":
                    self.git(self.repo, "merge", "--no-ff", "--no-edit", head)
                changes[change](path)
                state = self.store.reconcile(actor=self.actor, lane_id=lid, outcome=outcome)
                self.assertEqual(state["lanes"][lid]["status"], expected[outcome])

    def test_cli_reconcile_names_the_reserved_merge_after_the_driver_commits_again(self):
        self.link_session()
        _, _, head = self.completed()
        self.reserve()
        self.git(self.repo, "merge", "--no-ff", "--no-edit", head)
        merge = self.git(self.repo, "rev-parse", "HEAD")
        # A later driver edit to a lane path is normal after integration.
        tip = self.commit(self.repo, "L1/driver.txt", "later\n")
        parser = argparse.ArgumentParser()
        tl.add_parser(parser.add_subparsers())
        args = parser.parse_args(["team-lanes", "reconcile", "--state", str(self.path),
                                  "--actor-session", self.actor["session"], "--actor-kind", self.actor["kind"],
                                  "--actor-model", self.actor["model"], "--lane", "L1",
                                  "--outcome", "integrated", "--merged-head", merge])
        output = io.StringIO()
        with redirect_stdout(output):
            code = args.func(args)
        self.assertEqual(code, 0, output.getvalue())
        lane = json.loads(output.getvalue())["result"]["lanes"]["L1"]
        self.assertEqual((lane["status"], lane["integration"]["merged_head"]), ("integrated", merge))
        tl.readiness_check(json.loads(self.session_path.read_text()), tip)

    def test_merged_head_must_be_the_reserved_merge_on_the_driver_branch(self):
        self.completed()
        self.reserve()
        reservation = self.store.status()["lanes"]["L1"]["integration"]
        driver, lane, tree = (reservation[key] for key in ("driver_head", "lane_head", "expected_tree"))

        def commit(tree, *parents):
            return self.git(self.repo, "commit-tree", "-m", "Candidate",
                            *(arg for parent in parents for arg in ("-p", parent)), tree)

        other_tree = commit(self.git(self.repo, "rev-parse", driver + "^{tree}"), driver, lane)
        other_parents = commit(tree, other_tree)
        second_parent_only = commit(tree, driver, lane)
        self.git(self.repo, "merge", "-q", "--ff-only", commit(tree, other_parents, second_parent_only))
        for name, candidate in (("other tree", other_tree), ("other parents", other_parents),
                                ("second parent only", second_parent_only)):
            with self.subTest(candidate=name):
                self.assertIssue("team_lanes_reconcile_ambiguous", self.store.reconcile, actor=self.actor,
                                 lane_id="L1", outcome="integrated", merged_head=candidate)
        self.assertEqual(self.store.status()["integrating"], ["L1"])

    def test_driver_required_for_state_mutations(self):
        self.completed()
        self.assertIssue("team_lanes_driver_required", self.store.integrate,
                         actor=self.worker, lane_id="L1")

    def test_protected_main_cannot_be_driver(self):
        self.git(self.repo, "switch", "-c", "main")
        self.assertIssue("team_lanes_protected_branch", tl.LaneStore(self.root / "other.sqlite").initialize,
                         repo=self.repo, run_id="bad", driver=self.actor)

    def test_configured_default_branch_cannot_be_driver(self):
        self.git(self.repo, "config", "init.defaultBranch", "trunk")
        self.git(self.repo, "switch", "-c", "trunk")
        self.assertIssue("team_lanes_protected_branch", tl.LaneStore(self.root / "other.sqlite").initialize,
                         repo=self.repo, run_id="bad", driver=self.actor)

    def test_existing_database_cannot_be_reinitialized(self):
        self.assertIssue("team_lanes_already_initialized", self.store.initialize,
                         repo=self.repo, run_id="other", driver=self.actor)
        self.assertEqual(self.store.status()["run_id"], "run-one")

    def test_hot_rollback_journal_copy_reads_its_pre_crash_state(self):
        self.register()
        # A writer that crashed inside a transaction leaves a hot journal.
        # Copying the files while the transaction is open reproduces that.
        writer = sqlite3.connect(str(self.path), isolation_level=None)
        writer.execute("PRAGMA journal_mode=DELETE")
        writer.execute("PRAGMA cache_size=1")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("CREATE TABLE filler(x BLOB)")
        for _ in range(200):
            writer.execute("INSERT INTO filler VALUES (randomblob(4096))")
        journal = Path(str(self.path) + "-journal")
        self.assertTrue(journal.exists(), "The writer produced no rollback journal.")
        copies = {}
        for name in ("status", "control"):
            copies[name] = self.root / (name + ".sqlite")
            shutil.copyfile(self.path, copies[name])
            shutil.copyfile(journal, str(copies[name]) + "-journal")
        writer.execute("ROLLBACK")
        writer.close()
        # The control shows that a read-write open rolls the same journal back.
        healer = sqlite3.connect(str(copies["control"]))
        healer.execute("SELECT count(*) FROM run").fetchone()
        healer.close()
        for name, copy in copies.items():
            with self.subTest(copy=name):
                try:
                    pending = tl.LaneStore(copy).status()["pending"]
                except sqlite3.Error as exc:
                    self.fail(f"SQLite {sqlite3.sqlite_version}: {type(exc).__name__}: {exc}")
                self.assertEqual(pending, ["L1"], f"SQLite {sqlite3.sqlite_version}")

    def test_refused_linked_init_leaves_a_path_that_init_can_reuse(self):
        self.write_session(run_id="other-run")
        unlinked, linked = (tl.LaneStore(self.root / name) for name in ("unlinked.sqlite", "relinked.sqlite"))
        for store in (unlinked, linked):
            self.assertIssue("team_lanes_session_mismatch", store.initialize, repo=self.repo,
                             run_id="run-one", driver=self.actor, session_path=self.session_path)
            self.assertIssue("team_lanes_state_missing", store.status)
        self.assertEqual(unlinked.initialize(repo=self.repo, run_id="run-one", driver=self.actor)["run_id"], "run-one")
        self.write_session()
        state = linked.initialize(repo=self.repo, run_id="run-one", driver=self.actor, session_path=self.session_path)
        self.assertEqual(state["session_path"], str(self.session_path))
        damaged = self.root / "damaged.sqlite"
        damaged.write_bytes(b"not a lane ledger\n" * 64)
        with self.assertRaises(sqlite3.DatabaseError):
            tl.LaneStore(damaged).status()

    def test_cancel_pending_retains_failure_reason(self):
        self.register()
        state = self.store.stop(actor=self.actor, lane_id="L1", reason="User cancelled", cancelled=True)
        self.assertTrue(state["all_terminal"])
        self.assertFalse(state["all_integrated"])
        self.assertEqual(state["lanes"]["L1"]["reason"], "User cancelled")

    def test_resent_terminal_request_returns_the_committed_state(self):
        committed = []
        real_connect = sqlite3.connect

        class Connection(sqlite3.Connection):
            def commit(self):
                super().commit()
                committed.append(True)

        def locked_after_commit(*args, **kwargs):
            if committed:
                raise sqlite3.OperationalError("database is locked")
            return real_connect(*args, factory=Connection, **kwargs)

        def once(call, **kwargs):
            # Any transaction after the change commits fails, as under lock contention.
            committed.clear()
            with patch.object(sqlite3, "connect", locked_after_commit):
                return call(**kwargs)

        def resend(store, call, **kwargs):
            before = store.status()
            self.assertEqual(call(**kwargs), before)
            self.assertEqual(store.status(), before)

        with self.subTest(verb="complete"):
            path, worker = once(self.register, lid="L1")
            once(self.store.start, actor=self.actor, lane_id="L1", worker=worker)
            head = self.commit(path, "L1/result.txt", "done\n")
            request = {"actor": self.actor, "lane_id": "L1", "worker": worker, "result_head": head}
            self.assertEqual(once(self.store.complete, **request)["completed"], ["L1"])
            resend(self.store, self.store.complete, **request)
            self.assertIssue("team_lanes_identity_mismatch", self.store.complete,
                             **{**request, "worker": {**worker, "model": "other"}})
            self.assertIssue("team_lanes_transition_invalid", self.store.complete,
                             **{**request, "result_head": self.git(path, "rev-parse", "HEAD~1")})
        for verb, lid, cancelled in (("fail", "L2", False), ("cancel", "L3", True)):
            with self.subTest(verb=verb):
                once(self.register, lid=lid)
                request = {"actor": self.actor, "lane_id": lid, "cancelled": cancelled}
                self.assertEqual(once(self.store.stop, reason="First report", **request)["lanes"][lid]["reason"],
                                 "First report")
                resend(self.store, self.store.stop, reason="Second report", **request)
        with self.subTest(verb="abandon"):
            empty = tl.LaneStore(self.root / "empty.sqlite")
            once(empty.initialize, repo=self.repo, run_id="run-two", driver=self.actor)
            self.assertTrue(once(empty.abandon, actor=self.actor, reason="First report")["ready"])
            resend(empty, empty.abandon, actor=self.actor, reason="Second report")
            self.assertEqual(empty.status()["disposition"]["reason"], "First report")

    def test_linked_session_records_all_writer_contributors_before_launch(self):
        self.link_session()
        _, worker = self.register()
        session = json.loads(self.session_path.read_text())
        self.assertEqual(session["team_lanes"], {"state_path": str(self.path), "run_id": "run-one"})
        self.assertIn({"session_id": worker["session"], "kind": worker["kind"],
                       "model": worker["model"], "role": "implementer"}, session["team"]["contributors"])

    def test_linked_readiness_uses_real_integration_and_blocks_pending(self):
        self.link_session()
        self.completed()
        session = json.loads(self.session_path.read_text())
        self.assertIssue("team_lanes_not_ready", tl.readiness_check,
                         session=session, head=self.git(self.repo, "rev-parse", "HEAD"))
        self.store.integrate(actor=self.actor, lane_id="L1")
        tl.readiness_check(session, self.git(self.repo, "rev-parse", "HEAD"))
        self.register("L2")
        session = json.loads(self.session_path.read_text())
        self.assertIssue("team_lanes_not_ready", tl.readiness_check,
                         session=session, head=self.git(self.repo, "rev-parse", "HEAD"))

    def test_integrated_readiness_survives_writer_cleanup_and_branch_reuse(self):
        self.link_session()
        path, _, _ = self.completed()
        self.store.integrate(actor=self.actor, lane_id="L1")
        session = json.loads(self.session_path.read_text())
        head = self.git(self.repo, "rev-parse", "HEAD")
        self.commit(path, "L1/later.txt", "new work\n")
        tl.readiness_check(session, head)
        self.git(self.repo, "worktree", "remove", str(path))
        self.git(self.repo, "branch", "-D", "writer/L1")
        tl.readiness_check(session, head)

    def test_linked_readiness_rejects_removed_contributor(self):
        self.link_session()
        self.completed()
        self.store.integrate(actor=self.actor, lane_id="L1")
        session = json.loads(self.session_path.read_text())
        session["team"]["contributors"] = session["team"]["contributors"][:1]
        self.assertIssue("team_lanes_contributor_missing", tl.readiness_check,
                         session=session, head=self.git(self.repo, "rev-parse", "HEAD"))
        self.session_path.write_text(json.dumps(session))
        self.assertIssue("team_lanes_contributor_missing", tl.readiness_check,
                         session=session, head=self.git(self.repo, "rev-parse", "HEAD"))

    def test_landing_check_reports_an_unreadable_lane_ledger(self):
        self.link_session()
        # The strict landing check reads only a session that HEAD tracks.
        self.git(self.repo, "add", "-f", str(self.session_path))
        self.git(self.repo, "commit", "-m", "Track the session")
        self.path.write_bytes(b"not a lane ledger\n" * 64)
        import elves_landing_check as landing
        report = landing.run_checks(landing.parse_args(
            ["--session", str(self.session_path), "--repo-root", str(self.repo)]))
        self.assertIn("team_lanes_storage_failed", [finding.code for finding in report.errors])

    def test_failed_lane_requires_explicit_resolution_before_readiness(self):
        self.link_session()
        self.register()
        self.store.stop(actor=self.actor, lane_id="L1", reason="Worker failed")
        session = json.loads(self.session_path.read_text())
        self.assertIssue("team_lanes_not_ready", tl.readiness_check,
                         session=session, head=self.git(self.repo, "rev-parse", "HEAD"))
        state = self.store.stop(actor=self.actor, lane_id="L1", reason="User cancelled this item", cancelled=True)
        self.assertEqual(state["lanes"]["L1"]["reason"], "User cancelled this item")
        tl.readiness_check(session, self.git(self.repo, "rev-parse", "HEAD"))

    def test_lane_write_preserves_ambiguous_session_for_recovery(self):
        self.link_session()
        original = self.session_path.read_text()
        bad = '{"usage_observed":1,"usage_observed":2,' + original.lstrip()[1:]
        self.session_path.write_text(bad)
        self.assertIssue("team_input_invalid", self.register)
        self.assertEqual(self.session_path.read_text(), bad)

    def test_linked_session_identity_drift_blocks_mutations(self):
        self.link_session()
        _, worker = self.register()
        session = json.loads(self.session_path.read_text())
        session["team"]["driver"]["model"] = "different"
        self.session_path.write_text(json.dumps(session))
        self.assertIssue("team_lanes_identity_mismatch", self.store.start,
                         actor=self.actor, lane_id="L1", worker=worker)

    def test_standalone_readiness_remains_neutral(self):
        tl.readiness_check({"run_id": "standalone"}, "not-needed")

    def test_empty_linked_ledger_requires_explicit_abandonment(self):
        session = self.link_session()
        self.assertFalse(self.store.status()["all_terminal"])
        head = self.git(self.repo, "rev-parse", "HEAD")
        self.assertIssue("team_lanes_not_ready", tl.readiness_check, session=session, head=head)
        self.assertIssue("team_lanes_reason_required", self.store.abandon, actor=self.actor, reason="")
        result = self.store.abandon(actor=self.actor, reason="Driver chose the serial path")
        self.assertTrue(result["ready"])
        self.assertTrue(result["all_terminal"])
        self.assertFalse(result["all_integrated"])
        tl.readiness_check(session, head)
        self.assertEqual(tl.LaneStore(self.path).status()["disposition"]["reason"], "Driver chose the serial path")
        with self.assertRaises(ValidationIssue) as caught:
            self.register()
        self.assertEqual(caught.exception.code, "team_lanes_run_abandoned")

    def test_abandon_cannot_hide_registered_writers(self):
        self.register()
        self.assertIssue("team_lanes_abandon_invalid", self.store.abandon,
                         actor=self.actor, reason="Switch to serial")

    def test_public_cli_abandons_empty_ledger(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/cobbler_agents.py"), "team-lanes", "abandon",
             "--state", str(self.path), "--actor-session", self.actor["session"],
             "--actor-kind", self.actor["kind"], "--actor-model", self.actor["model"],
             "--reason", "Use the serial driver"], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["result"]["ready"])

    def test_linked_session_must_stay_inside_worktree_without_symlinks(self):
        self.link_session()
        outside = self.root / "outside-session.json"
        original = self.session_path.read_text()
        outside.write_text(original)
        candidates = [outside]
        linked = self.session_path.parent / "linked.json"
        linked.symlink_to(outside)
        candidates.append(linked)
        directory = self.session_path.parent / "linked-dir"
        directory.symlink_to(self.root, target_is_directory=True)
        candidates.append(directory / "outside-session.json")
        for index, candidate in enumerate(candidates):
            with self.subTest(path=candidate):
                self.assertIssue("team_lanes_session_path", tl.LaneStore(self.root / f"bad-{index}.sqlite").initialize,
                                 repo=self.repo, run_id="run-one", driver=self.actor, session_path=candidate)
        self.assertEqual(outside.read_text(), original)

    def test_usage_waits_for_helper_and_grant_and_cannot_restore_review(self):
        from concurrent.futures import ThreadPoolExecutor, TimeoutError
        from threading import Event
        from cobbler_runtime import teams, usage_ledger
        import elves_landing_check as landing

        session = self.link_session()
        self.store.abandon(actor=self.actor, reason="Only a helper contributes")
        session["team"]["review"] = {"clean": True}
        self.session_path.write_text(json.dumps(session))
        task = self.root / "helper.json"
        task.write_text(json.dumps({"task_id": "inspect", "task": "Check input", "role": "critic",
                                    "identity": {"session_id": "other", "kind": "codex", "model": "m"}}))
        started = Event()

        def observe():
            started.set()
            alternate = self.session_path.with_name("SESSION.JSON")
            usage_ledger.write_session_block(alternate if alternate.exists() else self.session_path, {"n": 1})

        with ThreadPoolExecutor(1) as pool:
            with teams.session_lock(self.session_path):
                pending = pool.submit(observe)
                self.assertTrue(started.wait(5))
                with self.assertRaises(TimeoutError):
                    pending.result(timeout=0.2)
                args = argparse.Namespace(team_action="add-helper", session=str(self.session_path),
                                          input=str(task), max_helpers=2, repo_root=str(self.repo))
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(teams.run(args), 0)
                landing._grant_session_driver_authorization(self.session_path, "land-pr")
            pending.result(timeout=5)
        saved = json.loads(self.session_path.read_text())
        self.assertEqual(saved["usage_observed"], {"n": 1})
        self.assertTrue(saved["landing"]["driver_authorized"])
        self.assertNotIn("review", saved["team"])
        with self.assertRaises(ValidationIssue) as error:
            teams.readiness_check(saved, self.git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(error.exception.code, "team_helpers_pending")

    def test_linked_transactions_share_reentrant_canonical_session_lock(self):
        from cobbler_runtime.teams import session_lock
        self.link_session()
        with session_lock(self.session_path):
            self.register()
            self.assertEqual(self.store.status()["pending"], ["L1"])

    def test_lane_registration_waits_for_team_session_writer_and_retains_both_contributors(self):
        self.link_session()
        worker_path = self.root / "L1"
        self.git(self.repo, "worktree", "add", "-b", "writer/L1", str(worker_path))
        ready = self.root / "session-lock-held"
        release = self.root / "release-session-lock"
        attempted = self.root / "writer-lock-requested"
        helper_script = '''import json, sys, time
from pathlib import Path
from cobbler_runtime.teams import contributor, session_lock
from cobbler_runtime.storage import atomic_write_json
session_path, ready, release = map(Path, sys.argv[1:])
with session_lock(session_path):
    session = json.loads(session_path.read_text())
    ready.write_text("locked")
    deadline = time.monotonic() + 15
    while not release.exists():
        if time.monotonic() > deadline:
            raise RuntimeError("Test release did not arrive")
        time.sleep(0.01)
    contributor(session, {"session_id":"brainstorm-helper", "kind":"grok", "model":"model-c"}, "proposer")
    atomic_write_json(session_path, session)
'''
        writer_script = '''import sys
from pathlib import Path
from contextlib import contextmanager
from cobbler_runtime import teams
from cobbler_agents import main
original = teams.session_lock
@contextmanager
def traced_lock(path):
    Path(sys.argv[1]).write_text("requested")
    with original(path):
        yield
teams.session_lock = traced_lock
raise SystemExit(main(sys.argv[2:]))
'''
        env = {**os.environ, "PYTHONPATH": str(ROOT / "scripts")}
        helper = subprocess.Popen([sys.executable, "-c", helper_script, str(self.session_path), str(ready), str(release)],
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        writer = None
        try:
            import time
            deadline = time.monotonic() + 10
            while not ready.exists() and time.monotonic() < deadline and helper.poll() is None:
                time.sleep(0.01)
            self.assertTrue(ready.exists())
            writer = subprocess.Popen(
                [sys.executable, "-c", writer_script, str(attempted), "team-lanes", "register",
                 "--state", str(self.path), "--actor-session", self.actor["session"],
                 "--actor-kind", self.actor["kind"], "--actor-model", self.actor["model"],
                 "--lane", "L1", "--worktree", str(worker_path), "--branch", "writer/L1",
                 "--session", "writer-L1", "--kind", "claude", "--model", "model-b", "--owns", "src/"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
            # Prove the writer waits on the canonical lock instead of reading
            # and overwriting the helper's in-flight JSON session update.
            deadline = time.monotonic() + 10
            while not attempted.exists() and time.monotonic() < deadline and writer.poll() is None:
                time.sleep(0.01)
            self.assertTrue(attempted.exists(), "Lane CLI did not enter the canonical session lock")
            with self.assertRaises(subprocess.TimeoutExpired):
                writer.communicate(timeout=0.1)
            release.write_text("release")
            helper_output = helper.communicate(timeout=15)
            writer_output = writer.communicate(timeout=15)
            self.assertEqual(helper.returncode, 0, helper_output)
            self.assertEqual(writer.returncode, 0, writer_output)
            contributors = json.loads(self.session_path.read_text())["team"]["contributors"]
            self.assertEqual({row["session_id"] for row in contributors},
                             {self.actor["session"], "brainstorm-helper", "writer-L1"})
        finally:
            release.touch()
            for process in (helper, writer):
                if process is not None and process.poll() is None:
                    process.kill()
                    process.communicate()

    def test_parser_and_error_envelopes(self):
        parser = argparse.ArgumentParser()
        tl.add_parser(parser.add_subparsers())
        args = parser.parse_args(["team-lanes", "status", "--state", str(self.path), "--json"])
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(args.func(args), 0)
        self.assertEqual(json.loads(output.getvalue())["result"]["run_id"], "run-one")
        args.state = self.root / "absent.sqlite"
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(args.func(args), 1)
        self.assertEqual(json.loads(output.getvalue())["issues"][0]["code"], "team_lanes_state_missing")

    def test_public_cli(self):
        result = subprocess.run([sys.executable, str(ROOT / "scripts/cobbler_agents.py"),
                                 "team-lanes", "status", "--state", str(self.path), "--json"],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["result"]["run_id"], "run-one")

    def test_database_serializes_competing_ownership_registration(self):
        processes = []
        for lid in ("L1", "L2"):
            path = self.root / lid
            branch = "writer/" + lid
            self.git(self.repo, "worktree", "add", "-b", branch, str(path))
            processes.append(subprocess.Popen(
                [sys.executable, str(ROOT / "scripts/cobbler_agents.py"), "team-lanes", "register",
                 "--state", str(self.path), "--actor-session", self.actor["session"],
                 "--actor-kind", self.actor["kind"], "--actor-model", self.actor["model"],
                 "--lane", lid, "--worktree", str(path), "--branch", branch,
                 "--session", "writer-" + lid, "--kind", "claude", "--model", "model-b", "--owns", "src/"],
                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        try:
            results = [process.communicate(timeout=30) for process in processes]
            self.assertEqual(sorted(process.returncode for process in processes), [0, 1], results)
            payloads = [json.loads(result[0]) for result in results]
            failure = next(payload for payload in payloads if not payload["ok"])
            self.assertEqual(failure["issues"][0]["code"], "parallel_lanes_surface_overlap")
            self.assertEqual(len(self.store.status()["lanes"]), 1)
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.communicate()


if __name__ == "__main__":
    unittest.main()
