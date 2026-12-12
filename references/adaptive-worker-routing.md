# Adaptive subscription-native workers

Start with the user flow, not route vocabulary:

> “Implement this plan while I’m offline. Keep the PR unmerged.”

The live Claude Code, Codex, Grok Build, or Oh My Pi driver classifies execution reasoning separately from review risk,
shows one worker recommendation, and asks at most one useful preference question. The default is a
separate worker on the subscription already in use. The worker receives the complete packet, the
driver exposes a capability-proven native agent view or exact follow command before parking, and
wakes for one cumulative terminal review. Worker completion never grants PR or merge authority.

## Small policy surface

Both hosts read the same versioned convenience file:

```text
${XDG_CONFIG_HOME:-~/.config}/elves/config.json
```

```json
{
  "version": 1,
  "worker": {
    "provider": "auto",
    "native_effort": "auto",
    "prewalk": "auto",
    "parallel": "off"
  }
}
```

Inspect or change it from the active installed skill root (commands shown with source-checkout
shorthand):

```bash
python3 scripts/cobbler_agents.py preferences show
python3 scripts/cobbler_agents.py preferences set worker.provider native
python3 scripts/cobbler_agents.py preferences set worker.provider grok
python3 scripts/cobbler_agents.py preferences set worker.prewalk required
python3 scripts/cobbler_agents.py preferences set worker.parallel auto
python3 scripts/cobbler_agents.py preferences reset
```

Writes are private and atomic. Safe unknown fields survive updates. Credentials and
merge/destructive/protected-ref/approval-bypass authority are rejected. Resolution is:

```text
repository safety veto > explicit run intent > repository defaults > global convenience > built-in default
```

Repository prohibition is always a veto. A current-run or global `provider=grok` is remembered
consent; repository `allow_grok=true` is not consent. Availability, preference, recommendation,
consent, and prohibition are separate facts.

## Saved Codex usage resets

The driver runs the Lantern checks and records the decision. The Elves
runtime does not request resets or select a replacement seat. For a failed
native attempt use `--source-run-id` with the same `--session-id` and branch
and a new `--run-id`. Send only the recovery instructions in the new packet.

Lantern manages saved Codex usage resets for a registered native Herdr team.
The owner's saved Lantern team file sets `usage_resets.max_per_run`.
An absent setting grants one reset per run. A cap of zero disables spending.
An early reset needs less than `switch_below` percent left, default 1. Record the setup in
Run Control. Use Lantern home to register the team and record any assignment
changes. The team file and current assignment govern each request.

Use the `bin/codex_resets.py` path from the Lantern setup. From the lead
terminal, run `status --seat <terminal-id>` to read the current balance.
Use `consume --seat <terminal-id> --stage spent` after a structured Codex
usage limit stops the turn. An early check is allowed when the turn ended,
the worktree is clean and pushed, and the next packet is ready. Use
`consume --seat <terminal-id> --stage low --worktree "<worker worktree path>" --reason "<one line>"`.
Get the worker worktree path from the session's `worktree_path`. Give the
reason that packet is likely to exhaust the active model quota before
refill. Let healthy turns finish.

If Lantern returns `wait`, wait until the refill and recheck. If the weekly
window is limiting, check the saved reset before fallback. For a 5 hour
limit alone, check the saved cross provider fallback first. Use
`--no-qualified-fallback` only when the saved fallback check finds none.
If a reset cannot recover the seat, apply the saved fallback rule or report
the usage block. If the helper returns `pending`, recheck so Lantern can
settle the saved attempt against its original assignment. If the result
names a `settled_seat`, give the result to that seat's lead and check the
current seat again. After `expired` or `void`, check again if the current
seat still meets a trigger. Report `unresolved` for operator review.

Resume the same session only when Lantern confirms recovery. Keep one
active assignment. Record the outcome, confirmed resets used, saved resets
left and next expiry in the execution log, a board status post and the final
report. Use unknown for values Codex omits. If Lantern does not manage the
team or the team has no grant, use the existing worker recovery rule.

## Deterministic recommendation

`route-worker` performs no model inference and reports provider, transport, model policy, effort,
review risk, provenance, fallback, optional driver-upgrade advice, advertised goal evidence, and
separately recorded behavioral verification:

```bash
python3 scripts/cobbler_agents.py route-worker --json \
  --host codex --execution-reasoning medium --review-risk high --probe-grok
```

