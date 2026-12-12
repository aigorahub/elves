#!/usr/bin/env python3
"""Report or reclaim fully merged, fully pushed Elves git worktrees.

This is the reclaim side of the worktree lifecycle and deliberately a separate
helper from the create helper (preflight_worktree.py), which does not reuse,
delete, or repair existing worktrees. Report mode is the default and strictly
read-only; removal happens only with an explicit --apply and only through
git's own guarded commands: `git worktree remove` (never --force),
`git branch -d` (never -D), and `git worktree prune` only after a successful
removal when all remaining registrations have unchanged release evidence.
The helper lists unregistered sibling directories and never deletes them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


class WorktreeError(Exception):
    """Expected user-facing helper failure."""


def run_git(
    args: list[str],
    cwd: Path | None = None,
    check: bool = False,
    timeout: int | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    # Local history overrides cannot prove the remote contains this tip.
    env["GIT_GRAFT_FILE"] = os.devnull
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    # Universal newline conversion changes valid Git paths, including
    # names in NUL-delimited output and a final CR before Git's newline.
    result.stdout = os.fsdecode(result.stdout)
    result.stderr = os.fsdecode(result.stderr)
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise WorktreeError(detail or f"git {' '.join(args)} failed")
    return result


def repo_root() -> Path:
    result = run_git(["rev-parse", "--show-toplevel"])
    if result.returncode != 0:
        raise WorktreeError("Not inside a git repository.")
    return Path(result.stdout.removesuffix("\n")).resolve()


def default_base(root: Path) -> str:
    # The cached symbolic ref can still point to a published former default.
    try:
        result = run_git(["ls-remote", "--symref", "--", "origin", "HEAD"],
                         cwd=root, timeout=30)
    except subprocess.TimeoutExpired:
        raise WorktreeError("Cannot verify origin HEAD. Pass --base <ref>.") from None
    branches = [line.removeprefix("ref: refs/heads/").removesuffix("\tHEAD")
                for line in result.stdout.splitlines()
                if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD")]
    if result.returncode or len(branches) != 1 or not branches[0]:
        cached = run_git(["symbolic-ref", "-q", "refs/remotes/origin/HEAD"], cwd=root)
        if cached.returncode == 0 and cached.stdout.startswith("refs/remotes/origin/"):
            # Retain the missing-ref diagnostic without authorizing the cached base.
            resolve_base(root, cached.stdout.strip().removeprefix("refs/remotes/"), explicit=False)
        raise WorktreeError("Cannot identify the default branch of origin. Pass --base <ref>.")
    return "origin/" + branches[0]


def resolve_base(root: Path, base_ref: str, explicit: bool) -> str:
    result = run_git(["rev-parse", "--verify", f"{base_ref}^{{commit}}"], cwd=root)
    if result.returncode != 0:
        if explicit:
            raise WorktreeError(f"Base ref {base_ref!r} does not resolve to a commit.")
        raise WorktreeError(f"Default base {base_ref} does not resolve; pass --base <ref>.")
    return result.stdout.strip()


@dataclass
class Worktree:
    path: Path
    head: str = ""
    branch: str = ""
    is_main: bool = False
    is_bare: bool = False
    is_detached: bool = False
    locked: bool = False
    prunable: bool = False


def parse_worktrees(root: Path) -> list[Worktree]:
    result = run_git(["worktree", "list", "--porcelain", "-z"], cwd=root, check=True)
    worktrees: list[Worktree] = []
    current: Worktree | None = None
    for line in result.stdout.split('\0'):
        if line.startswith("worktree "):
            current = Worktree(path=Path(line[len("worktree ") :]))
            current.is_main = not worktrees
            worktrees.append(current)
        elif current is None:
            continue
        elif line.startswith("HEAD "):
            current.head = line[len("HEAD ") :]
        elif line.startswith("branch refs/heads/"):
            current.branch = line[len("branch refs/heads/") :]
        elif line == "bare":
            current.is_bare = True
        elif line == "detached":
            current.is_detached = True
        elif line == "locked" or line.startswith("locked "):
            current.locked = True
        elif line == "prunable" or line.startswith("prunable "):
            current.prunable = True
    return worktrees


def checkout_link(admin: Path) -> Path:
    # With worktree.useRelativePaths Git anchors the backlink at the admin directory.
    return (admin / os.fsdecode((admin / "gitdir").read_bytes()).removesuffix("\n")).resolve()


def owner_record(worktree: Worktree) -> tuple[Path, dict]:
    path = worktree.path
    admin = Path(run_git(["rev-parse", "--absolute-git-dir"], cwd=path, check=True).stdout.removesuffix("\n"))
    if (path.resolve() != path or not (path / ".git").is_file()
            or (path / ".git").is_symlink() or admin.parent.name != "worktrees"
            or checkout_link(admin) != path / ".git"):
        raise WorktreeError(f"Cannot verify the linked checkout at {path}")
    # A moved path or a different checkout at the same name needs a new release.
    info = path.stat()
    return admin / "elves-worktree-owner.json", {
        "path": str(path), "branch": worktree.branch, "head": worktree.head,
        "directory": [info.st_dev, info.st_ino], "git_dir": str(admin),
    }


def recovery_files(admin: Path) -> dict[str, str]:
    # An offline registration can hold the only copy of a staged change or
    # detached commit. Save the state the owner actually released.
    hashes = {}
    for name in ("HEAD", "index", "logs/HEAD"):
        source = admin / name
        if source.is_symlink():
            raise WorktreeError(f"Unexpected link at {source}")
        if source.exists():
            h = hashlib.sha256()
            with source.open("rb") as stream:
                for chunk in iter(lambda: stream.read(65536), b""):
                    h.update(chunk)
            hashes[name] = h.hexdigest()
    return hashes


def record_owner(worktree: Worktree, state: str) -> None:
    from cobbler_runtime.storage import StorageError, atomic_write_json
    try:
        marker, binding = owner_record(worktree)
        if state == "released":
            binding["recovery"] = recovery_files(marker.parent)
        atomic_write_json(marker, {**binding, "state": state}, repo_root=marker.parent)
    except (OSError, StorageError) as exc:
        raise WorktreeError(f"Cannot record checkout ownership at {worktree.path}: {exc}") from exc


def ownership_refusal(worktree: Worktree) -> str | None:
    try:
        marker, binding = owner_record(worktree)
        if not marker.is_symlink() and marker.is_file():
            owner = json.loads(marker.read_bytes())
            if isinstance(owner, dict):
                owner.pop("recovery", None)  # Older releases cover online checkouts only.
            if owner == {**binding, "state": "released"}:
                return None
            if isinstance(owner, dict) and owner.get("state") == "active":
                return "active ownership (the owner has not released this checkout)"
    except (OSError, ValueError, WorktreeError):
        pass
    return "ownership unknown or release does not match this path, branch and tip"


def hidden_edits(path: Path) -> bool:
    # Status and worktree remove both trust these index flags. Compare the
    # flagged files to the actual blobs without running clean filters.
    entries = run_git(["ls-files", "-v", "--stage", "-z"], cwd=path, check=True)
    for row in entries.stdout.split("\0"):
        if not row or (row[0] != "S" and not row[0].islower()):
            continue
        header, name = row.split("\t", 1)
        flag, mode, oid, stage = header.split()
        try:
            info = (path / name).lstat()
        except FileNotFoundError:
            if flag.upper() == "S":  # Sparse entries can have no local file.
                continue
            return True
        expected = "100755" if info.st_mode & stat.S_IXUSR else "100644"
        if stage != "0" or not stat.S_ISREG(info.st_mode) or mode != expected:
            return True
        blob = run_git(["hash-object", "--no-filters", "--", name], cwd=path)
        if blob.returncode or blob.stdout.strip() != oid:
            return True
    return False


def checkout_refusals(worktree: Worktree) -> list[str]:
    result = run_git(
        ["--no-optional-locks", "status", "--porcelain=v1", "-z", "--ignored=matching",
         "--untracked-files=all", "--ignore-submodules=none"],
        cwd=worktree.path,
        check=True,
    )
    reasons = []
    if result.stdout:
        reasons.append("dirty (uncommitted or untracked changes)")
    if any(row.startswith("!! ") for row in result.stdout.split("\0")):
        reasons.append("ignored files or directories may contain recovery evidence")
    if hidden_edits(worktree.path):
        reasons.append("hidden edit or unverifiable assume-unchanged or skip-worktree file")
    if (worktree.path / ".elves-session.json").exists():
        reasons.append("active session record")
    # Read the live checkout last. Status may have examined a new branch
    # after the worktree list and release marker were read.
    branch = run_git(["symbolic-ref", "--quiet", "HEAD"], cwd=worktree.path)
    tip = run_git(["rev-parse", "--verify", "HEAD"], cwd=worktree.path)
    if (branch.returncode or branch.stdout.removesuffix("\n") != "refs/heads/" + worktree.branch
            or tip.returncode or tip.stdout.strip() != worktree.head):
        reasons.append("checkout branch or tip changed")
    return reasons


def published_base(root: Path, base: str, head: str) -> bool:
    # An obsolete tracking ref or an absent feature upstream is insufficient.
    # Check the exact remote target without fetching or updating local refs.
    target = run_git(["rev-parse", "--symbolic-full-name", "--verify", base], cwd=root)
    ref = target.stdout.strip()
    if ref.startswith("refs/heads/"):
        ref = run_git(["rev-parse", "--symbolic-full-name", "--verify",
                       f"{base}@{{upstream}}"], cwd=root).stdout.strip()
    if not ref.startswith("refs/remotes/"):
        return False
    remote, _, branch = ref.removeprefix("refs/remotes/").partition("/")
    if not remote or not branch:
        return False
    name = "refs/heads/" + branch
    try:
        # An unreachable remote must not stall teardown. Keep the checkout on timeout.
        observed = run_git(["ls-remote", "--exit-code", "--refs", "--", remote, name],
                           cwd=root, timeout=30)
    except subprocess.TimeoutExpired:
        return False
    return observed.returncode == 0 and observed.stdout.splitlines() == [head + "\t" + name]


def is_ancestor(root: Path, commit: str, base_commit: str) -> bool:
    result = run_git(["merge-base", "--is-ancestor", commit, base_commit], cwd=root)
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    detail = (result.stderr or result.stdout).strip()
    raise WorktreeError(detail or "git merge-base --is-ancestor failed")


def upstream_ref(root: Path, branch: str) -> str | None:
    result = run_git(
        ["rev-parse", "--abbrev-ref", "--verify", "--quiet", f"{branch}@{{upstream}}"],
        cwd=root,
    )
    if result.returncode != 0:
        return None
    upstream = result.stdout.strip()
    return upstream or None


def commits_ahead(root: Path, upstream: str, head: str) -> int:
    result = run_git(["rev-list", "--count", f"{upstream}..{head}"], cwd=root, check=True)
    return int(result.stdout.strip() or "0")


def refusal_reasons(
    worktree: Worktree,
    invoking_dir: Path,
    root: Path,
    base_label: str,
    base_commit: str,
    *, remote_verified: bool,
) -> list[str]:
    """Every clause of the candidate predicate, as human-readable refusals.

    An empty return value means the worktree is a removal candidate: a
    registered linked worktree that is not the main worktree, not the invoking
    directory, released, clean (including ignored files), merged into a verified remote base,
    and carrying zero commits ahead of its upstream.
    """
    if worktree.prunable:
        return [
            "prunable registration (directory missing or moved) - "
            "inspect with: git worktree prune --dry-run"
        ]

    vetoes: list[str] = []
    if worktree.is_main:
        vetoes.append("main worktree (never a candidate)")
    if worktree.is_bare:
        vetoes.append("bare repository entry")
    if worktree.path == invoking_dir or worktree.path in invoking_dir.parents:
        vetoes.append("invoking directory (never a candidate)")
    if worktree.locked:
        vetoes.append("locked")
    if worktree.is_detached or not worktree.branch:
        vetoes.append("detached HEAD (no branch)")
    if vetoes:
        return vetoes

    reasons: list[str] = []
    if not worktree.path.exists():
        return ["directory missing (registration is stale)"]
    owner = ownership_refusal(worktree)
    if owner:
        reasons.append(owner)
    if not remote_verified:
        reasons.append("missing remote proof for the selected merge target")
    if not is_ancestor(root, worktree.head, base_commit):
        reasons.append(f"not merged into {base_label}")
    upstream = upstream_ref(root, worktree.branch)
    if upstream is not None:
        ahead = commits_ahead(root, upstream, worktree.head)
        if ahead:
            reasons.append(f"{ahead} commit(s) ahead of upstream {upstream} (unpushed)")
    reasons.extend(checkout_refusals(worktree))
    return reasons


def unregistered_siblings(main_worktree_path: Path, registered: set[Path]) -> list[Path]:
    parent = main_worktree_path.parent
    prefix = f"{main_worktree_path.name}-"
    siblings: list[Path] = []
    try:
        entries = sorted(parent.iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.name.startswith(prefix):
            continue
        try:
            if not entry.is_dir():
                continue
            resolved = entry.resolve()
        except OSError:
            continue
        if resolved in registered:
            continue
        siblings.append(resolved)
    return siblings


def select_worktrees(
    worktrees: list[Worktree], requested_paths: list[str], invoking_dir: Path
) -> list[Worktree]:
    if not requested_paths:
        return worktrees
    by_path = {worktree.path: worktree for worktree in worktrees}
    selected: dict[Path, Worktree] = {}
    for raw in requested_paths:
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = invoking_dir / candidate
        if candidate.is_symlink():
            raise WorktreeError(f"--path must name the registered directory itself: {candidate}")
        resolved = candidate.resolve()
        worktree = by_path.get(resolved)
        if worktree is None:
            raise WorktreeError(f"--path is not a registered worktree of this repository: {resolved}")
        selected[resolved] = worktree
    return list(selected.values())


def print_report(
    root: Path,
    main_worktree_path: Path,
    invoking_dir: Path,
    base_label: str,
    base_commit: str,
    apply_mode: bool,
    candidates: list[Worktree],
    kept: list[tuple[Worktree, list[str]]],
    siblings: list[Path],
) -> None:
    print("Worktree gc report")
    print(f"repo root: {root}")
    print(f"main worktree: {main_worktree_path}")
    print(f"invoking directory: {invoking_dir}")
    print(f"base ref: {base_label} ({base_commit})")
    if apply_mode:
        print("mode: apply (removing candidates with git worktree remove + git branch -d)")
    else:
        print("mode: report (read-only; pass --apply to remove candidates)")
    print()
    print(f"candidates (registered, clean, merged into {base_label}, nothing unpushed):")
    for worktree in candidates:
        print(f"  {worktree.path}  branch: {worktree.branch}  tip: {worktree.head}")
    if not candidates:
        print("  (none)")
    print()
    print("kept (refused):")
    for worktree, reasons in kept:
        branch = worktree.branch or "(detached)"
        print(f"  {worktree.path}  branch: {branch}  reason: {'; '.join(reasons)}")
    if not kept:
        print("  (none)")
    print()
    print("unregistered sibling directories (operator-owned; listed only, never deleted):")
    for sibling in siblings:
        print(f"  {sibling}")
    if not siblings:
        print("  (none)")


def released_registrations_only(root: Path, base_commit: str) -> bool:
    # Prune is global. Never invoke it while a peer or an unknown registration
    # could also be removed. A missing directory alone proves no release.
    common = run_git(["rev-parse", "--path-format=absolute", "--git-common-dir"],
                     cwd=root, check=True)
    directory = Path(common.stdout.removesuffix("\n")) / "worktrees"
    remaining = {item.path: item for item in parse_worktrees(root) if not item.is_main}
    if not remaining:
        return False
    try:
        for admin in directory.iterdir():
            marker = admin / "elves-worktree-owner.json"
            if admin.is_symlink() or marker.is_symlink() or not marker.is_file():
                return False
            owner = json.loads(marker.read_bytes())
            link = checkout_link(admin)
            tree = remaining.pop(link.parent, None)
            if (not tree or not tree.prunable or tree.locked or not tree.branch
                    or link.name != ".git" or tree.path.exists() or not isinstance(owner, dict)
                    or owner.get("state") != "released" or owner.get("git_dir") != str(admin)
                    or owner.get("path") != str(tree.path) or owner.get("branch") != tree.branch
                    or owner.get("head") != tree.head or owner.get("recovery") != recovery_files(admin)
                    or not is_ancestor(root, tree.head, base_commit)):
                return False
    except (OSError, ValueError, WorktreeError):
        return False
    return not remaining


def apply_removals(root: Path, base_label: str, candidates: list[Worktree], *,
                   base_commit: str | None = None, prune_stale: bool = False,
                   follow_default: bool = False) -> int:
    failures = 0
    removed_any = False
    for worktree in candidates:
        # Selection is only a preview. Re-read the registration, release,
        # publication and ignored files immediately before each removal.
        current_base = resolve_base(root, base_label, explicit=True)
        verified = ((not follow_default or default_base(root) == base_label)
                    and published_base(root, base_label, current_base))
        registered = [item for item in parse_worktrees(root) if item.path == worktree.path]
        if (registered != [worktree] or (base_commit and current_base != base_commit)
                or refusal_reasons(worktree, Path.cwd().resolve(), root, base_label,
                                   current_base, remote_verified=verified)):
            print(f"kept {worktree.path}: checkout or removal evidence changed")
            failures += 1
            continue
        # The branch can switch between symbolic-ref and rev-parse at the
        # same tip. Check one Git registration with both fields together.
        final = [item for item in parse_worktrees(root) if item.path == worktree.path]
        if final != [worktree] or ownership_refusal(worktree):
            print(f"kept {worktree.path}: checkout changed after inspection")
            failures += 1
            continue
        result = run_git(["worktree", "remove", str(worktree.path)], cwd=root)
        if result.returncode != 0:
            failures += 1
            detail = (result.stderr or result.stdout).strip()
            print(f"error: failed to remove worktree {worktree.path}: {detail}")
            continue
        removed_any = True
        branch = run_git(["rev-parse", "--verify", "refs/heads/" + worktree.branch], cwd=root)
        if branch.returncode or branch.stdout.strip() != worktree.head:
            print(f"kept branch {worktree.branch}: branch tip changed during removal")
            failures += 1
            continue
        delete = run_git(["branch", "-d", worktree.branch], cwd=root)
        if delete.returncode != 0:
            failures += 1
            detail = (delete.stderr or delete.stdout).strip()
            print(f"removed worktree {worktree.path}")
            print(
                f"error: failed to delete branch {worktree.branch}: {detail} "
                f"(the branch is merged into {base_label}; fast-forward your local "
                "default branch and retry - never use -D)"
            )
        else:
            print(f"removed worktree {worktree.path}; deleted branch {worktree.branch}")
    if removed_any and prune_stale and released_registrations_only(root, current_base):
        prune = run_git(["worktree", "prune"], cwd=root)
        if prune.returncode != 0:
            failures += 1
            detail = (prune.stderr or prune.stdout).strip()
            print(f"error: git worktree prune failed: {detail}")
        else:
            print("pruned stale worktree registrations (git worktree prune)")
    return failures


def handle_gc(args: argparse.Namespace) -> int:
    root = repo_root()
    invoking_dir = Path.cwd().resolve()
    worktrees = parse_worktrees(root)
    if args.release is not None:
        if args.apply or args.path or args.base:
            raise WorktreeError("Run --release SHA alone from the checkout being released.")
        matches = [tree for tree in worktrees if tree.path == root]
        if len(matches) != 1:
            raise WorktreeError("Cannot identify the invoking checkout.")
        tree = matches[0]
        if (tree.is_main or tree.locked or not tree.branch or tree.head != args.release
                or checkout_refusals(tree)):
            raise WorktreeError("Release requires the exact clean, unlocked linked checkout and tip.")
        record_owner(tree, "released")
        print(f"released {tree.path} on {tree.branch} at {tree.head}")
        return 0
    base_ref = args.base if args.base is not None else default_base(root)
    base_commit = resolve_base(root, base_ref, explicit=args.base is not None)
    if not worktrees:
        raise WorktreeError("git worktree list reported no worktrees.")
    main_worktree_path = worktrees[0].path
    registered = {worktree.path for worktree in worktrees}
    selected = select_worktrees(worktrees, args.path, invoking_dir)

    candidates: list[Worktree] = []
    kept: list[tuple[Worktree, list[str]]] = []
    verified = published_base(root, base_ref, base_commit)
    for worktree in selected:
        reasons = refusal_reasons(worktree, invoking_dir, root, base_ref, base_commit,
                                  remote_verified=verified)
        if reasons:
            kept.append((worktree, reasons))
        else:
            candidates.append(worktree)

    siblings = unregistered_siblings(main_worktree_path, registered)
    print_report(
        root,
        main_worktree_path,
        invoking_dir,
        base_ref,
        base_commit,
        args.apply,
        candidates,
        kept,
        siblings,
    )
    if not args.apply:
        return 0
    print()
    failures = apply_removals(root, base_ref, candidates, base_commit=base_commit,
                              prune_stale=not args.path, follow_default=args.base is None)
    return 1 if failures else 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Report or remove fully merged, fully pushed Elves git worktrees. "
            "Report mode (the default) is read-only."
        ),
    )
    parser.add_argument("--release", metavar="SHA",
                        help="Record owner release from inside this linked worktree at the exact tip.")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Remove candidate worktrees (default is a read-only report).",
    )
    parser.add_argument(
        "--base",
        help="Merge target for the ancestor check (defaults to the origin default branch).",
    )
    parser.add_argument(
        "--path",
        action="append",
        default=[],
        metavar="WORKTREE_DIR",
        help=(
            "Only consider this registered worktree (repeatable), e.g. the run's "
            "recorded worktree_path from .elves-session.json."
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return handle_gc(args)
    except (OSError, WorktreeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
