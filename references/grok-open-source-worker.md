# Optional open-source Grok Build worker

Grok Build is an optional autonomous worker. Native Codex or Claude Code remains the default, and
Grok receives no protected-ref, PR, merge, or final-acceptance authority.

## Install and authenticate

Install Grok Build from the [official `xai-org/grok-build` source](https://github.com/xai-org/grok-build)
and authenticate once in an ordinary terminal:

```bash
curl -fsSL https://x.ai/cli/install.sh | bash
grok
```

The first `grok` launch opens the browser login flow; finish it, then exit the interactive CLI.
Elves trusts the installed executable's observed behavior for launches; upstream source is a
semantic reference, not a substitute for probing the installed build.

Use exactly one noninteractive credential route:

- trusted local OAuth: `--grant-grok-auth` keeps a private per-run `HOME` and `GROK_HOME` and
  exposes only the validated owner-private canonical auth file through `GROK_AUTH_PATH`;
- API key: `--grant-env XAI_API_KEY`, preferred for CI and non-trusted lanes.

Never grant host `HOME`, `GROK_HOME`, SSH state, Git configuration, or both auth strategies.

## Capability-check and choose a route

From the target repository, invoke the helper under the active installed Elves skill root (the
`scripts/...` form below is source-checkout shorthand):

```bash
ELVES_HOST=claude  # Use codex when Codex is the live driver.
python3 scripts/cobbler_agents.py route-worker --json \
  --host "$ELVES_HOST" --execution-reasoning medium --review-risk high \
  --provider grok --allow-grok --probe-grok
```

The safe snapshot contains no credentials or raw OAuth/provider output. It records installed
version/build, supported permission and read-only controls, create/resume session grammar,
streaming JSON, JSON schema, ACP, live model catalog/default, and concrete unavailable reasons.
`--new-session` is unsupported; new launches use a caller-generated UUID with `--session-id`, and
recovery uses exact `--resume`.

Provider qualification does not depend on goal support. The isolated `/goal status` probe uses the
narrow auth projection, but is independent of catalog lookup and model inference. It proves only
command resolution; it never enables goal launch by itself. Headless `/goal <objective>` requires
separately recorded behavioral evidence that the exact authenticated prompt-file canary reached a
terminal state and returned the requested session identity. The installed 0.2.101 canary emitted
work but did not reach terminal state within 120 seconds, so Elves currently records and uses the
one-packet fallback. A core capability, auth, or live-catalog failure selects native fallback with
a concrete reason before spawn.

Goal evidence is a path passed with `--grok-goal-behavioral-evidence <artifact.json>` alongside
`--probe-grok` or during `full-run-prepare`. The artifact must be a regular non-symlink JSON file no
larger than 64 KiB and not writable by group or others. It has exactly these fields:

```json
{
  "artifact_type": "grok_goal_terminal_canary",
  "schema_version": 1,
  "installed_version": "<exact-version>",
  "installed_build_commit": "<exact-build-commit>",
  "session_id": "<canonical-uuid>",
  "prompt": "/goal <packet-backed objective>",
  "prompt_sha256": "<sha256-of-exact-prompt>",
  "exit_code": 0,
  "terminal_event": {"type": "end", "sessionId": "<same-canonical-uuid>"}
}
```

The UTF-8 prompt must begin with `/goal `, contain a nonempty objective, and be no larger than
32 KiB. Version, build, prompt digest, successful exit, and terminal session must all match. Elves
stores only a digest-derived evidence ID in safe state. Missing, unsafe, malformed, mismatched, or
incomplete evidence leaves goal mode disabled and uses the one-packet fallback.

Model selection uses only the authenticated live catalog. Omitting `--model` (or using the CLI's
`auto` preparation value) prefers **`grok-4.7`** when the live catalog returns it, then
`grok-4.6`, then `grok-4.5`, then a
non-retired live default. Composer 2.5 (`grok-composer-2.5-fast`) is retired and is never selected.
The CLI default `grok-4.7-build-fast` is a speed route and is not this preference.
An explicit model is accepted only if the catalog returns that exact identifier. Elves passes
`--effort high` by default—the highest Grok Build effort. The operator can still make an explicit
lower-effort tradeoff.

## Qualified prewalk lane (distinct from trusted full-run)

Everything below this section describes the **trusted full-run lane**: yolo-approved
(`--always-approve`), optionally `--grant-github-push`, worker-owned feature-branch progress. The
**prewalk lane** is a separate, narrower authority profile in the host-profile registry:

- non-yolo: `--permission-mode auto` only — this lane never emits `--always-approve`, `--yolo`,
  or `dontAsk`;
- no `--grant-github-push` and no push authority; narrow Git roots and the existing
  protected-ref/no-push checks apply;
- caller-generated UUID via `--session-id` (create-only), exact `--resume`, supervisor `--cwd`
  (sandbox is resume-sticky), streaming JSON without tool-call events;
- the private JSON TODO mirror is authoritative because the installed build's `plan.json`
  persistence is vestigial.

Required mode automatically runs the bounded live canary when matching proof is absent and records
a `grok_prewalk_qualification_canary` (schema version 1) artifact. The canary must prove, on the
exact installed version and build commit: the same session and worktree across both phases, the
route change actually applied on resume, guide-only fact retention after transition, no packet
replay, stream identity, honest `retained_safe` instruction fidelity under the persisted-
instruction transport. The real run separately proves whether the lane can complete task edits and
commits under `--permission-mode auto`. Elves writes only bounded fact evidence and never stores
model output or the random canary values. An artifact reporting `pruned` or `turn_scoped` loads as
recorded, non-activating evidence.

Validate a recorded artifact only against the installed binary:

```bash
python3 "$ELVES_SKILL_ROOT/scripts/cobbler_agents.py" route-worker --json \
  --host codex --execution-reasoning medium --review-risk high \
  --provider grok --allow-grok --probe-grok \
  --prewalk auto --grok-prewalk-qualification /path/to/grok-prewalk-canary.json
```

The registry keeps single-phase Grok native-worker launch gated. A valid artifact or explicit
experimental request may enter only the two-phase prewalk supervisor. Provider consent,
`allow_grok=false`, live model catalog, API-key, Git, and landing restrictions remain unchanged.

Verification basis: grok-build 0.2.102 source (commit `98c3b24`) plus the 2026-07 repository audit
(repo-only `docs/reviews/2026-07-repo-audit-grok-prewalk.md` in a source checkout via PR #82;
installed bundles must not depend on that file). Advertised grammar and registry rows follow that
verified source. The cross-family delegation default was rechecked against Grok Build 0.2.103 and
source commit `7cfcb20`: the live/default model is catalog-owned, and `high` is the advertised
highest implementation-quality effort. Qualification claims remain bound to the cached artifact's
exact build and routes.

## Launch, follow, and recover

Before prepare, set `ELVES_DRIVER_ACK_KEY` to a private random driver secret.
Keep it outside the packet, worker environment and push credentials.

Create the host-owned rollback ref, prepare one exact session, launch with one auth strategy, and
park on the sanitized stream:

```bash
python3 scripts/cobbler_agents.py implement rollback-ref --json \
  --run-id <run-id> --session-id <uuid> --batch B0 --head <start-head> --push

python3 scripts/cobbler_agents.py implement full-run-prepare --json \
  --session-id <uuid> --branch <feature-branch> --start-head <start-head> \
  --worktree <path> --packet <packet.json> --session .elves-session.json \
  --adapter grok-build --model auto

python3 scripts/cobbler_agents.py implement full-run-launch --json \
  --session-id <uuid> --grant-grok-auth --grant-github-push

python3 scripts/cobbler_agents.py implement full-run-await --json \
  --session-id <uuid>
```

On successful terminal reconciliation, the monitor/await JSON includes the bounded host-neutral
`review_context` (`schema=elves-worker-confidence-review-v1`). Before primary Final Readiness,
Claude Code and Codex attach `review_context.review_prompt_block` verbatim. It preserves baseline
review, deepens attention for low confidence, reservations or conflicts, and exposes only a count
when shared-OAuth safety hides reservation text.

The trusted launcher emits Grok's `--always-approve` flag without also emitting
`--permission-mode auto`. Grok Build 0.2.101 makes the explicit permission mode win over the yolo
flag; combining them disables the intended unattended path and can end the first tool turn as
`Cancelled`. Restricted/non-yolo routes still retain their explicit permission mode. A structural
terminal cancellation, refusal, provider error, or max-turn event is a typed failed run even if
the Grok process itself exits zero.

Add `--grok-goal-behavioral-evidence <artifact.json>` to `full-run-prepare` only when that artifact
meets the contract above. Otherwise the same launch uses the one-packet fallback.

For API-key auth, replace `--grant-grok-auth` with `--grant-env XAI_API_KEY`. The default follower
shows sanitized progress, bounded usage, terminal state, and typed errors; unknown event types are
reported safely. Shared OAuth never exposes raw transcript text.

After an interruption, stop the exact session and resume its stored attempt.
Launch verifies the registered worktree, packet, original start and current
pushed descendant. Prepare refuses to replace a stopped attempt.

```bash
python3 scripts/cobbler_agents.py implement full-run-stop --json --session-id <uuid>

python3 scripts/cobbler_agents.py implement full-run-launch --json \
  --session-id <uuid> --resume

python3 scripts/cobbler_agents.py implement full-run-await --json \
  --session-id <uuid>
```

When a supervisor disappears, use full-run-stop to record an interruption.
The host checks the supervisor, process group and marked descendants. A live
or uncertain domain blocks recovery. Stop preserves any terminal outcome.
Use full-run-launch --resume with the same session and driver key. A refusal
before provider handoff can retry the prepared successor. Interrupted archive
moves resume only when their recorded digests match. A changed checkpoint
or material change needs new review. An unchanged accepted checkpoint carries
to the next attempt with its original evidence.

If the process exits cleanly after committing and pushing but leaves a missing or partial report,
keep the original attempt. Run the affected host tests. Reconstruct only fields with evidence.

```bash
python3 scripts/cobbler_agents.py implement full-run-reconcile --json \
  --session-id <uuid> --host-tests-pass --acceptance-proof <proof.json>
```

Supply a JSON object that maps each staged criterion ID to independent host evidence.
A test result alone cannot prove the rows. Resolve contested rows or missing provider
identity first. The host preserves a valid running report in a private file named
report.worker-ATTEMPT-DIGEST.json before replacement. Invalid and terminal reports
require driver review. After clean exit each reader ignores an incomplete final event
line and uses the complete records. Reconstruction marks this evidence partial.

A successful host reconstruction also returns the same `review_context`; attach its prompt block
before Final Readiness just as on the ordinary terminal monitor/await path. Invalid optional
confidence evidence falls back to an explicit no-signal baseline review and cannot make an
otherwise permitted reconstruction fail.

Local ref movement fails the run. Origin movement does not, because anyone with push access can
move origin and the host cannot tell who did. Two wakes hold the run at its current status
instead. `driver_wake_remote_audit_deferred` means origin could not be read when the run
completed. The remote ref audit stays due, and readiness waits for one successful read. While
origin stays unreadable, `full-run-reconcile` refuses with the reason `remote_ref_audit_deferred`.

`driver_wake_remote_ref_rebaseline` means origin refs other than the feature branch moved.
Readiness, reconcile, and report reconstruction stay blocked. The monitor's `--json` output holds the delta
in `remote_ref_delta` and its digest in `remote_ref_delta_digest`. The driver inspects the delta
and decides. If the movement is acceptable, the driver runs `full-run-monitor` (or
`full-run-await`) with `--ack-remote-ref-delta <digest>`. That re-baselines exactly the refs in
that delta, and the call returns when the wake clears. A healthy run then parks again with a new
`full-run-await`. Otherwise the driver ends the run with `full-run-stop`. A digest of any other
delta is refused with `full_run_rebaseline_ack_stale`, and the refusal hint shows the current
delta and its digest. An acknowledgement with no pending delta, or while origin cannot be read, is
refused with `full_run_rebaseline_ack_invalid`. There is no blanket re-baseline.

Both `--ack-remote-ref-delta` and `--ack-high-risk-checkpoint` require
the original driver key and the current pending fact for this attempt.
A run prepared without a verifier cannot acknowledge either wake. A process
that can read the driver secret or change trusted state under the same account
can impersonate the driver. See [driver authority](landing-authority.md).

A completed run freezes its remote audit after one successful origin read at the validated exit.
After that, the monitor does not audit origin refs for that run. A resume clears the freeze.

The source packet can use the full 1 MiB. The host adds `"/goal "` to the
private command and checks its size and digest again before launch.
The event log allows 2,000 rows and 1 MiB in total. Preparation and launch
use two rows. Each checkpoint needs one row. Leave space for progress and
any terminal event. Devin discovery also writes a row for its session ID.

Goal-enhanced recovery uses `/goal resume`; it never resends `/goal <packet>`. Use `full-run-logs`
only for bounded diagnosis and `full-run-stop` only for explicit cancellation or recovery of a
live/wedged process. The host still owns cumulative review, acceptance proof, protected refs, PR
actions, and any user-authorized merge.

## The worker reports progress during long calls.

Emit a heartbeat in events.jsonl before the stale window expires when a tool or
provider call is still making progress. Use the configured --stale-after value.
The default is 300 seconds. On monitor and await, `--stale-after 0` marks
any positive age as stale. Report observable progress in the summary. Host
discovery and repeated polls do not refresh liveness. A stale run retains its
pending checkpoint. Await parks again until the next material change or timeout.
A validated nonzero exit can include `provider_quota` or `provider_transport`
in the blocker. The monitor reads typed errors from the private transcript
tail and saves only the category for that attempt. It ignores ordinary output.
A signal on a stale, live run does not prove exit. The driver must verify
settlement and the exact session before recovery. A class grants no restart.

Monitor and await return a nonzero exit for a driver wake. Inspect next_action.
Healthy progress and final_readiness have different meanings. A follow safety
failure persists across restart. Review uses only confidence records for this
session and its proved commits. Missing confidence stays unknown.