Use `--host claude` when Claude Code is the live driver. The host value matters when an optional
provider falls back to the subscription-native worker.

An operator may bind a previously recorded terminal canary with
`--grok-goal-behavioral-evidence <artifact.json>` while using `--probe-grok`. The bounded JSON
artifact must validate against the exact installed version/build, canonical session, prompt digest,
successful exit, and matching terminal event. The help probe alone never sets goal mode, and an
invalid or incomplete artifact keeps the one-packet fallback.

“Inherit the driver model” means the exact observed model identity, not a cheaper sibling carrying
the same provider label. The worker route is always described as a `(model, effort)` pair:

| Live driver route | Default implementation-worker route | What changed |
|---|---|---|
| GPT-6 Astra at `ultra`/`max`/`xhigh` | same observed `gpt-6-astra` model ID at `medium` | effort only |
| GPT-5.6 at `xhigh`/extra-high/`ultra` | same observed GPT-5.6 model ID at `medium` | effort only |
| GPT-4.8 Max/UltraCode | same observed GPT-4.8 model ID at `medium` | effort only |
| Claude Fable 5.1 at `max`/`ultra` | same observed `claude-fable-5-1` model ID at `low` | effort only |
| Claude Opus 5.5 at `max`/`ultracode` | same observed `claude-opus-5-5` model ID at `high` | effort only |
| permitted Grok Build handoff | `grok-4.7` at `high` when present in the live catalog, then `grok-4.6`, then `grok-4.5` | cross-family; explicitly opted in; Composer 2.5 is retired |

**Native delegation stays inside one model family.** Every native row above lowers effort on the
exact observed driver model and never substitutes a sibling. Elves no longer defines a
Fable→Opus route: a driver planning at Fable 5.1 `max`/`ultra` hands off to `claude-fable-5-1` at
`low`, which is a capable implementation worker, rather than crossing into the Opus family. The live
Opus resolved id can carry a context badge such as `claude-opus-5-5[1m]`. Codex also lists
`gpt-6-sol` and `gpt-6-luna` beside Astra. Bare `gpt-6`, bare `sol`, and bare `luna` stay ambiguous.

**Two-route prewalk (v2.30+).** Automatic delegation stays same-family, but an operator running
exact-session prewalk pins both phase routes explicitly, and the two may be different models:

```
--guide-model <strong-model> --guide-effort <level> \
  --execution-model <cheaper-model> --execution-effort <level>
```

The guide phase orients, writes the bounded TODO and checkpoint, and makes the first real edit;
the execution phase resumes that exact session, in the same worktree, on one stream. Nothing
here is a model name Elves knows. Both routes are validated against the host's own live catalog,
so a pin is accepted when the installed host publishes that reasoning level for that model.

**Where the proof binds.** The bounded qualification canary proves properties of the *execution*
route: that this transport resumes one exact session, and that the model resuming retains the
guide phase's instructions across the resume. So a cached proof is reused for any guide route and
for no other execution route. Switching guide model or guide effort costs nothing; changing the
execution model or its level requires its own canary. This rule is identical on Claude Code,
Codex, Grok Build, and Oh My Pi. Guide-phase quality is never assumed: every run checks the guide's
TODO, checkpoint, meaningful edit, session identity, and worktree binding against real evidence
before the transition, which is stricter than any canary.

The only cross-family worker is the explicitly permitted, capability-probed Grok Build handoff,
which a user opts into rather than receiving as a default.

These named defaults apply to a separate worker and to the execution phase of an exact-session
prewalk. An explicit user route still wins. Unlisted native routes use the plan's low/medium/high
execution classification. Permitted Grok workers prefer **`grok-4.7`** when the authenticated live
catalog returns it, then `grok-4.6`, then `grok-4.5`, at effort **`high`**. The CLI default
`grok-4.7-build-fast` is a speed route and is not this preference. xAI retired Composer 2.5 (`grok-composer-2.5-fast`);
Elves never selects that identifier. An explicit catalog pin of any non-retired id still wins
when that exact id is returned live. The live driver itself is never downgraded. High review risk may advise a stronger
terminal-review driver without changing it in place.

## Optional exact-session prewalk route

