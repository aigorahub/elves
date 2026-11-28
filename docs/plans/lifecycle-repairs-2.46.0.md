# Plan: Lifecycle repairs from the 2026-11-28 lifecycle deep dive (Elves 2.46.0)

> Staged plan for Elves.
>
> **Source:** the reviewed action list at
> `/Users/john/aigora/audits/20261128-110239/reports/elves-lifecycle-deep-dive-review-action-list.md`,
> with John's adopted decisions in `elves-lifecycle-deep-dive-decisions-neon.md` (same directory).
> Item numbers below (item 1 to item 19) are that list's numbers. The C, T, L, and P criteria are
> the audit's scratch criteria under
> `/private/tmp/claude-501/-Users-john-aigora-audits-20261128-110239-worktrees-elves/42181841-57c3-416e-a6f5-a3d1563c49ce/scratchpad/deep/synth/`.
>
> **Staged workspace:**
> - Branch: `feat/lifecycle-repairs-2.46.0`
> - Worktree: `/Users/john/aigora/dev/elves-lifecycle-repairs-2-46-0`
> - Base tip / collision tripwire: `9e9f5bb27a8032839e2592383b3586b65910a3db`

## Mission

Fix the team-lane, legacy implement, Parallelves planning, and full-run ref-audit defects that the
lifecycle deep dive and its four reviews confirmed, and remove the dead or unwired surfaces John
chose to delete. The result is a landable PR for Elves 2.46.0.

## Scope

### In Scope

- Every item in the action list's priority 1, 2, and 3 sections (items 1 to 19).
- Version bump to 2.46.0 with CHANGELOG and synced version narration.

### Out of Scope

- The dropped items: the `LaneSupervisor.reconcile()` demotion fix, the provisional re-gate record
  and `resume-batch` warning, and the `_gate` `IndexError` guard.
- Any change to actor checks, contributor exclusion, or writer-gate authorization beyond what an
  item states.
- New findings outside these items. File them as GitHub issues.

## Non-negotiables

- John's direction for code: do not add arbitrary limits, caps, allowlists, or restrictions that
  refuse valid input. Do not add defensive clutter for cases that cannot happen. A limit or a
  timeout exists only for a concrete reason (a contract line such as `SKILL.md:926-927`, data
  integrity, or a real external limit), and its comment states that reason. Prefer deleting dead
  or unwired surface over patching it.
- Tests follow the repository's test rules: the fewest tests that catch real failures, at the
  boundary, each failing on 9e9f5bb because of the defect. Extend an existing test before adding a
  new one. No tests for what types enforce, no mocks of the code under test.
- Comments explain why only.
- Never `git reset --hard`, force push, or rebase. Never merge. John owns merge.
- Keep every pinned phrase in `scripts/consistency_policy.py` valid unless an item says to change
  it.

## Batches

### Batch 1 [B1]: Team-lane store recovery

- **Intent / why:** a crash, a lost reply, or a refused `init` can leave a team-lane run stuck with
  no command exit.
- **Non-obvious rationale:** the probe must stay read-write without create (`?mode=rw`), because
  plain read-write creates an empty database if the file disappears. `reconcile` must prove the
  result from the driver repository, as `readiness_check` already does. Retries return the
  existing state instead of refusing.
- **Build On targets:** `LaneStore._transaction`, `_database_transaction`, `_result_history`,
  `readiness_check` in `scripts/cobbler_runtime/team_lanes.py`.
- **Owned surfaces:** `scripts/cobbler_runtime/team_lanes.py`, `tests/test_team_lanes.py`,
  `references/parallelves.md` (unpinned lines only).
- **Forbidden surfaces:** run memory files, other modules except as an item names them.
- **Acceptance evidence:** the criteria below, run on the branch and on 9e9f5bb.
- **Failure modes / pitfalls:** the hot-journal criterion fails before the fix only on affected
  SQLite builds (3.54.1 fails, Apple 3.51.0 does not), so record `sqlite3.sqlite_version`.
- **HEAD / run-doc paths / output format:** see the worker packet.

**Tasks:** items 1, 2, 3, 4, 7, and 9.

