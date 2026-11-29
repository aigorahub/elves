# Plan: Lifecycle repairs from the 2026-11-28 lifecycle deep dive (Elves 2.46.0)

> Staged plan for Elves. Revision 3: revision 2 after plan reviews by t4nf, Sol, Neon, and Carbon, plus the revision 2 delta reviews by Sol and Neon.
>
> **Source:** the reviewed action list at
> `/Users/john/aigora/audits/20261128-110239/reports/elves-lifecycle-deep-dive-review-action-list.md`,
> with John's adopted decisions in `elves-lifecycle-deep-dive-decisions-neon.md` (same directory).
> Item numbers (item 1 to item 19) are the final action list's numbers. Neon's decision memo uses
> older numbers for some items; the action list wins. The C, T, L, and P criteria are the audit's
> scratch criteria in `test_deep_synth.py`, `test_deep_team_lanes.py`, `test_deep_recovery.py`,
> `test_reply_checks.py`, and `test_reply_checks2.py` under
> `/private/tmp/claude-501/-Users-john-aigora-audits-20261128-110239-worktrees-elves/42181841-57c3-416e-a6f5-a3d1563c49ce/scratchpad/deep/synth/`.
> Each criterion below states its input and expected result, so the repository tests stand alone.
>
> **Staged workspace:**
> - Branch: `feat/lifecycle-repairs-2.46.0`
> - Worktree: `/Users/john/aigora/dev/elves-lifecycle-repairs-2-46-0`
> - Audit and comparison base / collision tripwire: `9e9f5bb27a8032839e2592383b3586b65910a3db`
> - Implementation starts at the latest staging commit on the branch (revision 2).

## Mission

Fix the team-lane, legacy implement, Parallelves planning, and full-run ref-audit defects that the
lifecycle deep dive and its reviews confirmed, and remove the dead or unwired surfaces John chose to
delete. The result is a landable PR for Elves 2.46.0.

## Scope

### In Scope

- Every item in the action list's priority 1, 2, and 3 sections (items 1 to 19).
- Version bump to 2.46.0 with CHANGELOG, synced version narration, and API break approvals.

### Out of Scope

- The dropped items: the `LaneSupervisor.reconcile()` demotion fix, the provisional re-gate record
  and `resume-batch` warning, and the `_gate` `IndexError` guard.
- **Accepted risk:** after an integration reservation, if the driver HEAD moves before any merge
  (`team_lanes.py:469-470`), no command moves the lane out of `integrating`. It stays blocked for
  inspection. Filed as a GitHub issue for a later run.
- Any change to actor checks, contributor exclusion, or writer-gate authorization beyond what an
  item states.
- New findings outside these items. Report them to the lead, who files issues.

## Non-negotiables

- John's direction for code: no arbitrary limits, caps, allowlists, or refusals of valid input, and
  no guards for cases that cannot happen. A limit or timeout exists only for a concrete reason, and
  its comment states it. Prefer deleting dead or unwired surface over patching it.
- Tests follow the repository rules: the fewest tests that catch real failures, at the public
  boundary. A defect regression test fails on 9e9f5bb because of the defect. Guards of existing
  behavior and doc changes pass on both. Extend an existing test before adding one. No tests for
  what types enforce, no mocks of the code under test, no SQLite byte comparisons.
- Comments explain why only.
- Never `git reset --hard`, force push, or rebase. Never merge. John owns merge.
- Keep every pinned phrase in `scripts/consistency_policy.py` valid.
- Parallel subagents in this one worktree edit pairwise-disjoint files. One integrator (t4nf) owns
  commits.
- Local failures that do not block: Fugu catalog tests (John stopped using Fugu on 2026-11-27) and
  `tests.test_provider_shortcuts.LocalCliRunnerTests` in a scrubbed environment. CI on the PR
  decides these.

## Batches

Order: B1 then B2. B3 then B4. B5 after B2 and B4. B6 any time. B8 after B6 and B5. B7 last.

### Batch 1 [B1]: Team-lane store recovery

- **Intent / why:** a crash, a lost reply, or a refused `init` can leave a team-lane run stuck with
  no command exit.
