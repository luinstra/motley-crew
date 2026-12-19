# Engine Notes: Mechanics, Contracts and Rationale

> **Not auto-loaded.** The engine's mechanics and contracts, and the rationale
> and history behind them. [`plugins/crew/scripts/CLAUDE.md`](../scripts/CLAUDE.md)
> loads whenever a script is read, so it keeps only the rules to know before
> editing a script and points here for the rest.
> If this file and `scripts/CLAUDE.md` disagree, `scripts/CLAUDE.md` wins.

## File map

Paths are relative to `plugins/crew/scripts/`.

- `../crew`: the plugin-root dispatcher. `crew-state.py`: the loop state CLI.
- `models.py`: JSON dataclasses, `update_state_json`, `state_lock`,
  `atomic_write_json`, `SCHEMA_VERSION`. `state_discovery.py`: `crew_base()`,
  `anchor_path`, state-file naming.
- `persistent-mode.py`: the Stop hook. `session-start.py`: the SessionStart
  hook (loop banner, crew agent hint, stale-state sweep, orphan report).
- `host_policy.py`: the one host-detection table. `pi_context.py`: Pi bash-tool
  identity. `artifact_prune.py`: the enumerate-only stale-artifact finder
  shared by `crew swab` and session-start.
- `multiagent/`: the engine. `cli.py` (subcommands), `prompts.py` (prompt
  builder), `targets.py`, `review_runs.py` (run identity, session folders,
  snapshots, preserve-valid writes), `rounds.py` (debate rounds),
  `continuations.py`, `channels.py` and `child_env.py` (host resolution, child
  env), `seats.py` and `seats.toml` (seat catalog), `config.py`, `findings.py`
  and `render.py` (digests), `providers/` (one adapter per external CLI;
  `_proc.py` runs and reaps them).

## Working here checklist

- [ ] Import models from `models.py`, don't duplicate dataclasses
- [ ] Resolve the project root via `crew_base()`, never a hand-rolled `os.environ.get("CLAUDE_PROJECT_DIR", os.getcwd())`
- [ ] Handle missing state files gracefully (`LoopState.load` returns defaults)
- [ ] Mutate a live loop's state only via `update_state_json` (locked read-modify-write, own keys only); `state.save` is a whole-state replace, never an edit
- [ ] Never hand-roll a write + chmod (`atomic_write_json` is 0600-from-birth, atomic)
- [ ] Run `tests/test-hooks.py` after changes
- [ ] Output valid JSON only (no print debugging to stdout)

## Invocation and anchoring

- **Invoke through the plugin-root `crew` dispatcher:**
  `"${CLAUDE_PLUGIN_ROOT}/crew" <sub> …`, never `…/scripts/multiagent/cli.py`.
  Loop state is routed through it too, as `crew state <sub> …`, never the bare
  `crew-state.py`, so one allowlist rule (`Bash(*/crew *)`) covers engine and
  state, with the README's `ask` rules keeping `--force` and `swab --yes`
  prompting. The dispatcher lets `crew-state.py`'s `SystemExit` propagate, so exit
  codes are unchanged. `--out <file>` replaces a shell redirect for the same
  allowlisting reason.
- **Every `.crew` path from `crew_base()`** (`CLAUDE_PROJECT_DIR`, else cwd,
  except a fallback cwd that is itself a terminal `.crew` dir re-anchors to its
  parent with a stderr advisory). Two resolvers once disagreed, and a cwd away
  from the root spawned a phantom nested `.crew`.
- **Explicit path args through `anchor_path`** at parse time (`-f`, `-o`,
  `--out`, `--full`, `--seat`, `--detection`, `--prior-round`, `--base-dir`,
  `state init -f`, `--plan-file`, a `set plan_file` value): a relative path
  resolves against `crew_base()`, never the shell cwd; absolute paths, `-` and
  `""` pass through. Plan targets anchor the same way in `targets.resolve`.
- **No `${...}` expansion in recipe fences.** A Bash line carrying one defeats
  permission allowlisting (a prompt on every call); anchoring is what lets
  recipes pass plain `.crew/...` paths instead. The `${CLAUDE_PLUGIN_ROOT}`
  prefix is exempt because the harness substitutes it before the shell runs. The
  fence lints in `tests/test-multiagent.py` enforce this.

