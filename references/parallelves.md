# Parallelves: Cobbler-coordinated parallel implementation lanes

## Promise

**Parallelves** is Cobbler-coordinated parallel implementation lanes within one run. It is not a
second orchestration layer, not a default, not a runtime scheduler, and not an authority change.
There is exactly one coordination hierarchy: Cobbler routes lanes the way it already routes
lenses. The distinction is explicit: Cobbler lenses are read-only responders; Parallelves lanes
are writer agents, and every writer rule already in force applies to them unchanged — the
existing worktree, lease, and branch authority model governs each lane. The coordination pattern
is shared; the authority model is not. Lanes never gain merge, PR, or protected-ref authority.

Serial remains the default everywhere. Parallelism is an earned routing outcome: the
`worker.parallel` preference is `off` by default, and `auto` may only recommend lanes when every
width-test gate passes. Nothing auto-launches. v1 ships contracts and deterministic tooling only;
no sentence in this contract claims a runtime lane orchestrator, and none exists.

## Topology

The shape is trunk -> lanes -> integration.

- **Trunk batches** build shared foundations serially, before any lane forks. Anything two lanes
  would both need lives in a trunk batch.
- **Lanes** run on pairwise-disjoint owned surfaces, each on its own feature branch.
  A lane running a native worker needs its own clone with its own origin; a second worktree of the same repository is not enough, because
  worktrees share refs. Disjointness uses path-prefix semantics: a lane owning a directory conflicts
  with any lane owning a path inside it.
- **Integration** merges lanes into an integration branch with regular merge commits (never
  rebase), in a driver-owned order, and produces one PR for the whole run.

Phase-1 operation composes existing per-session worker runs (native or trusted full-run), one
per lane, per each host's documented grammar; the driver stages and reviews each lane as its own
supervised session. Host-by-host invocation parity lives in the Parallelves parity section of
[`host-parity.md`](host-parity.md).

A trusted full-run lane treats origin movement outside its own feature branch as the
`driver_wake_remote_ref_rebaseline` wake, not as a lane failure. Full-run lanes that share one
origin therefore wake each other, because each lane's branch push creates or moves a ref outside
every other lane's feature branch. The driver inspects the delta in that lane's monitor
`--json` output. If the movement is acceptable, the driver acknowledges its digest with
`--ack-remote-ref-delta` on that lane's monitor or await call. Otherwise the driver stops that lane
with `full-run-stop`. A lane whose origin is its own bare mirror sees only pushes to that mirror.
The full-run wake contract is in [`grok-open-source-worker.md`](grok-open-source-worker.md).

## Operator recipe for parallel native workers

1. Make a bare mirror for each lane: `git clone --bare <origin-url> <lanes>/<lane>.git`.
2. When the last trunk batch is complete, record its tip in the integration repository with
   `git -C <integration-repo> rev-parse HEAD`. This commit is `<trunk-sha>`. Push it to each lane
   mirror by path, so that no ref changes in the integration repository:
   `git -C <integration-repo> push <lanes>/<lane>.git <trunk-sha>:refs/heads/<trunk-branch>`.
   Push even when the trunk branch is on origin. A mirror cloned before this tip existed is stale.
3. If the lane clone does not exist, clone it: `git clone <lanes>/<lane>.git <lanes>/<lane>`.
   Then fetch in the lane clone: `git -C <lanes>/<lane> fetch origin`. A lane clone made before
   the push in step 2 keeps a stale `origin/<trunk-branch>` until it fetches.
4. Check the lane start before you create the lane branch:
   `git -C <lanes>/<lane> rev-parse origin/<trunk-branch>` must print `<trunk-sha>`. If it prints
   another commit, repeat steps 2 and 3. Then create the lane branch with
   `git -C <lanes>/<lane> switch -c <lane-branch> origin/<trunk-branch>`, and confirm that
   `git -C <lanes>/<lane> rev-parse HEAD` prints `<trunk-sha>` before you launch the worker.
5. Launch the native worker with `--repo-root` and `--worktree` set to that clone.
   Its origin is the lane's bare mirror; worker progress must reach that mirror before integration.
6. While a worker runs, no other process commits, branches, tags, fetches, or pushes in
   that repository. This includes the driver and every linked worktree.
7. After the lane worker ends, push its branch to the bare mirror with
   `git -C <lanes>/<lane> push origin <lane-branch>`.
   Bring the lane back between worker runs: in the integration repository, run
   `git fetch <lanes>/<lane>.git <lane-branch>`, then `git merge --no-ff FETCH_HEAD`.
   Use a regular merge commit, and wait until any worker in the integration repository has ended.

