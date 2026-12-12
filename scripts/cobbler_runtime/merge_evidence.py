"""Computed landing evidence: "can it merge?" and "was it tested?" (Elves 2.39).

The host reads both answers from GitHub and the pull request's local test
record for the exact HEAD instead of trusting a boolean typed into the
session. Bot checks (Socket, Vercel) and skipped test jobs satisfy branch
rules but never prove that tests ran.

Two landing paths:
- ordinary: the pull request base is the repository default branch. Tested
  means a ``Local tests passed on <head>`` pull request comment from the
  repository owner, a member, or a collaborator, listing every gate as passed.
- release: the base is ``main`` and ``main`` is not the default branch
  (releases and hotfixes). Tested means the ``release`` label and the pull
  request's own latest ``release-gate`` and ``full-tests`` results passed on
  the head, with ``main`` up to date.

A repository can list its tests in ``.github/ci-suite.json`` (the suite
inventory), read from the pull request's base branch so a pull request
cannot edit its own list::

    {"schema_version": 1,
     "local_gates": ["npm run lint", "npm test"],
     "test_jobs": ["Lint, typecheck, test, build"]}

With an inventory, a local record must list every ``local_gates`` command as
passed, a failed ``test_jobs`` check means not tested, any other failed check
is listed in ``failed_checks`` for the driver to triage, and a Dependabot
pull request is tested when every ``test_jobs`` check passed. Without one,
Elves stays strict: any failed GitHub Actions job means not tested, a record
is trusted as written, and Dependabot pull requests are not tested here (a
person lands them). A failed app check (Socket, a Vercel preview) is always
triaged. An unreadable or invalid inventory fails closed.

Evaluation is pure. ``fetch_pr_snapshot`` makes bounded ``gh`` reads with
closed stdin and explicit timeouts. Nothing here grants merge authority.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence


EXACT_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{40}$")
LOCAL_TEST_RECORD_RE = re.compile(r"^Local tests passed on ([0-9a-fA-F]{40})$")
# A record holds only its first line and gate lines, each exactly
# ``- `<command>`: passed`` (``*`` bullets, any case, and a trailing period are
# fine; blank lines are ignored). Any other line makes it not a record, so a
# failed or skipped gate cannot hide in notes, and notes go in a separate
# comment.
STRICT_GATE_RE = re.compile(r"^[-*][ \t]+`([^`\n]*[^`\s][^`\n]*)`:[ \t]+passed\.?$", re.IGNORECASE)
# A public commenter could copy a passing record. Require a repository relationship.
TRUSTED_AUTHOR_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
DEPENDABOT_LOGINS = frozenset({"app/dependabot", "dependabot[bot]", "dependabot"})
RELEASE_BRANCH = "main"
RELEASE_LABEL = "release"
RELEASE_CHECKS: tuple[str, ...] = ("release-gate", "full-tests")
REQUIRED_CHECK_OK_BUCKETS = frozenset({"pass", "skipping"})
# Hooks or optional check failures can coexist with a mergeable PR. Required checks
# are verified separately. Unknown, draft, blocked and conflicting states cannot pass.
MERGE_STATE_OK = frozenset({"CLEAN", "HAS_HOOKS", "UNSTABLE"})
_BOM = chr(0xFEFF)
# A stalled API read must yield missing evidence instead of blocking the driver.
GH_TIMEOUT_SECONDS = 60
PR_URL_RE = re.compile(r"^https://github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)$")
SUITE_INVENTORY_PATH = ".github/ci-suite.json"
SUITE_INVENTORY_SCHEMA = 1
MAX_SUITE_INVENTORY_BYTES = 64 * 1024

GhRunner = Callable[[Sequence[str], Path], tuple[int, str, str]]


@dataclass(frozen=True)
class MergeEvidence:
    head: str
    path: str  # ordinary | release | unsupported | unavailable
    can_merge: bool
    tested: bool
    merge_reasons: tuple[str, ...] = ()
    test_reasons: tuple[str, ...] = ()
    failed_checks: tuple[str, ...] = ()
    repo: str | None = None
    number: int | None = None
    base: str | None = None

    @property
    def green(self) -> bool:
        return self.can_merge and self.tested

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["green"] = self.green
        return payload


def landing_path(base: Any, default_branch: Any) -> str:
    if not isinstance(base, str) or not isinstance(default_branch, str):
        return "unsupported"
    if not base or not default_branch:
        return "unsupported"
    if base == default_branch:
        return "ordinary"
    if base == RELEASE_BRANCH:
        return "release"
    return "unsupported"


def parse_suite_inventory(raw: Any) -> dict[str, tuple[str, ...]]:
    """Validate a ``.github/ci-suite.json`` payload. Raises ``ValueError``."""

    if not isinstance(raw, Mapping) or raw.get("schema_version") != SUITE_INVENTORY_SCHEMA:
        raise ValueError("suite inventory needs schema_version 1")
    parsed: dict[str, tuple[str, ...]] = {}
    for key in ("local_gates", "test_jobs"):
        value = raw.get(key)
        if (
            not isinstance(value, list)
            or not value
            or not all(isinstance(item, str) and item.strip() for item in value)
        ):
            raise ValueError(f"suite inventory {key} must be a non-empty list of names")
        parsed[key] = tuple(item.strip() for item in value)
    return parsed


def _parse_record(body: Any) -> tuple[str, frozenset[str]] | None:
    """``(head, passed commands)`` for a valid record, or ``None``.

    The first line is ``Local tests passed on <sha>``. Every other non-blank
    line is a gate line ``- `<command>`: passed`` with a non-empty command,
    and there is at least one. Anything else (notes, counts, indented or
    wrapped lines, another result) means the comment is not a record.
    """

    if not isinstance(body, str) or not body.strip():
        return None
    lines = [line.rstrip() for line in body.lstrip(_BOM).strip().splitlines()]
    match = LOCAL_TEST_RECORD_RE.fullmatch(lines[0].strip())
    if match is None:
        return None
    commands: set[str] = set()
    for line in lines[1:]:
        if not line.strip():
            continue
        gate = STRICT_GATE_RE.fullmatch(line)
        if gate is None:
            return None
        commands.add(gate.group(1).strip())
    if not commands:
        return None
    return match.group(1).lower(), frozenset(commands)


def local_test_record_head(body: Any) -> str | None:
    """Head SHA of a valid record, or ``None``."""

    parsed = _parse_record(body)
    return parsed[0] if parsed else None


def _driver_record(comment, login, exit_time):
    if (not isinstance(login, str) or not login or not isinstance(comment, Mapping)
            or str(comment.get("login") or "").casefold() != login.casefold()):
        return False
    try:
        created, exited = [datetime.fromisoformat(value.replace("Z", "+00:00"))
                           for value in (comment.get("created_at"), exit_time)]
        return bool(created.tzinfo and exited.tzinfo and created > exited)
    except (AttributeError, TypeError, ValueError):
        return False


def _trusted_records(comments: Sequence[Any]) -> list[tuple[str, frozenset[str]]]:
    records = []
    for comment in comments:
        if not isinstance(comment, Mapping):
            continue
        if comment.get("author_association") not in TRUSTED_AUTHOR_ASSOCIATIONS:
            continue
        parsed = _parse_record(comment.get("body"))
        if parsed is not None:
            records.append(parsed)
    return records


def local_test_record_heads(comments: Sequence[Any]) -> frozenset[str]:
    """Heads with a valid record from the owner, a member, or a collaborator."""

    return frozenset(head for head, _ in _trusted_records(comments))


def has_complete_record(
    comments: Sequence[Any], head: str, gates: Sequence[str] | None
) -> bool:
    """A trusted record for ``head`` that lists every inventory gate as passed."""

    return any(
        record_head == head and (gates is None or set(gates) <= commands)
        for record_head, commands in _trusted_records(comments)
    )


def unavailable(head: str, reason: str) -> MergeEvidence:
    return MergeEvidence(
        head=head,
        path="unavailable",
        can_merge=False,
        tested=False,
        merge_reasons=(reason,),
        test_reasons=(reason,),
    )


def evaluate_merge_evidence(
    snapshot: Mapping[str, Any], *, local_head: str
) -> MergeEvidence:
    """Answer both landing questions for ``local_head`` from a PR snapshot."""

    head = str(snapshot.get("head") or "").lower()
    local = local_head.lower()
    path = landing_path(snapshot.get("base"), snapshot.get("default_branch"))
    merge: list[str] = []
    tested: list[str] = []

    if EXACT_COMMIT_RE.fullmatch(head) is None or head != local:
        merge.append("pr_head_mismatch")
        tested.append("pr_head_mismatch")
    if path == "unsupported":
        merge.append("base_not_default_or_release")
    if snapshot.get("state") != "OPEN":
        merge.append("pr_not_open")
    if snapshot.get("is_draft") is not False:
        merge.append("pr_draft")
    mergeable = str(snapshot.get("mergeable") or "UNKNOWN")
    if mergeable != "MERGEABLE":
        merge.append(f"mergeable:{mergeable.lower()}")
    merge_state = str(snapshot.get("merge_state_status") or "UNKNOWN")
    if merge_state not in MERGE_STATE_OK:
        merge.append(f"merge_state:{merge_state.lower()}")

    required = snapshot.get("required_checks")
    if not isinstance(required, list):
        merge.append("required_checks_unavailable")
    else:
        for check in required:
            name = str(check.get("name") or "?") if isinstance(check, Mapping) else "?"
            bucket = check.get("bucket") if isinstance(check, Mapping) else None
            if bucket in REQUIRED_CHECK_OK_BUCKETS:
                continue
            if bucket == "pending":
                merge.append(f"required_check_pending:{name}")
            else:
                merge.append(f"required_check_failed:{name}")

    checks = snapshot.get("checks")
    if not isinstance(checks, list):
        tested.append("checks_unavailable")
        checks = []
    checks = [check for check in checks if isinstance(check, Mapping)]
    inventory = snapshot.get("suite_inventory")
    gates: tuple[str, ...] | None = None
    test_jobs: frozenset[str] | None = None
    if isinstance(inventory, Mapping):
        try:
            parsed = parse_suite_inventory(inventory)
        except ValueError:
            tested.append("suite_inventory_invalid")
        else:
            gates = parsed["local_gates"]
            test_jobs = frozenset(parsed["test_jobs"])
    elif inventory is not None:
        tested.append("suite_inventory_unavailable")

    # GitHub Actions jobs carry a workflow name; app checks (Socket, Vercel) do not.
    # Without an inventory every failed Actions job counts as a failed test.
    triage: list[str] = []
    for check in checks:
        if check.get("bucket") != "fail":
            continue
        name = str(check.get("name") or "?")
        is_test = name in test_jobs if test_jobs is not None else bool(check.get("workflow"))
        if is_test:
            tested.append(f"test_job_failed:{name}")
        else:
            triage.append(name)
    failed = tuple(dict.fromkeys(triage))

    if path == "ordinary" and snapshot.get("author") in DEPENDABOT_LOGINS:
        if test_jobs is None:
            tested.append("dependabot_suite_unverifiable")
        else:
            for name in sorted(test_jobs):
                named = [check for check in checks if check.get("name") == name]
                if not named:
                    tested.append(f"test_job_missing:{name}")
                elif any(check.get("bucket") != "pass" for check in named):
                    tested.append(f"test_job_not_passed:{name}")
    elif path == "ordinary":
        comments = snapshot.get("comments")
        if isinstance(comments, list) and ("worker_exit" in snapshot or "driver_login" in snapshot):
            comments = [row for row in comments if _driver_record(
                row, snapshot.get("driver_login"), snapshot.get("worker_exit"))]
        if not isinstance(comments, list):
            tested.append("local_test_record_unavailable")
        elif local not in local_test_record_heads(comments):
            tested.append("local_test_record_missing")
        elif not has_complete_record(comments, local, gates):
            tested.append("local_test_record_incomplete")
    elif path == "release":
        labels = snapshot.get("labels")
        if not isinstance(labels, list) or RELEASE_LABEL not in labels:
            tested.append("release_label_missing")
        for name in RELEASE_CHECKS:
            named = [check for check in checks if check.get("name") == name]
            if not named:
                tested.append(f"release_check_missing:{name}")
            elif any(check.get("bucket") != "pass" for check in named):
                tested.append(f"release_check_not_success:{name}")
        behind = snapshot.get("behind_by")
        if not isinstance(behind, int) or isinstance(behind, bool):
            tested.append("main_up_to_date_unknown")
        elif behind != 0:
            tested.append("main_not_up_to_date")
    else:
        tested.append("landing_path_unsupported")

    return MergeEvidence(
        head=local,
        path=path,
        can_merge=not merge,
        tested=not tested,
        merge_reasons=tuple(dict.fromkeys(merge)),
        test_reasons=tuple(dict.fromkeys(tested)),
        failed_checks=failed,
        repo=snapshot.get("repo"), number=snapshot.get("number"), base=snapshot.get("base"),
    )


def run_gh(args: Sequence[str], cwd: Path) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["gh", *args],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, "", f"gh unavailable: {exc.__class__.__name__}"
    return proc.returncode, proc.stdout, proc.stderr


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _pages(raw: Any) -> list[Any]:
    # ``gh api --paginate --slurp`` returns one array of pages.
    return raw if isinstance(raw, list) else []


_CHECKS_QUERY = """
query($owner: String!, $repo: String!, $head: GitObjectID!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $repo) {
    object(oid: $head) {
      ... on Commit {
        oid
        statusCheckRollup {
          contexts(first: 100, after: $endCursor) {
            pageInfo { hasNextPage endCursor }
            nodes {
              ... on CheckRun {
                name status conclusion isRequired(pullRequestNumber: $number)
                checkSuite { workflowRun { workflow { name } } }
              }
              ... on StatusContext { context state isRequired(pullRequestNumber: $number) }
            }
          }
        }
      }
    }
  }
}
"""


def _checks(run, number, repo, repo_root, head):
    # The PR can change heads and change back between reads. Each page must
    # identify the actual commit. GitHub permits up to 100 contexts per page.
    owner, name = repo.split("/", 1)
    code, out, _ = run([
        "api", "graphql", "--paginate", "--slurp", "-f", f"query={_CHECKS_QUERY}",
        "-f", f"owner={owner}", "-f", f"repo={name}", "-f", f"head={head}",
        "-F", f"number={number}",
    ], repo_root)
    pages = _pages(_json(out)) if not code else []
    if not pages:
        return None, None
    required, checks = [], []
    try:
        for index, page in enumerate(pages):
            commit = page["data"]["repository"]["object"]
            if page.get("errors") or commit["oid"] != head:
                return None, None
            rollup = commit["statusCheckRollup"]
            if rollup is None and len(pages) == 1:
                return [], []
            contexts = rollup["contexts"]
            if contexts["pageInfo"]["hasNextPage"] is not (index + 1 < len(pages)):
                return None, None
            for row in contexts["nodes"]:
                if not isinstance(row["isRequired"], bool):
                    return None, None
                if "context" in row:
                    label, result, workflow = row["context"], row["state"], ""
                else:
                    label = row["name"]
                    result = row["conclusion"] if row["status"] == "COMPLETED" else "PENDING"
                    run_info = (row.get("checkSuite") or {}).get("workflowRun") or {}
                    workflow = (run_info.get("workflow") or {}).get("name") or ""
                bucket = {"SUCCESS": "pass", "PENDING": "pending", "EXPECTED": "pending",
                          "NEUTRAL": "skipping", "SKIPPED": "skipping",
                          "CANCELLED": "cancel"}.get(result, "fail")
                item = {"name": label, "bucket": bucket, "workflow": workflow}
                checks.append(item)
                if row["isRequired"]:
                    required.append(item)
    except (TypeError, KeyError, AttributeError):
        return None, None
    return required, checks


def _suite_inventory(
    run: GhRunner, repo: str, base: Any, repo_root: Path
) -> Any:
    """The base branch's ``.github/ci-suite.json``.

    Returns the decoded JSON, ``None`` when the file does not exist, or the
    string ``"unavailable"`` when it could not be read (fail closed).
    """

    if not isinstance(base, str) or not base:
        return "unavailable"
    code, out, err = run(
        [
            "api", f"repos/{repo}/contents/{SUITE_INVENTORY_PATH}?ref={base}",
            "--jq", ".content",
        ],
        repo_root,
    )
    if code != 0:
        return None if "HTTP 404" in err else "unavailable"
    try:
        payload = base64.b64decode("".join(out.split()), validate=True)
    except (ValueError, binascii.Error):
        return "unavailable"
    if len(payload) > MAX_SUITE_INVENTORY_BYTES:
        return "unavailable"
    try:
        decoded = _json(payload.decode("utf-8")) if payload else None
    except UnicodeDecodeError:
        return "unavailable"
    return decoded if isinstance(decoded, dict) else "unavailable"


def fetch_pr_snapshot(
    repo_root: Path,
    *,
    pr: str | None = None,
    run: GhRunner = run_gh,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read the live pull request state. Returns ``(snapshot, error)``."""

    target = [pr] if pr else []
    code, out, _ = run(
        [
            "pr", "view", *target, "--json",
            "number,url,state,isDraft,baseRefName,headRefOid,labels,"
            "mergeable,mergeStateStatus,author",
        ],
        repo_root,
    )
    view = _json(out) if code == 0 else None
    if not isinstance(view, dict):
        return None, "pull_request_unavailable"
    match = PR_URL_RE.fullmatch(str(view.get("url") or ""))
    if match is None:
        return None, "pull_request_url_invalid"
    repo, number = match.group(1), match.group(2)
    # The PR must belong to this checkout's repository: a URL for another
    # repository (a fork sharing the commit) must not stand in for it.
    code, out, _ = run(["repo", "view", "--json", "nameWithOwner"], repo_root)
    local_view = _json(out) if code == 0 else None
    local_repo = local_view.get("nameWithOwner") if isinstance(local_view, dict) else None
    if not isinstance(local_repo, str) or not local_repo:
        return None, "local_repository_unavailable"
    if local_repo.lower() != repo.lower():
        return None, "pull_request_repository_mismatch"
    head = str(view.get("headRefOid") or "")
    if not EXACT_COMMIT_RE.fullmatch(head) or str(view.get("number")) != number:
        return None, "pull_request_identity_invalid"
    if pr and (pr.isdigit() and pr != number or "://" in pr and pr.casefold() != view["url"].casefold()):
        return None, "pull_request_identity_mismatch"

    def same_pull_request():
        code, out, _ = run(["pr", "view", number, "--repo", repo, "--json",
                            "number,url,baseRefName,headRefOid"], repo_root)
        latest = _json(out) if code == 0 else None
        return isinstance(latest, dict) and all(latest.get(field) == view.get(field)
            for field in ("number", "url", "baseRefName", "headRefOid"))


    code, out, _ = run(["repo", "view", repo, "--json", "defaultBranchRef"], repo_root)
    repo_view = _json(out) if code == 0 else None
    default_branch = (
        (repo_view.get("defaultBranchRef") or {}).get("name")
        if isinstance(repo_view, dict)
        else None
    )
    if not isinstance(default_branch, str) or not default_branch:
        return None, "default_branch_unavailable"

    required, checks = _checks(run, number, repo, repo_root, head)
    if not same_pull_request():
        return None, "pull_request_changed"

    code, out, _ = run(
        [
            "api", "--paginate", "--slurp",
            f"repos/{repo}/issues/{number}/comments?per_page=100",
        ],
        repo_root,
    )
    comments: list[dict[str, Any]] | None = None
    if code == 0:
        comments = [
            {
                "body": item.get("body") or "",
                "author_association": item.get("author_association"),
                "login": item["user"].get("login") if isinstance(item.get("user"), dict) else None,
                "created_at": item.get("created_at"),
            }
            for page in _pages(_json(out))
            if isinstance(page, list)
            for item in page
            if isinstance(item, dict)
        ]

    base = view.get("baseRefName")
    suite_inventory = _suite_inventory(run, repo, base, repo_root)
    behind_by: int | None = None
    if landing_path(base, default_branch) == "release" and EXACT_COMMIT_RE.fullmatch(head):
        code, out, _ = run(
            ["api", f"repos/{repo}/compare/{RELEASE_BRANCH}...{head}", "--jq", ".behind_by"],
            repo_root,
        )
        if code == 0 and out.strip().isdigit():
            behind_by = int(out.strip())

    if not same_pull_request():
        return None, "pull_request_changed"
    labels = [
        item.get("name")
        for item in view.get("labels") or ()
        if isinstance(item, dict)
    ]
    return (
        {
            "repo": repo,
            "number": int(number),
            "head": head,
            "base": base,
            "default_branch": default_branch,
            "state": view.get("state"),
            "is_draft": view.get("isDraft"),
            "author": (view.get("author") or {}).get("login")
            if isinstance(view.get("author"), dict)
            else None,
            "mergeable": view.get("mergeable"),
            "merge_state_status": view.get("mergeStateStatus"),
            "labels": labels,
            "required_checks": required,
            "checks": checks,
            "comments": comments,
            "behind_by": behind_by,
            "suite_inventory": suite_inventory,
        },
        None,
    )


def compute_merge_evidence(
    repo_root: Path,
    *,
    local_head: str,
    pr: str | None = None,
    worker_exit: str | None = None,
    run: GhRunner = run_gh,
) -> MergeEvidence:
    snapshot, error = fetch_pr_snapshot(repo_root, pr=pr, run=run)
    if snapshot is None:
        return unavailable(local_head.lower(), error or "pull_request_unavailable")
    if worker_exit is not None and snapshot.get("author") not in DEPENDABOT_LOGINS and landing_path(
        snapshot["base"], snapshot["default_branch"]
    ) == "ordinary":
        code, login, _ = run(["api", "user", "--jq", ".login"], repo_root)
        snapshot.update(driver_login=login.strip() if code == 0 else None, worker_exit=worker_exit)
    return evaluate_merge_evidence(snapshot, local_head=local_head)
