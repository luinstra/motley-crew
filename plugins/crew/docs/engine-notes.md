# Engine Notes — Rationale, Decisions & History

> **Not auto-loaded.** This file is maintainer reference material — the WHY behind
> the contracts. The binding rules live in
> [`plugins/crew/scripts/CLAUDE.md`](../scripts/CLAUDE.md); this file only records
> the rationale/history/decision-gloss that used to sit inline there. Nothing here
> is a rule; if a statement below conflicts with scripts/CLAUDE.md, scripts/CLAUDE.md
> wins.

## Provider / seat model

- **Providers own external execution; the resolver owns host placement.** The
  provider adapters invoke external CLIs and return `ProviderResult`. Claude
  catalog seats are native Task dispatches on a Claude host, but use
  `ClaudeProvider` through the claude CLI on hosts without a native Claude
  channel. This keeps the orchestrator's native ownership while making the
  external path explicit and testable.
- **"One prompt builder" evolves an older contract.** The rule that `render`
  BUILDS the prompt for ANY seat, including Claude Task seats, also supports
  external Claude seats. Host resolution decides whether the engine executes a
  seat or the orchestrator dispatches it, while the shared prompt builder keeps
  the two paths from drifting. The parity test in `test-multiagent.py` asserts
  `render` output == `prompts.build_prompt(...)`.

## Why the provider supervisor exists

Every provider CLI runs through `providers/_proc.py`'s `run_reaped`, which starts
it in its own session so a timeout can kill the whole process group, grandchildren
included. That same session boundary detaches the provider from crew's own group,
so when the host kills crew's shell outright (a user abort, a cancelled tool call,
a shell timeout, all of which may arrive as SIGKILL), nothing would reap the
provider, and it would keep running and billing with no one to read its output.

On POSIX a small supervisor closes that gap. Crew launches it (`sys.executable
-I -S -c`, stdlib only) as the leader of the new group, and it launches the provider
inside that group. Crew holds the write end of a liveness pipe and never writes
to it; the kernel closes it when crew dies, by any signal. EOF on that pipe makes
the supervisor send SIGTERM to the group, wait three seconds, and then always send
SIGKILL, so a TERM-ignoring provider or grandchild is still reaped. The
supervisor ignores SIGTERM itself so it survives its own TERM long enough to
escalate, and it stays single-threaded so resetting the provider's signal
dispositions before exec is safe.

The supervisor is transparent to callers. Provider stdout and stderr are the
pipes crew reads; a provider killed by a signal is re-raised on the supervisor, so
the returncode is the same negative value a direct launch gives; a launch failure
crosses a separate status pipe as its errno and is re-raised as the matching
`OSError` subclass, so a missing binary is still `FileNotFoundError`. The
supervisor's pipe ends are moved above fd 2, so a crew started with stdin, stdout,
or stderr closed does not get them clobbered by the provider's stdio setup.

