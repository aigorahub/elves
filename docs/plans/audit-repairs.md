# Elves preserves the evidence for each run across recovery and landing.

## Mission

Make the next read after a failure agree with the last verified effect. Keep the identity of each run, attempt, worker, task, review and Git commit explicit. Preserve valid existing behavior on Codex, Claude Code, Grok Build and omp.

The audit base is `a5b17da611f4518595164e0781c4bbcc14f770eb` in `aigorahub/elves`. All source anchors below refer to that commit. Module paths without a directory refer to `scripts/cobbler_runtime/`. Test names refer to modules in `tests/`.

## Scope

These batches cover every issue open at staging, the catalog draft and the independent audit. Issue descriptions are inputs. Verify each premise against the current code before a change. If another change has resolved a part, record the exact evidence and avoid duplicate work. Keep the remaining parts open until proved.

| Issue | Batch | Reported behavior |
| --- | --- | --- |
| [#298](https://github.com/aigorahub/elves/issues/298) | B13 | Let team-lanes reconcile not-applied recover when the driver HEAD moved before the merge |
| [#299](https://github.com/aigorahub/elves/issues/299) | B6 | Full runs fail on a loaded macOS host because the supervisor's ps scan has a 2 second bound |
| [#300](https://github.com/aigorahub/elves/issues/300) | B3 | Authenticate the driver for full-run acknowledgements |
| [#302](https://github.com/aigorahub/elves/issues/302) | B2 | Strict landing check never computes merge evidence on the documented landing path |
| [#303](https://github.com/aigorahub/elves/issues/303) | B5 | Host reconstruction marks every acceptance criterion met after a rejected or partial worker report |
| [#304](https://github.com/aigorahub/elves/issues/304) | B3 | Landing check accepts a test record comment without binding it to the driver login or time |
| [#305](https://github.com/aigorahub/elves/issues/305) | B7 | Documented full-run resume recipe and the resume watchdog cannot resume a run with progress |
| [#306](https://github.com/aigorahub/elves/issues/306) | B15 | Learnings ledger update and retire corrupt entries that wrap onto more than one line |
| [#307](https://github.com/aigorahub/elves/issues/307) | B6 | Full-run session whose supervisor died without an exit record cannot be stopped, resumed, or reconciled |
| [#308](https://github.com/aigorahub/elves/issues/308) | B6 | Full-run stop and resume ignore the worker result, so finished or blocked work is relabeled or relaunched |
| [#309](https://github.com/aigorahub/elves/issues/309) | B6 | A refused full-run launch --resume consumes the resume authority before launch checks run |
| [#310](https://github.com/aigorahub/elves/issues/310) | B6 | Acknowledged high-risk checkpoints do not carry across full-run attempts, so a resumed run fails |
| [#311](https://github.com/aigorahub/elves/issues/311) | B4, B8 | Liveness signals mislead the driver, and the native lane has no stop, timeout, or saved stale state |
| [#312](https://github.com/aigorahub/elves/issues/312) | B4, B5 | Full-run reconcile and await produce states that the next monitor call contradicts |
| [#313](https://github.com/aigorahub/elves/issues/313) | B9, B17 | Label mismatches give false landing errors and wrong recovery hints |
| [#314](https://github.com/aigorahub/elves/issues/314) | B7, B8, B9, B16 | Six recovery and liveness contracts exist only in prose |
| [#315](https://github.com/aigorahub/elves/issues/315) | B16 | Most hard-coded runtime limits have no stated reason |
| [#316](https://github.com/aigorahub/elves/issues/316) | B17 | Consistency policy pins about 1,400 exact substrings with no stated reason |
| [#317](https://github.com/aigorahub/elves/issues/317) | B9 | Re-drive guard is futile on first use, and no lane classifies a quota stop |
| [#318](https://github.com/aigorahub/elves/issues/318) | B2 | Declared state machine, authority matrix, and readiness helpers have no runtime caller |
| [#319](https://github.com/aigorahub/elves/issues/319) | B1 | Several writers update .elves-session.json without the session lock |
| [#320](https://github.com/aigorahub/elves/issues/320) | B12, B13 | Callback rows and PREPARED leases can block work with no local resolve, and the lease process-leak check is dead |
| [#321](https://github.com/aigorahub/elves/issues/321) | B9 | omp install command fails from an installed skill root, and the prewalk proof doc overstates the check |
| [#322](https://github.com/aigorahub/elves/issues/322) | B10 | Provider shell runners and the Codex catalog read do not stop the child on every cancel path |
| [#323](https://github.com/aigorahub/elves/issues/323) | B4 | Full-run monitor calls contend on the session lock, and confidence sidecars never reach the review prompt |
| [#324](https://github.com/aigorahub/elves/issues/324) | B7 | Continuity watchdog config supports one session per repository and writes an unquoted ExecStart |
| [#325](https://github.com/aigorahub/elves/issues/325) | B14 | Worktree teardown treats ignored files as clean and removes them |

[Issue #326](https://github.com/aigorahub/elves/issues/326) is closed. The strict check already verifies ancestry in `scripts/elves_landing_check.py:1195-1214,1519-1520`. Preserve that behavior. [Draft PR #327](https://github.com/aigorahub/elves/pull/327) covers one part of #322. B10 owns reconciliation. The draft has no effect on the pinned base.

Additional findings cover relative grant paths, linked reviews and clean checkouts, repeated acceptance sections, absent local profiles, checks from different PR heads, native startup failure, implicit proof migration, quorum, Manus result retrieval and coverage, lease replays, parked consumption, peer checkout ownership, history recovery, focused checks and CLI position order. B1-B18 include these in the acceptance rows.

## The following handoff rules apply to each batch.

- **Intent and caution.** Use the named failure and review focus below. Keep ownership with the component that can prove the effect. Check both the old reader and the next writer after an interruption.
- **Constitution impacts.** Follow AGENTS.md, SKILL.md and .ai-docs/conventions.md. Preserve exact identity, redaction, process and worktree isolation, independent review, current proof and host authority. Keep evidence that an older version can still read or document a tested migration.
- **Forbidden surfaces.** Workers cannot change canonical run records, credentials, other checkouts, protected refs, remote PR state or unrelated tests. Keep real provider requests, live timer activation and destructive cleanup out of the fixtures. Separate the target implementation from the installed driver.
- **Acceptance evidence and output.** For each stable ID report the input or failure state, result before and after the change, relevant command, exact SHA and evidence location. Extend the least costly existing boundary test that detects the defect. Preserve tests for active children, stale reviews, missing proof, altered patches and unknown provider outcomes. Do not weaken a test to obtain a pass.
- **Identity.** The driver binds the current launch SHA, run documents, route and single worker identity in the separate packet. The host owns all master criteria. The worker owns batch criteria. Work serially on `fix/audit-repairs`. Update affected references with each change. Use two independent reviews at the full SHA, then focused review of fixes. Use the existing repository gate for the finished PR.

## Batches

### Batch 1 [B1]: One session update preserves the other writers' changes.

**Intent / why:** Whole-file replacement protects a reader from half a file. A writer can still publish an older copy. Keep the lock order used by the lane store.

**Build On targets and owned surfaces:** teams.py:532-541, usage_ledger.py:143-152, message_board.py:66-100, scripts/{workspace_guard.py:458-491,acceptance_contract.py:1043-1160,elves_landing_check.py:1461-1516,1654-1681}. Extend the matching contracts and focused tests listed below.

**Dependencies:** None. **Risk:** high. **Scope:** #319.

**Focused tests:** test_team_lanes, test_usage_ledger, test_workspace_guard, test_elves_landing_check. **Review focus:** Stale reads and wrong roots.

**Acceptance criteria:**

- [x] [B1-A1] All canonical writers share one read, validate, update and atomic replace operation under the canonical session lock. An interrupted write preserves a valid record.
- [x] [B1-A2] Interleave a usage update with helper registration and a grant. All fields survive, the prior review stays invalidated and readiness sees the pending helper.
- [x] [B1-A3] From checkout A with an explicit root B, checks, output and grants refer only to B. Invalid or mismatched sessions stay unchanged. Preserve a matching readiness record.

### Batch 2 [B2]: A clean reviewed commit can reach readiness.

**Intent / why:** A tracked file cannot normally contain its own commit ID. Bind changing receipts to the run and tip outside the committed evidence. Preserve the independent clean check.

**Build On targets and owned surfaces:** scripts/elves_landing_check.py:1153-1168,1321-1458, landing_authority.py:226-310,467-561, teams.py:146-176,464-473, team_lanes.py:564-586, preflight_cache.py:465, risk_policy.py:94, canonical_contract.py:28-47,676-697. Extend the matching contracts and focused tests listed below.

**Dependencies:** B1. **Risk:** high. **Scope:** #302, #318.

**Focused tests:** test_elves_landing_check, test_agent_teams, test_team_lanes, test_landing_authority, test_joyful_runs_contract. **Review focus:** The clean evidence tip and the later cleanup tip.

**Acceptance criteria:**

- [x] [B2-A1] The strict check uses committed plan and session bytes, checks actual cleanliness and recomputes the input digest. A dirty tree or stale proof blocks readiness. Solo and linked team review can both pass on one clean tip and expire on change.
- [x] [B2-A2] Document and exercise the receipt writer and reader. Missing landing state gives a clear proof status. It cannot imply readiness. Authorization alone never supplies proof. The cleanup tip has fresh merge evidence with one consistent definition of operational paths.
- [x] [B2-A3] Match the declared transition and authority tables to actual command guards or identify their descriptive role. Cover worker statuses, wake actions, review scope invalidation, contributor binding and report provenance. Correct broken proof references.

### Batch 3 [B3]: Each decision uses the complete plan and the correct pull request head.

**Intent / why:** A shared account alone cannot identify the driver. Keep existing grants separate from the proof. Do not replace a host check with a worker supplied flag.

**Build On targets and owned surfaces:** acceptance.py:330-435, scripts/elves_landing_check.py:534-554,1371-1425, landing_profile.py:265-288,932-1018, merge_evidence.py:162-178,277-309,352-377,421-524, full_run_monitor.py:528-541,616-676. Extend the matching contracts and focused tests listed below.

**Dependencies:** B2. **Risk:** high. **Scope:** #300, #304.

**Focused tests:** test_acceptance_contract, test_elves_landing_check, test_landing_profile, test_merge_evidence, test_full_run_supervisor. **Review focus:** Identity at each GitHub read and acknowledgement.

**Acceptance criteria:**

- [x] [B3-A1] Sync, staging and landing include every explicit acceptance section per batch. A second open row blocks. Two proved sections pass. Duplicate IDs fail. A profile present at HEAD requires its live result and matching host receipt even if the local file or landing block is absent.
- [x] [B3-A2] Pin GitHub results to the same repository, PR and commit from start to finish. Discard mixed A and B results. Keep ordinary, Dependabot and release proofs separate. Bind a delegated local test record to the driver login and a time after verified worker exit. Preserve the ordinary path without a worker.
- [x] [B3-A3] Both remote ref and checkpoint acknowledgements require independently verified driver authority for the run, attempt and pending fact. Reject replay, a wrong identity or missing authority. Test the accepted driver path. State the actual same-user limits and keep push credentials separate from proof authority.

### Batch 4 [B4]: The monitor reports the same state after a restart.

**Intent / why:** Poll frequency and provider activity are different facts. A slow remote read must not overwrite a newer attempt or block a second observer indefinitely.

**Build On targets and owned surfaces:** full_run_monitor.py:125-167,437-439,528-545,785-848,1033-1057,1233-1260, full_run.py:775-800,1004-1106,4523,6560-6575,6942-6950,7138-7145, confidence_sidecar.py, scripts/cobbler_agents.py:2410-2422. Extend the matching contracts and focused tests listed below.

**Dependencies:** B1. **Risk:** high. **Scope:** #311, #312, #323.

**Focused tests:** test_full_run_supervisor, test_follow_mode, test_confidence_sidecar. **Review focus:** Persisted state versus CLI output.

**Acceptance criteria:**

- [x] [B4-A1] Only real worker progress renews liveness. Document heartbeat obligations for long calls. Devin discovery cannot mask a hang. Stale preserves a pending checkpoint. Repeated await parks until a material change.
- [x] [B4-A2] Persist follow failures and their reasons. Never append a heartbeat after a terminal event. The CLI result, exit code and next poll agree on wakes that require action. Keep normal progress distinct from a clean finish.
- [x] [B4-A3] Overlapping monitor and await calls tolerate a slow remote read and discard an obsolete result. Both review paths use only matching confidence evidence for the run and commits. Missing evidence stays unknown.

### Batch 5 [B5]: Reconstruction preserves the evidence for each criterion.

**Intent / why:** Exit zero and one host test assertion cannot prove every acceptance row. An invalid report differs from an absent report.

**Build On targets and owned surfaces:** full_run_monitor.py:210-259,701-779,851-875, full_run.py:6719-6999, risk_policy.py:523-610, scripts/cobbler_agents.py:2475-2493. Extend the matching contracts and focused tests listed below.

**Dependencies:** B4. **Risk:** high. **Scope:** #303, #312.

**Focused tests:** test_full_run_supervisor, test_faster_goal_runs_policy. **Review focus:** Proof per criterion and original report retention.

**Acceptance criteria:**

- [x] [B5-A1] A rejected report fails with its diagnostics. A partial or missing report requires independent proof for each reconstructed row. Unproved or contested rows stay unmet. Keep the original bytes before any replacement. Identify the source and unknown facts in the review prompt.
- [x] [B5-A2] A valid omp or Devin report without a captured session ID stays intact and requires identity recovery. A torn final event has one classification across reconcile, await, logs and a fresh monitor. Clean reconstruction still requires ancestry, origin, checkpoints and host test proof.

### Batch 6 [B6]: An interrupted attempt can resume exactly once.

**Intent / why:** A dead supervisor, a dead process group and a completed worker are three different observations. Keep previous evidence until a successor is recoverable.

**Build On targets and owned surfaces:** full_run.py:3565-3598,4410-4501,4632-4806,6356-6575,7110-7126, full_run_monitor.py:580-600,806-809, scripts/provider_supervisor.py:230,379-410. Extend the matching contracts and focused tests listed below.

**Dependencies:** B4 B5. **Risk:** high. **Scope:** #299, #307, #308, #309, #310.

**Focused tests:** test_full_run_supervisor, test_follow_mode. **Review focus:** Every durable write before process launch.

**Acceptance criteria:**

- [x] [B6-A1] Monitor, stop and launch agree on final report, exit and event precedence. Repeated stop never reopens complete, failed or blocked work or clears an earlier failure. A reconstructed completion drops interruption authority. A new attempt starts with its own provenance.
- [x] [B6-A2] After a missing exit record, verified absence of the whole supervised domain permits recorded interruption recovery. A live or unverifiable descendant stays visible and blocks relaunch. Handle slow Mac scans in both callers and retain identity checks and bounded escalation on both platforms.
- [x] [B6-A3] A refusal before launch and an interruption after any archive move preserve a retry path. At most one successor launches. A matching archive resumes safely. A conflicting archive stays untouched. Preserve the original start, exact provider session and pushed checkpoint.
- [x] [B6-A4] Carry accepted checkpoint evidence only for the same immutable work and checkpoint. Require new proof after a material change. The next clean completion accepts a prior valid acknowledgement without repeating the action.

### Batch 7 [B7]: The watchdog can inspect recovery without changing the run.

**Intent / why:** The current check flag configures a worker. It does not make prepare read only. Use the same eligibility decision as authenticated launch.

**Build On targets and owned surfaces:** scripts/{resume_watchdog.py:72-112,sync_installed_skills.py:40-64,cobbler_agents.py:687-714}, continuity.py:48-285, full_run.py:3915-3926,3993-4193, references/{operations-guide.md:11-24,grok-open-source-worker.md:174-186}. Extend the matching contracts and focused tests listed below.

**Dependencies:** B6. **Risk:** high. **Scope:** #305, #314, #324.

**Focused tests:** test_continuity_watchdog, test_installed_bundle_smoke, test_sync_installed_skills. **Review focus:** Read only checks, valid configuration and installed paths.

**Acceptance criteria:**

- [x] [B7-A1] Inspection leaves all worker files unchanged. Report a resumable run only with valid interruption evidence. Explicit automatic resume uses the stored route, identity, packet and current descendant tip. Live, terminal and ambiguous runs cannot relaunch.
- [x] [B7-A2] Installed bundles include every timer target. Two sessions have independent configuration, claims, logs and removal. Preserve existing unambiguous configs. Handle spaces and reserved characters in arguments and paths. Status diagnoses moved tools and reports the latest fire after log rotation.
- [x] [B7-A3] Document the tested recovery path. Report meaningful outcomes through the configured notification route once. Overlapping timer fires produce at most one launch. No helper activates an OS timer.

### Batch 8 [B8]: Native workers publish a final result after startup and stop failures.

**Intent / why:** An absent child ID alone cannot prove that the child never started. Save the distinction while the launcher still knows.

**Build On targets and owned surfaces:** native_worker.py:1635-1683,1749-1782,2073-2075,2341-2394,2569-2741,3180-3318, full_run.py:2573-2607, scripts/cobbler_agents.py:3182. Extend the matching contracts and focused tests listed below.

**Dependencies:** B1 B4. **Risk:** high. **Scope:** #311, #314.

**Focused tests:** test_native_worker_hardening, test_native_worker_shared_refs, test_native_worker_prewalk. **Review focus:** Child identity before and after an interrupted spawn.

**Acceptance criteria:**

- [x] [B8-A1] Serialize parent and supervisor writes. Missing Git identity, spawn refusal, cancellation, identity timeout and a crash before child publication lead to a recoverable state. After a proved pre-spawn failure a corrected new run proceeds.
- [x] [B8-A2] Persist observed terminal failure. Provide bounded follow, operator stop and a documented liveness policy. An orphan or uncertain identity blocks another writer until reconciled. A live child cannot disappear from status when the supervisor exits.

### Batch 9 [B9]: Routing distinguishes recovery, confidence and failure.

**Intent / why:** A cache miss and an invalid explicit proof have different recovery rules. A changed clean tip must count as progress. Required quorum controls blocking. Target quorum controls confidence.

**Build On targets and owned surfaces:** native_worker.py:844-861,1181-1194,2490-2505,2889-3174, prewalk.py:169-196,1160-1180, worktree_fingerprint.py:160-185,313-386, dispatch.py:87-159,600-650, scripts/cobbler_agents.py:1132-1154, references/omp-worker.md:25. Extend the matching contracts and focused tests listed below.

**Dependencies:** B8. **Risk:** high. **Scope:** #313, #314, #317, #321.

**Focused tests:** test_native_worker_prewalk, test_worktree_fingerprint, test_cobbler_agents_dispatch, test_installed_bundle_smoke. **Review focus:** Cache upgrades, quota and simultaneous quorum settings.

**Acceptance criteria:**

- [x] [B9-A1] Obsolete implicit proof falls back in auto and requalifies once in required mode. An invalid explicit proof still fails. Bind the documented execution route. Record the correct failing phase for executing. Distinguish Grok exit before end from a real session mismatch. Preserve the ban on cold fallback after edits.
- [x] [B9-A2] A repeat without changed work consumes the documented budget once. First failure and new clean commits stay distinct. Provider quota and transport stops survive classification across native and supervised paths without consuming substantive retries. Keep recovery tied to the same session.
- [x] [B9-A3] Two distinct reports with required two and target three permit reduced synthesis without a verified label. Required lane failure blocks and clears verification. Count each execution once.
- [x] [B9-A4] The omp install command uses a source checkout. Installed smoke checks catch unavailable helper references through ELVES_SKILL_ROOT. State which prewalk, compaction and Lantern recovery steps the driver owns and which the runtime enforces.

### Batch 10 [B10]: Provider cancellation preserves the last known result.

**Intent / why:** PR #327 only covers catalog capture. Recheck its head and use the reviewed result once. Keep its authorship and leave the draft branch alone.

**Build On targets and owned surfaces:** scripts/{run_grok.sh:275-305,run_omp.sh:211-231,run_devin.sh:163-230}, codex_catalog.py:170-198, subprocess_output.py:192-227, isolation.py:2767-2773. Extend the matching contracts and focused tests listed below.

**Dependencies:** B8. **Risk:** high. **Scope:** #322.

**Focused tests:** test_provider_shortcuts, test_subprocess_output, test_adaptive_worker_routing. **Review focus:** Cancel before and after provider acceptance.

**Acceptance criteria:**

- [x] [B10-A1] Compare PR #327 at b196345fcec0763e4beece5f0c72a9055ee74f3b with the implementation base. Reuse the landed change or coordinate an equivalent fix without duplicate commits. A local reader honors the deadline before EOF, rejects oversized output and preserves decoding and the exit result.
- [x] [B10-A2] Cancellation and timeout settle the owned Grok and omp process trees, retain bounded diagnostics and release their snapshots. A Devin intent precedes creation. Known sessions use supported cancellation. An ambiguous result retains a reconciliation record and cannot silently create a second task. Document cancellation for each shortcut. Use local fixtures.

### Batch 11 [B11]: One Manus task keeps its identity until the result is known.

**Intent / why:** A stopped task can still need a result read. Replacing a file atomically does not serialize concurrent resume decisions.

**Build On targets and owned surfaces:** manus.py:245-314,504-579,867-924,1006-1034,1127-1172,1249-1319,1368-1372,1450-1456, references/provider-shortcuts.md:405-443. Extend the matching contracts and focused tests listed below.

**Dependencies:** B10. **Risk:** high. **Scope:** Audit findings and shared contracts.

**Focused tests:** test_provider_shortcuts. **Review focus:** Stopped task with a missing result and duplicate resume.

**Acceptance criteria:**

- [x] [B11-A1] After detail returns stopped and message retrieval times out, retry reads the same ID before any repair. A genuine failed item remains repairable. Concurrent resumes of one manifest submit one create per item and retain its ID. An ambiguous create stays blocked.
- [x] [B11-A2] A failed, malformed or wrong-ID structured row with assistant prose stays uncovered. Only verified matching rows count. Waiting returns control. Missing coverage prevents synthesis. Valid complete and uncertain results remain usable.

### Batch 12 [B12]: Worker lease retries preserve a valid handoff.

**Intent / why:** A lost reply does not invalidate a successful audit. Only an operation that owns the current lease revision may reject it.

**Build On targets and owned surfaces:** leases.py:96-157,1276-1380,1728-1736,1980-1984, audit.py:561-566,2929-2942,3098,3687-3691, scripts/cobbler_agents.py:333-350,1923-1961,2025-2055,2175-2255. Extend the matching contracts and focused tests listed below.

**Dependencies:** B1. **Risk:** high. **Scope:** #320.

**Focused tests:** test_worker_cli_lifecycle, test_cobbler_agents_leases. **Review focus:** Lost responses between adjacent lease states.

**Acceptance criteria:**

- [x] [B12-A1] Recover an abandoned prepared lease through a host decision with evidence of inactivity. Never displace a live writer. Feed real baseline and observed process evidence into the audit or report the check unavailable.
- [x] [B12-A2] Retrying an accepted audit preserves the result and export rights. A genuine failure of the active audit still rejects it. A stale failure cannot reject a later revision.
- [x] [B12-A3] Default export followed by a checked retry verifies the same bundle in place and can advance to import. Recover a stop between export and apply proof. Refuse changed bytes or paths. Preserve the host import and refresh guards.

### Batch 13 [B13]: Driver decisions survive lost receipts and interrupted integration.

**Intent / why:** An absent merge in current history alone cannot prove that no external effect occurred. Keep ambiguous cases blocked.

**Build On targets and owned surfaces:** teams.py:118-181,270-300,515-526, team_callbacks.py:109-211, team_lanes.py:454-540,564-606, references/agent-teams.md:156-179. Extend the matching contracts and focused tests listed below.

**Dependencies:** B1 B2 B12. **Risk:** high. **Scope:** #298, #320.

**Focused tests:** test_agent_teams, test_team_lanes. **Review focus:** Unknown delivery and merge outcomes.

**Acceptance criteria:**

- [x] [B13-A1] A moved driver tip can return a reservation to completed only with proof of no integration and preserved history. Recheck dependencies and paths. Exact parents and tree recover a finished merge once. Preserve ambiguous reservations.
- [x] [B13-A2] A parked driver cannot consume a previously received message or send its acknowledgement. Store the decision before acknowledgement. Retry the same ID after loss. Allow the driver to record a proved resolution of expired, retired or unresolved delivery without claiming receipt or replaying the action.
- [x] [B13-A3] Verify contributor exclusion for linked and unlinked lanes, independent clones, leases and interrupted brainstorms. Record any missing contributor before work can count. A fresh independent reviewer remains eligible.

### Batch 14 [B14]: Cleanup preserves active checkouts and ignored evidence.

**Intent / why:** A new worktree and a merged worktree can have the same tip. A clean Git status does not identify the owner or the value of ignored files.

**Build On targets and owned surfaces:** scripts/{preflight_worktree.py:223-255,preflight.sh:72-78,worktree_gc.py:109-115,144-190,216-232,276-347}, SKILL.md:146-149. Extend the matching contracts and focused tests listed below.

**Dependencies:** B1. **Risk:** high. **Scope:** #325.

**Focused tests:** test_worktree_gc, test_preflight_worktree. **Review focus:** Ignored evidence and peer ownership at apply.

**Acceptance criteria:**

- [x] [B14-A1] A preview reports ignored evidence, active ownership and missing remote proof. Apply rechecks the exact intended path and tip. It preserves a peer at base, an ignored recovery copy, unpushed work and any ambiguous case.
- [x] [B14-A2] An explicitly owned clean merged checkout with verified remote history can still be reclaimed. A missing upstream alone never proves publication. Keep preview free of writes.

### Batch 15 [B15]: Learning edits remain reversible after interruption.

**Intent / why:** History and text are two durable files. A process lock cannot repair a partial transaction after exit.

**Build On targets and owned surfaces:** learnings_ledger.py:123-175,262-296,372-383,470-602,624-708, SKILL.md:964-974. Extend the matching contracts and focused tests listed below.

**Dependencies:** B1. **Risk:** standard. **Scope:** #306.

**Focused tests:** test_learnings_ledger. **Review focus:** Concurrent rollback and multiline records.

**Acceptance criteria:**

- [x] [B15-A1] Update, retire, migrate and undo preserve complete multiline entries, unrelated text, original line endings, headings and digest boundaries. Undo restores the correct full entry.
- [x] [B15-A2] Recover a stop between file replacement and history append without a phantom or duplicate edit. Choose the last reversible row under the same lock. Concurrent edit and rollback cannot silently reverse the wrong row.

### Batch 16 [B16]: Runtime rules reflect actual external and resource limits.

**Intent / why:** A limit needs a concrete failure mode. Preserve real resource and integrity controls. Treat instructions for the driver as instructions.

**Build On targets and owned surfaces:** scripts/{preflight.sh,provider_supervisor.py,cobbler_agents.py}, full_run.py, full_run_monitor.py, native_worker.py, merge_evidence.py, behavior_policy.py, continuity.py, team_callbacks.py, learnings_ledger.py, worktree_fingerprint.py, references/autonomy-guide.md. Extend the matching contracts and focused tests listed below.

**Dependencies:** B4 B6 B7 B8 B9 B13 B14 B10 B15. **Risk:** standard. **Scope:** #314, #315.

**Focused tests:** test_preflight_sh, test_landing_profile, test_worktree_gc, test_continuity_watchdog. **Review focus:** Policy reasons and valid boundary inputs.

**Acceptance criteria:**

- [x] [B16-A1] Resolve each row of issue #315, including packet, log, history and digest sizes, retry budgets, backoff, phase waits, callback expiry, merge evidence policy, clock skew, stale windows, turn counts and branch lag. Remove arbitrary refusals. State the reason beside each necessary bound. Support valid input at the boundary.
- [x] [B16-A2] Default GC and profile comparison use the repository default branch and respect an explicit base. Verify a non-main repository. Provide a safe path when history fills.
- [x] [B16-A3] Account for all six contracts in #314. Identify the writer, reader and recovery for progress records, hang detection, notifications, Stop Gate on resume, prewalk compaction and Lantern quota recovery. Make executable promises accurate and keep manual actions explicit.

### Batch 17 [B17]: Verification runs the tests that the plan selects.

**Intent / why:** Two different unit modules can share a gate name. Positional CLI order carries meaning. A green test command cannot establish acceptance.

**Build On targets and owned surfaces:** scripts/{verify_repo.py:416-461,1749-1811,1942-1956,consistency_policy.py,consistency_engine.py,elves_landing_check.py:114-116,1019-1034}, evidence_review.py:120-140,366-392, public_api_snapshot.py:809-865, implement.py:1154,1626-1647,1692-1695. Extend the matching contracts and focused tests listed below.

**Dependencies:** B2 B3. **Risk:** standard. **Scope:** #313, #316.

**Focused tests:** test_verify_repo, test_evidence_impact, test_check_repo_consistency, test_public_api_snapshot, test_cobbler_agents_implement, test_elves_landing_check. **Review focus:** Concrete modules executed versus selected.

**Acceptance criteria:**

- [x] [B17-A1] For a merge_evidence change the ordinary verifier runs its actual test module. Distinct selected modules run once each even past eight labels. A failing selected module blocks. Strict CI still runs broad discovery. Preserve positional argument order in API comparison while ignoring harmless named option order.
- [x] [B17-A2] Keep policy checks for required behavior with a reason. Wording edits, historical headings, supported model updates and compatible workflow action revisions do not require unrelated pin churn. Removal of a required contract still fails.
- [x] [B17-A3] Both documented batch validation labels work. Surface blocked, partial and unmet legacy reports independently of test success. Failed or older gates cannot regress the recorded completed batch.

### Batch 18 [B18]: The installed skill and source checkout agree on the repaired workflows.

**Intent / why:** Earlier batches own their relevant docs and regression proof. This batch reconciles shared instructions, release version and the final cross-component behavior.

**Build On targets and owned surfaces:** SKILL.md, AGENTS.md, README.md, CHANGELOG.md, guide/index.html, references/, .ai-docs/, scripts/{sync_installed_skills.py,installed_bundle_smoke.py,release_checklist.py,verify_repo.py}, .elves/landing-profile.json. Extend the matching contracts and focused tests listed below.

**Dependencies:** B1 through B17. **Risk:** standard. **Scope:** Audit findings and shared contracts.

**Focused tests:** test_installed_bundle_smoke, test_release_checklist, test_check_repo_consistency. **Review focus:** Source and installed commands at the release tip.

**Acceptance criteria:**

- [x] [B18-A1] The skill, host adapter, templates, guide and versioned release notes agree. Installed bundles resolve their actual dependencies. Existing installations retain supported records and migrations. No paid call or service activation is needed for proof.
- [x] [B18-A2] Trace each open issue and audit finding to its batch, changed paths, exact proof and remaining limitations. Account for PR #327 once. Confirm the existing ancestry check for #326 remains active. Reconcile the draft against the current base before final review.

## The checks cover the following changes.

The issue table above identifies the responsible batches. The links below open the exact revisions that both reviewers checked. Each row lists the changed implementation and test files. The release checks use a separate installation. Provider checks use local fixtures.

| Batch and issues | Reviewed revision | Source and tests | Evidence |
| --- | --- | --- | --- |
| B1 #319 | [810ecbaee1](https://github.com/aigorahub/elves/commit/810ecbaee1dd84c354c6e95f05063efbe7db5f31) | `scripts/acceptance_contract.py`, `scripts/cobbler_agents.py`, `scripts/cobbler_runtime/message_board.py`, `scripts/cobbler_runtime/team_lanes.py`, `scripts/cobbler_runtime/teams.py`, `scripts/cobbler_runtime/usage_ledger.py`, `scripts/elves_landing_check.py`, `scripts/workspace_guard.py`, `tests/test_elves_landing_check.py`, `tests/test_team_lanes.py`, `tests/test_workspace_guard.py` | Workspace guard, session and landing tests cover concurrent writes, interrupted replacement, duplicate keys and the macOS path alias. See 905b1362cba3c0202433e605d65c7ab9ec25b8b6 and the 89 focused tests on the review commit. |
| B2 #302 #318 | [810ecbaee1](https://github.com/aigorahub/elves/commit/810ecbaee1dd84c354c6e95f05063efbe7db5f31) | `scripts/cobbler_runtime/canonical_contract.py`, `scripts/cobbler_runtime/landing_authority.py`, `scripts/cobbler_runtime/landing_receipts.py`, `scripts/cobbler_runtime/preflight_cache.py`, `scripts/cobbler_runtime/risk_policy.py`, `scripts/cobbler_runtime/teams.py`, `scripts/elves_landing_check.py`, `tests/test_elves_landing_check.py`, `tests/test_faster_goal_runs_policy.py` | Landing, authority and team tests cover separate receipts, exact path and digest checks, stale reviews, missing proof and unavailable stores. See 0657e1663fcae32347577119214903ebe104c126 and the 89 focused tests on the review commit. |
| B3 #300 #304 | [8dda69b80b](https://github.com/aigorahub/elves/commit/8dda69b80bf3582838c4d875bc977d11cd9d3068) | `scripts/cobbler_runtime/acceptance.py`, `scripts/cobbler_runtime/full_run.py`, `scripts/cobbler_runtime/full_run_monitor.py`, `scripts/cobbler_runtime/landing_profile.py`, `scripts/cobbler_runtime/merge_evidence.py`, `scripts/cobbler_runtime/native_worker.py`, `scripts/elves_landing_check.py`, `tests/test_acceptance_contract.py`, `tests/test_elves_landing_check.py`, `tests/test_full_run_supervisor.py`, `tests/test_landing_profile.py`, `tests/test_merge_evidence.py` | Acceptance, landing profile, merge evidence and supervisor tests cover multiple sections, host authority, replay and mixed PR heads. See 90 checks at 3b2cab072031edba5aa403ac76938ed560d99c3a and the monitor tests on the review commit. |
| B4 #311 #312 #323 | [8dda69b80b](https://github.com/aigorahub/elves/commit/8dda69b80bf3582838c4d875bc977d11cd9d3068) | `scripts/cobbler_agents.py`, `scripts/cobbler_runtime/confidence_sidecar.py`, `scripts/cobbler_runtime/full_run.py`, `scripts/cobbler_runtime/full_run_monitor.py`, `tests/test_full_run_supervisor.py` | The focused supervisor, follow and confidence checks cover heartbeat age, remote reads, pending checkpoints, failure persistence and confidence identity. The host recorded 59 passes on the review commit. |
| B5 #303 #312 | [8dda69b80b](https://github.com/aigorahub/elves/commit/8dda69b80bf3582838c4d875bc977d11cd9d3068) | `scripts/cobbler_agents.py`, `scripts/cobbler_runtime/full_run.py`, `scripts/cobbler_runtime/full_run_monitor.py`, `scripts/elves_landing_check.py`, `tests/test_full_run_supervisor.py` | Supervisor and reconstruction checks cover invalid evidence, missing identities, partial final records, replay and per-row host proof. The host recorded 59 passes on the review commit. See also d964d83186449f299c37d36e563d090e6b04e701 for the follow-up validation. |
| B6 #299 #307 #308 #309 #310 | [637f3ec7db](https://github.com/aigorahub/elves/commit/637f3ec7db72d61bfd6da6595d84767f39632c3b) | `scripts/cobbler_runtime/full_run.py`, `scripts/cobbler_runtime/full_run_monitor.py`, `scripts/provider_supervisor.py`, `tests/test_full_run_supervisor.py` | The host observed 16 passes and one Linux-only skip on this commit. The supervisor tests cover exit precedence, orphan journals, retry after archive moves, unchanged proof and scope changes. Regression failures at caefac9984b111b6ee4310383719d0f0dc4a04f9 and efa6d735da5f271c6c15ee602dae20df06c4690d are resolved. |
| B7 #305 #314 #324 | [041c7f3b4c](https://github.com/aigorahub/elves/commit/041c7f3b4cc8eb95072d60542d51295d0472f212) | `scripts/cobbler_agents.py`, `scripts/cobbler_runtime/continuity.py`, `scripts/cobbler_runtime/full_run.py`, `scripts/installed_bundle_smoke.py`, `scripts/resume_watchdog.py`, `scripts/sync_installed_skills.py`, `tests/test_continuity_watchdog.py`, `tests/test_full_run_supervisor.py`, `tests/test_subprocess_output.py`, `tests/test_sync_installed_skills.py` | The continuity, installation and supervisor checks passed at 97241e5dfaf6aea2cad499840820e61c08b98a81. The follow-up checks at c9414428740d6f3c267e25c20b8836c0d07831fe include the watchdog tests. Both reviewers cleared the recovery paths. |
| B8 #311 #314 | [041c7f3b4c](https://github.com/aigorahub/elves/commit/041c7f3b4cc8eb95072d60542d51295d0472f212) | `scripts/cobbler_agents.py`, `scripts/cobbler_runtime/native_worker.py`, `scripts/elves_landing_check.py`, `tests/test_adaptive_worker_routing.py`, `tests/test_elves_landing_check.py`, `tests/test_native_worker_hardening.py`, `tests/test_native_worker_prewalk.py`, `tests/test_native_worker_shared_refs.py` | 154 focused tests passed at c9414428740d6f3c267e25c20b8836c0d07831fe. These cover terminal records, prewalk startup, output backpressure, retained recovery evidence and checkout identity. |
| B9 #313 #314 #317 #321 | [041c7f3b4c](https://github.com/aigorahub/elves/commit/041c7f3b4cc8eb95072d60542d51295d0472f212) | `scripts/cobbler_agents.py`, `scripts/cobbler_runtime/dispatch.py`, `scripts/cobbler_runtime/full_run.py`, `scripts/cobbler_runtime/native_worker.py`, `scripts/cobbler_runtime/prewalk.py`, `scripts/cobbler_runtime/worktree_fingerprint.py`, `scripts/installed_bundle_smoke.py`, `tests/test_cobbler_agents_dispatch.py`, `tests/test_full_run_supervisor.py`, `tests/test_installed_bundle_smoke.py`, `tests/test_native_worker_hardening.py`, `tests/test_native_worker_prewalk.py`, `tests/test_worktree_fingerprint.py` | 143 tests passed at the review revision. They cover routing proof, monitor and await, installed calls, confidence, retry scope and a terminal provider error with process exit 0. |
| B10 #322 | [6f31b97fee](https://github.com/aigorahub/elves/commit/6f31b97fee039f0c7ec7ffd5dca76871b5e9524a) | `scripts/cobbler_runtime/codex_catalog.py`, `scripts/cobbler_runtime/isolation.py`, `scripts/cobbler_runtime/subprocess_output.py`, `scripts/run_devin.sh`, `scripts/run_grok.sh`, `scripts/run_omp.sh`, `tests/test_codex_catalog_reader.py`, `tests/test_provider_shortcuts.py` | The catalog tests cover #327 at b196345fcec0763e4beece5f0c72a9055ee74f3b. Five Devin cases passed at 660dd7c7f1e8efea85006b8105da831642521b5a. 28 tests passed at 3fb918c27254e5e054af60a8e01597477516ecae for the output and process boundary. A double fork and blocked delivery failed before the fix. |
| B11  | [6f31b97fee](https://github.com/aigorahub/elves/commit/6f31b97fee039f0c7ec7ffd5dca76871b5e9524a) | `scripts/cobbler_runtime/manus.py`, `tests/test_provider_shortcuts.py` | All 12 recovery cases passed. They cover file aliases, waiting items, stopped claims, ID mismatches, retry after unknown creation successful fallback reuse and changed evidence after a running poll. |
| B12 #320 | [88baef6ffa](https://github.com/aigorahub/elves/commit/88baef6ffa2f183c7192ac29091a0c80546fd686) | `scripts/cobbler_agents.py`, `scripts/cobbler_runtime/audit.py`, `scripts/cobbler_runtime/leases.py`, `tests/test_cobbler_agents_leases.py`, `tests/test_worker_cli_lifecycle.py` | 86 tests passed. The fixtures cover a second checkout, repeated observations, missing samples, typed evidence, export reservations, interrupted cleanup and import recovery. |
| B13 #298 #320 | [b23f147659](https://github.com/aigorahub/elves/commit/b23f147659d502e6f3243cb1e219554b27e22c0c) | `scripts/cobbler_runtime/team_callbacks.py`, `scripts/cobbler_runtime/team_lanes.py`, `scripts/cobbler_runtime/teams.py`, `tests/test_agent_teams.py`, `tests/test_team_lanes.py` | 93 checks passed at 5c4a519f1bcf7fb3f1e7cd97bfb8cd6831ad8460. They cover interrupted Git dispatch, inbox and outbox retries, contributor records and the local mailbox. 18 tests at 83bb62b5d92c54dbbc245e78f6e65fa1e8f11d35 cover the lost receive reply. The live Lantern test was excluded. |
| B14 #325 | [b23f147659](https://github.com/aigorahub/elves/commit/b23f147659d502e6f3243cb1e219554b27e22c0c) | `scripts/preflight.sh`, `scripts/preflight_worktree.py`, `scripts/worktree_gc.py`, `tests/test_preflight_sh.py`, `tests/test_preflight_worktree.py`, `tests/test_worktree_gc.py` | 55 tests passed at 1fa3d04cfb9f9f1cc44211772a26fbfbb038c745 with temporary repositories and file remotes. They include hidden and ignored edits, exact registration, owner release, relative Git paths, grafts, changed branches and offline peers. |
| B15 #306 | [b23f147659](https://github.com/aigorahub/elves/commit/b23f147659d502e6f3243cb1e219554b27e22c0c) | `scripts/cobbler_agents.py`, `scripts/cobbler_runtime/learnings_ledger.py`, `tests/test_learnings_ledger.py` | 48 tests passed at the review head. They include interrupted history, repeated rollback, different documents with the same stem, fenced examples, digest restoration and API inspection. |
| B16 #314 #315 | [3add5767c1](https://github.com/aigorahub/elves/commit/3add5767c1133aeacf53acac7aa8739b4bfddccf) | `scripts/cobbler_agents.py`, `scripts/cobbler_runtime/behavior_policy.py`, `scripts/cobbler_runtime/full_run.py`, `scripts/cobbler_runtime/full_run_monitor.py`, `scripts/cobbler_runtime/landing_profile.py`, `scripts/cobbler_runtime/landing_profile_learn.py`, `scripts/cobbler_runtime/learnings_ledger.py`, `scripts/cobbler_runtime/merge_evidence.py`, `scripts/cobbler_runtime/native_worker.py`, `scripts/cobbler_runtime/team_callbacks.py`, `scripts/cobbler_runtime/worktree_fingerprint.py`, `scripts/elves_landing_check.py`, `scripts/landing_profile.py`, `scripts/preflight.sh`, `scripts/provider_supervisor.py`, `scripts/run_devin.sh`, `scripts/run_omp.sh`, `scripts/worktree_gc.py`, `tests/test_agent_teams.py`, `tests/test_full_run_supervisor.py`, `tests/test_landing_profile.py`, `tests/test_learnings_ledger.py`, `tests/test_preflight_sh.py`, `tests/test_preflight_worktree.py`, `tests/test_worktree_gc.py` | The 168 tests at 8122f3ee41744c346cb92aab28dbadbcadd2949f and 85 at 4cfb83e6e2b1e4639a7132c7c1a9899ca7e24acf cover #314 and #315. Another 20 passed at 11588794c2276409947230bb8f186bf4c238ea62. They include retry receipts, long branch names, exact event budgets and isolated checkout creation. |
| B17 #313 #316 | [3add5767c1](https://github.com/aigorahub/elves/commit/3add5767c1133aeacf53acac7aa8739b4bfddccf) | `scripts/check_repo_consistency.py`, `scripts/cobbler_runtime/evidence_review.py`, `scripts/cobbler_runtime/implement.py`, `scripts/cobbler_runtime/public_api_snapshot.py`, `scripts/consistency_engine.py`, `scripts/consistency_policy.py`, `scripts/elves_landing_check.py`, `scripts/verify_repo.py`, `tests/test_check_repo_consistency.py`, `tests/test_cobbler_agents_implement.py`, `tests/test_elves_landing_check.py`, `tests/test_evidence_impact.py`, `tests/test_public_api_snapshot.py`, `tests/test_verify_repo.py` | 355 tests passed at 225087db64325a70f8c60ccd80f92556a31b7c30. Another 139 and the consistency check passed at the review commit. Fixtures cover late failing modules, broad discovery, missing bases, wrapped commands, positional order, recovery and concurrent gates. |
| B18  | [6996557d72](https://github.com/aigorahub/elves/commit/6996557d726023aedf62c8d9cf896cdacd3c9ec3) | `AGENTS.md`, `CHANGELOG.md`, `README.md`, `SKILL.md`, `guide/index.html`, `scripts/installed_bundle_smoke.py`, `scripts/release_checklist.py`, `tests/test_installed_bundle_smoke.py`, `tests/test_release_checklist.py` | At af5db225cf1a2ee6635ee5e8bbd85642f7f69909, 215 focused tests and 52 issue checks passed. Four installed hosts resolved the helpers and parsed 15 commands. The upgrade retained configuration and packet files. The strict reader rejected unrelated history for #326. The branch includes #327 once. After the guide corrections, 159 tests passed at 99f360cd3689cec6f5c876d3cd9bbb954636c8ec. Another 110 and the consistency check passed at this revision. Native Grok cannot use single-phase retry. |

Batch 10 includes the original [catalog change](https://github.com/aigorahub/elves/commit/b196345fcec0763e4beece5f0c72a9055ee74f3b) from #327. The driver preserved its authorship. The ancestry check for #326 remains in the landing reader. The driver checks branch ancestry again before handoff.

## The final review found nine more cases.

At 0da6196bb2a686f7ac22fe81eb795d6a227c847a, 282 tests passed. They include case variants of one session file (B1), independent review without a saved checkout path (B2 and B13), two pull requests at one commit (B2 and B3), a stale default branch (B14 and B16) and a repeated rollback after a later edit (B15). Use a distinct run ID for each rollback.

At c4ed60ed4b76ff4e1dcfdd7979f6456ff268c2b2, 183 tests passed. They include a checkpoint before a clean exit without a report (B3 and B5), a refused handoff and a missing driver key during a pending retry (B6 and B7), and the space for both Devin discovery events (B16). The release gate rejected two old API exceptions. The API comparison against the audit base passed with no exceptions for 2.47.0 (B18).

## Master Acceptance

- [x] [M-A1] Each of the 27 open issues at staging and each additional audit finding has evidence at the repaired revision. Multi-part issues have evidence for every part. No closure rests on a title or a prior report.
- [x] [M-A2] A stopped, repeated or concurrent operation retains its original identity and evidence or reports the precise unresolved state. Valid retries succeed once. Unknown outcomes stay explicit.
- [x] [M-A3] The committed plan, session and worker evidence agree on every criterion. The actual candidate tip has an independent review, current checks and separate authorization. No worker decision grants landing rights.
- [x] [M-A4] Both independent reviews and the repository merge gate are green at the exact candidate SHA. The driver records any remaining external limits and delivers a landable PR.