The route decision represents guide and execution independently instead of overloading one worker
model/effort. It reports requested/actual prewalk mode, provenance, guide/execution transport,
model policy/model/effort, exact-resume and route-override capability, instruction fidelity,
fallback reason, and whether qualification made model calls (help probes always report false).

`worker.prewalk` accepts `off`, `auto`, `required`, and `experimental`. `auto` is conservative:
only matching cached behavioral proof may activate it, only for medium/high or multi-step work;
atomic low-reasoning work records a skip. `required` marks the model-free route as
`qualification_required`, then the launch command runs the bounded live canary if matching cached
proof is absent. It either proceeds with exact-session proof or stops before task launch with a
private evidence path. `experimental` accepts only qualification uncertainty, reports
`exact_session_experimental`, and preserves every real-run continuity and authority check.

For `provider=grok` that separate qualification is a valid `grok_prewalk_qualification_canary`
artifact, either created automatically by required mode or passed with
`--probe-grok --grok-prewalk-qualification <artifact.json>`. The live probe binds the artifact to
the exact installed version/build; the artifact's own identity fields are never accepted as proof
of what is installed. A valid artifact or explicit experimental request opens only the two-phase
prewalk supervisor. Grok single-phase native-worker launch remains registry-gated.
`allow_grok=false` remains an absolute veto regardless of evidence.

Inspect the installed grammar without inference:

```bash
python3 scripts/cobbler_agents.py native-worker prewalk-capabilities --host codex --json
python3 scripts/cobbler_agents.py native-worker prewalk-capabilities --host claude --json
python3 scripts/cobbler_agents.py native-worker prewalk-capabilities --host grok --json
```

Static help establishes advertised flags only. Normal prewalk additionally requires exact-version
behavioral evidence for one session/worktree/stream, route change, guide-only fact retention, no
packet replay, and honest instruction fidelity. The current persisted-instruction delivery path
activates normally only for proven `retained_safe`; `pruned` and `turn_scoped` remain future
transport states. With no qualifying evidence, `auto` resolves to actual mode `off`; the probe
makes zero model calls. Required mode is the explicit paid qualification
request. See the normative [`prewalk.md`](prewalk.md) contract.

When Grok Build is explicitly permitted and silently qualifies:

- prefer `grok-4.7` when the authenticated live `grok models` catalog returns it, then `grok-4.6`,
  then `grok-4.5`; otherwise use a
  non-retired live default (never `grok-composer-2.5-fast`);
- pass `--effort high` by default because `high` is Grok Build's highest supported effort; an
  explicit operator effort override remains authoritative;
- never invent an unavailable model: an explicit identifier (including `grok-4.7`, `grok-4.5`, or
  `grok-code-fast-1`) is valid only when the authenticated live catalog returns that exact
  identifier;
- missing install, auth, live catalog, supported session grammar, consent, or another core launch
  capability records an honest native fallback with a concrete reason;
- goal support is separate: behaviorally verified headless `/goal` enhances the launch, while an
  otherwise qualified provider uses the recorded one-packet prompt fallback when goal is absent.
  Help text alone proves only an advertised entrypoint.

The installed executable is launch authority; upstream source is semantic reference only. See
[`grok-open-source-worker.md`](grok-open-source-worker.md) for the complete optional-worker path.

## Host transports, same contract

| Concern | Claude Code | Codex |
|---|---|---|
| Fresh identity | caller-assigned UUID | capture `thread.started.thread_id` |
| Exact resume | `--resume <uuid>` | `codex exec resume <thread-id>` |
| Worktree | native isolated worktree or supervisor CWD | `-C` on create; supervisor OS CWD on resume |
| Model | inherit unless explicitly pinned | inherit unless explicitly pinned |
| Effort | `--effort <level>` | `model_reasoning_effort=<level>` |
| Unattended commit | Claude `auto` classifier; `acceptEdits` is not commit-capable | workspace-write sandbox plus narrow Git roots |
| Visibility | capability-proven native agent view or private follow log | capability-proven native agent view or private follow log |

Build an inspectable CLI-fallback launch specification with `native-worker spec --host claude|codex
--worktree <path> --effort <level> --model <observed-current-model> --json`. Native custom agents
inherit the live model. A supervised CLI child cannot safely infer a parent invocation override, so
the host must supply the observed current model (or an explicit routed model) and the command pins
it. Every path uses a separate session, never uses `--last`, and never claims a cross-session cache
handoff.