On a timeout crew closes the liveness pipe first, which hands the same TERM,
three-second grace, KILL escalation to the supervisor; it finishes that even if
the provider dies of the TERM at once and crew is killed during the grace. That
holds while the provider is still running: if it had already exited (a grandchild
holding the output pipes is what kept crew waiting), the supervisor exited with
it and only crew's reap runs. Crew then runs its own reap as the backstop: it
signals the group by its known id (the supervisor's pid) even after the leader
has exited, escalating TERM to KILL until the group is empty. Because the supervisor ignores TERM and sits out its grace, a
timed-out call takes about three seconds longer to return. Non-POSIX platforms
launch the provider directly and keep only crew's reap.

Accepted residuals, both marked `shortcut:` in the code: the supervisor does not
reap a grandchild that outlives a provider which exited normally (it exits with
the provider, and waiting on the group would stall every call on a daemonized
child); crew's timeout reap still catches one that holds the output pipes, unless
crew itself dies mid-reap, while a daemon that closed them escapes. And a group id can in principle be reused between the group emptying and
a late signal.

## agy seat re-validation (history)

The agy-channel seat (then named `agy`, now `gemini`) was re-validated 2026-07-01: a 3-run `crew probe agy` = pass/pass/pass
(6–11s) — the CLI connects and follows instructions; historical empty/off-target
REVIEWS were prompt-level, not a dead seat. Re-probe before any future demotion
decision.

## Why some registered seats are opt-in

The default panel roster of record is scripts/CLAUDE.md + `seats.toml`'s `[panels]`
table (loaded via `seats.merged_panels()`)
(the DEFAULT codex-channel seats are distinct OpenAI voices on the one codex
CLI, a deliberate same-lineage set at different reasoning styles). Seats fall out
of the default panel for two distinct
reasons, redundancy or cost.

Opt-in for REDUNDANCY (not bucket cost):

- `terra`: the default codex-channel seats already span the OpenAI lineage, so
  another OpenAI voice is redundant on every default review (run via
  `--seats terra`).

Opt-in for COST (premium/metered Cursor buckets):

- `cursor-gpt`: the codex-channel seats already cover the GPT lineage, so it isn't defaulted.
- `cursor-gemini`: `gemini` (agy channel) covers the Gemini lineage flat-rate, so the metered
  `cursor-gemini` is left opt-in.
- `cursor-glm` — glm-max draws on Cursor's shared premium MAX allotment, so it's
  opt-in too; `cursor-auto` fills that slot from the cheap/dedicated bucket.
- `cursor-grok` — grok-4.5-xhigh draws that same shared premium MAX allotment,
  so it's opt-in for the same reason as `cursor-glm`.

## Why the debate panel uses `seats --debate`, not a `debate-prep` mirror

`/crew:debate` cannot call `review-prep` (it resolves its panel in the command
markdown), so `crew seats --debate` prints the FULL debate panel. Extending the
existing `seats` subcommand is the lightest hook — not a heavyweight `debate-prep`
mirror of `review-prep`. Note debate adds the `debate_panel` tier that
`review-prep` has no equivalent for.

## Why `crew state …` routes through the dispatcher instead of a plugin-root shim

`crew-state.py` does a bare `from models import …` with NO `sys.path` guard. A
plugin-root `crew-state.py` shim would put the plugin root (not `scripts/`) on
`sys.path[0]` and break that import. The `crew` dispatcher's guard already adds
`scripts/`, so routing `crew state …` through it resolves the import with NO edit
to `crew-state.py`.

## Why `debate` is scaffold-only

The old internal `_fan_out` branch inside `debate` was a killability split-brain
vs. `review-prep` (seats hidden in a thread pool instead of per-seat visible
shells). Making `debate` scaffold-only — it writes the dir + `question.md` + an
empty `subprocess.json` and never runs seats internally — removed that split-brain;
the single-round path now fans seats out per-seat with `run <seat>`, same as the
review-bearing commands.

## Why review folders are named for the day and the target

A review run lives at `.crew/reviews/<session folder>/<run id>/`, and both names
are meant to be read by a person.

- **Session folder: `<YYYY-MM-DD>-<first 8 hex>`.** The date is the local day the
  folder was first claimed. A `.session` file inside holds the full session id,
  and every later call finds the folder through that marker, so the name stays
  stable across midnight without a separate ledger. Writers claim, readers only
  compute the name and create nothing. The marker is hard-linked into place, so
  the reviews folder needs a filesystem that supports hard links; on one that
  does not, the first write to a UUID session's folder fails with an error.
- **Run id: `<label>-<8 hex>`.** The label comes from the target spec alone
  (`working-tree`, `plan-<stem>`, `commit-<sha7>` and so on); the suffix is the
  start of the identity digest. The suffix can be short because a name never
  holds two identities: `run.json` carries the full digest, which resume,
  `begin-review` and a run-scoped `collect` or `wait` check, and seat stamps
  and verdict checks compare the run id together with the full
  `target_sha256`.
- **Collisions are handled differently on purpose.** Two runs of one session
  that share a label and 8 hex refuse at mint (remove the older run dir and
  re-prep), which keeps one identity to one name. A session has no such
  recovery (nobody can change a session id), so when another session's marker
  already holds today's short name, the folder takes the full 32-hex name
  instead. Neither path ever merges two sessions or two runs.
- **Hosts with clock-ordered ids.** Where the session id begins with a
  millisecond clock, sessions started within about a minute of each other share
  the first 8 hex, so the second one routinely gets the full-hex name. That is
  the designed outcome, not an error.
- **No adoption of old folders.** Folders named by the full raw id stay where
  they are; a session that runs this code starts a dated folder. Swab still
  shields a run an active loop froze under the old layout.

## `collect --group` merge decisions (labels)

- **Decision-C** — a finding is NEVER dropped: any non-parseable seat is rendered
  verbatim in the RAW / UNPARSED SEATS section.
- **Decision-D** — merge predicate: severity is the only hard partition; within a
  severity, COMPLETE-LINKAGE clustering on
  `path_compatible AND line_compatible AND jaccard>=0.5`.

## Review-bearing command decisions (labels moved out of the command docs)

The `review`/`build`/`measure-twice` markdown used to carry these bare labels
inline. The RULE each names is still stated in the command docs; only the label
gloss lives here.

- **Decision-H** — persist EACH normalized Task seat through `crew persist-seat`
  with the prep JSON's `--run-id` (engine-owned filename + six-field core shape,
  stamped with the run identity from the run dir's own `run.json`, under the
  preserve-valid write rule; a catalog seat's name is its own slug), NOT a
  hand-rolled Write-tool `<seat>.json`. Without `--run-id` while a session
  pointer exists, `persist-seat` refuses (exit 2): completion-time attribution
  by mutable pointer is the stale-fold bug the run scoping closes.
- **Decision-I** — the WHOLE panel (subprocess AND Task seats) flows through ONE
  grouped `collect`, including the Claude-only branch (subprocess seats empty),
  which collects over the Task seats alone. There is NO "synthesize from raw Task
  returns" path.
- **Decision-J** — `<ran_seats>` order is `subprocess_seats` (resolved prep order)
  THEN the `task_seats` (verbatim: the `name == slug(name)` invariant means no dot-stripping).

## T3a reference-spawn (why Task seats fetch their prompt by file)

- **Reference-spawn (T3a).** The review-bearing commands spawn `crew:reviewer`
  Task seats with a REFERENCE to the prep-staged prompt file in the run dir
  (`Read <run_dir>/prompt-<seat>.txt and follow it exactly`, the path from the
  prep JSON's `task_prompt_paths`; the prompt points the seat at the run's
  frozen snapshot as the review authority) instead of pasting the staged
  prompt's contents inline — reference-not-payload applied to Task seats (the
  reviewer has `Read`). build.md also passes the executor summary as a PATH
  (`<run_dir>/executor-summary.md`), not inline.
