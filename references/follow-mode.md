# Follow mode (capability-bound worker window)

Machine source: `scripts/cobbler_runtime/full_run.py` (`await_full_run`, `format_follow_stream_line`).

## Default

Before parking, a separate-worker run binds either a capability-proven user-visible native host
agent view or a private durable follow log. Merely emitting JSONL is not visibility. If neither is
bound, the launch reports commit-only visibility and does not claim a stream. Trusted Grok
full-run uses the sanitized await stream below.

```bash
python3 scripts/cobbler_agents.py implement full-run-await --session-id <id>
# Quiet opt-out:
python3 scripts/cobbler_agents.py implement full-run-await --session-id <id> --quiet
```

For supervised native CLI workers, launch returns the exact watcher command:

```bash
python3 scripts/cobbler_agents.py native-worker follow --repo-root <repo> --run-id <id>
python3 scripts/cobbler_agents.py native-worker follow --repo-root <repo> --run-id <id> --timeout 300
python3 scripts/cobbler_agents.py native-worker stop --repo-root <repo> --run-id <id> --json
python3 scripts/cobbler_agents.py native-worker status --repo-root <repo> --run-id <id> --json
```

(`python3 scripts/...` is source-checkout shorthand; prefer `$ELVES_SKILL_ROOT` when installed.)

Native follow returns at the deadline or when status needs attention. The default
deadline and inactivity window are 300 seconds. Set `--stale-after` to adjust the
window. The last phase start or complete output record counts as activity. A retry
backoff has its own wait. Silence marks the worker stale. It does not prove exit.
Inspect the run before using `stop`. Stop requests go to the supervisor for that
attempt. A timed out stop remains pending until the supervisor confirms exit.
Status retains a live child after supervisor loss. The driver must resolve a live
or unknown child identity before another writer can start.

## Guarantees

- **No model inference** while following.
- Replaces timed driver chat updates.
- Shared OAuth runs project structural fields only (no free-text summary).
- Raw transcript tail remains restricted; shared OAuth refuses raw transcript.
- Stream lines are operator-readable activity, not hidden reasoning.

## Wakes

Follow mode does not decide completion. The parked sentinel still wakes on death, hangs,
malformed completion, safety tripwires, blockers, material scope/assumption changes, checkpoints,
user input, and worker exit. Previously pushed trusted progress survives recovery from the
verified feature tip.

## Recovery

On wake: verify process fingerprint and protected refs, reconcile report/events, resume from the
verified feature-branch tip when safe. Do not discard pushed commits.
