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

## Operator recipe for parallel native workers

1. Make a bare mirror for each lane: `git clone --bare <origin-url> <lanes>/<lane>.git`.
2. Clone it: `git clone <lanes>/<lane>.git <lanes>/<lane>`, then create the lane branch
   from the completed trunk-batch tip with
   `git -C <lanes>/<lane> switch -c <lane-branch> origin/<trunk-branch>` (push the trunk branch to
   the mirror first if it is not on origin yet).
3. Launch the native worker with `--repo-root` and `--worktree` set to that clone.
   Its origin is the lane's bare mirror; worker progress must reach that mirror before integration.
4. While a worker runs, no other process commits, branches, tags, fetches, or pushes in
   that repository. This includes the driver and every linked worktree.
5. After the lane worker ends, push its branch to the bare mirror with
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

A persisted integration reservation prevents automatic repeat after interruption.
Use `reconcile --lane L1 --outcome integrated` only when the exact merge parents
and result tree prove completion. `--outcome not-applied` requires proof that the
reservation made no Git change. Ambiguous results stay blocked for inspection.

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

If the driver creates a linked ledger but then chooses no writer lanes, use
`team-lanes abandon --state PATH --actor-session SESSION --actor-kind KIND
--actor-model MODEL --reason TEXT`. This records an explicit empty run disposition
and prevents later registration. It does not discard an existing lane.
