# Lead handoff: lifecycle repairs 2.46.0 (t4ny to Codex Sol t4nz)

John transferred lead coordination and implementation for this run to Codex Sol t4nz for the night of 2026-11-28. Sol is the run driver and the only writer. No Claude seat (Opus lead t4ny, t4nf, subagents, advisor) works on this run before 4 AM US Eastern on 2026-11-29.

## Where the run is

- Worktree: `/Users/john/aigora/dev/elves-lifecycle-repairs-2-46-0`. Branch `feat/lifecycle-repairs-2.46.0`. Draft PR https://github.com/aigorahub/elves/pull/297. Audit base `9e9f5bb`.
- Run ledger: plan `docs/plans/lifecycle-repairs-2.46.0.md` (revision 3 plus the writer change), session `.elves-session.json`, survival guide and execution log `docs/elves/*-lifecycle-repairs-2.46.0.md`, worker packet `docs/elves/worker-packet-lifecycle-repairs-2.46.0.md` (read its "Handoff to Codex Sol" section). Run board path is in the packet.
- Done, each with two approvals recorded in the session: B1 `3852e7a`, B2 `09a1b7f`, B3 `5bd99d5`, B4 `8051e4f`, B5 `3c56fee`, B6 `b853f75`.
- B8 checkpoint: t4nf's handoff slice (see `.elves/runtime/handoff-t4nf/HANDOFF.md` for its SHA, the remaining B8 steps, and the scratch artifacts). B7 not started; its release script and CHANGELOG draft are in that folder.

## What Sol does, in order

1. Finish B8 per HANDOFF.md, run its focused gates one at a time, commit B8 Close, push.
2. Send the B8 review to Neon `t4p0` and Carbon `t4p1` with `hc send`, naming the exact commit range, the plan criteria B8-A1 to B8-A4, the B8-A4 finding, and the #299 load note. Each saves `.elves/runtime/review-B8-<seat>.md`. Watch them with `hc get` and `hc read`; if an Agy seat sits idle with an incomplete review, resume it in the same session. Grant only in-scope read-only permission prompts.
3. Fix blocking findings as `Batch 8/8 · Review` commits. Send each fix as a delta review to the reviewer whose finding it answers (both if it answers both). Bank advisories in the survival guide's Deferred Hygiene.
4. B7: one commit with the 2.46.0 bump, the CHANGELOG section, and the approvals at release 2.46.0; keep the plan file. Run the fast checks and `verify_repo.py --ci` once at that state. Review by Neon and Carbon.
5. Final review: send the cumulative diff `9e9f5bb..<tip>` to Neon and Carbon. Fix and delta-review until neither has a blocking finding.
6. Record each verdict in the execution log and the batch's acceptance rows in `.elves-session.json` (`met`, `evidence`), then run `python3 scripts/acceptance_contract.py validate --repo-root . --session .elves-session.json`.
7. On the acceptance commit, run `python3 scripts/elves_landing_check.py --session .elves-session.json --repo-root .`, then wait for PR CI on the exact head. PR CI is the full-suite evidence; do not run full local suites in parallel.
8. Post a PR comment with the result, and mark the PR ready for review only if the landing check and PR CI are green. Do not merge.
9. Report to Lantern `t4pz` at completion, or with the exact blocker.

## Scope and authority

- Scope: the plan's remaining items only. New findings go to GitHub issues (as with #298 and #299), not into this run.
- Authority: feature-branch commits and pushes, review routing, run-doc edits, PR comments, and marking the PR ready. No merge, no deploy, no protected-ref change, no spending, no new product decisions.
- Neither Sol nor any reviewer reviews its own change. Sol reviews nothing in this run.

## Open items for John

- B8-A4: no boundary keeps the worker from clearing the ref wake (`full_run.py:1814`, policy trust); `--ack-high-risk-checkpoint` has the same exposure. Document it and list it as an open item in the PR body. John decides the trust model.
- Issue #299: full-run tests fail at high host load only on the 2 s ps bounds; not this run's scope.