**Acceptance criteria:**
- [ ] B1-A1: With a hot rollback journal, `status()` returns the pre-crash state instead of `OperationalError` (item 1, criterion T5 and its control).
- [ ] B1-A2: After a refused linked `team-lanes init`, `status()` reports `team_lanes_state_missing` and an unlinked `init` succeeds (item 2, criterion C2).
- [ ] B1-A3: With the exact reserved merge at HEAD, `reconcile --outcome integrated` succeeds when the writer worktree is removed, dirty, or switched (item 3, criteria C1a, C1b, C1c).
- [ ] B1-A4: `references/parallelves.md` says to keep the writer worktree unchanged until `status` shows the lane `integrated` (item 4).
- [ ] B1-A5: Repeating `complete`, `fail`, `cancel`, or `abandon` with the same inputs returns ok with no write, and `readiness_check` maps storage errors to `team_lanes_storage_failed` (item 7, criterion C11 and the same shape for the other verbs).
- [ ] B1-A6: `register` refuses a dependency on a cancelled or failed lane with its own code (item 9, criterion C3).
- [ ] B1-A7: The existing team-lane tests still pass, including the pinned refusal at `tests/test_team_lanes.py:278-286`.

**Docs likely touched:** `references/parallelves.md`.
**Risk:** `standard` — reconcile changes recovery semantics.
**Caution:** do not weaken the exact parents and tree check in `reconcile integrated`.
**Affected surfaces:** `team_lanes.py`.
**Constitution impacts:** none.
**Review focus:** reconcile proof from the driver repository; idempotent retry never hides a real state change.
**Focused tests:** `tests.test_team_lanes`.
**Depends on:** none.

### Batch 2 [B2]: Team-lane recovery routes

- **Intent / why:** a moved driver branch has no safe exit, and a cancelled lane blocks a
  replacement writer.
- **Non-obvious rationale:** the explicit `--merged-head` flag keeps the default refusal pinned by
  `tests/test_team_lanes.py:278-286`. Replacement keeps worktree, branch, and session uniqueness
  and the contributor exclusion ledger.
