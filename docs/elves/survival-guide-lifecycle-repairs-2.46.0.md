# READ THIS FILE FIRST AFTER ANY COMPACTION OR RESTART

> Survival guide for the lifecycle repairs run (Elves 2.46.0). Trust this file over chat memory.

## Mission

Fix the confirmed lifecycle defects from the 2026-11-28 deep dive and remove the dead surfaces John chose to delete. Deliver a landable PR for 2.46.0.

## Run Control

- **Run mode:** finite
- **Stop policy:** Master Acceptance met, or John stops the run, or a hard blocker
- **User intent:** finish the lifecycle repairs with Codex Sol as the only writer. Agy Neon and Carbon review. Use focused local checks and PR CI for the full suite.
- **Workspace ownership:** dedicated worktree from `./scripts/preflight.sh --create-worktree feat/lifecycle-repairs-2.46.0 --base origin/main`, path `/Users/john/aigora/dev/elves-lifecycle-repairs-2-46-0`
- **Branch tip at start (collision tripwire):** `9e9f5bb27a8032839e2592383b3586b65910a3db`
- **Merge policy:** John merges. Never merge without his explicit approval in the current session.
- **Final-response policy:** allowed when staged, when blocked, or when the finite run completes
- **Coordination mode:** Cobbler-first
- **E2E mode:** chat-to-work
- **Work driver:** Codex Sol 6.2 t4nz, the only writer after checkpoint e900d3a.
- **Implementation lane:** fast
- **Delegation scope:** read-only reviews by Neon t4p0 and Carbon t4p1.
- **Git mode:** branch_progress (worker may commit and push this feature branch only)
- **Worker packet:** `docs/elves/worker-packet-lifecycle-repairs-2.46.0.md` (also `worker_packet_path`)
- **Handoff validation:** v2.8 advisory path
- **Driver:** Codex Sol t4nz, owns run docs, review routing, verdicts, and the authorized PR steps.
- **Driver review policy:** Neon and Carbon review B8, B7, and the cumulative diff. The reviewer who found a defect reviews its fix. Sol writes and coordinates.
- **Reviewer handoff:** use the assigned Agy terminals. Opus and Claude seats remain idle until after 4 AM US Eastern on 2026-11-29.
- **Risk posture:** high (B6 touches protected-ref safety)
- **Trust mode:** trusted
- **Landing outcome:** landable_pr
- **Driver merge authorized:** no
- **Worker merge authority:** false
- **Worker continuity:** use the existing worktree and handoff. Report completion or the exact blocker to Lantern t4pz.
- **Re-read rule:** after every host commit and push, re-read this guide
- **Plan path:** `docs/plans/lifecycle-repairs-2.46.0.md`
- **Learnings path:** `docs/elves/learnings-lifecycle-repairs-2.46.0.md`
- **Execution log:** `docs/elves/execution-log-lifecycle-repairs-2.46.0.md`
- **Board:** `/Users/john/aigora/dev/elves/.git/elves/runtime/board/run-lifecycle_repairs_2_46_0-8681d5bc5b20c0f0/message-board.jsonl`

## Stop Gate

- **Stop allowed right now:** yes (owner disposition required for acceptance proof)
- **continuation_guard.stop_allowed:** true

## Current State

- Phase: blocked on acceptance evidence. B7 and B8 have two approvals each. Both final reviewers approved `9e9f5bb..1b2ae18`. PR CI `46218190388` and required consistency `46218190405` passed at that product tip. The PR remains draft. The local execution log records the blocker and the exact resume step. Lantern has the request for John's decision.

## Batch Status

| Batch | Status | Close commit | Reviewers | Verdict |
|---|---|---|---|---|
| B1 | reviewed | `3852e7a` | Neon, Carbon | APPROVE, APPROVE |
| B2 | reviewed | `09a1b7f` | Carbon, Neon | APPROVE, APPROVE |
| B3 | reviewed | `5bd99d5` | Neon, Carbon | APPROVE, APPROVE |
| B4 | reviewed | `8051e4f` | Carbon, Neon | APPROVE, APPROVE (delta APPROVE) |
| B5 | reviewed | `3c56fee` | Neon, Carbon | APPROVE, APPROVE |
| B6 | reviewed | `b853f75` | Neon, Carbon | APPROVE, APPROVE (after one fix) |
| B8 | reviewed | `f23cec5`, delta `aca4f38` | Neon, Carbon | APPROVE, APPROVE |
| B7 | reviewed, acceptance pending | `1b2ae18` | Neon, Carbon | APPROVE, APPROVE |

## Deferred Hygiene

- B6: stale comment at `tests/test_full_run_supervisor.py:7953-7954` (Carbon advisory).

- B3: use `.expanduser().resolve()` on the recorded worktree in `run_gate` (Neon advisory).

- B8 (Carbon): stop only terminates a live worker. After exit, the wake can remain pending. A remote ref restored to baseline clears a pending delta on the next successful read. No change to the existing stop or snapshot contract.

## Decisions Made

- Decisions D1 to D7 follow Neon's advice, adopted by John (see the plan's source line).
- Plan revision 2 decisions are in the execution log (owned-path condition dropped, no trunk-membership rule, repeats succeed by state).
- Accepted risk: issue #298.