## Engine contracts

- **Six-field result core.** Every seat result (subprocess or normalized Task
  seat) is a `ProviderResult` with `name, model, ok, output, error, elapsed`,
  always present. Other fields are additive and optional (serialized only when
  set): `repaired_output`, the run stamps `run_id` and `target_sha256`,
  `channel`, `continuation`. Stamps come from the run dir's own `run.json`, never
  the pointer, so a stamp describes the dir the file sits in.
- **Providers and host-resolved seats.** A `Provider` runs one external CLI. A
  Claude seat is a native Task dispatch on a Claude host and a `ClaudeProvider`
  seat elsewhere; the resolver (`channels.py`), not the provider, owns that
  split, and the engine never spawns a Task seat.
- **One prompt builder for every seat.** `prompts.build_prompt` and `council`
  build all prompts, Task seats included, so they cannot drift; a parity test
  asserts `render` equals `build_prompt`.
- **Never choke.** A failed or skipped seat (a missing CLI included) is
  `ok=False` with a named error; a fan-out exits nonzero only when every seat
  failed, and still prints the full array.
- **Reference mode is the default.** Seats fetch the diff or plan themselves;
  `--inline-diff` embeds it. The native reviewer and panelist `Bash` is
  read-only by convention, not sandbox-enforced (see the reviewer and panelist
  hardening note below).
- **Child env.** `CREW_HOST` and every identity name
  (`child_env.IDENTITY_ENV_NAMES`, project-dir names included) are scrubbed
  before every provider child, probes included, so a nested crew re-detects its
  host; billing, auth and PATH never are. `CREW_DELEGATED_CHILD=1` is set on
  every Pi child and on a Claude `agent-run` role child, so a crew extension
  there stays inert and a role child cannot start another role.
- **Pi bash identity.** The dispatcher maps a call's `PI_SESSION_ID` to the
  session, `CREW_HOST=pi` and the `crew pi-root` project root. A Claude or Codex
  session started from Pi's bash inherits stale Pi markers and maps as Pi: set
  `CREW_HOST=claude` (or `codex`) there.
- **Seats.** Seats are named for the model voice, never the channel; each
  external channel name (`codex`, `agy`, `cursor`, `pi`) is a group token, so a
  seat table named after a channel is refused as reserved. `--panel <channel>`
  equals `--seats <channel>` unless a configured `[panels]` entry has that name:
  the entry then wins wherever the name resolves as a panel (`--panel`,
  `default_panel`, `[debate].panel`), never for `--seats`. A seat named after a
  run-dir stem (`run`, `current-run`, `seat`) is rejected on every derived
  destination. Seat lists come from the catalog, never a hardcoded list. `review-prep` falls back to the
  unfiltered panel only when availability empties the whole panel, so disabling
  one seat kind cannot resurrect the other.

## Run-scoped results: run-scoping, preserve-valid, quorum recount

The review-bearing recipes rely on these mechanics.

- **Identity and mint.** `review-prep` resolves the target, splits the panel
  into subprocess and Task seats, and mints
  `.crew/reviews/<session_segment>/<run_id>/`. Identity covers the content hash,
  the target spec and base, and each seat's kind, provider and model, so any
  change mints a new run and stale results are unreachable, not merely
  inadvisable. `run.json` is write-once; a re-prep of the same spec resumes,
  with landed valid seats left out of the pending lists. Prep runs nothing.
- **Frozen snapshot and heal order.** Seat prompts are staged against the frozen
  `target.md` / `target.diff`, and only `review-prep` writes a run dir's prompts.
  On resume, a snapshot that no longer hashes to `target_sha256` heals in a
  fixed order: every roster seat's `<seat>.json` first moves to
  `<seat>.json.pre-heal` (it may have reviewed tampered bytes), then the snapshot
  is rewritten. A failed move exits 2 with the snapshot unrepaired.
- **Prep clears stale subprocess seat files.** Before printing, prep removes each
  pending subprocess seat's non-valid `<seat>.json`, which keeps `wait`'s
  existence barrier honest without a race (no launch exists yet). `run` repeats
  the clear only as a backstop for a relaunch without re-prep. Task-seat files
  are left for `persist-seat` to overwrite.
- **Preserve-valid writes.** An incoming failure never replaces a landed valid
  success; a fresh `ok=true` replaces anything.
