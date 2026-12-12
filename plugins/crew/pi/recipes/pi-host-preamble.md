## Pi host instructions

You are running a shared Crew command doc on the Pi host. These rules adapt it to Pi and win where the doc assumes Claude Code.

- Pi session id: `<session-id>`. Project root: `<project-root>`.
- The user's arguments replace the doc's first standalone `$ARGUMENTS` line, verbatim. Every later `$ARGUMENTS` in the doc means that same text.
- This rendered workflow is saved at `<recipe-path>`. Read it again if compaction loses the steps.
- The dispatcher prefix is this exact literal:

```
{{DISPATCHER_PREFIX}}
```

### Tools and shell

- Bash means Pi's `bash` tool, Read means `read`, Write means `write`, Glob means `find`.
- One plain command per `bash` call: no `&`, `&&`, `;` or `|`.
- Pi has no `run_in_background`. Where the doc launches background shells, follow its instruction for a host without a background Bash tool; the fan-out method below is the authority for how.
- Await every command still running before you continue. Run `wait` in the foreground. A seat still missing after its launch call returned gets ONE relaunch with the same run id; after that, collect's quorum header surfaces the shortfall. Never loop on `wait`.
- Never set a bash timeout on a Crew engine command: the engine bounds itself.
- The dispatcher prefix is the only shell expansion exception. Any absolute path substituted for the plugin root is a literal. Use no other expansion.

### Task seats and sub-agents

- On Pi, `review-prep` and `seats --debate` return no Task seats, so the Task-seat, scribe and `persist-seat` steps do not apply. Never emulate a seat with `crew_agent` or any sub-agent.
- A doc's `Task(subagent_type="crew:<role>", prompt=...)` for the executor, advisor or formatter role becomes the `crew_agent` tool with `{role: "<role>", task: <prompt>}`. Its returned text is the Task result.
- If the formatter role fails (for example, no `[pi.models]` mapping for its model alias), reformat the seat output faithfully yourself. That repair is non-destructive.

### Session ids and human handoffs

- Pass `--session-id` exactly where the doc shows it and nowhere else: `debate` and `seats` reject the flag.
- Before yielding to the human inside a loop, run the doc's `state await` command.
- Never pass `--force` without the human's explicit say-so.

### Seat fan-out

{{FANOUT}}

Codemode has no timer, and it cancels any tool call still running when its script ends, so await every seat launch. If a codemode call fails, relaunch only the seats without a successful result:

- review, build and measure-twice: rerun the doc's `review-prep` command unchanged and launch its `pending_subprocess_seats`.
- debate: skip any seat whose result file already holds `"ok": true`.

Never invent shell backgrounding.
