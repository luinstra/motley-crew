# Claude Crew - Development Guide

A Claude Code plugin marketplace with one plugin, `crew` (agents, commands,
persistence loops, the multi-model review engine). There is no build step: the
plugin installs straight from the repo.

**Python 3.11+, everywhere**, and every entry point guards the floor before its
real imports.

## Commits and versions

Use conventional commits: the post-commit hook
(`scripts/post-commit-version-bump.sh`) reads the commit type and bumps versions
right after each commit. Install it once:

```bash
ln -sf ../../scripts/post-commit-version-bump.sh .git/hooks/post-commit
```

Format: `type(scope): description`, then an optional body and footer. The scope
is optional and names the plugin or area (`crew`, `readme`).

| Commit | Bump |
|--------|------|
| `feat:` | minor |
| `type!:` subject, or `BREAKING CHANGE:` footer | major |
| `fix:`, `chore:`, `docs:`, `refactor:`, `test:`, etc. | patch |

## Commands

| Command | Purpose |
|---------|---------|
| `scripts/check.sh` | Run every test suite (each `plugins/*/scripts/tests/test-*.py`; the last line names any failed suite) |
| `"${CLAUDE_PLUGIN_ROOT}/crew" state show bl` | Inspect build loop state (`mt` for measure-twice) |

## Rules

**Code comments stay repo-local.** Comments are concise and reference only
what's in the repo. State a non-obvious constraint or a "why" the code can't
show, then stop, with no restating the code or padding. No em-dashes (use a
colon, comma, or parentheses). Never cite a plan/phase/tier name or
decision/ticket label ("Phase 5", "Decision-D", "the C2 smoke", "per the
plan"), even if the task prompt uses that vocabulary, because a future reader
has only the repo and those labels resolve to nothing.

**Command references carry the plugin prefix** in all docs: `/crew:build`, never
`/build`.

**Agents:** frontmatter `model:` is `inherit` for varied work; pin `sonnet` for
cost-optimized agents whose work is consistently simple (search, doc writing);
pin `haiku` for the cheapest tier of trivial mechanical agents (the scribe
verbatim-Write seat is the precedent). Don't put `#` comment lines inside
frontmatter; document optional MCP tools in the agent body instead. Commands
reference an agent as `Task(subagent_type="crew:<name>", ...)`.

**A new command** is also registered for Pi in the `COMMANDS` list of
`plugins/crew/pi/index.js` (`test-pi-adapter.py` enforces it).

**Keep the docs in step:** a new command goes into `README.md`, and a change to
user-facing behavior goes into `plugins/crew/docs/CLAUDE.md`.

## Documentation Index

| Guide | Coverage |
|-------|----------|
| [Scripts Guide](../plugins/crew/scripts/CLAUDE.md) | Rules to know before editing a script (auto-loaded) |
| [Engine Notes](../plugins/crew/docs/engine-notes.md) | Engine, hook and loop-state mechanics, contracts and rationale |
| [plugins/crew/docs/CLAUDE.md](../plugins/crew/docs/CLAUDE.md) | **User instructions** (installed as `crew-instructions.md` by `/crew:crew-config`) |
