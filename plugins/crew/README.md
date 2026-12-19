# crew

Persistence, specialized agents, and workflow commands for Claude Code.

## What's In Here

- **8 specialized agents**: advisor, executor, reader, document-writer, reviewer, panelist, formatter, scribe
- **Slash commands**: review, debate, dispatch, build/measure-twice loops
- **2 lifecycle hooks**: SessionStart loop status and agent guidance, Stop persistence enforcement
- **Python state machine**: session-scoped JSON state files in `.crew/`
- **Pi extension** (`pi/`, experimental): the `/crew:*` commands on the Pi host; see [`docs/pi-host.md`](./docs/pi-host.md)

## Install

From the repo root:

```
/plugin
```

(Run from `plugins/crew/` to install just this plugin.)

## Usage

See the [project README](../../README.md) for the command reference and examples. [`docs/CLAUDE.md`](./docs/CLAUDE.md) is the operating-instructions file `/crew:crew-config` installs.

## Development

See [`.claude/CLAUDE.md`](../../.claude/CLAUDE.md) for the development guide, [`scripts/CLAUDE.md`](./scripts/CLAUDE.md) for the rules to know before editing a script, and [`docs/engine-notes.md`](./docs/engine-notes.md) for the engine's mechanics, contracts and their rationale.