- **Non-obvious rationale:** the probe stays `?mode=rw` (read-write, no create), because plain
  read-write creates an empty database if the file disappears. `reconcile` proves the result from
  the driver repository, as `readiness_check` does at `team_lanes.py:539`, for both outcomes.
  Mutations return the status built inside their own transaction, and a repeat of the same request
  returns the current state instead of refusing.
- **Build On targets:** `LaneStore._transaction`, `_database_transaction`, `_result_history`,
  `readiness_check` in `scripts/cobbler_runtime/team_lanes.py`.
- **Owned surfaces:** `scripts/cobbler_runtime/team_lanes.py`, `tests/test_team_lanes.py`,
  `references/parallelves.md` (unpinned lines only).
- **Forbidden surfaces:** run memory files, other modules.
- **Failure modes / pitfalls:** the hot-journal test fails before the fix only on affected SQLite
  builds (3.54.1 fails; Apple 3.51.0 does not). Record `sqlite3.sqlite_version` in the evidence and
  run it once on an affected build. No version allowlist in code. The dependency refusal checks only
  the new lane's own `depends_on`, so registering an unrelated lane after a cancel still works.

**Tasks:** items 1, 2, 3, 4, 7, and 9.

**Acceptance criteria:**
- [ ] B1-A1: A copy of a ledger with a hot rollback journal returns its pre-crash state from `status()` instead of `OperationalError` (item 1, criterion T5 and its control), with the SQLite version recorded.
- [ ] B1-A2: After a refused linked `team-lanes init`, `status()` reports `team_lanes_state_missing` and a later `init` of the same path succeeds; a damaged non-empty database still reports an error (item 2, criterion C2).
- [ ] B1-A3: With the exact reserved merge at HEAD, `reconcile --outcome integrated` succeeds when the writer worktree is removed, dirty, or switched; with HEAD still at the reservation's `driver_head`, `reconcile --outcome not-applied` succeeds in the same three cases (item 3, criteria C1a, C1b, C1c).
- [ ] B1-A4: `references/parallelves.md` says to keep the writer worktree unchanged until `status` shows the lane `integrated`, and says the driver may then remove it (item 4).
- [ ] B1-A5: Repeating `complete` (same worker and `--result-head`), `fail`, `cancel`, or `abandon` on a lane or ledger already in the requested state returns ok with no state change and keeps the original result and reason; `cancel` on a `failed` lane still writes; a mutation reports success even when a second transaction would fail (item 7, criterion C11, one test with a subtest per verb).
- [ ] B1-A6: `readiness_check` reports storage errors as `team_lanes_storage_failed`, checked through `elves_landing_check` (item 7).
- [ ] B1-A7: `register` refuses a new lane whose own `depends_on` names a cancelled or failed lane, with its own code; existing dependants still get the cancellation diagnosis at `start` (item 9, criterion C3).
- [ ] B1-A8: The existing team-lane tests still pass, including the pinned refusal at `tests/test_team_lanes.py:278-286`.

**Docs likely touched:** `references/parallelves.md`.
**Risk:** `standard` — reconcile changes recovery semantics.
**Caution:** keep the exact parents and tree check in `reconcile integrated`.
**Affected surfaces:** `team_lanes.py`.
**Constitution impacts:** none.
**Review focus:** reconcile proof from the driver repository; a repeat never hides a real state change.
**Focused tests:** `tests.test_team_lanes`, `tests.test_elves_landing_check`.
**Depends on:** none.

### Batch 2 [B2]: Team-lane recovery routes

- **Intent / why:** a moved driver branch has no safe exit, and a cancelled lane blocks a
  replacement writer.
- **Non-obvious rationale:** the explicit `--merged-head` flag keeps the default refusal that
  `tests/test_team_lanes.py:278-286` pins. The flag needs only the proofs that identify the
  reserved merge: M's parents are `[driver_head, lane_head]`, M's tree is `expected_tree`, and M is
  on HEAD's first-parent chain. Later driver edits to lane paths are normal after integration
  (`readiness_check` accepts them), so the flag does not refuse them. Replacement keeps worktree,
  branch, and session uniqueness and the contributor exclusion ledger.
- **Build On targets:** `reconcile` (after B1), the overlap loop of `validate_lane_partition`.
- **Owned surfaces:** `scripts/cobbler_runtime/team_lanes.py`, `scripts/cobbler_runtime/parallel_lanes.py` (overlap loop only), `tests/test_team_lanes.py`, `tests/test_parallel_lanes.py`, `references/parallelves.md` (unpinned lines).
- **Failure modes / pitfalls:** skip cancelled pairs inside the overlap loop; do not drop cancelled lanes from the validator's input, or the dependency check breaks.

