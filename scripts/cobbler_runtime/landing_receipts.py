"""Host review and grant records live outside the evidence commit."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess

from .landing_authority import compute_readiness_inputs_digest
from .storage import StorageError, atomic_write_json, digest_key, guard_repo_path, read_json


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Receipts:
    def __init__(self, root, session, path):
        git = subprocess.check_output(["git", "rev-parse", "--absolute-git-dir"], cwd=root,
                                      text=True, stdin=subprocess.DEVNULL, timeout=10)
        self.base = Path(git.rstrip("\n")).resolve(strict=True)
        self.identity = {key: session.get(key) for key in ("run_id", "branch", "start_head")}
        self.identity["session"] = str(Path(path).absolute().relative_to(root))
        self.identity["root"] = str(root)
        self.directory = self.base / "elves/landing" / digest_key(digest(self.identity))

    def path(self, kind):
        return guard_repo_path(self.base, self.directory / (kind + ".json"))

    def write(self, kind, value):
        atomic_write_json(self.path(kind), {"binding": self.identity, **value}, repo_root=self.base)

    def read(self, kind):
        path = self.path(kind)
        if not path.exists():
            return {}
        data = read_json(path, repo_root=self.base)
        if data.get("binding") != self.identity:
            raise StorageError("receipt_mismatch", "Landing receipt belongs to another run")
        return data


def checked_review(session, review, head, *, new=False):
    from .teams import identity, reviewer_check
    if not isinstance(review, dict) or review.get("head") != head or review.get("clean") is not True:
        raise ValueError("The review must be clean at the exact evidence commit")
    agent = identity(review.get("identity"))
    reviewer_check(session, agent)
    # Solo runs can also have a delegated author without a team ledger.
    routes = session.get("model_routes") or {}
    if agent["session_id"] == session.get("worker_session_id"):
        raise ValueError("A contributing worker cannot review its work")
    for author in (session.get("driver"), session.get("worker_report"),
                   routes.get("implementation"), routes.get("driver")):
        if isinstance(author, dict) and agent["session_id"] == author.get("session_id"):
            raise ValueError("A contributing session cannot review its work")
    path = Path(review.get("artifact") or "")
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("The review needs an absolute regular report file")
    raw = path.read_bytes()
    verdict = raw.partition(b"\n")[0].decode().strip()
    if verdict not in {f"{word} @ {head}" for word in ("PASS", "READY", "APPROVE", "APPROVED")}:
        raise ValueError("The report must start with a clean verdict at the exact commit")
    result = {"identity": agent, "artifact": str(path), "sha256": hashlib.sha256(raw).hexdigest(),
              "head": head, "clean": True, "contributors": digest(session.get("team", {}))}
    if not new and any(review.get(key) != value for key, value in result.items()):
        raise ValueError("The contributor ledger or review artifact changed")
    return result


def proof_digest(session, head, review, profile, checks):
    return compute_readiness_inputs_digest(
        head=head, review_evidence_id=digest(review), required_check_digest=digest(checks),
        project_landing_checks_digest=profile, proof_scopes={"session": digest(session)},
    )
