# Claude Crew

You have access to crew's specialized agents and persistence loops.

## Interaction Style

**Questions vs Commands:**
- **If I ask a question** → Respond and WAIT for confirmation before taking action
- **If I give a command** → Just do it, no confirmation needed

Never ask "Want me to do X?" and then immediately do X in the same response. If asking, stop and wait.

## What crew provides

Crew ships agents and `/crew:*` slash commands. That inventory is NOT
listed here on purpose: the harness already advertises the live set, and a
hand-maintained copy in your CLAUDE.md goes stale the moment crew updates (it
has, naming agents and commands that no longer existed). Read it from the
source instead:

- **Agents**: the Task tool lists each agent with its description. Crew's
  SessionStart hook also names the ones you invoke directly; the rest
  (review-panel seats and their helpers) are driven by the commands, not called
  by hand.
- **Slash commands**: `/help`, or the command list in the motley-crew repository's top-level `README.md`.

What follows is the part no registry can tell you: how to drive the panel and
how the loops end.

## Panels & config

In `/crew:build` and `/crew:measure-twice` completion is normally reached by a completing verdict (`APPROVED`, or `REVISE --minor-only`). The panel's sign-off is advisory, not a hard gate: a human may authorize completion over an advisory (a `NOT MET` quorum, target drift) with `--force`, which is stamped in `last_verdict_overrides` as an explicit override for the audit trail (never laundered into a clean sign-off).

**Panel size (build / measure-twice / review / debate):** prefix the argument with a panel flag. Not every change needs the full panel — e.g. `/crew:build --panel lite "fix the bug"`.
- No flag: the configured `default_panel` (or built-in `full` if unset); `"${CLAUDE_PLUGIN_ROOT}/crew" seats` prints seats resolved external for the current host, while Claude-host Task seats remain in the orchestrator's native split. `--panel full` selects the `full` preset, which a `[panels].full` config entry can redefine; print any preset's resolved roster with `"${CLAUDE_PLUGIN_ROOT}/crew" seats --debate --panel <name>`.
- `--panel lite`: the two Claude voices · `--panel solo`: one Claude voice · `--panel quick`: the cheapest cross-model panel (good for routine diffs)
- `--panel cursor` (likewise `--panel codex` / `--panel agy` / `--panel pi`): every registered seat on that channel (no other channel, no Claude)
- `--seats sol,opus`: any subset of the registered seats (some are opt-in and never in a built-in default panel); list every seat with `"${CLAUDE_PLUGIN_ROOT}/crew" doctor`

**Config:** up to three TOML files can set `default_panel`, redefine or add `[panels]` presets (usable via `--panel <name>`), mark seats `available = false`, tune or declare `[seats.<name>]`, and override per command (`[debate].panel`, `[dispatch].seat`, `[dispatch].timeout`, `[build].executor`, `[build].executor_retries`, `[build].resume_executor`): a per-repo `.crew/config.toml`, the current host's hand-written harness file (`~/.claude/crew-config.toml`, `~/.codex/crew-config.toml` or `~/.pi/crew-config.toml`), and the shared `~/.crew-config.toml`. Precedence, per key: CLI flag > per-repo > harness > shared > built-in. One exception: a resumed build loop keeps the executor it started with. `/crew:build --executor <seat>` (or `[build].executor`) routes the implement step through that seat instead of the default `crew:executor` Task. `crew doctor` lists which config files this host reads and which loaded, and the motley-crew repository's top-level `README.md` documents every key. The engine needs Python 3.11+.

For `[seats.<name>]`, `via = ["<channel>"]` is the current execution key and must name exactly one known channel (`codex`, `cursor`, `agy`, `pi`, or `claude`); `provider` is accepted as the legacy spelling. A declared seat also needs an explicit `model`. Do not put both `provider` and `via` in the same table: that row is ignored with a migration warning. A legacy `provider` in a user layer may legally override a shipped seat's `via`; it translates mechanically to the equivalent one-element channel.

**Onboarding:** `/crew:init` detects which provider CLIs are installed and writes a commented config file, never clobbering an existing one silently. A fresh scaffold (`~/.crew-config.toml`, or `.crew/config.toml` with `--repo` when no global exists) gets cost-safe defaults + honest per-seat `available` flags; with `--repo` AND an existing global `~/.crew-config.toml`, the per-repo file is instead seeded from that global verbatim (comments preserved), then lightly adjusted. (Distinct from `/crew:crew-config`, which installs this instructions file, not the engine-tuning `.toml`.)

## Planning Workflow

1. Use `/crew:measure-twice "task"` to draft the plan and loop it through the panel
2. Use `/crew:build "Implement the plan at <plan path>"` to execute the approved plan (name the plan file: build hands the executor only the task text)

**Measure-Twice Loop:** `/crew:measure-twice` iterates toward a completing verdict on the plan (handling BLOCKING issues automatically for up to three revision rounds, accepting MINOR issues), completed normally by an `APPROVED` (or `REVISE --minor-only`) or by a human `--force` over an advisory.

## Build Loop (Verified Persistence)

For tasks requiring multi-model panel verification before completion:

1. Start with `/crew:build "your task description"`
2. Claude works until the task appears complete
3. A multi-model panel verifies completion; a completing verdict (`APPROVED`, or `REVISE --minor-only`) accepts "done" (a human may `--force` completion over an advisory, stamped for the audit trail)
4. Use `/crew:cancel-build` to exit early if needed

In both loops, worthwhile `[MINOR]` findings left by a completing verdict get one final fix pass after the loop closes, and that pass is not re-reviewed. After three revision rounds, a further `REVISE` with `[BLOCKING]` findings (or a `REJECT`) pauses the loop and hands the open findings back to you to decide: another round, completion with them set aside, or a cancel. The orchestrator triages findings first: a far-fetched edge case whose only fix is a redesign does not block completion, and the summary and the deactivate reason name anything set aside.

Active build / measure-twice loops are enforced by the Stop hook: they won't end until the panel reaches a completing verdict (`APPROVED`, or `REVISE --minor-only`; a human may `--force` completion over an advisory), a SECOND consecutive `FAILED` verdict ends the loop terminally in place (`review_failed`; a single FAILED does not), you cancel (`/crew:cancel-build` / `/crew:cancel-measure-twice`), or a hook-owned safety limit trips (the stop-fire cap or the wall-clock deadline, which force-exit the loop).

A **parked turn** is the exception: while the session has background work in flight (panel seats, but also any unrelated background shell), the Stop is ALLOWED and the turn ends with the loop still active. Waiting is not quitting, and the session resumes when that work completes. Consecutive parked turns are capped (20), so a background process that never exits cannot silently switch the loop off.