**Tasks:** items 13 and 16.

**Acceptance criteria:**
- [ ] B2-A1: After reserve, merge M, and one more driver commit that edits a lane-owned path, `reconcile --outcome integrated --merged-head M` records `merged_head = M` and `readiness_check` passes at HEAD (item 13).
- [ ] B2-A2: The flag refuses a commit off HEAD's first-parent chain and a commit with other parents or another tree; without the flag the pinned refusal stays (item 13).
- [ ] B2-A3: After L1 is cancelled, a new lane L3 with L1's surfaces on a fresh worktree, branch, and session registers as pending; a cancelled lane's worktree, branch, or session still cannot be reused, and two active lanes still cannot overlap (item 16, criterion T2 and its guard).
- [ ] B2-A4: With L2 depending on cancelled L1, the driver cancels L2, registers L2' depending on L3, integrates L3, fast-forwards the L2' checkout to the new driver tip, and starts L2' (item 16).
- [ ] B2-A5: `start` on a lane whose dependency was cancelled gets a message that names the cancellation, and `references/parallelves.md` states the replacement rule (item 16).

**Docs likely touched:** `references/parallelves.md`.
**Risk:** `standard` — new recovery flag.
**Affected surfaces:** `team_lanes.py`, `parallel_lanes.py`.
**Constitution impacts:** none.
**Review focus:** the `--merged-head` proofs identify the reserved merge exactly; a cancelled writer can never be integrated.
**Focused tests:** `tests.test_team_lanes`, `tests.test_parallel_lanes`.
**Depends on:** B1.

### Batch 3 [B3]: Legacy gate bounds and evidence

- **Intent / why:** the legacy gate can hang without limit, test the wrong checkout, record a commit
  it did not test, and leave orphans on SIGTERM.
- **Non-obvious rationale:** the timeout and closed stdin are a contract requirement
  (`SKILL.md:926-927`). Default 3600 seconds (the current `_EXEC_TIMEOUT_SECONDS` value), override
  with `implement gate --timeout-seconds`, no ceiling, no environment variable. Group cleanup is a
  short stdlib routine inside the gate: start the child with `start_new_session=True`; on timeout
  or any exception (including `KeyboardInterrupt` and SIGTERM), send SIGTERM to the group, wait a
  short grace, send SIGKILL, then `wait()`. Do not reuse `_terminate_and_reap_process_group`; it
  depends on the exec selector and descendant supervisor that B4 deletes. Re-raise SIGTERM only
  after `_managed_implement_env` exits, so the temp directories are removed.
- **Build On targets:** `run_gate`, `_git_rev_parse`, `detect_native_grok_goal`,
  `_managed_implement_env` in `scripts/cobbler_runtime/implement.py`; the `implement gate` parser
  in `scripts/cobbler_agents.py`.
- **Owned surfaces:** `scripts/cobbler_runtime/implement.py` (gate paths), `scripts/cobbler_agents.py` (`implement gate` parser, dispatch, and help), `tests/test_cobbler_agents_implement.py` (gate tests), `references/grok-implementer-launch-prompt.md` (gate example).
- **Forbidden surfaces:** the `--exec` code (B4 removes it).
- **Failure modes / pitfalls:** split the mock at `tests/test_cobbler_agents_implement.py:1092-1093` (test at 1069), which feeds both the gate command and `_git_rev_parse`. `detect_native_grok_goal` already has a timeout and also runs through full-run; only add closed stdin there.

**Tasks:** items 5, 8, and 19.

**Acceptance criteria:**
- [ ] B3-A1: A gate whose test hangs ends within the bound, reaps the child group, writes a failed gate record, and returns a CLI failure; a gate whose test reads stdin gets end-of-file (item 5, criteria C10a and C10b).
- [ ] B3-A2: `_git_rev_parse` runs with closed stdin and a timeout, and `detect_native_grok_goal` runs with closed stdin (item 5).
- [ ] B3-A3: The gate records the HEAD it tested; if HEAD moved during the gate, or the tip read fails, the gate is not ok. Without `--cwd` it tests the prepared worktree, an explicit `--cwd` wins, and with no preparation it falls back to the repository root. The doc example passes `--cwd` (item 8, criteria C6 and C7).
- [ ] B3-A4: SIGTERM or SIGINT to the gate leaves no live test child and no `elves-impl-*` directory, and a SIGTERM ends the gate by SIGTERM (item 19, criterion L2 extended), with redaction and the existing failure record preserved.

