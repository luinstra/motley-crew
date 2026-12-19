# Scripts - Claude Code Guidance

> The Python behind crew's persistence loops, its two lifecycle hooks, and the
> multi-model review engine. Parent: [Project Root](../../../.claude/CLAUDE.md).
> This guide keeps only the rules to know before editing a script; each records
> a real incident or a non-obvious constraint: do not regress it. The file map,
> every engine mechanic and contract, and the rationale live in
> [docs/engine-notes.md](../docs/engine-notes.md) (not auto-loaded).

Tests: `scripts/check.sh` (repo root) runs every suite; or run
`tests/test-hooks.py`, `tests/test-multiagent.py`, `tests/test-pi-adapter.py`,
`tests/test-version-bump.py`.

## Paths and output

- Every `.crew` path comes from `crew_base()` and every explicit path argument
  goes through `anchor_path`, never a hand-rolled `CLAUDE_PROJECT_DIR` lookup or
  the shell cwd: two resolvers once disagreed and spawned a phantom nested `.crew`.
- Hooks, `lifecycle stop`, `doctor` and `scaffold-config` print only their
  payload on stdout (valid JSON for the hooks), because Claude Code, Pi's
  extension and `init.md` parse it; everything else goes to stderr.
- Block a Stop with `{"decision": "block"}`, never `{"continue": false}`: Claude
  Code treats `continue: false` as a hard stop, and a live session ended at its
  first stop attempt.

## Loop state

- Mutate a live loop only through `update_state_json` (locked read-modify-write,
  own keys only); `state.save` is a whole-state replace. Hook and CLI are two
  processes on one file, and an unlocked `set` once rolled back a `stop_fires` bump.
- Write state with `atomic_write_json` (atomic, 0600 from birth), never a
  hand-rolled write plus chmod.
- Refuse to touch a newer-schema file, bytes untouched, on every mutating path
  (Stop hook, `crew state` verbs, cleanup sweep): a downgrade must never clobber
  a live newer-format loop.
- `--force` is the human's call, never the agent's convenience: it records a
  verdict over an engine advisory (zero usable seats, quorum, pointer or target
  drift) and restarts a force-exited loop.

## Stop hook: the loop contract

The hook writes only what a Stop hook can honestly observe; each rule is a bug
that already happened.

1. It counts fires, not rounds: a round counter with no honest writer read
   `Round 1/N` forever.
2. Termination bounds are hook-owned and the sanctioned paths to them stay
   closed (`AGENT_SETTABLE`, `init`'s force-exit refusal): a cornered loop once
   reset its own counter 30 times.
3. A parked turn or an `awaiting_input` loop allows the stop without a
   `stop_fire`: blocking a wait forced polling that burned the counter.
4. `max_parked_fires` bounds both waits, since any background shell parks
   every Stop.
5. Termination beats parking: the stop-fire cap and wall-clock deadline are
   checked before the parked check.

A stall timer was deliberately not added: one panel seat legitimately takes
minutes, and a late-landing seat would reset it forever. The absolute deadline
does the job, though bounds are checked only when a Stop fires.

## Cleanup

- Anchored globs only: cleanup runs over the shared `~/.claude` root, so every
  glob anchors to a name crew generates, never a bare suffix such as
  `*.corrupt`, `.*.tmp` or `*.lock`.
- The unattended SessionStart hook never deletes review-run folders, debate
  folders or `pi-recipe-*.md` files: its old review-run sweep caused three
  data-loss bugs. It reports them, and the attended `crew swab` (dry-run by
  default) deletes. It still sweeps crew's own stale state, lock and temp files.
- A state-file delete re-checks under the state lock, and a lock sibling stays
  while a writer may wait on it: unlinking would split writers across inodes.

## Engine

- Never choke: a failed or skipped seat is `ok=False` with a named error, and a
  fan-out exits nonzero only when every seat failed, still printing every result.
- Provider children get `CREW_HOST` and the identity names scrubbed so a nested
  crew re-detects its host; billing, auth and `PATH` are never stripped.