The supervised Claude transport uses `--safe-mode --print --verbose
--output-format stream-json` and `--permission-mode auto`. Current Claude requires `--verbose` for
that streaming combination. `acceptEdits` can apply file edits but cannot approve the Bash calls
needed for an unattended commit, so Elves does not describe it as commit-capable. Claude's `auto`
classifier supplies the approval boundary without using `bypassPermissions`; the stripped child
environment still disables network Git push, and terminal Git-contract checks constrain the result
to the assigned feature branch. A Claude version without this grammar fails visibly rather than
silently falling back to edit-only behavior.

`native-worker launch` supervises the child and tees redacted structured stdout/stderr into a
mode-0600 per-run follow log. It returns an exact `native-worker follow --run-id <id>` command
before the driver parks; `native-worker status` reports the bound PID, session, worktree,
visibility state, commit mode, and exit status. When a child exits nonzero before emitting any
provider event, status also includes a bounded redacted stderr tail so launch grammar and
authentication failures are diagnosable without opening the raw follow log. A spec with neither a
proven host view nor a follow log reports `visibility_ready=false` and
`visibility_mode=commit_only`.

The launcher records its supervisor under the run lock. The supervisor releases
the provider only after it records the child PID. A failed setup before release
allows a corrected attempt under a new run ID. Earlier records without that
proof still block when a child ID is missing. Use [native follow and stop](follow-mode.md)
to inspect a stalled attempt.

Native status reports `provider_signal` for an observed quota or transport
error. A failed turn records `failure_class` as `provider_quota` or
`provider_transport`. Pass that class to the retry guard. A live signal does
not prove a stop. Recover the exact recorded session or leave the result
unresolved when identity is missing.

This retry requires a host that supports single-phase launch. Native Grok
cannot use it. The host rejects a prewalk with a source run ID. Use
`--prewalk off` with the original execution `--model` and `--effort`.
For exact recovery after failure, keep `--session-id` and the assigned branch.
Give `native-worker launch` a distinct `--run-id` and the failed `--source-run-id`.
The host checks the source record and stores its digest, original run ID, source
session and branch in the new record. Codex and omp must confirm the session
on the provider stream. A different session fails the attempt. The old attempt
remains available for review.

### What the built-in redaction filter does *not* cover

Elves redacts and bounds streams that pass through its **transport helpers** (native-worker follow
logs, full-run event/status surfaces, provider shortcut wrappers that scrub env and logs). The
following surfaces can still carry secrets or unfiltered tool output because they **bypass** those
helpers:

- Host-native UI prompts and chat panels that the user types or pastes into directly
- Third-party IDE plugins, MCP servers, and CLI tools launched outside Elves runners
- Operator terminals and screenshots outside the supervised child process
- Shared clipboard and OS-level accessibility tooling

Do not claim that Elves intercepts MCP, host UI, or OS-wide I/O. Honest coverage is limited to the
supervised runners and their documented private logs. Prefer not pasting secrets into host UI even
when a worker is under Elves supervision.

## Cache and authority limits

Exact worker resume preserves provider conversation continuity. Provider-side prompt caching may
also report cached tokens. Neither host exposes a supported cache object that Elves can export from
the driver and inject into another process or model; a session ID is not such an object. Cache hits
are opportunistic telemetry, never launch or acceptance gates.

Preferences cannot grant credentials, unattended approval bypass, destructive commands, protected
refs, PR operations, or merge. A trusted assigned worker may advance only its registered feature
branch when the packet grants that narrow authority. The driver retains canonical run memory,
terminal proof/review, PR state, landing policy, and merge.

## User-specified worker models (cross-family allowed)

Operators may pin **any model id present in the authenticated live catalog** as the
implementation worker. Resolution uses `resolve_user_specified_worker_model` in
`scripts/cobbler_runtime/worker_routing.py`:

- Unknown, retired, or unlisted ids **fail closed** with a stable reason token.
- Same-family lower-effort defaults remain the zero-config path when no pin is set.
- Grok remains capability-probed when selected; other providers require their existing
  adapters and credentials.
- Exact-session **prewalk** still requires transport qualification for that host/model
  pair. Unqualified pins use honest one-packet / cold handoff semantics.
- `handoff_cache_key(...)` derives a stable non-secret key for reusing successful
  qualification/cache evidence across batches when routes match.