**Docs likely touched:** `references/grok-implementer-launch-prompt.md`.
**Risk:** `standard` — signal handling.
**Caution:** POSIX-only tests skip cleanly elsewhere.
**Affected surfaces:** `implement.py`, `cobbler_agents.py`.
**Constitution impacts:** none.
**Review focus:** signal and cleanup ordering; no leaked handlers.
**Focused tests:** `tests.test_cobbler_agents_implement`.
**Depends on:** none.

### Batch 4 [B4]: Legacy route removals and prepare reruns

- **Intent / why:** `--exec` cannot run on any platform, `omp-cli` is half-wired in the legacy
  route, and a bare `prepare` rerun corrupts the recorded route.
- **Non-obvious rationale:** deletion makes F8 impossible. Delete `_terminate_and_reap_process_group`,
  `_signal_process_group`, `_drain_selector_until`, and `_close_selector_streams` with the rest of
  the exec code. Keep the omp helpers that `full_run.py` uses (`resolve_implement_model`,
  `_build_omp_launch_argv`, `build_launch_argv`). Refuse `omp-cli` inside `prepare_implement` and
  `launch_payload` after `reject_fugu_implementation_route`; do not add `choices=` to the
  `--adapter` parser.
- **Build On targets:** `prepare_implement`, `launch_payload`, `resume_batch_payload`, the
  `implement` parsers in `scripts/cobbler_agents.py`.
- **Owned surfaces:** `scripts/cobbler_runtime/implement.py`, `scripts/cobbler_agents.py` (implement parsers, help, and print branches), `tests/test_cobbler_agents_implement.py`, `references/grok-implementer-launch-prompt.md`, `references/cobbler-setup-recipes.md`, `references/community-grok-plugin-ideas.md`, `docs/elves/learnings.md` (the `--exec` line at 325), `api-break-approvals.json`.
- **Forbidden surfaces:** full-run code paths.
- **Failure modes / pitfalls:** keep the word "legacy" in each edited launch-prompt paragraph (`scripts/consistency_policy.py:349-354`), avoid `full-run-*` there (358, 363), and keep `cobbler_agents.py implement prepare` pinned (1874). Commit the deletions (items 17 and 18) as their own slice before the `prepare` fix (item 15).

**Tasks:** items 15, 17, and 18; the `--exec` doc lines and the legacy cancel paragraph of item 12.

**Acceptance criteria:**
- [ ] B4-A1: `--exec`, `exec_process`, the dead bounded-exec and process-supervision code, `humanize_grok_failure`, the dead print branches, and their mock-only tests are gone, and the help text no longer mentions `--exec`; `implement launch --exec` and `implement resume-batch --exec` are both refused and leave `state.json` unchanged (item 17).
- [ ] B4-A2: The `--exec` and `error_human` doc lines are removed from the three references and from `docs/elves/learnings.md:325`, and the legacy launch prompt has a cancel paragraph: the host stops the worker, then the operator runs `gate --cwd <worktree> --batch N` and `resume-batch --session-id <id>` (item 12 part).
- [ ] B4-A3: Legacy `prepare_implement` and `launch_payload` refuse `omp-cli`, including a legacy state already saved with `omp-cli`, with a hint to the omp full-run or native-worker route; the full-run omp tests and `tests/test_cobbler_agents_implement.py:157-180` still pass (item 18).
- [ ] B4-A4: A bare `implement prepare` rerun through the CLI for the same session, with the session id omitted or repeated, keeps the recorded worktree and route (adapter, model, executable, branch, lane, Git mode, permission mode) for a non-default route; first-call defaults are unchanged; an explicit adapter change does not carry provider-specific values across; a new session clears `last_batch` and `last_packet` and is not bound to the old worktree; the merged values pass the Fugu-route and `dontAsk` checks (item 15, criteria L5, the L5 guard, C8, C9).
- [ ] B4-A5: The strict public-API gate passes, with one `api-break-approvals.json` entry for each break the gate reports, at `release: "Unreleased"`.