- **`run <seat>`** derives `-f` / `-o` from the run (explicit `--run-id` >
  pointer > flat dir), resolved once at start so a pointer flip cannot re-route
  a running seat. `--json` exits 0 for every result it writes; run-scoped misuse
  exits 2 before writing.
- **`wait`** exits 0 once every named subprocess `<seat>.json` exists (a failed
  seat has finished) and 1 on timeout. It refuses a Task seat: the orchestrator
  persists those itself, so waiting on one would deadlock.
- **`persist-seat`** writes one Task-seat result; an empty output is `ok=false`,
  never a fabricated success. Without `--run-id` while a session pointer exists
  it exits 2, because attribution through a mutable pointer was a real bug.
  `persist-seat --verify` exit codes: 0 when the landed record has boolean
  `ok=true`; 4 for any other landed record (failed, malformed, unreadable); 2
  with `verify: seat file missing, fall back` when the `-f` file is missing; any
  other error is a hard 2. `--verify` excludes `--failed`.
- **`collect` reads only the named seats** and never globs, so a stale file from
  an earlier panel cannot fold in. A run-scoped read also checks each file's
  stamps, `name` and panel membership against `run.json` and renders a mismatch
  as `skipped: stale result`. `--group` never drops a finding (unparseable seats
  render raw).
- **Non-destructive `repair-seat`.** The formatter's reformat goes to a separate
  `repaired_output`, only if it parses; the original `output` is never
  overwritten, and `--full` and the raw section always render it.
- **Quorum recount.** A run-scoped `--group` digest opens with
  `PANEL: <N> launched · <usable> usable · quorum <N//2+1>: MET|NOT MET`. The
  header is advisory, and a loop recipe (build, measure-twice) must not certify
  a completion over NOT MET without the user's `--force`. `crew state record-verdict` recounts usable
  seats itself against the identity frozen in loop state, and that count
  decides: a below-quorum completion is exit 3, cleared only by `--force`.

## Write-mode and Pi bridges

- **Dispatch's HEAD, staged and branch guards.** `dispatch` runs one
  write-capable seat on the working tree (review and debate stay read-only). The
  seat must leave changes uncommitted, unstaged and on the same branch, and
  `cmd_dispatch` checks HEAD, staged and branch before and after, pinned to the
  one `repo_dir` the seat edits. `_git_head` is tri-state so an unborn repo's
  first commit is caught. Codex drops `--ignore-user-config` only in write mode,
  so a work seat loads project context while review stays hermetic.
- **`build-executor`** resolves the implement-step executor: active-loop stamp >
  `--executor` > `[build].executor` > `crew:executor`, so a resumed loop cannot
  drift. An unreadable or mismatched active state file exits 2 rather than
  resolving fresh.
- **`agent-run <role>`** routes on the role file's own `model:`, never
  `--parent-model`. A Claude-pinned role runs `claude -p --restricted`, which
  ignores settings files so no inherited allow rule approves its `Bash`. A role
  with bash, write or edit runs inside the dispatch guards.
- **`lifecycle stop`** prints exactly one JSON object on stdout on every path,
  because Pi's extension parses all of it; everything else goes to stderr.

## Other subcommands

- `debate` is scaffold-only: it never runs a seat (the round loop is in
  `commands/debate.md`).
- `doctor` and `scaffold-config` put only the payload on stdout, because
  `init.md` parses it. `doctor` is non-billable; `probe` is the billable smoke.
- `swab` is dry-run by default; `--yes` deletes only what `artifact_prune`
  enumerated, and is refused from a terminal `.crew` cwd with no
  `CLAUDE_PROJECT_DIR`, because that root is only a guess. A run dir is a
  candidate only as an older `run-<12 hex>` dir with a `run.json`, or a
  `<label>-<8 hex>` dir whose `run.json` derives that name (a name alone proves
  nothing). An active loop or current-run pointer protects its run.

## Presets and config layers

The commands pass `--panel` / `--seats` straight to `crew review-prep`, which
owns resolution and prints the subprocess and Task splits and the Task model
pins; the orchestrator hardcodes no seat or pin. `/crew:debate` cannot call
`review-prep`, so it uses `crew seats --debate`.

