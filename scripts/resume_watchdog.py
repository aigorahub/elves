#!/usr/bin/env python3
"""Inspect one saved worker attempt. Only an explicit auto-resume can relaunch it."""

from __future__ import annotations

import argparse
import json
import os
from contextlib import nullcontext
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cobbler_runtime import continuity, full_run  # noqa: E402
from cobbler_runtime.subprocess_output import OutputLimitExceeded, run_bounded  # noqa: E402

def _notify(repo_root, session_id, outcome):
    if outcome["outcome"] == "live_quiet":
        return
    routes = ("ELVES_SLACK_WEBHOOK", "ELVES_NOTIFY_CMD")
    if not any(os.environ.get(name) for name in routes):
        return
    path = continuity.continuity_dir(repo_root, session_id) / "notice.json"
    fact = {k: v for k, v in outcome.items() if k not in {"ts", "auto_resume"}}
    if continuity.repo_regular_file_exists(repo_root, path) and continuity.read_json(
            path, repo_root=repo_root) == fact:
        outcome["notification"] = "already_claimed"
        return
    # A lost reply cannot establish non-delivery. Reserve before the external call.
    continuity.atomic_write_json(path, fact, repo_root=repo_root)
    env = {key: os.environ[key] for key in (*routes, "HOME", "PATH", "TMPDIR") if key in os.environ}
    # Run outside any checkout so notify.sh cannot fall through to an unrelated PR.
    try:
        result = run_bounded(
            ["/bin/bash", str(SCRIPT_DIR / "notify.sh"), "Elves continuity",
             f"{session_id} {outcome['outcome']} {outcome.get('detail', '')}"],
            cwd="/", env=env, timeout=30,  # A stalled notifier must release the timer claim.
        )
        outcome["notification"] = ("dispatched" if not result.returncode and
                                   b"falling back to stdout" not in result.stderr else "unconfirmed")
    except (OSError, subprocess.TimeoutExpired, OutputLimitExceeded):
        outcome["notification"] = "unconfirmed"


def run_once(repo_root: Path, *, session_id: str | None = None, now: float | None = None) -> dict:
    repo_root = repo_root.resolve()
    # Old timers did not supply an ID. Never redirect one to a newly installed session.
    if session_id is None:
        legacy = repo_root / ".elves/runtime/continuity" / continuity.CONFIG_FILE_NAME
        if continuity.repo_regular_file_exists(repo_root, legacy):
            session_id = continuity.read_json(legacy, repo_root=repo_root).get("session_id")
    config = continuity.read_config(repo_root, session_id)
    sid = config["session_id"]
    outcome = {"ts": now if now is not None else time.time(), "session_id": sid}
    with continuity.claim(repo_root, sid) as held:
        if not held:
            return {**outcome, "outcome": "claim_busy"}
        config = continuity.read_config(repo_root, sid)
        auto = config.get("auto_resume") is True
        outcome.update(auto_resume=auto, outcome="refused_other")
        try:
            # Inspection must not even create a worker lock file. A real launch
            # rechecks under the same lock as manual stop and resume.
            with full_run._full_run_lock(repo_root, sid) if auto else nullcontext():
                outcome.update(full_run.inspect_full_run_resume(
                    repo_root, session_id=sid, branch=config["branch"],
                    start_head=config["start_head"], packet=config["packet"]))
                if auto:
                    outcome["outcome"] = "launch_failed"
                    result = full_run.launch_full_run(repo_root, session_id=sid, resume=True)
                    if result.get("ok"):
                        outcome["outcome"] = "resumed"
                else:
                    outcome["outcome"] = "resumable_report_only"
        except (full_run.ValidationIssue, full_run.StorageError) as exc:
            outcome["detail"] = exc.code
            if exc.code in {"full_run_resume_prepare_terminal", "full_run_resume_event_log_unverifiable"}:
                outcome["outcome"] = "terminal_refused"
            elif exc.code == "full_run_resume_prepare_live":
                outcome["outcome"] = "live_quiet"
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            outcome["detail"] = type(exc).__name__
        _notify(repo_root, sid, outcome)
        continuity.append_log(repo_root, outcome, sid)
        return outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--session-id")
    args = parser.parse_args(argv)
    try:
        repo = Path(args.repo_root).resolve()
        if args.session_id is None and not (repo / ".elves/runtime/continuity/config.json").is_file():
            raise continuity.ContinuityError("continuity_missing_session", "Use the session-specific timer")
        outcome = run_once(repo, session_id=args.session_id)
    except (continuity.ContinuityError, full_run.StorageError) as exc:
        print(json.dumps({"outcome": "error", "code": exc.code, "error": exc.message}))
        return 1
    print(json.dumps(outcome, sort_keys=True))
    return int(outcome["outcome"] in {"launch_failed", "refused_other"})


if __name__ == "__main__":
    raise SystemExit(main())