Launching another native worker in a repository that already has an active recorded run (including one
in a linked worktree) is refused with `native_worker_shared_refs_active_run`; use a separate clone.
An unreadable or malformed native-worker state file blocks launch with
`native_worker_shared_refs_unreadable_state`. A state object without a string `status` or string
`run_id` is malformed, and a `.elves/runtime/native-worker` directory that exists but cannot be
listed blocks the same way. A run directory under that tree whose `state.json` is missing blocks
the same way: inspect the run directory, or remove it only if no worker is running. The launching
run's own directory is excluded. On a Git checkout, a failed `git worktree list` during the
active-run scan blocks the same way; a non-Git fixture does not. Inspect and repair an unreadable
state file, or remove it only if no worker is running. A recorded active run whose supervisor and
worker processes are both gone is stale and does not block a new launch. A run that has not recorded
pid info yet (for example while it is staged or launching) still blocks. Only the terminal statuses
`complete` and `failed` are exempt; any other status blocks launch.

Launches serialize the active-run scan and initial state registration with a lock in the
Git common directory. `--repo-root` must be a registered checkout of the same repository
as `--worktree`; a matching run ID in another checkout still blocks launch.
Protected-ref failure details report observed movement without identifying its actor:
"The branch of another native worker run (<run id>) moved in this repository. Two native workers cannot share one repository."
For other refs: "<ref> moved outside this worker's assigned branch. A running worker treats every other ref in the repository as protected. Do not commit, branch, fetch, or push in this repository while it runs."

## The width test

Serial by default; parallel only when it clearly helps. The width test is a deterministic,
model-free check with four gates. Every failed gate yields a concrete
`parallel_declined:<gate>:<detail>` reason, recorded as provenance.

1. **Structural width** — the plan declares >= 2 lanes with pairwise-disjoint owned surfaces and
   an acyclic `depends_on` graph containing no cross-lane edge between concurrent lanes.
2. **Worker dominance** — recorded per-batch timings show worker execution dominating the
   driver's serial obligations (staging, review, integration). Absent history declines honestly:
   `parallel_declined:worker_dominance:no_recorded_timings`. A positive worker duration with a
   zero driver duration is valid recorded evidence (there was no serial driver bottleneck); a
   zero worker duration is invalid evidence, including the `0/0` case.
3. **Lane budget** — 2-3 lanes maximum in v1; the concurrent-worker cost is acknowledged, and a
   plan asking for more declines.
4. **Risk posture** — high blast-radius or shared-surface-heavy plans stay serial.

The `worker.parallel` grammar is `off` (default) | `auto`. `auto` is recommend-only and
conservative: a passing width test produces a recommendation for the driver, never a launch.
After the four gates, `lanes plan` applies this preference as a separate policy veto. `off`
records `parallel_declined:preference:off`; it is not a fifth width-test gate.

`lanes plan` does not read batch risk from the plan. Pass the plan's highest batch risk with
`--risk <highest batch risk>` (`low`, `standard`, or `high`). Without the flag the command uses
`standard`, and gate 4 passes. `--risk high` declines with
`parallel_declined:risk_posture:high_risk_serial`.

## Integration review

The cross-lane entropy review is mandatory before the integration PR is review-ready. Duplicated
helpers, convention divergence, and conflicting approaches to shared concerns are findings that
per-lane review structurally cannot see, because each lane's reviewer saw only its own diff.
Cobbler's preserve-dissent stage names this review. Per-lane confidence signals order the
driver's review queue: low-confidence lanes and flagged unsure areas are reviewed first.

## Reclassification and demotion

Going parallel is a reversible bet. A lane discovery that invalidates the partition — a shared
surface neither plan section anticipated, a dependency the DAG missed — pauses the lanes: the
driver runs a trunk batch to rebuild the shared foundation, then either re-forks the lanes on a
corrected partition or collapses the run to serial. Collapsing to serial is a normal outcome,
not a failure.

## Competitive lanes

Competitive lanes are an optional mode: two lanes may deliberately attack the same problem with
different approaches, and integration judges the results — dissent is preserved literally as
competing implementations. Owned surfaces remain disjoint via per-lane scratch namespaces, and at
most one lane's result lands.

## Prewalk lanes

Per-lane prewalk is the existing per-session prewalk lifecycle unchanged. Automatic required-mode
qualification, cached-proof auto activation, explicit experimental mode, and every runtime gate in
`references/prewalk.md` apply independently per lane. Per-lane prewalk needs no new machinery.

## Phase roadmap

- **Phase 1** (this contract): the normative contract plus N parked full-run sessions composed by
  the driver, one per lane.
- **Phase 2**: session-schema lane state and staging validation.
- **Phase 3**: prewalk lanes after the lane runtime ships.

Runtime lane supervision is explicitly future work and ships in no v1 batch.

The driver keeps lane disposition (decline provenance, demotion, and lane status) in the
session's `lanes[].status`, and the cross-lane review evidence in the execution log. No code
writes these records or checks their content. The session `lanes` key is described in
[`schema-and-acceptance.md`](schema-and-acceptance.md).

