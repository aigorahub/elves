# Execution log: lifecycle repairs (Elves 2.46.0)

## 2026-11-28 staging

- Worktree created with `./scripts/preflight.sh --create-worktree feat/lifecycle-repairs-2.46.0 --base origin/main` at `/Users/john/aigora/dev/elves-lifecycle-repairs-2-46-0`, tip `9e9f5bb27a8032839e2592383b3586b65910a3db` (equal to `origin/main`).
- Plan, worker packet, survival guide, learnings, and session written by the driver t4ny from the reviewed action list and John's adopted decisions.
- Roster: driver t4ny (Opus 5.5 high); worker t4nf (Opus 5.5 xhigh, Claude Code, many subagents); reviewers t4nz (Codex Sol 6.2), t4p0 (Agy Neon high), t4p1 (Agy Carbon high).
- Board initialized: `/Users/john/aigora/dev/elves/.git/elves/runtime/board/run-lifecycle_repairs_2_46_0-8681d5bc5b20c0f0/message-board.jsonl`.
- `acceptance_contract.py sync-session --write` derived 7 batch rows and 4 Master Acceptance rows; `validate` OK.
- Draft PR opened: https://github.com/aigorahub/elves/pull/297.

## 2026-11-28 plan review and revision 2

- Plan feedback at `e282e84` from t4nf (accept with changes), Sol t4nz, Neon t4p0, and Carbon t4p1 (approve with adjustments). Files: `.elves/runtime/plan-review-{t4nf-worker,sol,neon,carbon}.md` (untracked).
- Adopted by all or most: B3 does its own stdlib group cleanup and B4 deletes `_terminate_and_reap_process_group` and the selector helpers; `api-break-approvals.json` owned by B4, B5, B8, and B7 (`Unreleased` until B7); B1-A3 covers `not-applied`; the legacy cancel paragraph moves to B4; B3 owns the `implement gate` parser (`--timeout-seconds`, default 3600, no ceiling); B6 commits to shared files after B5; full-run-only exclusions protect the native worker; the re-baseline uses one digest flag mirroring `--ack-high-risk-checkpoint`; B7 adds the canonical landing check.
- Split: the re-baseline wake moved from B6 into new batch B8 (B6 keeps B6-A2..A4; B6-A1 and B6-A5 became B8-A1..A3). Order B6, B8, B7.
- Lead decisions under John's "no silly limits" direction: dropped the owned-path condition on `--merged-head` (t4nf and Neon for, Sol for keeping); the batch-id fix refuses only duplicates and dependencies on another lane's batch, with no trunk-membership rule (t4nf question, Carbon proposed the stricter form); repeats succeed by state and keep the original result and reason (Sol proposed refusing a different reason).
- Rejected: Neon's numbering correction (items 18/19/20). The plan follows the final action list, where item 18 is the `omp-cli` refusal and item 19 the SIGTERM reaping; Neon cited the older decision-memo numbers.
- Accepted risk filed: https://github.com/aigorahub/elves/issues/298 (HEAD moves before the merge).
- Sol reviewer quota at revision: 7% weekly, 0 saved resets. Fallback order recorded in the plan.

## B3 closed

