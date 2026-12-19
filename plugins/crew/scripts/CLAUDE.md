# Scripts - Claude Code Guidance

> The Python behind crew's persistence loops, its two lifecycle hooks, and the
> multi-model review engine. Parent: [Project Root](../../../.claude/CLAUDE.md).
> Rationale and history: [docs/engine-notes.md](../docs/engine-notes.md) (not
> auto-loaded). Each rule below records a real incident or a non-obvious
> constraint: do not regress it.

Tests: `scripts/check.sh` (repo root) runs every suite; or run
`tests/test-hooks.py`, `tests/test-multiagent.py`, `tests/test-pi-adapter.py`.

## Map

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

## Invocation and anchoring

- **Invoke through the plugin-root `crew` dispatcher:**
  `"${CLAUDE_PLUGIN_ROOT}/crew" <sub> …`, never `…/scripts/multiagent/cli.py`.
  Loop state is routed through it too, as `crew state <sub> …`, never the bare
  `crew-state.py`, so one allowlist rule (`Bash(*/crew *)`) covers engine and
  state. The dispatcher lets `crew-state.py`'s `SystemExit` propagate, so exit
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
  read-only by convention, not sandbox-enforced (engine-notes covers hardening).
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
- `signal` / `wait --signal` serve long-lived teammates only. Markers persist and
  `wait` releases on any marker whose tag and session id both match (a mismatch
  on either exits 2), so a reused tag needs `signal <tag> --clear` before
  dispatch. `signal` requires `--session-id` with
  no env fallback: a teammate's env names its own session, not the
  orchestrator's.

## Hook output

- **Block a Stop with `{"decision": "block"}`, never `{"continue": false}`.** A
  live smoke showed Claude Code treats `continue: false` as a hard stop: the
  session ended at its first stop attempt.
- **SessionStart context goes through `additionalContext`**
  (`SessionStartResult.with_context`), not `message`.
- **`build_plugin_guidance` names no sk skill and no LSP.** crew cannot see
  whether sk is installed, and its skill list once advertised a deleted skill
  for days; stack detection lives in sk's hook. A test in `tests/test-hooks.py`
  pins this.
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

## Orphan cleanup

- `session-start.py` deletes inactive state files after 1 day and active ones
  after 7 days, but never a newer-schema file: refuse-to-touch binds the sweep
  too.
- **Anchored globs only.** Cleanup also runs over the shared `~/.claude` root,
  so every glob anchors to a name crew generates, never a bare suffix such as
  `*.corrupt`, `.*.tmp` or `*.lock`: the exact legacy state name or its
  `-<id>` form (`state_discovery.is_loop_state_file`; `build-statement.json` is
  foreign), plus those names with `.corrupt`, `.lock` or the atomic-write temp
  pattern, and signal markers matching the `<tag>.json` grammar. These
  non-state artifacts go after 7 days.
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

## Presets and roster

The commands pass `--panel` / `--seats` straight to `crew review-prep`, which
owns resolution and prints the subprocess and Task splits and the Task model
pins; the orchestrator hardcodes no seat or pin. `/crew:debate` cannot call
`review-prep`, so it uses `crew seats --debate`.

<!-- seat-roster:default -->
- Built-in default panel: `astra`, `sol`, `luna`, `gemini`, `cursor-auto`, `cursor-composer`, `opus`, `sonnet`
<!-- seat-roster:opt-in -->
- Registered but opt-in: `terra`, `cursor-gpt`, `cursor-gemini`, `cursor-glm`, `cursor-grok`
<!-- seat-roster:task-opt-in -->
- Opt-in Task seats: `fable`
- These lines document the BUILT-IN roster; a configured `default_panel`/`[panels]`
  override changes what actually runs. `"${CLAUDE_PLUGIN_ROOT}/crew" seats` prints
  the seats resolved external for the current host. Claude seats appear there
  off-host, while native Claude-host Task seats stay in the Task split. WHY each
  opt-in seat is opt-in → engine-notes.

Config layers, highest first: project `.crew/config.toml`, the current host's
harness file, shared `~/.crew-config.toml`, resolved per key under the CLI flag.
Every per-file warning names its file; an invalid value is dropped with a
warning, never clamped.

## Working Here Checklist

- [ ] Import models from `models.py`, don't duplicate dataclasses
- [ ] Resolve the project root via `crew_base()`, never a hand-rolled `os.environ.get("CLAUDE_PROJECT_DIR", os.getcwd())`
- [ ] Handle missing state files gracefully (`LoopState.load` returns defaults)
- [ ] Mutate a live loop's state only via `update_state_json` (locked read-modify-write, own keys only); `state.save` is a whole-state replace, never an edit
- [ ] Never hand-roll a write + chmod (`atomic_write_json` is 0600-from-birth, atomic)
- [ ] Run `tests/test-hooks.py` after changes
- [ ] Output valid JSON only (no print debugging to stdout)