Config layers, highest first: project `.crew/config.toml`, the current host's
harness file, shared `~/.crew-config.toml`, resolved per key under the CLI flag.
Every per-file warning names its file; an invalid value is dropped with a
warning, never clamped.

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

The default panel roster of record is the repo-root README.md + `seats.toml`'s
`[panels]` table (loaded via `seats.merged_panels()`)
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

## Hook output

- **Block a Stop with `{"decision": "block"}`, never `{"continue": false}`.** A
  live smoke showed Claude Code treats `continue: false` as a hard stop: the
  session ended at its first stop attempt.
- **SessionStart context goes through `additionalContext`**
  (`SessionStartResult.with_context`), not `message`.
- **`build_plugin_guidance` names no other plugin's skill and no LSP.** crew
  cannot see whether another plugin is installed, and its skill list once
  advertised a deleted skill for days; stack detection belongs to the plugin
  that ships the skills. A test in `tests/test-hooks.py` pins this.
- `CREW_HOOK_DEBUG` appends to `.crew/hook-payload-keys.txt`, which nothing
  sweeps: truncate it by hand.

## Loop state

- **Schema version and refuse-to-touch.** Every write stamps
  `"schema": SCHEMA_VERSION` (absent loads as 1). Every mutating path, the Stop
  hook and the `crew state` verbs, refuses a newer-schema file with the bytes
  untouched (the hook allows the stop with a loud diagnostic): a downgrade must
  never clobber a live newer-format loop. A corrupt file is set aside as
  `<name>.corrupt` by the hook and `init`; `set` and `deactivate` refuse.
- **One locked read-modify-write (`update_state_json`).** Hook and CLI are two
  processes on one file, and an atomic replace does not make the
  read-modify-write atomic: an unlocked `set` once rolled back a `stop_fires`
  bump. Every mutation holds `fcntl.flock` on a sibling `<state-file>.lock`
  (the replace changes the state file's inode) across read and write, and each
  `mutate_fn` touches only its owner's keys. The wait is bounded (2s, under the
  hook's 5s budget); on failure the hook fails open (allow plus `systemMessage`,
  since blocking without writing would nudge forever) and the CLI exits 2.
- **`AGENT_SETTABLE`.** `crew state set` writes only `plan_file`, field-level,
  because a whole-state save would carry back a stale snapshot of the hook's
  counters; anything else exits 2.
- **`init` refuses over a force-exited loop** (exit 1) without `--force`: a
  fresh loop zeroes `stop_fires` and restarts the clock, which is exactly the
  way around a safety limit. `-f <file> --consume` keeps `$ARGUMENTS` (which may
  hold `$(...)` or backticks) off the shell line. `deadline_minutes = 0` is
  honored only from a user config file, because the project file sits in the
  tree the bounded agent writes.
- **Review verbs.** `begin-review` freezes the run the `current-run.json`
  pointer names (no pointer exits 2), taking its identity from that run's own
  `run.json`, and is legal from `reviewing` too, so a re-prep after compaction
  re-arms instead of erroring. `record-verdict` reads only the run frozen in
  state. A completing verdict (APPROVED, or `REVISE --minor-only`) sets
  `phase: done`; any other REVISE, REJECT or a lone FAILED returns the loop to
  `drafting`. Advisories exit 3 and record only with `--force` (stamped in
  `last_verdict_overrides`): zero usable seats on any verdict but FAILED (an
  all-failed panel recorded as REVISE would look like progress and reset the
  failure counter), plus quorum, pointer divergence and target drift on a
  completing verdict. `--force` is the human's call, never the agent's
  convenience. Hard errors stay exit 2, FAILED over a usable panel among them.
  REVISE and REJECT advance `revision_round` (its only writer), except
  `REVISE --minor-only`, which completes instead; the three-round hand-back is
  recipe text, not an engine bound. A second consecutive FAILED deactivates the
  loop in the same transaction (`review_failed`).
- **Gated `deactivate`.** A live loop turns off only from `phase: done`
  (`exit_kind: approved`) or with `--cancel` (legal from any phase, because an
  escape hatch a phase check could veto is not one). Pass the `--session-id`
  `init` used.
- The `build-state-*` / `measure-twice-state-*` file prefixes and the `bl` /
  `mt` aliases are load-bearing across the hook, state discovery and the
  cleanup globs.

## Stop hook: the loop contract