- B3 Close `5bd99d5` (Implement `818649c`), writer t4nf. Worker gates: `tests.test_cobbler_agents_implement` 79 OK, 3 skipped; `check_repo_consistency` OK. Worker reports all 5 new tests fail on 9e9f5bb. Unsure: unreadable HEAD refuses ok; broken state file stops a gate without `--cwd`; SIGTERM handler only when SIG_DFL; Popen-to-wait window; 24 h wait slices.
- Review sent to Neon t4p0 and Carbon t4p1 at `5bd99d5` (diff `2e06fce..5bd99d5`).
- B3 review, Neon t4p0 at `5bd99d5`: APPROVE, no blocking findings (`.elves/runtime/review-B3-neon.md`). Ran on a git archive export: 79 OK, 3 skipped; the 5 new tests fail on 9e9f5bb. Advisories: `expanduser()` on the recorded worktree path (deferred hygiene); reject `--timeout-seconds inf` (declined by the lead: an explicit `inf` is the caller's choice, and John wants no extra limits); `B3-A2` checked by reading.
- B3 review, Carbon t4p1 at `5bd99d5`: APPROVE, no blocking findings (`.elves/runtime/review-B3-carbon.md`). Ran 79 OK and 83 neighboring tests OK, consistency OK, strict public-API gate ok (one compatible change: `implement gate`); all 5 new tests fail on 9e9f5bb. Advisories: the `inf` timeout (same decision as above); keep `_pid_is_executable` when B4 removes the exec test helpers (forwarded to t4nf). Carbon is processing the unsure-area addendum; any change is logged on arrival.
- B3 status: two approvals at `5bd99d5`.

## B1 closed

- B1 Close `3852e7a` (Implement `89e6e6b`), writer t4nf. Worker gates: `tests.test_team_lanes` and `tests.test_elves_landing_check` 99 OK on Python 3.12 with SQLite 3.54.1; consistency OK; new defect tests fail on 9e9f5bb. New code `team_lanes_dependency_closed`. Unsure: no-run-table files count as missing; not-applied with a removed writer worktree leaves the lane completed and the exit is cancel; the resend test patches `sqlite3.connect`. Note for B5: `tests/test_team_lanes.py:20` imports `LaneSupervisor`.
- Review sent to Neon t4p0 and Carbon t4p1 at `3852e7a` (diff `5bd99d5..3852e7a`).
- Carbon's B3 addendum on the four unsure areas: verdict unchanged (APPROVE). All four are sound; it advises against signal masking around Popen and confirms the 24 h slices avoid a poll() OverflowError, which keeps --timeout-seconds uncapped.
- John (2026-11-28): keep t4nf running end to end; the reviewers and the lead clean up in its wake. The lead now fixes review findings itself, with Claude subagents, and sends each fix to the reviewer whose finding it answers. t4nf told to keep going.
- t4nf file locks (2026-11-28): in use for B2 (team_lanes.py, test_team_lanes.py, parallelves.md, parallel_lanes.py, test_parallel_lanes.py), B4 phase 2 (implement.py, cobbler_agents.py, test_cobbler_agents_implement.py), B6/B8 (git_contract.py, full_run_monitor.py, full_run.py, test_full_run_supervisor.py), B4-owned (grok-implementer-launch-prompt.md, api-break-approvals.json). Cleanup holds until t4nf releases each file.
- B1 review, Carbon t4p1 at `3852e7a`: APPROVE, no blocking findings (`.elves/runtime/review-B1-carbon.md`). SQLite 3.54.1; 99 OK; consistency and strict public-API gate OK; all 6 new tests fail on 9e9f5bb for their defects. Unsure areas judged sound; one advisory note (an unrelated SQLite file with no run table reads as missing), no action.
- B1 review, Neon t4p0 at `3852e7a`: APPROVE, no blocking findings (`.elves/runtime/review-B1-neon.md`). Advisories: an unrelated SQLite file with no run table reads as missing (no action); reconcile is not in the resend test (no action, same pattern). B1 status: two approvals at `3852e7a`.

## B6 closed

- B6 Close `07a9164` (Implement `b7b57e7`), writer t4nf. Worker gates: `tests.test_full_run_supervisor` and `tests.test_native_worker_shared_refs` 227 OK, 1 skipped; 5 related modules 65 OK; the four new tests fail on 9e9f5bb. New: keyword `exclude_routine_local_refs` (default False), state `remote_ref_audit_deferred_at` and `remote_ref_audit_frozen_at`, next_action `driver_wake_remote_audit_deferred`, reconstruction reason `remote_ref_audit_deferred`. Unsure: no origin audit after the freeze; a feature-branch push after completion still fails via head mismatch; one ps scan timeout under load 42 passed on rerun.
- Review sent to Neon t4p0 and Carbon t4p1 at `07a9164` (diff `fe61daa..07a9164`, B6 commits only).
- B6 review, Neon t4p0 at `07a9164`: CHANGES REQUIRED, one blocking finding (`.elves/runtime/review-B6-neon.md`): the first production completion poll inside the remote-audit cadence does not set `remote_ref_audit_frozen_at`, although its reconcile ran a clean remote audit, so a teammate push before the next poll fails an attested run (B6-A3 not met). Reproduced on a FAKE_DEVIN run. The current test hides it with an extra monitor call. B6-A2 and B6-A4 met; native worker unaffected (34 OK). Fix sent to t4nf, which holds the B6 files for B8, as a B6 Review commit.
- t4nf accepted the B6 finding: the fix (freeze on a successful reconcile remote audit, cache stamp, deferral cleared, payload field) and the teammate test change (push right after the first completed poll, checked to fail on 07a9164) commit as Batch 6/8 Review before any B8 commit. Delta review goes to Neon.
- B6 review, Carbon t4p1 at `07a9164`: CHANGES REQUIRED, two blocking findings (`.elves/runtime/review-B6-carbon.md`): (1) the exit poll runs incremental, so production does not freeze (same root as Neon's) and the fixture path runs no terminal remote audit; fix: make the exit poll a full remote audit; (2) `reconstruct_missing_report` leaves the deferral set and the freeze unset after a clean remote audit. Both reproduced. Sent to t4nf for the same B6 Review commit. Delta review: Neon and Carbon.

## B4 closed

- B4 commits `fe61daa` (Implement, deletions), `c5ff3ce` (Implement, prepare rerun), `8f8b1c5` (Close), writer t4nf. `fe61daa` also edits `.ai-docs/architecture.md` and `.ai-docs/gotchas.md` (not listed in the plan; reviewers asked to judge). Review sent to Carbon t4p1 and Neon t4p0 at `8f8b1c5`.
- t4nf B4 report: gates 122 OK; strict gate OK with 2 approvals at Unreleased; 28 of 30 importer files pass, 2 also fail on base (Fugu LocalCliRunnerTests, a load-dependent full-run Grok test). Unsure: state with no session id plus a passed --session-id is the same session (untested); Python adapter=opencode-cli gets OpenCode defaults; launch and resume-batch JSON exit always 0. Released for lead cleanup: implement.py, test_cobbler_agents_implement.py, the three legacy references, learnings.md, .ai-docs. Still held: cobbler_agents.py, api-break-approvals.json.

## 2026-11-28 plan revision 3 (delta reviews of revision 2)

- Sol t4nz: CHANGES (`.elves/runtime/plan-delta-review-sol.md`). Neon t4p0: OK, two advisories (`plan-delta-review-neon.md`). Carbon has B4 and B6 work; its delta review is deferred.
- Adopted from Sol: B2-A4 fast-forwards the L2' checkout before start; B2-A1's later driver commit edits a lane-owned path; new B8-A4 (only the driver can clear the wake; worker exit while the wake is pending does not attest completion); B7-A2 no longer cites the landing check, which is circular because the check requires every box, so the check is a lead gate on the named acceptance commit; M-A2 and the packet now agree that PR CI decides the Fugu and LocalCliRunnerTests failures; the packet names the API-only gate for `Unreleased` approvals before B7. Lead verified the `--ci` version default at `scripts/verify_repo.py:827-833` and `1909-1912`.
- Adopted from Neon: the stale B6 shared-file order line is removed (B8 owns those files); B8 focused tests add the public-API and consistency suites.
- Sol confirmed the three lead decisions.
- B4 review, Carbon t4p1 at `8f8b1c5`: APPROVE, no blocking findings (`.elves/runtime/review-B4-carbon.md`). 212 + 83 + 27 tests OK; strict gate reports exactly the two approved breaks; `release_checklist.py --allow-unreleased` 0 failures; no live references to the deleted code; all 6 new tests fail on 9e9f5bb. The .ai-docs edits are correct. Unsure areas sound. Advisory: a subtest for the sessionless prepare then --session-id flow (banked as deferred hygiene; decision after Neon's review).

## B2 closed

- B2 Close `09a1b7f` (Implement `59bf4b3`), writer t4nf. Worker gates: team-lane, parallel-lane, and landing-check suites 160 OK on SQLite 3.54.1; consistency OK; all 4 new tests fail on 9e9f5bb. Unsure: a long rev-list may stop at `team_lanes_git_output_limit` before `reconcile_ambiguous` (both refuse); the validator skip is covered through register only. Released: `team_lanes.py`, `tests/test_team_lanes.py` (except the `LaneSupervisor` parts). Review sent to Carbon t4p1 and Neon t4p0 at `09a1b7f`.
- B4 review, Neon t4p0 at `8f8b1c5`: APPROVE, no blocking findings (`.elves/runtime/review-B4-neon.md`). Advisories: a new session keeps the old `created_at`; a subtest for the sessionless prepare then `--session-id` flow (same as Carbon). B4 status: two approvals at `8f8b1c5`. The lead fixes both advisories in released files.
- Lead cleanup `8051e4f` (B4 Review): new prepare session gets its own `created_at`; subtest for the late OpenCode session id. Fails on 8f8b1c5 for the `created_at` defect; 64 OK. Delta review queued with Neon and Carbon after their B2 reviews.
- B4 delta review of `8051e4f`: Carbon APPROVE, Neon APPROVE. B4 complete at `8051e4f`.
- B2 review, Neon t4p0 at `09a1b7f`: APPROVE, no blocking findings and no advisories (`.elves/runtime/review-B2-neon.md`). The merged-head proofs admit at most one commit; a cancelled lane cannot reach integrate; both unsure areas acceptable.
- B2 review, Carbon t4p1 at `09a1b7f`: APPROVE, no blocking findings (`.elves/runtime/review-B2-carbon.md`). B2 status: two approvals at `09a1b7f`; complete.
