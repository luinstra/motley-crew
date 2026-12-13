# Pi host

Crew runs inside the Pi coding agent through a Pi extension at
`plugins/crew/pi/index.js`. Status: **experimental**. It is written against Pi
1.3.0 and tested with a stand-in for Pi's extension API, and live abort
reaping inside a running Pi is unverified.

For Pi as a review or executor seat under another host, see
[pi-seats.md](pi-seats.md).

## Load it

```
pi --extension /abs/path/to/plugins/crew/pi/index.js
```

To load it in every session, list the same absolute path in the `extensions`
array of your Pi settings. The extension imports nothing beyond what Pi itself
provides, so there is no install step. The engine runs as `plugins/crew/crew`
through its `python3` shebang, so Python 3.11+ must be the `python3` on the
`PATH` Pi runs with.

Use interactive or RPC mode. The workflow commands hand Pi a follow-up turn,
and print and JSON modes exit without running it.

## What each command does

- `/crew:review`, `/crew:debate`, `/crew:build`, `/crew:measure-twice` render
  the shared command doc from `plugins/crew/commands/` for Pi and send it as a
  follow-up turn. The rendering puts Pi rules first, inlines your arguments
  once, fills in the session id, project root and dispatcher path, and cuts the
  native Task-seat steps (every seat runs external on Pi). A copy is saved as
  `.crew/pi-recipe-<command>-<session>.md` so the model can re-read it after
  compaction; `crew swab` lists copies older than seven days.
- `/crew:plan`, `/crew:analyze`, `/crew:code-search`, `/crew:execute` run one
  crew role as an isolated Pi child (`crew agent-run`). The model may call the
  same roles through the `crew_agent` tool.
- `/crew:init [--repo]` scaffolds crew's TOML config, without provider
  detection, so the scaffold carries no per-seat availability flags.
  `/crew:status`, `/crew:dispatch` and the two cancel commands call the engine
  directly.
- `/crew:save-context`, `/crew:restore-context` and `/crew:deepinit` send short
  Pi recipes. `/crew:crew-config` only explains that it does not apply on Pi.
  The deepinit guides are `CLAUDE.md` files written for Claude Code: Pi reads a
  directory's `CLAUDE.md` only when no `AGENTS.md` (or `AGENTS.override.md`)
  sits in the same directory.

The project root is the nearest directory holding `.crew` up to the git top,
else the git top, else the cwd: the same rule a crew call from Pi's bash tool
uses (`crew pi-root`). Crew refuses to run from a root whose path holds a
double quote, `$`, backtick, backslash or newline, because recipes paste it
into double-quoted shell arguments.

## Role models: `[pi.models]`

A role whose agent file says `model: inherit` runs on the current Pi model.
A role pinned to a Claude alias needs that alias mapped to an exact Pi model in
any crew config file, or it fails naming the missing key:

```toml
[pi.models]
sonnet = "provider/model-id"
haiku = "provider/model-id"
```

## Seat fan-out

When Pi's `codemode` tool is available, the workflows switch it on (once, with
a notice) and launch every pending seat from one script, so the seats run
concurrently. Without it the model issues the seat commands as parallel
foreground bash calls in one turn.

## Loop enforcement

Pi has no Stop hook. Instead, when a run in a session with an active build or
measure-twice loop finishes, the extension calls `crew lifecycle stop`, which
applies the same bounds the Claude Code Stop hook does: a runnable loop gets
one continuation and costs one stop fire, a loop waiting on you settles, a
completed loop deactivates, and a tripped bound ends the loop with a warning
that the work was not approved by the panel. A run you abort, or one that ends
in a provider error, costs no stop fire and gets no continuation.

## Cancel and shutdown

The cancel commands deactivate the loop and stop every engine call the
extension started, provider children included (SIGTERM, then SIGKILL after a
grace period). Session shutdown does the same. Engine commands the model ran
through Pi's bash tool are Pi's to stop. If the Pi process itself is killed
outright, an engine call it started keeps running until it finishes.

In the interactive TUI, a `/crew:cancel-*` typed while a role command
(`/crew:execute`, `/crew:plan`, `/crew:analyze`, `/crew:code-search`,
`/crew:dispatch`) runs is queued behind it, and Esc cannot abort an idle
command. There, cancel reaps only `crew_agent` calls made during a streaming
run. In RPC mode it reaps any call.

Crew's own Pi children (seats, dispatch, roles) run with
`CREW_DELEGATED_CHILD=1`, which keeps this extension inert inside them.

## Troubleshooting CPU usage

High CPU in a delegated Pi agent while it emits a large tool argument is a Pi
parser cost, not a crew busy-wait, and Pi 1.5.0 fixed it upstream: upgrade. [The
Pi streaming JSON CPU note](pi-streaming-json-cpu.md) records the Pi 1.4.0
investigation, the local patch used before that release, and how to roll the
patch back.