## Persistent team writer lanes (v2.37)

`cobbler_agents.py team-lanes` adds persistent driver records to the existing lane
validator. Existing worker adapters launch and stop workers. The lane store does
not create a competing process supervisor. Use `team init` first, then bind the
lane store to the canonical session:

```sh
python3 "$ELVES_SKILL_ROOT/scripts/cobbler_agents.py" team-lanes init \
  --state /absolute/run/lanes.sqlite3 --repo /absolute/run/worktree \
  --run-id RUN --session /absolute/run/worktree/.elves-session.json \
  --actor-session DRIVER_SESSION --actor-kind codex --actor-model MODEL
```

Register each `L1`, `L2`, or later lane with `register --lane L1 --worktree PATH
--branch BRANCH --session EXACT_SESSION --kind KIND --model MODEL --owns src/area`.
`team-lanes register` requires lanes in the same Git common directory as the driver,
so registered lanes are worktrees of that repository. Native-worker lanes that use
the separate-clone recipe are integrated manually per the operator recipe, outside
`team-lanes`. Worktree lanes registered with `team-lanes` must not run concurrent
native workers, because those worktrees share refs.
Repeat `--owns` for separate roots and `--depends-on` for earlier lane IDs. Every
mutation and integration gate takes the recorded driver `--actor-session`,
`--actor-kind`, and `--actor-model`, plus `--state`.

After the qualified adapter starts the writer, record `start` with its exact
session, kind, and model. Record `complete` with the same identity and
`--result-head SHA`. This checks the actual worktree and branch. Completion is not
integration. `gate --lane L1` checks commit ancestry, all changed paths, clean
worktrees, dependencies, and a conflict free merge preview. This requires Git 2.38 or later for
`merge-tree --write-tree`; unsupported Git fails the gate. `integrate --lane L1`
checks again and creates a regular merge commit on the recorded driver branch.
It does not merge the integration PR onto main or grant landing authority.
Registered lanes integrate only through `team-lanes integrate`. The ledger does not
see a manual merge: the lane stays `completed`, a later `gate` or `integrate`
refuses with `already_integrated`, and readiness fails.

A persisted integration reservation prevents automatic repeat after interruption.
Use `reconcile --lane L1 --outcome integrated` only when the exact merge parents
and result tree prove completion. `--outcome not-applied` requires proof that the
reservation never reached Git dispatch. The driver saves `merge_started`
before spawning Git. If that flag is true or missing, a clean reflog cannot
exclude a live child or a merge followed by a reset. Keep the reservation.
For a confirmed prelaunch stop, the driver checks the saved branch reflog and
each later commit. Only a continuous line of single-parent commits outside
the lane paths can move the tip. The driver rechecks dependencies. A reset,
a merge, a missing log or an older reservation without this proof keeps the
lane blocked. The driver can still prove an exact merge as described below.

If the driver committed after the reserved merge, inspect the driver history.
When the exact reserved merge is on the first-parent history of the driver branch,
pass it with `reconcile --lane L1 --outcome integrated --merged-head SHA`. The
store checks that this merge has the reserved driver and lane commits as parents
and the reserved merge tree. Never rewrite the driver branch to reconcile a lane.

`status` reads durable state after restart. Pending, running, completed, and
integrating lanes are not terminal. A failed lane blocks readiness until the
driver resolves it. `cancel --lane L1 --reason TEXT` records a disposition only.
Stop the exact worker through its existing adapter first. Cancellation never
removes a contributor from the review exclusion ledger. A cancelled lane releases
its owned surfaces to a replacement lane on a fresh worktree, branch, and session.

A linked session records `team_lanes` with the state path and run ID. Registration
records writer contributors before committing its lane record. Final readiness
checks the live store, exact Git head, integrated ancestry, contributor retention,
and terminal dispositions. After integration, these checks use the recorded
commits in the driver checkout. The writer worktree can be removed or reused.
Before integration, its worktree must still match the registered result.
Keep the writer worktree unchanged until `status` shows the lane `integrated`.
The driver may then remove it.
Without `--session`, the store remains a standalone
instrument and does not attest canonical run readiness. Use linked mode for an
Elves team run.

The `ready` field of `team-lanes status` (`status()["ready"]`) checks the ledger
only. It is true when every lane is `integrated` or `cancelled`, or when an empty
ledger is abandoned. It does not check Git, the session, or contributor retention.
Canonical run readiness is `readiness_check`, which the landing check
(`scripts/elves_landing_check.py`) runs for a linked session.

If the driver creates a linked ledger but then chooses no writer lanes, use
`team-lanes abandon --state PATH --actor-session SESSION --actor-kind KIND
--actor-model MODEL --reason TEXT`. This records an explicit empty run disposition
and prevents later registration. It does not discard an existing lane.
