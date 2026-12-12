"""Persistent driver-owned writer lanes. Dispatch remains the launch owner.

Identity fields are assertions made by the trusted driver, not authentication.
This helper grants no merge-to-main authority. It integrates only into the
registered feature branch, and never launches or resumes a worker.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from typing import Any, Callable, Iterator
import uuid

from .parallel_lanes import validate_lane_partition
from .schema import ValidationIssue

SCHEMA_VERSION = 1
TERMINAL = {"integrated", "failed", "cancelled"}
MAX_COMMITS = 256


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise ValidationIssue("team_lanes_" + code, message)


def identity(session: str, kind: str, model: str) -> dict[str, str]:
    result = {"session": session, "kind": kind, "model": model}
    _require(all(isinstance(v, str) and v.strip() == v and v for v in result.values()),
             "identity_invalid", "Session, kind, and exact model are required.")
    return result


def _git(path: str | Path, *args: str, codes: tuple[int, ...] = (0,),
         before_spawn: Callable[[], None] | None = None) -> str:
    if before_spawn is not None:
        before_spawn()
    try:
        result = subprocess.run(
            ["git", "-C", str(path), *args], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValidationIssue("team_lanes_git_failed", f"Git failed: {exc}") from exc
    _require(result.returncode in codes, "git_failed",
             result.stderr.decode("utf-8", "replace").strip()[:2000] or "Git failed.")
    _require(len(result.stdout) <= 4 * 1024 * 1024, "git_output_limit", "Git output exceeds the lane limit.")
    return result.stdout.decode("utf-8", "surrogateescape").rstrip("\n")


def _ancestor(path: str | Path, older: str, newer: str) -> bool:
    return _git(path, "merge-base", older, newer) == older


def _checkout(path: str | Path, branch: str, common: str | None = None,
              *, clean: bool = True) -> dict[str, str]:
    root = str(Path(path).resolve())
    _require(_git(root, "rev-parse", "--show-toplevel") == root,
             "worktree_invalid", "Use an exact worktree root.")
    _require(_git(root, "symbolic-ref", "--quiet", "--short", "HEAD") == branch,
             "branch_drift", "The worktree branch differs from the registered branch.")
    actual_common = str(Path(_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve())
    _require(common is None or actual_common == common, "repository_mismatch",
             "The lane worktree belongs to another repository.")
    if clean:
        _require(not _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all"),
                 "dirty_worktree", "The worktree has staged, unstaged, or untracked changes.")
    for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"):
        marker_path = _git(root, "rev-parse", "--git-path", marker)
        if not Path(marker_path).is_absolute():
            marker_path = str(Path(root) / marker_path)
        _require(not Path(marker_path).exists(), "git_operation_pending",
                 "Complete or abort the existing Git operation before proceeding.")
    return {"worktree": root, "branch": branch, "common": actual_common,
            "head": _git(root, "rev-parse", "HEAD")}


def _feature_branch(path: str | Path, branch: str) -> None:
    from .full_run import _protected_branch_names
    _git(path, "check-ref-format", "--branch", branch)
    protected = _protected_branch_names(Path(path)) | {"HEAD"}
    _require(branch not in protected, "protected_branch",
             "Writer integration requires an assigned feature branch.")


def _canonical_session(path: str | Path, worktree: str | Path) -> Path:
    from .storage import StorageError, guard_repo_path
    try:
        target = guard_repo_path(Path(worktree), Path(path))
    except StorageError as exc:
        raise ValidationIssue("team_lanes_session_path", str(exc)) from exc
    _require(target.is_file() and not target.is_symlink(), "session_path",
             "The canonical session must be a regular file inside the driver worktree.")
    return target


def _owned(path: str, surfaces: list[str]) -> bool:
    path = path.casefold()
    return any(path == s.casefold().rstrip("/") or
               path.startswith(s.casefold().rstrip("/") + "/") for s in surfaces)


def _driver_log(driver):
    # Commit ancestry alone cannot distinguish a missed merge from a merge
    # followed by a reset. Bind the entire pre-reservation branch reflog.
    return _git(driver["worktree"], "reflog", "show", "--format=%H",
                "refs/heads/" + driver["branch"]).splitlines()


def _log_digest(entries):
    return hashlib.sha256("\n".join(entries).encode("ascii")).hexdigest()


def _prove_unapplied(state, lane, head):
    driver, reservation = state["driver"], lane["integration"]
    repo, base = driver["worktree"], reservation["driver_head"]
    # A surviving child or an expired merge/reset pair can leave the old log
    # intact. Older reservations have no proof that dispatch never started.
    _require(reservation.get("merge_started") is False, "reconcile_ambiguous",
             "Git may have started. Preserve the reservation and prove the exact merge.")
    log = _driver_log(driver)
    reason = "Cannot prove an intact driver history without the reserved integration."
    _require(log and log[0] == head and reservation["lane_head"] == lane["result_head"]
             and _ancestor(repo, base, head) and not _ancestor(repo, lane["result_head"], head),
             "reconcile_ambiguous", reason)
    # Each new reflog entry must be one linear commit. Reject rewrites, merges,
    # missing log entries and even reverted edits to a reserved path.
    for index, commit in enumerate(log):
        if commit == base:
            _require(_log_digest(log[index:]) == reservation.get("driver_log_sha256"),
                     "reconcile_ambiguous", reason)
            break
        _require(index + 1 < len(log) and _git(repo, "show", "-s", "--format=%P", commit) == log[index+1],
                 "reconcile_ambiguous", reason)
        changed = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "--no-renames", "-r", "-z", commit)
        _require(not any(_owned(p, lane["owned_surfaces"]) for p in changed.split("\0") if p),
                 "reconcile_ambiguous", "A driver commit touched a reserved path.")
    else:
        _require(False, "reconcile_ambiguous", reason)
    LaneStore._dependencies(state, lane, head)
    _require(_git(repo, "rev-parse", "HEAD") == head, "reconcile_ambiguous", reason)


def writer_record(repo, run_id, session_id):
    # A standalone database may be outside the checkout. Keep its exclusions
    # with the driver even if that database or the writer disappears.
    git_dir = Path(_git(repo, "rev-parse", "--absolute-git-dir"))
    digest = hashlib.sha256(json.dumps([run_id, session_id]).encode()).hexdigest()
    return git_dir, git_dir / "elves" / "team-writers" / (digest + ".json")


def _has_run_table(connection: sqlite3.Connection) -> bool:
    # A refused init rolls back its CREATE TABLE and leaves an empty file. That
    # file holds no run, so it reads as missing. Damaged bytes still raise here.
    return connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run'").fetchone() is not None


class LaneStore:
    """One SQLite ledger per run, with durable integration reservations."""

    def __init__(self, path: str | Path):
        self.path = Path(path).absolute()

    @contextmanager
    def _transaction(self, *, create: bool = False, session_path: Path | None = None
                     ) -> Iterator[tuple[sqlite3.Connection, dict[str, Any] | None]]:
        _require(not self.path.is_symlink(), "state_invalid", "The lane database cannot be a symlink.")
        if session_path is None and self.path.is_file():
            # Read immutable lock-routing metadata and close this connection
            # before acquiring any lock. The write transaction rechecks it.
            # Read-write, because a read-only connection cannot roll back the hot
            # journal of a crashed writer. No create, so a vanished file is not
            # replaced with an empty database.
            probe = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=10)
            try:
                row = (probe.execute("SELECT payload FROM run WHERE singleton=1").fetchone()
                       if _has_run_table(probe) else None)
                metadata = json.loads(row[0]) if row else None
                if isinstance(metadata, dict) and metadata.get("session_path"):
                    _require(isinstance(metadata["session_path"], str) and
                             isinstance(metadata.get("driver"), dict) and
                             isinstance(metadata["driver"].get("worktree"), str),
                             "state_invalid", "The lane database has invalid session metadata.")
                    session_path = _canonical_session(metadata["session_path"], metadata["driver"]["worktree"])
            finally:
                probe.close()
        if session_path is not None:
            from .teams import session_lock
            lock = session_lock(session_path)
        else:
            lock = nullcontext()
        # One order everywhere, including teams.run -> readiness: canonical
        # session lock first, then lane database. session_lock is reentrant.
        with lock:
            with self._database_transaction(create=create) as (connection, state):
                _require(state is None or state.get("session_path") ==
                         (str(session_path) if session_path is not None else None),
                         "session_mismatch", "Lane session binding changed during lock acquisition.")
                yield connection, state

    @contextmanager
    def _database_transaction(self, *, create: bool = False) -> Iterator[tuple[sqlite3.Connection, dict[str, Any] | None]]:
        _require(not self.path.is_symlink(), "state_invalid", "The lane database cannot be a symlink.")
        _require(create or self.path.is_file(), "state_missing", "Initialize the lane database first.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path), timeout=10, isolation_level=None)
        try:
            os.chmod(self.path, 0o600)
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("BEGIN IMMEDIATE")
            if create:
                connection.execute("CREATE TABLE IF NOT EXISTS run (singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload TEXT NOT NULL)")
            else:
                _require(_has_run_table(connection), "state_missing", "Initialize the lane database first.")
            row = connection.execute("SELECT payload FROM run WHERE singleton=1").fetchone()
            state = json.loads(row[0]) if row else None
            _require(create or state is not None, "state_invalid", "The lane database has no run record.")
            if state is not None:
                _require(isinstance(state, dict) and state.get("version") == SCHEMA_VERSION,
                         "schema_version", "Unsupported lane database version.")
                _require(isinstance(state.get("driver"), dict) and isinstance(state.get("lanes"), dict)
                         and isinstance(state.get("run_id"), str),
                         "state_invalid", "The lane database has an invalid run record.")
                if "disposition" in state:
                    disposition = state["disposition"]
                    _require(isinstance(disposition, dict) and disposition.get("status") == "abandoned" and
                             isinstance(disposition.get("reason"), str) and bool(disposition["reason"].strip()) and
                             disposition.get("actor") == state["driver"].get("identity") and not state["lanes"],
                             "state_invalid", "The lane database has an invalid empty-run disposition.")
                for record in [state["driver"], *state["lanes"].values()]:
                    _require(isinstance(record, dict) and all(isinstance(record.get(key), str) and record[key]
                             for key in ("worktree", "branch", "common", "head")),
                             "state_invalid", "The lane database has an invalid checkout record.")
                    agent = record.get("identity")
                    _require(isinstance(agent, dict) and set(agent) == {"session", "kind", "model"},
                             "state_invalid", "The lane database has an invalid agent identity.")
                    identity(**agent)
                for lane_id, lane in state["lanes"].items():
                    _require(lane.get("id") == lane_id and lane.get("status") in
                             {"pending", "running", "completed", "failed", "cancelled", "integrating", "integrated"}
                             and isinstance(lane.get("base_head"), str)
                             and isinstance(lane.get("owned_surfaces"), list)
                             and all(isinstance(surface, str) and surface for surface in lane["owned_surfaces"])
                             and isinstance(lane.get("depends_on"), list)
                             and all(isinstance(dep, str) and dep in state["lanes"] for dep in lane["depends_on"])
                             and "result_head" in lane and "integration" in lane,
                             "state_invalid", "The lane database has an invalid lifecycle record.")
                    if lane["status"] in {"integrating", "integrated"}:
                        reservation = lane["integration"]
                        _require(isinstance(reservation, dict) and all(isinstance(reservation.get(key), str)
                                 for key in ("id", "driver_head", "lane_head", "expected_tree")) and
                                 (lane["status"] != "integrated" or isinstance(reservation.get("merged_head"), str)),
                                 "state_invalid", "The lane database has an invalid integration reservation.")
            yield connection, state
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _save(connection: sqlite3.Connection, state: dict[str, Any]) -> None:
        connection.execute("INSERT OR REPLACE INTO run(singleton,payload) VALUES(1,?)",
                           (json.dumps(state, sort_keys=True),))

    def _driver(self, state: dict[str, Any], actor: dict[str, str]) -> None:
        _require(actor == state["driver"]["identity"], "driver_required",
                 "Only the exact registered driver can change lane state.")
        self._session(state)

    def _session(self, state: dict[str, Any]) -> dict[str, Any] | None:
        if not state.get("session_path"):
            return None
        from .teams import read_json, team_block
        path = _canonical_session(state["session_path"], state["driver"]["worktree"])
        session = read_json(path)
        team = team_block(session)
        _require(session.get("run_id") == state["run_id"] and
                 session.get("team_lanes") == {"state_path": str(self.path), "run_id": state["run_id"]},
                 "session_mismatch", "The canonical session does not match this lane ledger.")
        registered = state["driver"]["identity"]
        _require(all(team["driver"].get(key) == value for key, value in
                     {"session_id": registered["session"], "kind": registered["kind"], "model": registered["model"]}.items()),
                 "identity_mismatch", "The canonical driver identity changed.")
        _require(str(Path(session.get("worktree_path", "")).resolve()) == state["driver"]["worktree"],
                 "worktree_invalid", "The canonical session worktree differs from the driver worktree.")
        _check_contributors(session, state)
        return session

    def _contributor(self, state: dict[str, Any], worker: dict[str, str]) -> None:
        session = self._session(state)
        if session is None:
            from .storage import atomic_write_json
            git_dir, record = writer_record(state["driver"]["worktree"], state["run_id"], worker["session"])
            atomic_write_json(record, {"run_id": state["run_id"], "identity": worker}, repo_root=git_dir)
            return
        from .teams import contributor, identity as team_identity
        from .teams import save_session
        agent = {"session_id": worker["session"], "kind": worker["kind"], "model": worker["model"]}
        for existing in session["team"]["contributors"]:
            if existing.get("session_id") == agent["session_id"]:
                _require(all(existing.get(key) == value for key, value in agent.items()),
                         "identity_mismatch", "The contributor route differs from its registered identity.")
                agent = team_identity(existing)
                break
        contributor(session, agent, "implementer")
        # Persist before the lane enters the ledger. A crash can leave an extra
        # excluded reviewer, but cannot omit the identity of a registered writer.
        save_session(Path(state["session_path"]), session, repo_root=Path(state["driver"]["worktree"]))

    @staticmethod
    def _lane(state: dict[str, Any], lane_id: str) -> dict[str, Any]:
        _require(lane_id in state["lanes"], "lane_unknown", "The lane is not registered.")
        return state["lanes"][lane_id]

    def initialize(self, *, repo: str | Path, run_id: str,
                   driver: dict[str, str], session_path: str | Path | None = None) -> dict[str, Any]:
        identity(**driver)
        _require(bool(run_id.strip()), "run_id_required", "A run ID is required.")
        if session_path is not None:
            session_path = _canonical_session(session_path, repo)
        branch = _git(repo, "symbolic-ref", "--short", "HEAD")
        _feature_branch(repo, branch)
        checkout = _checkout(repo, branch)
        with self._transaction(create=True, session_path=session_path) as (db, state):
            _require(state is None, "already_initialized", "A run already owns this lane database.")
            state = {"version": SCHEMA_VERSION, "run_id": run_id,
                     "driver": {**checkout, "identity": driver}, "lanes": {}}
            if session_path is not None:
                from .teams import read_json, team_block
                from .teams import save_session
                session = read_json(session_path)
                team = team_block(session)
                binding = {"state_path": str(self.path), "run_id": run_id}
                _require(session.get("run_id") == run_id and
                         session.get("team_lanes", binding) == binding,
                         "session_mismatch", "The canonical run ID or lane binding differs.")
                _require(all(team["driver"].get(key) == value for key, value in
                             {"session_id": driver["session"], "kind": driver["kind"], "model": driver["model"]}.items()),
                         "identity_mismatch", "Initialize lanes with the canonical team driver identity.")
                _require(str(Path(session.get("worktree_path", "")).resolve()) == checkout["worktree"],
                         "worktree_invalid", "The canonical session worktree differs from the driver worktree.")
                state["session_path"] = str(session_path)
                session["team_lanes"] = binding
                save_session(session_path, session, repo_root=Path(checkout["worktree"]))
            self._save(db, state)
            return self._status_payload(state)

    def register(self, *, actor: dict[str, str], lane_id: str, worktree: str | Path,
                 branch: str, worker: dict[str, str], owns: list[str],
                 depends_on: list[str] | None = None) -> dict[str, Any]:
        identity(**worker)
        with self._transaction() as (db, state):
            self._driver(state, actor)
            _require(not state.get("disposition"), "run_abandoned", "An abandoned lane ledger cannot register writers.")
            _require(lane_id not in state["lanes"], "lane_exists", "This lane is already registered.")
            _require(worker != actor and worker["session"] != actor["session"],
                     "recursive_helper", "A driver cannot register itself as a helper.")
            driver = state["driver"]
            _feature_branch(driver["worktree"], branch)
            checkout = _checkout(worktree, branch, driver["common"])
            _require(checkout["worktree"] != driver["worktree"] and branch != driver["branch"],
                     "worktree_shared", "Each writer needs a separate worktree and branch.")
            for lane in state["lanes"].values():
                _require(checkout["worktree"] != lane["worktree"] and branch != lane["branch"] and
                         worker["session"] != lane["identity"]["session"],
                         "identity_reused", "A writer worktree, branch, or session is already assigned.")
            depends_on = list(depends_on or [])
            _require(len(set(depends_on)) == len(depends_on) and
                     all(dep in state["lanes"] for dep in depends_on),
                     "dependency_unknown", "Dependencies must name earlier registered lanes once each.")
            for dep in depends_on:
                closed = state["lanes"][dep]["status"]
                _require(closed not in {"cancelled", "failed"}, "dependency_closed",
                         f"Lane {dep} is {closed} and can never integrate, so a lane that depends on it can never start.")
            for surface in owns:
                _require(bool(surface) and "\\" not in surface and not re.search(r"[\x00-\x1f*?\[\]]", surface) and
                         all(part.casefold() not in {"", ".", "..", ".git"} for part in surface.rstrip("/").split("/")),
                         "surface_invalid", "Owned surfaces must be literal repository-relative paths.")
            lane = {**checkout, "id": lane_id, "identity": worker, "owned_surfaces": owns,
                    "depends_on": depends_on, "batches": [lane_id], "status": "pending",
                    "base_head": checkout["head"], "result_head": None, "integration": None}
            issues = validate_lane_partition([*state["lanes"].values(), lane])
            if issues:
                raise issues[0]
            current_driver = _checkout(driver["worktree"], driver["branch"], driver["common"])
            _require(checkout["head"] == current_driver["head"], "base_mismatch",
                     "Register the lane at the current driver commit.")
            self._contributor(state, worker)
            state["lanes"][lane_id] = lane
            self._save(db, state)
            return self._status_payload(state)

    @staticmethod
    def _dependencies(state: dict[str, Any], lane: dict[str, Any], head: str) -> None:
        for dependency in lane["depends_on"]:
            dep = state["lanes"][dependency]
            _require(dep["status"] not in {"cancelled", "failed"}, "dependency_unmet",
                     f"Lane {dependency} is {dep['status']} and can never integrate, so lane {lane['id']} "
                     "can never start. Cancel this lane and register a replacement with new dependencies.")
            _require(dep["status"] == "integrated" and
                     _ancestor(state["driver"]["worktree"], dep["integration"]["merged_head"], head),
                     "dependency_unmet", f"Lane {dependency} must be integrated in the lane base first.")

    def start(self, *, actor: dict[str, str], lane_id: str,
              worker: dict[str, str]) -> dict[str, Any]:
        with self._transaction() as (db, state):
            self._driver(state, actor)
            lane = self._lane(state, lane_id)
            _require(lane["identity"] == worker, "identity_mismatch", "Resume requires the same session, kind, and model.")
            _require(lane["status"] in {"pending", "running"}, "transition_invalid", "Only pending or running lanes can start.")
            current = _checkout(lane["worktree"], lane["branch"], state["driver"]["common"],
                                clean=lane["status"] == "pending")
            if lane["status"] == "running":
                _require(_ancestor(lane["worktree"], lane["base_head"], current["head"]),
                         "branch_drift", "The running lane lost its registered base.")
                # This is an identity check, never a request to launch a second worker.
                return {"ok": True, "lane": lane, "resume_only": True, "launch_authorized": False}
            driver = state["driver"]
            driver_now = _checkout(driver["worktree"], driver["branch"], driver["common"])
            self._dependencies(state, lane, current["head"])
            _require(current["head"] == driver_now["head"] and
                     _ancestor(lane["worktree"], lane["base_head"], current["head"]),
                     "base_mismatch", "Bring the pending lane to the current driver commit before launch.")
            lane["base_head"] = current["head"]
            lane["status"] = "running"
            self._save(db, state)
            return self._status_payload(state)

    @staticmethod
    def _result(lane: dict[str, Any], common: str) -> tuple[str, list[str]]:
        current = _checkout(lane["worktree"], lane["branch"], common)
        head = current["head"]
        if lane["result_head"] is not None:
            _require(head == lane["result_head"], "branch_drift", "The completed lane commit changed.")
        return LaneStore._result_history(lane, lane["worktree"], head)

    @staticmethod
    def _result_history(lane: dict[str, Any], repo: str, head: str) -> tuple[str, list[str]]:
        base = lane["base_head"]
        _require(_ancestor(repo, base, head), "branch_drift", "The lane lost its registered base.")
        commits = _git(repo, "rev-list", "--reverse", f"{base}..{head}").splitlines()
        _require(0 < len(commits) <= MAX_COMMITS, "result_empty_or_large",
                 f"A writer result requires 1-{MAX_COMMITS} commits.")
        _require(not _git(repo, "rev-list", "--merges", f"{base}..{head}"),
                 "result_merge_commit", "Writer results must have linear history from their registered base.")
        touched: set[str] = set()
        for commit in commits:
            touched.update(p for p in _git(repo, "diff-tree", "--no-commit-id", "--name-only",
                                          "--no-renames", "-r", "-z", commit).split("\0") if p)
        _require(bool(touched) and all(_owned(p, lane["owned_surfaces"]) for p in touched),
                 "ownership_violation", "Writer history changed a path outside its assigned surfaces, or has no changes.")
        return head, sorted(touched)

    def complete(self, *, actor: dict[str, str], lane_id: str,
                 worker: dict[str, str], result_head: str) -> dict[str, Any]:
        with self._transaction() as (db, state):
            self._driver(state, actor)
            lane = self._lane(state, lane_id)
            _require(lane["identity"] == worker, "identity_mismatch", "Completion requires the exact worker identity.")
            # A resend after a lost reply finds its own committed result.
            if lane["status"] == "completed" and lane["result_head"] == result_head:
                return self._status_payload(state)
            _require(lane["status"] == "running", "transition_invalid", "Only running lanes can complete.")
            head, touched = self._result(lane, state["driver"]["common"])
            _require(head == result_head, "branch_drift", "Report the exact current writer commit.")
            lane.update(status="completed", result_head=head, touched_paths=touched)
            self._save(db, state)
            return self._status_payload(state)

    def stop(self, *, actor: dict[str, str], lane_id: str, reason: str,
             cancelled: bool = False) -> dict[str, Any]:
        _require(bool(reason.strip()), "reason_required", "A failure or cancellation reason is required.")
        with self._transaction() as (db, state):
            self._driver(state, actor)
            lane = self._lane(state, lane_id)
            target = "cancelled" if cancelled else "failed"
            # A resend keeps the first recorded reason.
            if lane["status"] == target:
                return self._status_payload(state)
            _require(lane["status"] in ({"pending", "running", "completed", "failed"} if cancelled else
                                        {"pending", "running", "completed"}),
                     "transition_invalid", "This lane cannot be stopped through a state update.")
            lane.update(status=target, reason=reason)
            self._save(db, state)
            return self._status_payload(state)

    def abandon(self, *, actor: dict[str, str], reason: str) -> dict[str, Any]:
        _require(bool(reason.strip()), "reason_required", "Record why the empty writer plan was abandoned.")
        with self._transaction() as (db, state):
            self._driver(state, actor)
            # A resend keeps the first recorded reason.
            if state.get("disposition"):
                return self._status_payload(state)
            _require(not state["lanes"], "abandon_invalid", "Only an empty, active lane ledger can be abandoned.")
            state["disposition"] = {"status": "abandoned", "reason": reason, "actor": actor}
            self._save(db, state)
            return self._status_payload(state)

    def _gate(self, state: dict[str, Any], lane_id: str) -> dict[str, Any]:
        lane = self._lane(state, lane_id)
        _require(lane["status"] == "completed", "integration_state", "Integration requires a completed, unintegrated lane.")
        _require(not any(item["status"] == "integrating" for item in state["lanes"].values()),
                 "integration_pending", "Reconcile the existing integration reservation first.")
        driver = state["driver"]
        _feature_branch(driver["worktree"], driver["branch"])
        current = _checkout(driver["worktree"], driver["branch"], driver["common"])
        head, touched = self._result(lane, driver["common"])
        _require(_ancestor(driver["worktree"], driver["head"], current["head"]),
                 "branch_drift", "The driver lost its registered base.")
        _require(_ancestor(driver["worktree"], lane["base_head"], current["head"]),
                 "branch_drift", "The driver no longer contains the lane base.")
        _require(not _ancestor(driver["worktree"], head, current["head"]),
                 "already_integrated", "The driver already contains this writer result.")
        self._dependencies(state, lane, current["head"])
        driver_paths = [p for p in _git(driver["worktree"], "diff", "--name-only", "--no-renames", "-z",
                                       lane["base_head"], current["head"]).split("\0") if p]
        _require(not any(_owned(p, lane["owned_surfaces"]) for p in driver_paths),
                 "integration_overlap", "The driver changed an owned lane path after the lane base.")
        tree = _git(driver["worktree"], "merge-tree", "--write-tree", current["head"], head).splitlines()[0]
        _require(bool(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tree)),
                 "merge_preview_invalid", "Git did not return a clean merge tree.")
        return {"lane_id": lane_id, "driver_head": current["head"], "lane_head": head,
                "expected_tree": tree, "touched_paths": touched}

    def gate(self, *, actor: dict[str, str], lane_id: str) -> dict[str, Any]:
        with self._transaction() as (_, state):
            self._driver(state, actor)
            return {"ok": True, "preview_only": True, **self._gate(state, lane_id)}

    def integrate(self, *, actor: dict[str, str], lane_id: str) -> dict[str, Any]:
        with self._transaction() as (db, state):
            self._driver(state, actor)
            reservation = {**self._gate(state, lane_id), "id": str(uuid.uuid4()), "merge_started": False}
            lane = state["lanes"][lane_id]
            log = _driver_log(state["driver"])
            if log:
                _require(log[0] == reservation["driver_head"], "branch_drift", "The driver moved before reservation.")
                reservation["driver_log_sha256"] = _log_digest(log)
            lane.update(status="integrating", integration=reservation)
            worktree = state["driver"]["worktree"]
            driver = state["driver"]
            self._save(db, state)
        # Persist before touching Git. Failure or process death leaves a visible
        # reservation. Another invocation must reconcile, never retry blindly.
        with self._transaction() as (db, state):
            self._driver(state, actor)
            lane = self._lane(state, lane_id)
            _require(lane["status"] == "integrating" and lane["integration"] == reservation,
                     "integration_state", "The reservation changed before merge.")
            current = _checkout(worktree, driver["branch"], driver["common"])
            _require(current["head"] == reservation["driver_head"],
                     "branch_drift", "The driver changed after the integration reservation.")
            self._result(lane, driver["common"])

            def mark_started():
                # Commit before handing control to Git. A crash can release
                # SQLite's lock while the merge child continues to run.
                lane["integration"]["merge_started"] = True
                self._save(db, state)
                db.commit()

            _git(worktree, "merge", "--no-ff", "--no-edit", reservation["lane_head"],
                 before_spawn=mark_started)
        return self.reconcile(actor=actor, lane_id=lane_id, outcome="integrated")

    def reconcile(self, *, actor: dict[str, str], lane_id: str, outcome: str,
                  merged_head: str | None = None) -> dict[str, Any]:
        _require(outcome in {"integrated", "not-applied"}, "outcome_invalid", "Choose integrated or not-applied.")
        _require(merged_head is None or outcome == "integrated", "outcome_invalid",
                 "A merged head applies only to the integrated outcome.")
        with self._transaction() as (db, state):
            self._driver(state, actor)
            lane = self._lane(state, lane_id)
            _require(lane["status"] == "integrating", "integration_state", "No interrupted integration exists for this lane.")
            driver, reservation = state["driver"], lane["integration"]
            current = _checkout(driver["worktree"], driver["branch"], driver["common"])
            # Prove the result from the driver repository. After a crash the
            # writer worktree may already be removed, dirty, or switched.
            self._result_history(lane, driver["worktree"], lane["result_head"])
            if outcome == "not-applied":
                _prove_unapplied(state, lane, current["head"])
                lane.update(status="completed", integration=None)
            else:
                merge = current["head"]
                if merged_head is not None:
                    merge = _git(driver["worktree"], "rev-parse", "--verify", "--end-of-options",
                                 merged_head + "^{commit}")
                    # The reserved merge was made on the driver branch, so the
                    # branch must pass through it. A merge that HEAD reaches only
                    # through a second parent was made on another branch.
                    _require(merge in _git(driver["worktree"], "rev-list", "--first-parent",
                                           f"{reservation['driver_head']}..{current['head']}").splitlines(),
                             "reconcile_ambiguous", "The named merge is not on the driver branch's first-parent history.")
                parents = _git(driver["worktree"], "show", "-s", "--format=%P", merge).split()
                tree = _git(driver["worktree"], "rev-parse", f"{merge}^{{tree}}")
                _require(parents == [reservation["driver_head"], reservation["lane_head"]] and
                         tree == reservation["expected_tree"], "reconcile_ambiguous",
                         "The integration does not match the reserved parents and tree.")
                lane["status"] = "integrated"
                reservation["merged_head"] = merge
            self._save(db, state)
            return self._status_payload(state)

    def status(self) -> dict[str, Any]:
        with self._transaction() as (_, state):
            _require(state is not None, "state_missing", "Initialize the lane database first.")
            return self._status_payload(state)

    @staticmethod
    def _status_payload(state: dict[str, Any]) -> dict[str, Any]:
        # Mutations build this inside their own transaction. A second
        # transaction after commit could fail and hide a committed change.
        lanes = state["lanes"]
        abandoned = not lanes and state.get("disposition", {}).get("status") == "abandoned"
        groups = {status: [lid for lid, lane in lanes.items() if lane["status"] == status]
                  for status in ("pending", "running", "completed", "failed", "cancelled", "integrating", "integrated")}
        return {"ok": True, "version": state["version"], "run_id": state["run_id"],
                "driver": state["driver"], "session_path": state.get("session_path"), "lanes": lanes, **groups,
                "disposition": state.get("disposition"),
                "all_terminal": abandoned or (bool(lanes) and all(l["status"] in TERMINAL for l in lanes.values())),
                "all_integrated": bool(lanes) and all(l["status"] == "integrated" for l in lanes.values()),
                "ready": abandoned or (bool(lanes) and all(l["status"] in {"integrated", "cancelled"} for l in lanes.values())),
                "launch_authorized": False, "model_calls_made": False}


def readiness_check(session: dict[str, Any], head: str) -> None:
    """Optional canonical readiness gate; reports alone cannot satisfy it."""
    binding = session.get("team_lanes")
    if binding is None:
        return
    _require(isinstance(binding, dict) and isinstance(binding.get("state_path"), str),
             "session_mismatch", "Invalid canonical lane binding.")
    store = LaneStore(binding["state_path"])
    try:
        with store._transaction() as (_, state):
            canonical = store._session(state)
            _require(canonical is not None and canonical.get("team_lanes") == binding and
                     session.get("run_id") == state["run_id"], "session_mismatch",
                     "The canonical session does not match the lane ledger.")
            _check_contributors(session, state)
            driver, lanes = state["driver"], state["lanes"]
            current = _checkout(driver["worktree"], driver["branch"], driver["common"])
            _require(current["head"] == head, "branch_drift", "Readiness must inspect the actual current driver commit.")
            _require(_ancestor(driver["worktree"], driver["head"], head), "branch_drift",
                     "The current driver commit lost its registered base.")
            abandoned = not lanes and state.get("disposition", {}).get("status") == "abandoned"
            _require(abandoned or (bool(lanes) and all(lane["status"] in {"integrated", "cancelled"} for lane in lanes.values())),
                     "not_ready", "Integrate completed lanes and resolve pending, active, or failed lanes before readiness.")
            for lane in lanes.values():
                if lane["status"] == "integrated":
                    store._result_history(lane, driver["worktree"], lane["result_head"])
                    _require(_ancestor(driver["worktree"], lane["integration"]["merged_head"], head) and
                             _ancestor(driver["worktree"], lane["result_head"], head),
                             "branch_drift", "The current driver commit lost an integrated lane result.")
    except (sqlite3.Error, OSError, ValueError) as exc:
        # The landing check reports only ValidationIssue. Any other error
        # would stop it with a traceback instead of a readiness finding.
        raise ValidationIssue("team_lanes_storage_failed", f"Lane storage failed: {exc}") from exc


def _check_contributors(session: dict[str, Any], state: dict[str, Any]) -> None:
    from .teams import team_block
    team = team_block(session)
    for writer in [state["driver"]["identity"], *(lane["identity"] for lane in state["lanes"].values())]:
        required = {"session_id": writer["session"], "kind": writer["kind"], "model": writer["model"]}
        _require(any(all(row.get(key) == value for key, value in required.items())
                     for row in team["contributors"]), "contributor_missing",
                 "The canonical contributor ledger must retain each exact writer identity.")


def _command(args: argparse.Namespace) -> int:
    try:
        store = LaneStore(args.state)
        action = args.lane_action
        if action == "status":
            result = store.status()
        else:
            actor = identity(args.actor_session, args.actor_kind, args.actor_model)
            if action == "init":
                result = store.initialize(repo=args.repo, run_id=args.run_id, driver=actor, session_path=args.session)
            elif action == "register":
                result = store.register(actor=actor, lane_id=args.lane, worktree=args.worktree,
                                        branch=args.branch, worker=identity(args.session, args.kind, args.model),
                                        owns=args.owns, depends_on=args.depends_on)
            elif action in {"start", "complete"}:
                kwargs = {"actor": actor, "lane_id": args.lane,
                          "worker": identity(args.session, args.kind, args.model)}
                if action == "complete":
                    kwargs["result_head"] = args.result_head
                result = getattr(store, action)(**kwargs)
            elif action in {"fail", "cancel"}:
                result = store.stop(actor=actor, lane_id=args.lane, reason=args.reason, cancelled=action == "cancel")
            elif action == "reconcile":
                result = store.reconcile(actor=actor, lane_id=args.lane, outcome=args.outcome,
                                         merged_head=args.merged_head)
            elif action == "abandon":
                result = store.abandon(actor=actor, reason=args.reason)
            else:
                result = getattr(store, action)(actor=actor, lane_id=args.lane)
        print(json.dumps({"ok": True, "result": result}, sort_keys=True))
        return 0
    except ValidationIssue as exc:
        print(json.dumps({"ok": False, "issues": [exc.to_dict()]}))
        return 1
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(json.dumps({"ok": False, "issues": [{"code": "team_lanes_storage_failed", "message": str(exc)}]}))
        return 1


def add_parser(subparsers: Any) -> None:
    parser = subparsers.add_parser("team-lanes", help="Track writer lanes and integrate exact completed results")
    actions = parser.add_subparsers(dest="lane_action", required=True)
    for action in ("init", "register", "start", "complete", "fail", "cancel", "gate", "integrate", "reconcile", "abandon", "status"):
        command = actions.add_parser(action)
        command.add_argument("--state", required=True, type=Path)
        command.add_argument("--json", action="store_true", help="Output is always JSON")
        command.set_defaults(func=_command)
        if action == "status":
            continue
        for field in ("session", "kind", "model"):
            command.add_argument("--actor-" + field, required=True)
        if action == "init":
            command.add_argument("--repo", required=True, type=Path)
            command.add_argument("--run-id", required=True)
            command.add_argument("--session", type=Path, help="Canonical session with an initialized team")
            continue
        if action == "abandon":
            command.add_argument("--reason", required=True)
            continue
        command.add_argument("--lane", required=True)
        if action in {"register", "start", "complete"}:
            for field in ("session", "kind", "model"):
                command.add_argument("--" + field, required=True)
        if action == "register":
            command.add_argument("--worktree", required=True, type=Path)
            command.add_argument("--branch", required=True)
            command.add_argument("--owns", required=True, action="append")
            command.add_argument("--depends-on", action="append", default=[])
        elif action == "complete":
            command.add_argument("--result-head", required=True)
        elif action in {"fail", "cancel"}:
            command.add_argument("--reason", required=True)
        elif action == "reconcile":
            command.add_argument("--outcome", required=True, choices=("integrated", "not-applied"))
            command.add_argument("--merged-head", help="The reserved merge commit when the driver committed after it")
