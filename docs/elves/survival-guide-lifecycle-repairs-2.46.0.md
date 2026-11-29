# READ THIS FILE FIRST AFTER ANY COMPACTION OR RESTART

> Survival guide for the lifecycle repairs run (Elves 2.46.0). Trust this file over chat memory.

## Mission

Fix the confirmed lifecycle defects from the 2026-11-28 deep dive and remove the dead surfaces John chose to delete. Deliver a landable PR for 2.46.0.

## Run Control

- **Run mode:** finite
- **Stop policy:** Master Acceptance met, or John stops the run, or a hard blocker
- **User intent:** plan and stage an Elves run, get feedback from all agents, revise, then manage the run; the Opus xhigh Claude agent does the work with many subagents; Codex, Neon, and Carbon review; no silly limits or neurotic code
- **Workspace ownership:** dedicated worktree from `./scripts/preflight.sh --create-worktree feat/lifecycle-repairs-2.46.0 --base origin/main`, path `/Users/john/aigora/dev/elves-lifecycle-repairs-2-46-0`
- **Branch tip at start (collision tripwire):** `9e9f5bb27a8032839e2592383b3586b65910a3db`
- **Merge policy:** John merges. Never merge without his explicit approval in the current session.
- **Final-response policy:** allowed when staged, when blocked, or when the finite run completes
- **Coordination mode:** Cobbler-first
- **E2E mode:** chat-to-work
- **Work driver:** separate Claude Code session t4nf (Opus 5.5 xhigh), John's explicit route choice, with native subagents
- **Implementation lane:** fast
- **Delegation scope:** all batches
- **Git mode:** branch_progress (worker may commit and push this feature branch only)
- **Worker packet:** `docs/elves/worker-packet-lifecycle-repairs-2.46.0.md` (also `worker_packet_path`)
- **Handoff validation:** v2.8 advisory path
- **Driver:** Opus 5.5 high t4ny, manages the run, owns run docs, PR, review routing, and verdicts
- **Driver review policy:** each batch reviewed by two read-only reviewers who did not write it; delta review of each fix by the reviewer whose finding it answers; final cumulative review by Codex t4nz, Neon t4p0, and Carbon t4p1
- **Reviewer quota note:** Sol (Codex) had 8% weekly left at staging; assign it B6 and the final review; use the Lantern reset helper per its rules if it stops at a limit
- **Saved Codex usage resets:** Lantern space `sp2cd705ecfaadf1816fb86047b17c01fa`, registered lead terminal t4ny, standard team; helper `/Users/john/aigora/dev/herdr-lantern/bin/codex_resets.py`
- **Risk posture:** high (B6 touches protected-ref safety)
- **Trust mode:** trusted
- **Landing outcome:** landable_pr
- **Driver merge authorized:** no
- **Worker merge authority:** false
- **Worker continuity (John, 2026-11-28):** t4nf runs end to end without pausing for reviews. The lead fixes review findings in t4nf's wake, with Claude subagents, as Review-labeled commits in files of closed batches only. The reviewer whose finding a fix answers delta-reviews it. The lead never reviews its own fix.
- **Re-read rule:** after every host commit and push, re-read this guide
- **Plan path:** `docs/plans/lifecycle-repairs-2.46.0.md`
- **Learnings path:** `docs/elves/learnings-lifecycle-repairs-2.46.0.md`
- **Execution log:** `docs/elves/execution-log-lifecycle-repairs-2.46.0.md`
- **Board:** `/Users/john/aigora/dev/elves/.git/elves/runtime/board/run-lifecycle_repairs_2_46_0-8681d5bc5b20c0f0/message-board.jsonl`

## Stop Gate

- **Stop allowed right now:** no (batches pending)
- **continuation_guard.stop_allowed:** false

## Current State

- Phase: executing. Driver and only writer: Codex Sol t4nz (John, overnight 2026-11-28). Read docs/elves/lead-handoff-lifecycle-repairs-2.46.0.md and .elves/runtime/handoff-t4nf/HANDOFF.md. Next: finish B8 from e900d3a.

## Batch Status

| Batch | Status | Close commit | Reviewers | Verdict |
|---|---|---|---|---|
| B1 | reviewed | `3852e7a` | Neon, Carbon | APPROVE, APPROVE |
| B2 | reviewed | `09a1b7f` | Carbon, Neon | APPROVE, APPROVE |
| B3 | reviewed | `5bd99d5` | Neon, Carbon | APPROVE, APPROVE |
| B4 | reviewed | `8051e4f` | Carbon, Neon | APPROVE, APPROVE (delta APPROVE) |
| B5 | reviewed | `3c56fee` | Neon, Carbon | APPROVE, APPROVE |
| B6 | reviewed | `b853f75` | Neon, Carbon | APPROVE, APPROVE (after one fix) |
| B8 | in progress | | | |
| B7 | pending | | | |

## Deferred Hygiene

- B6: stale comment at `tests/test_full_run_supervisor.py:7953-7954` (Carbon advisory).

- B3: use `.expanduser().resolve()` on the recorded worktree in `run_gate` (Neon advisory).

## Decisions Made

- Decisions D1 to D7 follow Neon's advice, adopted by John (see the plan's source line).
- Plan revision 2 decisions are in the execution log (owned-path condition dropped, no trunk-membership rule, repeats succeed by state).
- Accepted risk: issue #298.
