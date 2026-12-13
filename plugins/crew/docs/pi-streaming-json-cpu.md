# Pi CPU usage while streaming large tool arguments

> **Status: fixed upstream in Pi 1.5.0.** Its release notes say large streamed
> tool calls took excessive CPU because every delta re-parsed the accumulated
> arguments, and that providers now parse each delta once
> ([#9265](https://github.com/earendil-works/pi/issues/9265)). On Pi 1.5.0 or
> later, upgrade instead of applying the local patch below. The rest of this
> note is the Pi 1.4.0 investigation record.

## Summary

During a `/crew:measure-twice` run on Pi **1.4.0**, a delegated planning agent used approximately 20–30% CPU, with later snapshots reaching 31.5% and 53.2%. CPU usage dropped when the workflow moved into panel review.

Investigation identified a reproducible performance problem in Pi's streamed tool-argument JSON parser: on each incoming fragment, it reparses the accumulated arguments and rebuilds the entire string to attempt repairs, even when the text needs no repair. Comparing that rebuilt string with the original adds substantial string-flattening and comparison work.

A local patch changes only the repair routine: it returns the original string when nothing needs changing and copies unchanged segments in bulk when repairs are necessary. The user reported that CPU usage looked fixed when the next delegated agent started with the patch.

This is a **Pi parser issue, not a missing sleep in Crew**. The patch is a local experiment, not a shipped Crew fix or a verified upstream release fix.

## Observations and diagnosis

### The busy process was the delegated agent

The initial report described the main session using CPU while waiting for an executor. Process inspection during the investigation instead found a delegated **advisor** doing planning/revision work:

```text
main Pi session                         ~2–4% CPU
└─ crew agent-run advisor
   └─ provider supervisor
      └─ delegated Pi process           ~22–32% CPU
```

These percentages are snapshots, not averages for the whole workflow. A later snapshot caught the delegated process at 53.2%.

The first sample covered only the parent and therefore missed the problem. That parent spent approximately 97% of sampled main-thread time waiting for events. The initial spinner/statusline hypothesis did not explain the busy child's subsequent sample.

### Crew was not busy-waiting

The relevant Crew paths already wait without spinning:

- `pi/engine.js`: `runCrew()` resolves from the child process's `close` event.
- The `crew_agent` tool awaits the role result without emitting continuous progress updates.
- CLI result barriers sleep roughly one second between checks.
- The provider supervisor uses a blocking `select()` with a 100 ms timeout while checking provider lifetime.

Adding a sleep to the parent's wait path would not remove CPU work inside the delegated Pi process.

### The child sample pointed at stream processing

A five-second native sample of the busy child showed approximately one-third of its sampled main-thread time processing incoming HTTPS stream data. A substantial portion was in V8 string comparison and flattening, with additional JSON parsing work.

The child completed before a JavaScript debugger profile could be captured. Therefore, exact source attribution is supported by the native sample, source inspection, and an offline reproduction, not by a live JavaScript CPU profile of that child.

## Root cause

The installed `@earendil-works/pi-ai` code handles Responses API tool-argument deltas in:

```text
node_modules/@earendil-works/pi-ai/dist/api/openai-responses-shared.js
```

The relevant operation is effectively:

```javascript
slot.block.partialJson += event.delta;
slot.block.arguments = parseStreamingJson(slot.block.partialJson);
```

Each delta reparses **all arguments received so far**, rather than only the new fragment.

The parser implementation is in:

```text
node_modules/@earendil-works/pi-ai/dist/utils/json-parse.js
```

For a typical incomplete tool call, the path is:

1. `parseStreamingJson()` calls `parseJsonWithRepair()`.
2. `JSON.parse()` throws because the arguments are not complete yet.
3. `repairJson()` scans and reconstructs the entire arguments string, appending characters individually.
4. `parseJsonWithRepair()` compares `repairedJson !== json` to decide whether to retry parsing the repaired text.
5. If no repair was possible, the original error propagates and `parseStreamingJson()` falls back to the incomplete-JSON parser.

Normally, a model's partially streamed JSON is **incomplete, not malformed**. Nevertheless, the old repair routine builds a new string for it on every fragment. Comparing the character-by-character reconstruction with the original forces V8 to flatten and compare large strings repeatedly.

For an argument of length `n` arriving in fragments of size `d`, repeatedly scanning growing prefixes entails approximately `O(n² / d)` aggregate work. The repair routine adds unnecessary allocation and comparison work to those scans.

### Why planning exposed it more than review

Writing a plan can require streaming the entire document inside a `write` tool's JSON arguments. The plan used in the reproduction was approximately 48 KB.

Ordinary response text follows a different path and does not require repeated tool-argument JSON parsing. Reviewers that read a plan and return text therefore need not trigger the same workload. This explains the observed phase difference, but it is not a universal rule: any role that emits a sufficiently large JSON tool argument can encounter this path.

## Fix: repair only the portions that change

The patch preserves the existing repair rules:

- Escape raw control characters inside JSON strings.
- Double backslashes before invalid escape sequences.
- Preserve valid escape sequences, including valid four-digit Unicode escapes.

It changes how the repaired output is constructed:

- Track string/escape state while scanning, as before.
- Do not allocate an output array until an actual repair is required.
- On a repair, append the preceding unchanged slice and the replacement.
- Return the original input if no repairs were needed.

The installed replacement is:

```javascript
export function repairJson(json) {
    let parts;
    let segmentStart = 0;
    let inString = false;

    for (let index = 0; index < json.length; index++) {
        const char = json[index];
        if (!inString) {
            if (char === '"') inString = true;
            continue;
        }
        if (char === '"') {
            inString = false;
            continue;
        }

        let replacement;
        if (char === "\\") {
            const next = json[index + 1];
            if (next === undefined) {
                replacement = "\\\\";
            } else if (
                next === "u" &&
                /^[0-9a-fA-F]{4}$/.test(json.slice(index + 2, index + 6))
            ) {
                index += 5;
                continue;
            } else if (VALID_JSON_ESCAPES.has(next)) {
                index++;
                continue;
            } else {
                replacement = "\\\\";
            }
        } else if (isControlCharacter(char)) {
            replacement = escapeControlCharacter(char);
        }

        if (replacement !== undefined) {
            (parts ??= []).push(json.slice(segmentStart, index), replacement);
            segmentStart = index + 1;
        }
    }

    return parts ? parts.join("") + json.slice(segmentStart) : json;
}
```

The helper functions and escape set are unchanged. In bundled files, the function has no `export` keyword.

This optimization **does not eliminate repeated full-prefix parsing** or change its asymptotic complexity. Incremental parsing or carefully designed batching could reduce that remaining cost, but neither is part of this patch. Parsing and malformed-argument handling were not reordered or intentionally changed.

## Validation

### Offline reproduction using the actual plan

The installed parser was exercised with growing prefixes of a JSON tool argument containing the plan. No model calls were needed. The benchmark compared the original implementation with the segment-based repair implementation:

| Fragment size | Argument length | Original | Optimized |
|---|---:|---:|---:|
| 12 characters | 48,088 characters | 1,766 ms | 584 ms |
| 4 characters | 48,088 characters | 5,261 ms | 1,758 ms |
| 1 character | 48,088 characters | 21,144 ms | 7,136 ms |

A JavaScript CPU profile of the offline original-parser reproduction placed most sampled CPU time in `parseJsonWithRepair()`, followed by `repairJson()` and the partial parser. This was consistent with the native live sample's heavy string-comparison/flattening work.

These are tight-loop elapsed times, not measured production CPU percentages. Fragment sizes were chosen for reproduction; actual network/model fragment sizes were not captured.

### Installed-file verification

After patching the installed files, verification covered:

- JavaScript syntax checks for all three modified files.
- Evaluation and equivalence testing of the repair function extracted from both patched bundle copies.
- 10,000 deterministic generated cases comparing original and patched repair output.
- Original/patched `parseStreamingJson()` and `parseToolCallArguments()` results for those cases.
- Original/patched results for growing prefixes of a synthetic plan argument.
- Successful `pi --version` startup.

A separate synthetic 51,031-character argument, streamed in four-character fragments, measured **3,463 ms original versus 1,938 ms patched**. Results vary with input contents, warm-up, and runtime conditions; no fixed speedup is promised.

The generated cases are regression evidence, not an exhaustive proof for every possible input.

### Live follow-up

After a new delegated process started, the user reported: “Looks like its fixed.” This is encouraging live confirmation, but no controlled before/after CPU series was recorded. Do not interpret the report as a quantified CPU reduction or a guarantee that all streaming overhead is gone.

## Local installation details

The tested installation was Pi **1.4.0** under:

```text
~/.asdf/installs/nodejs/24.21.0/lib/node_modules/@earendil-works/pi-coding-agent/
```

The CLI resolves to `dist/bundle/cli.js`. Editing only the unbundled parser would therefore not reliably change CLI behavior. Three installed files were patched relative to that package root:

```text
dist/bundle/chunks/chunk-3V45WARH.js
dist/bundle/chunks/bedrock-converse-stream.js
node_modules/@earendil-works/pi-ai/dist/utils/json-parse.js
```

The shared bundle chunk covers the relevant CLI parser; the Bedrock bundle's duplicate and the unbundled module were patched for consistency. The observed workload used the Responses API, not Bedrock. Bundle filenames are build-specific: do not blindly apply these paths to another Pi version.

Only the installed JavaScript was changed. Source maps were not regenerated, so mapped stack locations around the edited functions may be inaccurate.

### When the patch takes effect

- A **new Crew child process** reads the patched files immediately, even when launched by an existing main session.
- An already-running child retains its loaded code.
- The main Pi process must restart to use the changed core code. Resume the conversation with `pi --continue` (plus the same `--extension` flag if crew was loaded that way, or `--resume` if the session to continue may not be the latest); a new conversation is not required.
- `/reload` reloads extension resources, not Pi's already-loaded core modules.

### Backups, verification, and rollback

The local backup directory is:

```text
~/.pi/local-patches/json-repair-20261107/
```

It contains original copies of the modified files, a version/path/checksum manifest, patched-file checksums, and two scripts:

```bash
# Compare installed code with the backed-up original and rerun the benchmark.
node ~/.pi/local-patches/json-repair-20261107/verify.mjs

# Restore the original installed files.
node ~/.pi/local-patches/json-repair-20261107/restore.mjs
```

The restore script checks the Pi version and all file checksums before copying anything. It refuses to overwrite files that have changed since patching. Restart any process that needs to pick up the restored code; newly launched children use it automatically.

These backup files and scripts are machine-local artifacts, not files distributed with Crew. A Pi upgrade or reinstall may replace the patch. Reassess against the new version instead of restoring old bundle files over an upgraded installation.

## Upstream follow-up

Pi 1.5.0 shipped incremental per-delta parsing (#9265), so this list is kept as
history. An upstream report should have included:

1. Pi 1.4.0 and the affected `pi-ai` parser path.
2. The large-tool-argument prefix reproduction, independent of Crew or model access.
3. The unnecessary repair allocation/string comparison on incomplete but otherwise well-formed JSON.
4. The segment-based repair change and equivalence tests.
5. The separate remaining opportunity to avoid reparsing every accumulated prefix.

The conservative repair optimization can be evaluated independently of a larger incremental-parsing redesign. Crew does not need a new polling delay or provider sleep to address this problem.