**Docs likely touched:** the three references, `docs/elves/learnings.md`.
**Risk:** `standard` — large deletion.
**Caution:** run every test file that imports `implement` after the deletion.
**Affected surfaces:** `implement.py`, `cobbler_agents.py`.
**Constitution impacts:** none.
**Review focus:** nothing live depended on the deleted code.
**Focused tests:** `tests.test_cobbler_agents_implement`, `tests.test_omp_cli_adapter`, `tests.test_provider_shortcuts`, `tests.test_public_api_snapshot`.
**Depends on:** B3.

### Batch 5 [B5]: Parallelves planning truth

- **Intent / why:** the planning output and docs claim supervision and checks that do not run, the
  recipe can fork from a stale trunk, and the validator misreads batch ids.
- **Non-obvious rationale:** remove the unwired helpers instead of patching them; the pinned lines
  `references/parallelves.md:16` and `132` already say no runtime supervision exists. The batch-id
  fix refuses only the defect: one batch id in two lanes, or in a lane and the trunk, and a lane
  depending on a batch that another lane owns. It does not require every `B<n>` dependency to be
  listed in the trunk.
- **Build On targets:** `validate_lane_partition`, `width_test`, `parse_lanes_block`, `cmd_lanes`.
- **Owned surfaces:** `scripts/cobbler_runtime/parallel_lanes.py`, `scripts/cobbler_runtime/__init__.py` (exports), `scripts/cobbler_agents.py` (`lanes validate` and `lanes plan`), `tests/test_parallel_lanes.py`, `tests/test_team_lanes.py` (supervisor test only), `tests/test_v2_22_backlog_features.py` (supervisor test only), `references/parallelves.md`, `references/host-parity.md`, `SKILL.md:1010`, `AGENTS.md:240`, `api-break-approvals.json`.
- **Forbidden surfaces:** pinned lines 16, 78, 98, and 132 of `references/parallelves.md`; pinned lines 98-101 and 108-112 of `references/host-parity.md`; history docs (old `CHANGELOG.md` entries, `docs/elves/*` run records, `docs/reviews/*`).
- **Failure modes / pitfalls:** the `_lane()` fixture in `tests/test_parallel_lanes.py:53-60` gives every lane batch `B2`; give each fixture lane its own batch. Pass the parsed trunk from `cmd_lanes` into the validator, and keep an omitted trunk compatible (`tests/test_parallel_lanes.py:219-221`). `width_test` gate 1 skips batch tokens.

**Tasks:** items 6, 10, 11, and 12 (the parts not in B4).

**Acceptance criteria:**
- [ ] B5-A1: The separate-clone recipe pushes the completed trunk-batch tip to the mirror, fetches in the lane clone before `switch`, and says to check the lane start against that commit; a local mirror check starting from a stale lane clone proves the lane starts at the completed trunk commit (item 6).
- [ ] B5-A2: Through `lanes validate` and `lanes plan` on a real plan: a `B0` trunk dependency is accepted, a batch id in two lanes or in a lane and the trunk is refused, and a lane depending on a batch another lane owns is refused, including with a declared empty trunk (item 10, criteria C4, C5a, C5b).
- [ ] B5-A3: `LaneSupervisor`, `LaneRuntimeState`, `validate_lane_staging`, and the `supervisor` and `staging_ok` keys are gone, with their SKILL.md, AGENTS.md, and export mentions; the strict public-API gate passes, with approvals for any break it reports (item 11).
- [ ] B5-A4: The docs say the driver keeps lane disposition in the session's lane row and review evidence in the execution log, document `--risk <highest batch risk>`, state that registered lanes integrate only through `team-lanes integrate`, and say `status()["ready"]` checks the ledger only (items 11 and 12).

**Docs likely touched:** `references/parallelves.md`, `references/host-parity.md`, `SKILL.md`, `AGENTS.md`.
**Risk:** `standard`.
**Affected surfaces:** `parallel_lanes.py`, `cobbler_agents.py`.
**Constitution impacts:** none.
**Review focus:** no live caller of the removed helpers; pins intact.
**Focused tests:** `tests.test_parallel_lanes`, `tests.test_team_lanes`, `tests.test_v2_22_backlog_features`, `tests.test_public_api_snapshot`, `tests.test_check_repo_consistency`.
**Depends on:** B2, B4.

