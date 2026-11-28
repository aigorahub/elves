# Worker packet: lifecycle repairs (Elves 2.46.0)

Stand-alone packet for the implementing worker. Read it first, then the plan.

## Who does what

- **Worker (implementation writer):** Claude Code, Opus 5.5 xhigh, terminal t4nf. You wrote the lifecycle deep dive, so you know the evidence. You implement every batch. Use many Claude subagents in parallel: for example, one subagent per independent item, one per test file, and separate subagents to survey call sites before each deletion. You integrate their work, run the gates, and commit.
- **Run manager (Elves driver):** Opus 5.5 high, terminal t4ny. Owns the run docs, the PR, review routing, verdicts, and landing readiness.
- **Reviewers (read-only, independent):** Codex Sol 6.2 t4nz, Agy Neon t4p0, Agy Carbon t4p1. A reviewer never reviews its own fix. You do not review your own batch.
- **Owner:** John. Only John can approve a merge.

## Intent

Implement the plan `docs/plans/lifecycle-repairs-2.46.0.md` (revision 3), batches B1 to B6, B8, and B7, in this worktree. The plan carries each batch's intent, rationale, Build On targets, owned and forbidden surfaces, acceptance criteria, pitfalls, and dependencies. The action list and your reply file explain the evidence:
`/Users/john/aigora/audits/20261128-110239/reports/elves-lifecycle-deep-dive-review-action-list.md` and `elves-lifecycle-deep-dive-review-reply.md` in the same directory.

## John's direction for the code

- No silly limits or restrictions. Do not add caps, allowlists, or refusals of valid input. Do not add guards for cases that cannot happen. A timeout or limit needs a concrete reason, and its comment states it. The gate timeout in B3 exists because `SKILL.md:926-927` requires it, so give it a generous default and an override.
- Do not clutter the code with neurotic concerns. Small, direct changes. Delete dead surface instead of patching it.
- Subagents: use many. Give each one a disjoint set of files in this one worktree. You integrate, run the gates, and commit.
- Tests: the fewest that catch real failures, at the boundary, each failing on 9e9f5bb because of the defect. Reuse your scratch criteria where they fit, rewritten into the repository's test style. Extend existing tests first.
- Comments explain why only.

## Order and dependencies

B1, then B2. B3, then B4. B5 after B2 and B4. B6 any time. B8 after B6 and B5. B7 last. Independent batches can run in parallel through subagents. Commit each batch's work under its own label, in dependency order when two batches touch one file. Commit subjects use `Batch N/8`, where N is the batch id (B8 runs before B7).

## Git and commits

- Worktree: `/Users/john/aigora/dev/elves-lifecycle-repairs-2-46-0`. Branch: `feat/lifecycle-repairs-2.46.0`. Audit and comparison base: `9e9f5bb27a8032839e2592383b3586b65910a3db` (defect tests must fail there). Implementation starts at the latest staging commit (the revision 2 Contract commit). Work only in this worktree. Do not touch the main checkout or your audit worktree.
- You may commit and push to this feature branch only (git mode `branch_progress`). Never push another ref, never force push, never rebase, never `git reset --hard`, never merge, never edit the PR state.
- Subjects: `[feat/lifecycle-repairs-2.46.0 · Batch N/8 · Contract|Implement|Validate|Close] <concrete outcome>`. Push at least one non-Close slice per batch before its Close. One Close per batch, with a `Confidence:` trailer.
- Keep a progress ledger at `.elves/runtime/worker-progress-B<N>.md` (untracked).

## Gates

- Per batch: the focused tests named in the plan, plus `python3 scripts/check_repo_consistency.py` when docs change. Run on Python 3.12 if available.
- B7: `python3 scripts/verify_repo.py --ci --base-ref origin/main`. Fugu catalog tests and `LocalCliRunnerTests` may fail locally in a scrubbed environment; PR CI decides them.
- Any batch that removes a CLI flag or output field: run the strict public-API gate and add exact `api-break-approvals.json` entries at `release: "Unreleased"`. Until B7, check them with the API-only gate (`public_api_snapshot.compatibility_gate(..., required=True)` with release `Unreleased` against 9e9f5bb), not with `verify_repo.py --ci`: `--ci` defaults to the SKILL.md version (2.45.1) and rejects `Unreleased` entries (`scripts/verify_repo.py:827-833`, `1909-1912`). Full `verify_repo.py --ci` runs after the B7 bump.

## Forbidden surfaces

- The run docs owned by the manager: `docs/elves/survival-guide-lifecycle-repairs-2.46.0.md`, `docs/elves/execution-log-lifecycle-repairs-2.46.0.md`, `.elves-session.json`. You may read them.
- `.git` internals, credentials, other worktrees, client or live data.
- The original audit reports (read only).

## Reporting

After each batch Close is pushed, post one board entry and tell the manager with `hc send t4ny "<message>"`: batch id, Close commit SHA, gates run with results, acceptance ids met with evidence, and anything unsure. Board: `/Users/john/aigora/dev/elves/.git/elves/runtime/board/run-lifecycle_repairs_2_46_0-8681d5bc5b20c0f0/message-board.jsonl`; post with `python3 scripts/cobbler_agents.py board post --session .elves-session.json ...`. If you hit a real blocker or a decision outside the plan, tell the manager and continue with other independent batches. Send out-of-scope findings to the manager as notes; the manager files issues.

Fix review findings when the manager sends them. Push each fix as its own commit with the `Review` phase label.
