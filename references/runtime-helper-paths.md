# Runtime Helper Paths

Elves runtime helpers belong to the Elves skill, while run state belongs to the target repository.
Keep those two roots distinct.

## Source checkout shorthand

Commands written as `python3 scripts/<helper>.py ...` are source-checkout shorthand. Use that form
only when the current checkout actually contains Elves' `scripts/` directory.

## Installed Claude Code, Codex, Grok Build, or Oh My Pi skill

For an installed skill, set `ELVES_SKILL_ROOT` to the directory containing the active Elves
`SKILL.md`, then invoke the helper by its absolute installed path:

```bash
# Claude Code global install
ELVES_SKILL_ROOT="$HOME/.claude/skills/elves"

# Codex global install (use this instead when Codex is the active host)
ELVES_SKILL_ROOT="$HOME/.codex/skills/elves"

# Grok Build global install (use this instead when Grok Build is the active host)
ELVES_SKILL_ROOT="$HOME/.grok/skills/elves"

# Oh My Pi global install (use this instead when omp is the active host)
ELVES_SKILL_ROOT="$HOME/.omp/agent/skills/elves"

python3 "$ELVES_SKILL_ROOT/scripts/cobbler_agents.py" doctor \
  --repo-root "$PWD" --json
```

A project-local install uses its active `.claude/skills/elves`, `.codex/skills/elves`,
`.grok/skills/elves`, or `.omp/agent/skills/elves` directory instead. Resolve the path from the
skill that was actually loaded; do not assume the global copy won when a project-local copy may
shadow it.

Keep the target repository as the working directory. Do not `cd` into the installed skill merely to
make a relative helper path work. When the working directory is not the target repository, pass the
helper's `--repo-root <target-repository>` option where supported.

## Staging and final-readiness tools

The installed bundle ships `scripts/acceptance_contract.py` for prelaunch plan/session validation
and proof-preserving session scaffolding, `scripts/landing_profile.py` for deterministic project
checks, plus `scripts/elves_landing_check.py` for final readiness.
Invoke all three from the active skill root. Generic Elves runs combine final acceptance checking with
the target project's own broad gates: tests, lint, type checking, builds, links, secret scanning,
API checks, or other checks appropriate to that repository.

Repositories may track `.elves/landing-profile.json`; run it directly with
`python3 "$ELVES_SKILL_ROOT/scripts/landing_profile.py" check --repo-root . --json`.
Use `--base <ref>` to select a comparison base explicitly when the remote
default is unavailable or a different target applies. Strict landing runs it automatically and binds any present profile to exact HEAD, resolved
base/merge-base identity, normalized results, and host-owned readiness evidence. Schema v1 accepts
only declarative path checks and post-merge checklist items; it never runs profile-supplied commands.
The same CLI also exposes host-owned learning commands (`observe`, `propose`, `candidates`,
`promote`, `waive`, `clear-waiver`). Only explicit `promote` rewrites the tracked profile; runtime
learning state stays under gitignored `.elves/runtime/landing-profile/`.

## Shipped call-site runtime deps

Installed bundles also ship helpers that other entrypoints exec or load by relative path (not only
CLI entry points themselves):

- `scripts/worktree_gc.py` handles `scripts/preflight.sh --gc-worktrees`.
- `scripts/provider_supervisor.py` supervises full-run provider processes.
- `scripts/resume_watchdog.py` runs the continuity check from the operator's timer.

To update existing installations, run these commands in the Elves source checkout.

```bash
python3 scripts/sync_installed_skills.py --apply --target all
python3 scripts/sync_installed_skills.py --check --target all
```

For a new install, select `claude`, `codex`, `grok` or `omp` explicitly.
Keep run records in the target repository. A single legacy watchdog configuration
still works. After moving tools, check `continuity status --session-id ID` and
[regenerate the templates](operations-guide.md) with the new paths.

## Source-only archives

`docs/plans/` (historical plan archive) and `docs/elves/` (durable learnings and run memory for this
source repo) are **source-checkout only**. They are not part of the installed Claude Code, Codex,
Grok Build or Oh My Pi skill surface. Committed examples and templates remain non-identifying.

Repository-maintenance helpers such as `scripts/verify_repo.py`, `scripts/release_checklist.py`,
and `scripts/check_repo_consistency.py` are intentionally not part of an installed bundle. Use one
only when the target source checkout itself provides it. Never make an ordinary installed Elves run
depend on a repo-only helper.