### Batch 6 [B6]: Full-run ref audit fixes that need no new authority

- **Intent / why:** routine local Git activity, an unreachable origin, or a push after completion
  fails a good full run, and the failure sticks.
- **Non-obvious rationale:** these three fixes change no authority rule. The `refs/stash` and
  `refs/remotes/origin/*` exclusions apply to the full-run local snapshot only, through an explicit
  parameter, so the native worker keeps its current checks.
- **Build On targets:** `snapshot_protected_refs`, `verify_protected_refs_unchanged`
  (`git_contract.py`), the monitor (`full_run_monitor.py:104-112`, `595-621`, `781-815`),
  `reconstruct_missing_report` (`full_run.py:6695-6724`), `reconcile_full_run_with_git`
  (`full_run.py:7128-7148`); follow-up finding 1 in
  `/Users/john/aigora/audits/20261128-110239/reports/elves-follow-up.md`.
- **Owned surfaces:** `scripts/cobbler_runtime/git_contract.py`, `scripts/cobbler_runtime/full_run_monitor.py`, `scripts/cobbler_runtime/full_run.py`, `tests/test_full_run_supervisor.py`.
- **Forbidden surfaces:** `native_worker.py` behavior.
- **Failure modes / pitfalls:** the fixture path skips the production finalization call at completion; keep one test that reaches it.

**Tasks:** item 14 (the exclusions, the deferred audit, and the completion freeze).

**Acceptance criteria:**
- [ ] B6-A2: An unreachable origin defers the audit: the run keeps its status, readiness, reconcile, and report reconstruction stay blocked, and one successful audit clears the deferral; a failed read never marks the audit current (criterion F1 unreachable origin).
- [ ] B6-A3: After a validated completion with a successful terminal audit, a push to origin keeps the run `complete` through later monitor and reconcile calls; an exit while the audit is deferred cannot attest completion.
- [ ] B6-A4: In a full run, `refs/stash` and `refs/remotes/origin/*` movement no longer fails the run; local tag, notes, replace, and protected-branch creation still fails (`tests/test_full_run_supervisor.py:7587-7604` and `7631-7676` unchanged); native-worker ref checks are unchanged (criterion F1 local stash).

**Risk:** `high` — protected-ref audit.
**Affected surfaces:** `git_contract.py`, `full_run_monitor.py`, `full_run.py`.
**Constitution impacts:** protected-ref authority stays host-owned.
**Review focus:** the native worker is unaffected; a deferred audit never becomes a pass.
**Focused tests:** `tests.test_full_run_supervisor`, `tests.test_native_worker_shared_refs`.
**Depends on:** none (commits to shared files after B5).

### Batch 8 [B8]: Full-run foreign ref movement re-baseline

- **Intent / why:** any ref movement on origin by someone else fails a good full run.
- **Non-obvious rationale:** the audit cannot tell who moved a remote ref, because a worker can hold
  push credentials. So the driver decides, and the rule is concrete. Local ref movement fails
  closed. Remote movement other than the feature branch becomes a wake that blocks readiness,
  reconcile, and report reconstruction. The wake carries the readable delta and one digest of it.
  The driver clears it by passing that digest to one flag on `full-run-monitor` and `full-run-await`,
  mirroring `--ack-high-risk-checkpoint`, or stops the run with `full-run-stop`. A digest for any
  other delta is refused. There is no blanket re-baseline.
- **Build On targets:** the high-risk checkpoint acknowledgement (`full_run_monitor.py:63`, `516-527`; `cobbler_agents.py:2419`, `2463`), B6's audit changes.
- **Owned surfaces:** `scripts/cobbler_runtime/git_contract.py`, `scripts/cobbler_runtime/full_run_monitor.py`, `scripts/cobbler_runtime/full_run.py`, `scripts/cobbler_agents.py` (the acknowledgement flag), `tests/test_full_run_supervisor.py`, `references/grok-open-source-worker.md`, `references/parallelves.md`, `references/host-parity.md`, `api-break-approvals.json` if the gate reports a break.
- **Failure modes / pitfalls:** never re-baseline silently; use the existing full-run lock and state, no new store.

**Tasks:** item 14 (the re-baseline wake).