- **Return side: scribe-mediated persist.** The seat still returns its full
  review block as the Task RESULT (the only completion signal). On the success
  path the orchestrator hands that returned text INLINE to a `crew:scribe`
  sub-agent (Write-only), which Writes it to the tmp-seat file inside its OWN
  transcript, so the persist-Write never renders back into orchestrator context.
  The orchestrator keeps the landing authority. review.md, build.md, and
  measure-twice.md call `persist-seat --verify` and gate on its exit code for
  the landed record. The scribe's self-reported line is never the gate. On any
  scribe failure it falls back to
  Writing a DISTINCT `-fallback` path itself and persisting that, so a timed-out
  scribe's late write to the original tmp cannot clobber the persisted bytes. The
  reviewer and scribe are separate agents; the reviewer is read-only (no `Write`
  grant) — symmetric with `panelist.md`. Caveats stated honestly in `scribe.md`:
  the target path is PROMPT-pinned, not enforced, and verbatim fidelity is NOT
  byte-guaranteed (byte-verifying against the return would pull the full text back
  into context and defeat the terminal-hygiene purpose). (A reviewer-writes-its-
  own-return-file variant was prototyped and reverted: an unvalidated
  model-returned path plus stale-file risk outweighed the token saving.)

- **Why `--verify` exists.** The old grep gate was markdown prose enforcing an
  engine-checkable fact. Exit codes are allowlistable and un-driftable, while
  the grep string was neither, so all three review-bearing commands now gate
  the landed record through the flag.

