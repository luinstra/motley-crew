# Claude Crew - Development Guide

A Claude Code plugin marketplace with two plugins: `crew` (agents, commands,
persistence loops, the multi-model review engine) and `sk` (tech-stack skills).
There is no build step: plugins install straight from the repo.

**Python 3.11+, everywhere, one floor.** The engine needs it for stdlib
`tomllib`; the lifecycle hooks (crew's two and sk's) hold the same line so there
is only ever one number to remember. Every entry point enforces it with a
stdlib-only, old-parseable guard placed before its real imports, degrading to a
visible no-op (exit 0 + a loud diagnostic) rather than a traceback: the shebang
resolves to whatever `python3` PATH hands over, which on macOS can still be the
system 3.9.

## Commits and versions

Use conventional commits: the post-commit hook
(`scripts/post-commit-version-bump.sh`) reads the commit type and bumps versions
right after each commit. Install it once:

```bash
ln -sf ../../scripts/post-commit-version-bump.sh .git/hooks/post-commit
```

Format: `type(scope): description`, then an optional body and footer. The scope
is optional and names the plugin or area (`crew`, `sk`, `readme`).

| Commit | Bump |
|--------|------|
| `feat:` | minor |
| `type!:` subject, or `BREAKING CHANGE:` footer | major |
| `fix:`, `chore:`, `docs:`, `refactor:`, `test:`, etc. | patch |

Major bump triggers are precise: the `!:` marker counts only on the subject line
(`type!:` / `type(scope)!:`), and `BREAKING CHANGE:` only as a footer (line
start, colon). A prose mention of "breaking change" in the body does not force a
major bump.

What gets bumped: the marketplace version only if
`.claude-plugin/marketplace.json`, `README.md` or `docs/` changed; a plugin's
version only if that plugin's files changed. The bump commit goes out with yours
on the next `git push`.

## Commands

| Command | Purpose |
|---------|---------|
| `scripts/check.sh` | Run every test suite (each `plugins/*/scripts/tests/test-*.py`; the last line names any failed suite) |
| `python plugins/crew/scripts/tests/test-hooks.py` | Hook and loop-state tests |
| `python plugins/crew/scripts/tests/test-multiagent.py` | Multi-model engine and dispatcher tests |
| `python plugins/crew/scripts/tests/test-version-bump.py` | Post-commit version-bump tests |
| `python plugins/crew/scripts/tests/test-pi-adapter.py` | Pi host tests (detection, bash identity, project root, harness config, agent-run and lifecycle bridges, the Pi extension via node) |
| `python plugins/sk/scripts/tests/test-sk-hook.py` | sk stack-detection hook tests |
| `/plugin` | Install a plugin from the current directory (run from `plugins/crew/` or `plugins/sk/`) |
| `"${CLAUDE_PLUGIN_ROOT}/crew" state show bl` | Inspect build loop state (`mt` for measure-twice) |

## Rules

**Plugin boundary:** each plugin's hooks speak only for that plugin. crew's
SessionStart names crew agents; sk's SessionStart detects the stack and names sk
skills. Neither names the other's components: a plugin cannot see whether the
other is installed, so a cross-plugin list drifts silently (crew went on
advertising an sk skill for days after sk deleted it).

**Code comments stay repo-local.** Comments are concise and reference only
what's in the repo. State a non-obvious constraint or a "why" the code can't
show, then stop, with no restating the code or padding. No em-dashes (use a
colon, comma, or parentheses). Never cite a plan/phase/tier name or
decision/ticket label ("Phase 5", "Decision-D", "the C2 smoke", "per the
plan"), even if the task prompt uses that vocabulary, because a future reader
has only the repo and those labels resolve to nothing.

**Command references carry the plugin prefix** in all docs: `/crew:build`, never
`/build`.

**Resolve the project root with `crew_base()`** (`state_discovery`), never a
hardcoded path or a hand-rolled `CLAUDE_PROJECT_DIR` lookup. It resolves the root
once (`CLAUDE_PROJECT_DIR`, else cwd, except a fallback cwd that is itself a
terminal `.crew` artifact dir re-anchors to its parent with a one-time stderr
advisory); every `.crew` path derives from it, so nothing drifts to a phantom
tree when the cwd moves.

**Hook output channels:**
- Stop: `HookResult.allow()` emits `{}`, `HookResult.allow_with_diagnostic()`
  emits a loud `{"systemMessage": "..."}`, and `HookResult.block()` emits
  `{"decision": "block", "reason": "..."}`.
- SessionStart: context and crash diagnostics go on
  `SessionStartResult.with_context()` (the `hookSpecificOutput.additionalContext`
  channel). The one exception is SessionStart's pre-import 3.9 version-guard
  fallback, which is stdlib-only and can't build a `SessionStartResult`, so it
  emits `systemMessage`.

**Agents:** frontmatter `model:` is `inherit` for varied work; pin `sonnet` for
cost-optimized agents whose work is consistently simple (search, doc writing);
pin `haiku` for the cheapest tier of trivial mechanical agents (the scribe
verbatim-Write seat is the precedent). Don't put `#` comment lines inside
frontmatter; document optional MCP tools in the agent body instead. Commands
reference an agent as `Task(subagent_type="crew:<name>", ...)`.

**A new command** is also registered for Pi in the `COMMANDS` list of
`plugins/crew/pi/index.js` (`test-pi-adapter.py` enforces it).

**`deactivate` is gated:** it turns a live loop off only from `phase: done`
(either completing verdict on record, stamped `exit_kind: approved`) or with an
explicit `--cancel` (stamped `cancelled`), so an unreviewed finish cannot pass
for an approved one.

**`session-start` reports orphan dirs; `crew swab` deletes them.** The hook still
auto-cleans the ephemeral bookkeeping (stale state files, lock and temp
set-asides, aged agent signal markers), but it never deletes review-run or debate
directories or aged Pi `pi-recipe-*.md` recovery files: destructive removal of
the user's disk from an unattended hook was the wrong venue. It reports them as a
one-line count pointing at `crew swab`, and the attended `crew swab` command owns
their deletion (dry-run by default, `--yes` to remove).

## Documentation Index

| Guide | Coverage |
|-------|----------|
| [Scripts Guide](../plugins/crew/scripts/CLAUDE.md) | Engine, hook and loop-state rules |
| [plugins/crew/docs/CLAUDE.md](../plugins/crew/docs/CLAUDE.md) | **User instructions** (installed as `crew-instructions.md` by `/crew:crew-config`) |

## Working Here Checklist

- [ ] Run the tests above after modifying scripts
- [ ] Update `README.md` when adding commands
- [ ] Update `plugins/crew/docs/CLAUDE.md` if changing user-facing behavior
- [ ] Test plugin installation with `/plugin` from the plugin directory