The Stop hook writes only what a Stop hook can honestly observe. Each of these
five rules is a bug that already happened.

1. **It counts fires, not rounds.** It writes only `stop_fires`,
   `parked_fires`, `started_at`, and the deactivation when a bound trips. A
   round counter with no honest writer once read `Round 1/N` forever.
2. **Termination bounds are hook-owned, and the sanctioned paths to them are
   closed** (`AGENT_SETTABLE`, the validated `--deadline-minutes`, `init`'s
   force-exit refusal; `active` is not settable either). A live loop cornered by
   a cap it hit merely for waiting once reset its own counter 30 times. This is
   reliability hardening, not a security boundary: it makes every remaining
   route conspicuous. Counters and `started_at` are read defensively, so garbage
   falls back to a real bound instead of disabling enforcement.
3. **Waiting is free but bounded, in two shapes.** A parked turn (non-empty
   `background_tasks` or `session_crons`) and an `awaiting_input` loop (blocked
   on the human, set by `crew state await`, cleared by the review verbs) allow
   the stop without a `stop_fire`. Blocking a wait forced the agent to poll,
   which burned the counter and flooded context until compaction erased the
   panel from its memory.
4. **`max_parked_fires` (20) is the escape valve for both waits**, since any
   background shell parks every Stop. `parked_fires` counts consecutive waits
   and resets on any blocking fire; past the cap a parked Stop is nudged (one
   `stop_fire`), which also resets the run.
5. **Termination beats parking.** The stop-fire cap and the wall-clock deadline
   are evaluated before the parked check. The wall clock is the only bound in a
   unit the agent cannot spend.

**Known limitation.** Bounds are evaluated only on a Stop fire, and nothing fires
on a timer. A session parked on a task that hangs forever is never re-invoked,
so no bound (the deadline included) is evaluated; `max_parked_fires` bounds it
once turns resume, and the session-start sweep removes an active state file
after 7 days. The deadline caps a loop that keeps running, not one that is
asleep, and only while the clock is on.

**Deliberately not added: a stall timer.** One panel seat legitimately takes
minutes, so a stall timer risks killing healthy work, and any late-landing seat
would reset it forever. The absolute deadline does the job.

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
markers, name another plugin's matching skills, and order a Kotlin LSP load.
Both halves asserted what crew cannot verify. The skill list named that plugin's
skills without being able to see it, and a skill that plugin had deleted went on
being advertised for days; only the plugin that ships the skills can gate each
name on the skill being present. The LSP block ordered a required
`ToolSearch(query='select:LSP')` first action without being able to check that
the tool exists, is configured for Kotlin, or has a server running.
Language-server wiring is harness configuration, so it is gone rather than
moved.

## Orphan cleanup

- `session-start.py` deletes inactive state files after 1 day and active ones
  after 7 days, but never a newer-schema file: refuse-to-touch binds the sweep
  too.
- **Anchored globs only.** Cleanup also runs over the shared `~/.claude` root,
  so every glob anchors to a name crew generates, never a bare suffix such as
  `*.corrupt`, `.*.tmp` or `*.lock`: the exact legacy state name or its
  `-<id>` form (`state_discovery.is_loop_state_file`; `build-statement.json` is
  foreign), plus those names with `.corrupt`, `.lock` or the atomic-write temp
  pattern. These non-state artifacts go after 7 days.
- **Every state-file delete re-checks under the state lock.** The scan is a snapshot, so
  the sweep tries the sibling lock once (busy means skip until next time) and
  re-reads the file, keeping it if it is now missing, newer-schema or fresh.
- **Lock siblings.** A deleted state file's lock stays: a writer may be waiting
  on it, and unlinking would split writers across inodes. An aged lock is reaped
  only as an orphan, re-checked while held (state file still absent, lock still
  aged, path still the held inode). An acquire touches the mtime, so a live
  loop's lock never ages out.
- **Report-only for review-run and debate dirs.** The hook never deletes
  review-run dirs, debate dirs or aged `.crew/pi-recipe-*.md` files: destructive
  removal from an unattended hook was the wrong venue. It counts them through
  `artifact_prune.collect_prunable` (the list `crew swab` acts on) and returns
  one line pointing at `crew swab` on `additionalContext`. `crew swab` owns
  their deletion.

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