## Reviewer / panelist seat — maintainer hardening note (moved from the agents)

This applies to both `crew:reviewer` and `crew:panelist`. Their read-only-by-
discipline posture assumes a **local, trusted repo reviewing its own changes**. If
crew is ever pointed at untrusted / external-contributor diffs, these seats
(general `Bash`, no sandbox) are the first thing to harden. The clean native paths
(verified against the Claude Code subagent frontmatter reference):

- a subagent-scoped `hooks:` PreToolUse gate that allows only read-only
  git/inspection and denies mutations (keeps `Bash`, affects only that seat);
- `disallowedTools: Write, Edit`;
- `isolation: worktree` (runs in a throwaway worktree — note that won't contain
  *uncommitted* changes, so it can't review a working tree).

A `readonly: true` frontmatter key is NOT real — Claude Code ignores unknown
fields, so it's a no-op, not enforcement.

## Why the Stop hook writes only what it can observe

- **No round counter in the hook.** The hook once incremented a field named
  `iteration` on every fire, silently redefining "revision round" as "Stop
  fire". The field is gone rather than faked: nothing in the Stop path can see a
  revision round. `revision_round` has one honest writer, `record-verdict`, and
  the budget a loop runs on is `stop_fires` / `max_stop_fires` plus elapsed time
  against `deadline_minutes`, which is what `crew state show`, the nudge and the
  SessionStart banner report.
- **The counter-reset livelock.** A live loop, cornered by a cap it kept hitting
  merely for waiting, reset its own counter 30 times through `crew state set`,
  in good faith, one call at a time, and made the force-exit unreachable. Hence
  the `AGENT_SETTABLE` allowlist, the field-level `set`, and `init`'s refusal
  over a force-exited loop. The agent still has Write and Edit on the state
  file. What the allowlist removes is every sanctioned, convenient, plausibly
  innocent path, so each remaining route (hand-editing state, `init --force`) is
  a conspicuous act.
- **Defensive reads.** The counters are read through `effective_count`, so a
  garbage value falls back to a real bound instead of raising into the
  fail-open handler and disabling enforcement for that fire. `started_at` is
  read the same way (`effective_started_at`) and self-heals: a missing,
  unparseable, wrongly typed or future-dated stamp would leave elapsed time
  unknown or negative, so the deadline would never trip; the fire restamps it to
  now and persists that.
- **The busy-wait.** Blocking a Stop while the session waited forced a turn with
  nothing to do, so the agent polled. That burned the counter and flooded
  context until compaction wiped its memory of the panel mid-flight, and it
  re-ran the panel over its own completed seats. `awaiting_input` covers the
  same failure for a human wait (an `ok=false` executor stop, an exit-3
  `--force` advisory, an `AskUserQuestion`), where nothing is in flight and the
  session is not parked. The past-cap nudge also clears it, so a resumed loop
  re-arms; it gets a dedicated verb because it bounds nothing and so does not
  belong in `AGENT_SETTABLE`.
- **The cumulative parked cap.** `parked_fires` once kept counting across
  blocking fires. In a session whose every turn-end is parked, the
  nothing-in-flight reset is unreachable, so legitimate panel waits exhausted
  the cap cumulatively. The past-cap nudge now resets the run too, so a shell
  that never exits costs one nudge per cap-length run of parks, not a blocked
  stop on every later turn-end. The cap is a bound, not a budget: every turn
  that ends while a seat shell or a backgrounded `crew wait` is in flight counts
  one parked fire (per turn, not per shell), and a loop that never ends a turn
  with nothing in flight carries the count across rounds.
- **No-deadline loops.** With the user-config no-deadline opt-out, the stop-fire
  cap is the only bound on a running loop.

## Loop state notes

- **Why the write is locked.** An atomic write makes the replace indivisible,
  not the read-modify-write around it. Two unlocked writers each rebuild the
  file from what they read before the other landed, and whichever replaces last
  erases the other's field: that is how an allowlisted `set` rolled back a
  `stop_fires` bump and how a hook save reverted `last_verdict`. Without `fcntl`
  (non-POSIX) the write still happens, unlocked, with a stderr note:
  last-writer-wins beats wedging every state write on a platform that cannot
  lock.
- **Schema history.** Version 2 added the hook-owned termination fields; 3
  unified both loops into one `LoopState` with a single `task` field (a load
  coalesces the legacy `prompt` / `task_description`). The hook stamps a missing
  `started_at` on the first fire, so an adopted old loop is still bounded.
- **`reason` on a finished loop.** On a loop that is already off, `deactivate
  --reason` lands in `deactivate_reason`, because `reason` there is the exit
  that ended the loop and `init` quotes a tripped bound back when it refuses to
  restart. The first terminal `exit_kind` stands.

## Why crew's SessionStart names no skills and no LSP

`build_plugin_guidance` used to walk the tree for Kotlin, Gradle and Exposed
markers, name the matching `sk:*` skills, and order a Kotlin LSP load. Both
halves asserted what crew cannot verify. The skill list named another plugin's
skills without being able to see that plugin, and a skill sk had deleted went on
being advertised for days; sk's own hook now gates each name on the skill
directory being present. The LSP block ordered a required
`ToolSearch(query='select:LSP')` first action without being able to check that
the tool exists, is configured for Kotlin, or has a server running.
Language-server wiring is harness configuration, so it is gone rather than
moved.

## Why session-start stopped deleting review runs

The old review-run sweep carried three data-loss bugs: an over-broad run-id
pattern, following symlinks, and sweeping a live run. All three came from doing
destructive work in an unattended hook, so the hook now only reports. It
enumerates count-only (exact sizing is the attended command's job, never a walk
on every session start), and `crew swab`, where a person reads the list first,
deletes.

## Why the review commands run one seat per shell

Each subprocess seat runs as its own background `crew run <seat>` call, a
visible and killable shell, instead of one `crew review` call that hides every
seat in `_fan_out`'s thread pool. The run-dir `<seat>.json`, never the shell's
stdout, is the result, and the backgrounded `crew wait` is the barrier. A
running seat shell parks the Stop hook, which the loop contract allows and
`max_parked_fires` bounds. Debate's seats write outside a review run, so it
awaits each seat shell instead.

`review-prep` also stages every Task-seat prompt itself; the review commands
stopped calling `render --stage-all` because a separate render re-resolves the
live target and reopens the drift window the frozen snapshot closes.

## Signal markers

The signal protocol is convention, not enforcement. A one-shot Task needs none
of it (its return is the completion signal); it exists for a long-lived
teammate, which never completes, only idles. A forgotten signal looks exactly
like an agent still working, and `wait`'s timeout is what makes that failure
bounded and loud, so its timeout message says the agent may have finished
without signalling. A successful wait leaves the marker in place so the report
stays readable at the printed path. `wait --signal` checks the marker's tag and
session (exit 2 on a mismatch; without the check any JSON object, `{}`
included, would release it), and a `blocked` status releases too, because the
agent spoke. The residual: an orchestrator that reuses a tag without clearing,
over a surviving marker, can read a stale report.
