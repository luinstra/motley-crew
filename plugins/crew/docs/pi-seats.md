# Pi seats

`pi` is an external seat channel: crew can run any voice through the Pi coding
agent CLI. No shipped seat uses it; you route a voice there in config.

## Install

Install Pi 1.0.4 or later (the first release with `--no-mcp`, which every review
seat passes) and make sure `pi` is on the `PATH` crew runs with. `crew doctor`
reports a pi seat as unavailable when it is not, and a review skips it by name.
Authenticate Pi for the provider your model uses; crew passes your provider and
billing environment through to it unchanged.

## Declare a seat

In any crew config file (`.crew/config.toml`, the host's harness file, or
`~/.crew-config.toml`):

```toml
[seats.pi-review]
via = ["pi"]
model = "provider/model-id"     # an exact id from `pi --no-extensions --list-models`
reasoning_effort = "high"       # optional, passed through as `pi --thinking`
```

`reasoning_effort` takes one of Pi's thinking levels: `off`, `minimal`, `low`,
`medium`, `high`, `xhigh`, `max`. Pi only warns on any other value and runs at
its default level, and crew does not show that warning on a successful run, so
check the spelling. Pin the exact `provider/id`: `pi --model` also accepts a
partial match without saying which model it picked.

Run it with `--seats pi-review`, with `--seats pi` (the group token for every pi
seat), or from a `[panels]` roster. A declared seat never joins a built-in panel
on its own. To move an existing voice onto Pi instead, give that voice's table
`via = ["pi"]` and a `model` Pi accepts. `pi` itself is reserved as the group
token, so no seat can take that name.

## Read-only review

A review or council seat runs:

```
pi -p --no-session --no-approve --no-mcp --no-extensions --model <model> \
   [--thinking <level>] --tools read,grep,find,ls
```

The prompt goes on stdin and the seat runs from the project root. A review seat
runs with no extensions, no MCP servers and no shell: only Pi's built-in read
tools.

- **No extensions.** `--no-extensions` keeps your global Pi extensions out of a
  review, since extension code runs inside Pi whatever `--tools` allows.
  `--no-approve` likewise ignores project-local Pi files, and `--no-mcp` keeps
  MCP servers out. The repo's AGENTS.md and CLAUDE.md still load, so the seat
  sees the project's own rules. A model that only an extension provides is
  therefore missing in review, though the same seat still runs in write mode.
- **No shell.** The tool allowlist has no `bash`, so a pi seat cannot run the
  `git diff` command a reference-mode prompt names.
  - `/crew:review`, `/crew:build` and `/crew:measure-twice` already work: their
    prep step freezes the target into the run dir (`target.diff` or
    `target.md`), and the prompt tells the seat to read that file.
  - For an ad-hoc review or debate of a diff with a pi seat on the panel, use
    `crew review --inline-diff` or `/crew:debate --inline-diff` so the diff is
    in the prompt itself. That inlines it for every seat, and an agy or cursor
    seat skips a prompt over 256 KB.

## Write mode

`crew dispatch --seat pi-review` and `[build].executor = "pi-review"` run the
seat in the work tree with Pi's default tools (read, bash, edit, write), plus
your own Pi extensions and MCP servers:

```
pi -p --no-session --model <model> [--thinking <level>]
```

Pi has no built-in sandbox. Unlike a codex seat's `workspace-write` sandbox,
nothing confines a write-mode pi seat: its shell, edits, extensions and MCP
servers run with your user's full access. Route only tasks you trust to it.

Every run starts fresh: the pi channel does not resume a provider conversation,
so `[build].resume_executor` has no effect on a pi executor.

Every pi child, review or write mode, runs with `CREW_DELEGATED_CHILD=1`, so a
crew extension loaded into it stays inert and it cannot start a crew role.