**Acceptance criteria:**
- [ ] B8-A1: Through the monitor with a local remote, a sibling push to origin produces a wake with the delta and its digest, and readiness, reconcile, and reconstruction stay blocked (criterion P1).
- [ ] B8-A2: Passing the digest of the current delta clears the wake; a digest of a different or stale delta is refused and the wake stays.
- [ ] B8-A4: Only the driver can clear the wake: the commit names the boundary that keeps the worker from running the acknowledgement and a test exercises it (if no such boundary exists, the worker reports that to the lead instead of adding one); a worker exit while the wake is pending does not attest completion.
- [ ] B8-A3: `tests/test_full_run_supervisor.py:7678-7706` expects the wake instead of a sticky failure, and the docs describe the wake, the acknowledgement flag, and the `full-run-stop` alternative.

**Risk:** `high` — protected-ref safety.
**Caution:** a worker must not be able to clear its own wake.
**Affected surfaces:** `git_contract.py`, `full_run_monitor.py`, `full_run.py`, `cobbler_agents.py`.
**Constitution impacts:** protected-ref authority stays host-owned.
**Review focus:** the wake cannot be cleared without the exact current delta; local movement still fails closed.
**Focused tests:** `tests.test_full_run_supervisor`, `tests.test_native_worker_shared_refs`, `tests.test_public_api_snapshot`, `tests.test_check_repo_consistency`.
**Depends on:** B6, B5.

### Batch 7 [B7]: Release 2.46.0

- **Intent / why:** ship the run as one versioned release.
- **Owned surfaces:** version narration (`SKILL.md` metadata, `AGENTS.md`, `README.md`, the guide), `CHANGELOG.md`, `api-break-approvals.json` (release field to `2.46.0`).
- **Forbidden surfaces:** product code except fixes from the final review.
- **Lead-owned steps:** the acceptance evidence in `.elves-session.json`, the final review, the canonical landing check (`python3 scripts/elves_landing_check.py --session .elves-session.json --repo-root .`, a lead gate, not a checkbox), run-doc cleanup, and the post-cleanup tip attestation. The final review and the landing check run on the acceptance commit, before run-doc cleanup. The execution log names the acceptance commit and the post-cleanup PR tip separately.

**Tasks:** bump to 2.46.0, write the CHANGELOG section, change the approval release fields.

**Acceptance criteria:**
- [ ] B7-A1: Version strings read 2.46.0 everywhere the release gate checks, `CHANGELOG.md` describes every behavior change and removal, and each `api-break-approvals.json` entry names release `2.46.0`.
- [ ] B7-A2: The execution log records the final review verdicts and the exact-tip PR CI result, each against the named acceptance commit.

**Risk:** `low`.
**Depends on:** B1 to B6, B8.

## Master Acceptance

- [ ] M-A1: Every action-list item 1 to 19 is done with its criterion, or John records a disposition for it.
- [ ] M-A2: PR CI is green at the final tip, and local `python3 scripts/verify_repo.py --ci --base-ref origin/main` at that tip fails only in the Fugu catalog tests or `tests.test_provider_shortcuts.LocalCliRunnerTests`, if at all.
- [ ] M-A3: Two independent reviewers who did not write the batch approve each batch, and a final review of the cumulative diff by Neon and Carbon has no blocking finding.
- [ ] M-A4: The result is a landable PR that is not merged.

## Review plan

The lead (t4ny) routes reviews and records each verdict against its exact commit. Reviewers are
read-only and never review their own fixes. A fix goes back to the reviewer whose finding it answers.

| Batch | Reviewers |
|---|---|
| B1, B3, B5 | Neon t4p0 and Carbon t4p1 |
| B2, B4 | Carbon t4p1 and Neon t4p0 |
| B6 | Neon t4p0 and Carbon t4p1 |
| B8 | Neon t4p0 and Carbon t4p1 |
| B7 | Neon t4p0 and Carbon t4p1 |
| Final | Neon t4p0 and Carbon t4p1 |

Writer change (John, 2026-11-28 overnight): t4nf (Claude) wrote B1 to B6 and the first B8 slice.
Codex Sol t4nz is the only writer from the handoff onward (rest of B8, B7, and review fixes). Sol
writes, so it reviews nothing in this run, and B8, B7, and the final review go to Neon and Carbon.