- **Build On targets:** `reconcile` (after B1), `validate_lane_partition` overlap loop.
- **Owned surfaces:** `scripts/cobbler_runtime/team_lanes.py`, `scripts/cobbler_runtime/parallel_lanes.py` (overlap loop only), `tests/test_team_lanes.py`, `tests/test_parallel_lanes.py`, `references/parallelves.md` (unpinned lines).
- **Forbidden surfaces:** as B1.
- **Acceptance evidence:** below.
- **Failure modes / pitfalls:** the overlap skip must not drop cancelled lanes from the list given to the validator, or the dependency check breaks (the audit's first form did).

**Tasks:** items 13 and 16.

**Acceptance criteria:**
- [ ] B2-A1: `reconcile --outcome integrated --merged-head M` records `merged_head = M` and `readiness_check` passes at HEAD, when M has the reserved parents and tree, is on HEAD's first-parent chain, and no owned path changed after M (item 13).
- [ ] B2-A2: The flag refuses a commit off the first-parent chain, wrong parents or tree, and a later owned-path edit; without the flag the pinned refusal stays (item 13).
- [ ] B2-A3: After a lane is cancelled, a new lane with the same surfaces on a fresh worktree, branch, and session registers as pending, including when another lane depended on the cancelled one (item 16, criterion T2 and its guard).
- [ ] B2-A4: A dependency on a cancelled lane gets a message that names the cancellation, and `references/parallelves.md` states the replacement rule (item 16).

**Docs likely touched:** `references/parallelves.md`.
**Risk:** `standard` — new recovery flag.
**Caution:** keep active-versus-active overlap refusals.
**Affected surfaces:** `team_lanes.py`, `parallel_lanes.py`.
**Constitution impacts:** none.
**Review focus:** the `--merged-head` checks are complete; replacement cannot integrate a cancelled writer.
**Focused tests:** `tests.test_team_lanes`, `tests.test_parallel_lanes`.
**Depends on:** B1.

### Batch 3 [B3]: Legacy gate bounds and evidence

- **Intent / why:** the legacy gate can hang without limit, test the wrong checkout, record a commit
  it did not test, and leave orphans on SIGTERM.
- **Non-obvious rationale:** the timeout and closed stdin are a contract requirement
  (`SKILL.md:926-927`). Use a generous default with an override, not a tight cap.
  `_terminate_and_reap_process_group` already exists for group cleanup.
- **Build On targets:** `run_gate`, `_git_rev_parse`, `detect_native_grok_goal`,
  `_terminate_and_reap_process_group`, `_managed_implement_env` in `scripts/cobbler_runtime/implement.py`.
- **Owned surfaces:** `scripts/cobbler_runtime/implement.py` (gate paths), `tests/test_cobbler_agents_implement.py` (gate tests), `references/grok-implementer-launch-prompt.md` (gate example).
- **Forbidden surfaces:** the `--exec` code (B4 removes it).
- **Acceptance evidence:** below.
- **Failure modes / pitfalls:** with `start_new_session=True`, Ctrl-C no longer reaches the child, so cleanup runs on every exception; re-raise SIGTERM only after `_managed_implement_env` exits. Split the mock at `tests/test_cobbler_agents_implement.py:1092-1093`.

**Tasks:** items 5, 8, and 19.

**Acceptance criteria:**
- [ ] B3-A1: A gate whose test hangs returns `ok: false` within the bound, and a gate whose test reads stdin gets end-of-file (item 5, criteria C10a and C10b).
- [ ] B3-A2: `_git_rev_parse` and `detect_native_grok_goal` run with closed stdin, and `_git_rev_parse` has a timeout (item 5).
- [ ] B3-A3: The gate records the HEAD it tested and reports not ok if HEAD moved during the gate; without `--cwd` it tests the prepared worktree, and the doc example passes `--cwd` (item 8, criteria C6 and C7).
- [ ] B3-A4: SIGTERM to the gate leaves no live test child and no `elves-impl-*` directory, and the gate exits by SIGTERM (item 19, criterion L2 extended).

**Docs likely touched:** `references/grok-implementer-launch-prompt.md`.
**Risk:** `standard` — signal handling.
**Caution:** POSIX-only tests skip cleanly elsewhere.
**Affected surfaces:** `implement.py`.
**Constitution impacts:** none.
**Review focus:** signal and cleanup ordering; no leaked handlers.
**Focused tests:** `tests.test_cobbler_agents_implement`.
**Depends on:** none.

### Batch 4 [B4]: Legacy route removals and prepare reruns

- **Intent / why:** `--exec` cannot run on any platform, `omp-cli` is half-wired in the legacy
  route, and a bare `prepare` rerun corrupts the recorded route.
- **Non-obvious rationale:** deletion makes F8 impossible. Keep `_terminate_and_reap_process_group`
  (B3 uses it) and the omp helpers that `full_run.py` uses (`resolve_implement_model`,
  `_build_omp_launch_argv`, `build_launch_argv`).
- **Build On targets:** `prepare_implement`, `launch_payload`, `resume_batch_payload`, the
  `implement` parsers in `scripts/cobbler_agents.py`.
- **Owned surfaces:** `scripts/cobbler_runtime/implement.py`, `scripts/cobbler_agents.py` (implement parsers and print branches), `tests/test_cobbler_agents_implement.py`, `references/grok-implementer-launch-prompt.md`, `references/cobbler-setup-recipes.md`, `references/community-grok-plugin-ideas.md`.
- **Forbidden surfaces:** full-run code paths.
- **Acceptance evidence:** below.
- **Failure modes / pitfalls:** keep the word "legacy" in every edited launch-prompt paragraph (`scripts/consistency_policy.py:349-354`); keep `cobbler_agents.py implement prepare` pinned at `consistency_policy.py:1874`.

**Tasks:** items 15, 17, and 18, plus the `--exec` doc lines of item 12.

**Acceptance criteria:**
- [ ] B4-A1: `--exec`, `exec_process`, the dead bounded-exec code, `humanize_grok_failure`, and their mock-only tests are gone; `implement launch --exec` is refused and leaves `state.json` unchanged (item 17).
- [ ] B4-A2: The `--exec` and `error_human` doc lines are removed from the three references (item 12 part).
- [ ] B4-A3: Legacy `prepare_implement` and `launch_payload` refuse `omp-cli` with a hint to the omp full-run or native-worker route, and full-run omp tests still pass (item 18).
- [ ] B4-A4: A bare `implement prepare` rerun for the same session keeps the recorded worktree and route, including through the CLI; a new session clears `last_batch` and `last_packet` and is not bound to the old worktree (item 15, criteria L5, the L5 guard, C8, C9).

**Docs likely touched:** the three references above.
**Risk:** `standard` — large deletion.
**Caution:** run every test file that imports `implement` after the deletion.
**Affected surfaces:** `implement.py`, `cobbler_agents.py`.
**Constitution impacts:** none.
**Review focus:** nothing live depended on the deleted code; the merged prepare values still pass the Fugu-route and `dontAsk` checks.
**Focused tests:** `tests.test_cobbler_agents_implement`, `tests.test_omp_cli_adapter`, `tests.test_provider_shortcuts`.
**Depends on:** B3.

### Batch 5 [B5]: Parallelves planning truth

- **Intent / why:** the planning output and docs claim supervision and checks that do not run, the
  recipe can fork from a stale trunk, and the validator misreads batch ids.
- **Non-obvious rationale:** remove the unwired helpers instead of patching them. The pinned lines
  `references/parallelves.md:16` and `132` already say no runtime supervision exists.
- **Build On targets:** `validate_lane_partition`, `width_test`, `cmd_lanes`.
- **Owned surfaces:** `scripts/cobbler_runtime/parallel_lanes.py`, `scripts/cobbler_agents.py` (`lanes plan`), `tests/test_parallel_lanes.py`, `tests/test_team_lanes.py` (supervisor test only), `tests/test_v2_22_backlog_features.py` (supervisor test only), `references/parallelves.md`, `references/host-parity.md`, `SKILL.md:1010`, `AGENTS.md:240`.
- **Forbidden surfaces:** pinned lines 16, 78, 98, and 132 of `references/parallelves.md`; history docs (`CHANGELOG.md` old entries, `docs/elves/*`, `docs/reviews/*`).
- **Acceptance evidence:** below.
- **Failure modes / pitfalls:** `tests/test_parallel_lanes.py:219-221` pins that a `B<n>` dependency passes when no trunk list is given; keep that call shape. Rerun the public API snapshot gate without `supervisor` and `staging_ok`.

**Tasks:** items 6, 10, 11, and 12 (except the `--exec` doc lines).

**Acceptance criteria:**
- [ ] B5-A1: The separate-clone recipe forks from the exact completed trunk-batch tip after a fetch, and says to check the lane start (item 6).
- [ ] B5-A2: A `B0` trunk dependency is accepted; with a trunk list, a batch in two lanes or in a lane and the trunk is refused and a `B<n>` dependency resolves against the trunk; without a trunk list the pinned behavior holds (item 10, criteria C4, C5a, C5b).
- [ ] B5-A3: `LaneSupervisor`, `LaneRuntimeState`, `validate_lane_staging`, and the `supervisor` and `staging_ok` keys are gone, with their SKILL.md and AGENTS.md mentions, and the public API snapshot gate passes (item 11).
- [ ] B5-A4: The docs record where the driver keeps lane dispositions and the cross-lane review, document `--risk <highest batch risk>`, state that registered lanes integrate only through `team-lanes integrate`, add the legacy cancel paragraph, and say `status()["ready"]` checks the ledger only (items 11 and 12).

**Docs likely touched:** `references/parallelves.md`, `references/host-parity.md`, `SKILL.md`, `AGENTS.md`, `references/grok-implementer-launch-prompt.md`.
**Risk:** `standard`.
**Caution:** consistency pins.
**Affected surfaces:** `parallel_lanes.py`, `cobbler_agents.py`.
**Constitution impacts:** none.
**Review focus:** no live caller of the removed helpers; pins intact.
**Focused tests:** `tests.test_parallel_lanes`, `tests.test_check_repo_consistency`.
**Depends on:** B2 (both touch `parallel_lanes.py`), B4 (both touch `cobbler_agents.py`).

### Batch 6 [B6]: Full-run foreign ref movement re-baseline

- **Intent / why:** any ref movement on origin by someone else, an unreachable origin, or a push
  after completion fails a good full run, and the failure sticks.
- **Non-obvious rationale:** foreign movement becomes a wake that the driver inspects and
  re-baselines explicitly. Worker ref movement must still fail closed. Local creation or movement of
  tags, notes, replace refs, and protected branches still fails the run.
- **Build On targets:** `snapshot_protected_refs`, `verify_protected_refs_unchanged`
  (`scripts/cobbler_runtime/git_contract.py`), the monitor in `scripts/cobbler_runtime/full_run_monitor.py`,
  checkpoint acknowledgement patterns in `full_run.py`; follow-up finding 1 in
  `/Users/john/aigora/audits/20261128-110239/reports/elves-follow-up.md`.
- **Owned surfaces:** `git_contract.py`, `full_run_monitor.py`, `full_run.py` (re-baseline command and readiness), `scripts/cobbler_agents.py` (re-baseline CLI), `tests/test_full_run_supervisor.py`, `references/grok-open-source-worker.md`, `references/parallelves.md`, `references/host-parity.md`.
- **Forbidden surfaces:** worker authority checks other than ref audit.
- **Acceptance evidence:** below.
- **Failure modes / pitfalls:** never re-baseline silently; the driver names the ref delta.

**Tasks:** item 14.

**Acceptance criteria:**
- [ ] B6-A1: A sibling push to origin during a full run produces a re-baseline wake that blocks readiness, and an explicit driver re-baseline of that exact delta clears it (criterion P1).
- [ ] B6-A2: An unreachable origin defers the audit, keeps the run status, and blocks readiness until one audit succeeds (criterion F1 unreachable origin).
- [ ] B6-A3: A push to origin after `complete` keeps the run `complete`.
- [ ] B6-A4: `refs/stash` and `refs/remotes/origin/*` movement no longer fails the run; local tag, notes, replace, and protected-branch creation still fails (`tests/test_full_run_supervisor.py:7587-7604` and `7631-7676` unchanged).
- [ ] B6-A5: `tests/test_full_run_supervisor.py:7678-7706` expects the wake instead of a sticky failure, and the docs describe the re-baseline.

**Docs likely touched:** `references/grok-open-source-worker.md`, `references/parallelves.md`, `references/host-parity.md`.
**Risk:** `high` — protected-ref safety.
**Caution:** a worker with push credentials must not be able to launder its own ref movement through the re-baseline.
**Affected surfaces:** `git_contract.py`, `full_run_monitor.py`, `full_run.py`.
**Constitution impacts:** protected-ref authority stays host-owned.
**Review focus:** worker ref movement still fails closed; the wake cannot be cleared without the exact delta.
**Focused tests:** `tests.test_full_run_supervisor`.
**Depends on:** none.

### Batch 7 [B7]: Release 2.46.0

- **Intent / why:** ship the run as one versioned release.
- **Owned surfaces:** version narration (`SKILL.md` metadata, `AGENTS.md`, `README.md`, guide), `CHANGELOG.md`, run docs.
- **Forbidden surfaces:** product code except fixes found by the terminal review.

**Tasks:** bump to 2.46.0, write the CHANGELOG section, run the full gate, drain deferred hygiene.

**Acceptance criteria:**
- [ ] B7-A1: Version strings read 2.46.0 everywhere the release gate checks, and `CHANGELOG.md` describes every behavior change and removal.
- [ ] B7-A2: `python3 scripts/verify_repo.py --ci --base-ref origin/main` is green at the final tip.

**Risk:** `low`.
**Depends on:** B1 to B6.

## Master Acceptance

- [ ] M-A1: Every action-list item 1 to 19 is done with its criterion, or recorded as impossible with a reason and a proposed alternative.
- [ ] M-A2: `python3 scripts/verify_repo.py --ci --base-ref origin/main` is green at the final tip.
- [ ] M-A3: Two independent reviewers who did not write the batch approve each batch, and a final review by Codex, Neon, and Carbon of the cumulative diff has no blocking finding.
- [ ] M-A4: The result is a landable PR that is not merged.

## Review plan

Reviewers are Codex t4nz (Sol), Agy Neon t4p0, and Agy Carbon t4p1, all read-only. Each batch gets
two of them; a delta review of each fix goes back to the reviewer whose finding it answers. Neon
and Carbon take most batch reviews. Sol takes B6 and the final review, because its weekly Codex
quota is low. The lead (t4ny) manages review and records verdicts against exact commits.
