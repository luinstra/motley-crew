// Crew as a Pi extension: registers the /crew:* commands and the crew_agent tool,
// renders the shared command docs for Pi, and bridges a settling Pi run to the
// engine's loop bounds (`crew lifecycle stop`). Load with `pi --extension <this file>`.
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { Type } from "typebox";
import { USAGE, cancelInvocation, commandInvocation, parseCommandArguments } from "./arguments.mjs";
import { CREW, formatResult, piModel, projectRoot, runCrew, shutdownCrewChildren } from "./engine.js";

const COMMANDS = [
  "init", "status", "cancel-build", "cancel-measure-twice", "review", "debate",
  "dispatch", "plan", "analyze", "code-search", "execute", "build",
  "measure-twice", "save-context", "restore-context", "crew-config", "deepinit",
];
const ROLE_COMMANDS = new Map([
  ["plan", "plan"], ["analyze", "analyze"], ["code-search", "reader"], ["execute", "executor"],
]);
const WORKFLOW_COMMANDS = new Set(["review", "debate", "build", "measure-twice"]);
const AGENT_ROLES = ["advisor", "executor", "reader", "document-writer", "formatter", "scribe"];
const PLUGIN_ROOT = dirname(CREW);
const RECIPES = join(dirname(fileURLToPath(import.meta.url)), "recipes");
const injectedLoopContext = new Map();
const rootFailuresShown = new Set();
let codemodeNotified = false;

function roleTask(command, rawArgs) {
  if (command === "plan") {
    return `Produce a step-by-step plan and save it under .crew/plans/.\n\nUser request (verbatim):\n${rawArgs}`;
  }
  if (command === "analyze") {
    return `Provide analysis only. Do not create a plan file.\n\nUser request (verbatim):\n${rawArgs}`;
  }
  return rawArgs;
}

// stderr without a UI: stdout belongs to Pi's JSON and RPC protocols.
function show(ctx, text, level = "info") {
  if (ctx.hasUI) ctx.ui.notify(text, level);
  else console.error(text);
}

// Shown to the user and kept in the conversation, so the model sees it too. Pi
// renders the displayed message itself; only a UI-less run needs stderr as well.
function showResult(ctx, pi, text) {
  pi.sendMessage({ customType: "crew-result", content: text, display: true });
  if (!ctx.hasUI) console.error(text);
}

function surfaceStderr(result, ctx) {
  if (result.code !== 0 || !result.stdout.trim() || !result.stderr.trim()) return;
  show(ctx, `Crew command warning:\n${result.stderr.trim()}`, "warning");
}

async function invoke(args, input, ctx, signal = ctx.signal) {
  const result = await runCrew(args, input, ctx, signal);
  surfaceStderr(result, ctx);
  if (result.code !== 0) {
    let payload;
    try { payload = JSON.parse(result.stdout); } catch {}
    const warnings = Array.isArray(payload?.guard_warnings) ? payload.guard_warnings.filter(Boolean) : [];
    if (payload?.error || warnings.length) {
      throw new Error([payload.error || `crew exited ${result.code}`, ...warnings].join("\n"));
    }
  }
  return formatResult(result);
}

async function runRole(role, task, ctx, signal) {
  const args = ["agent-run", role, "--json"];
  const model = piModel(ctx);
  if (model) args.push("--parent-model", model);
  if (ctx.thinkingLevel) args.push("--parent-thinking", ctx.thinkingLevel);
  return JSON.parse(await invoke(args, task, ctx, signal));
}

// Inline the request once, at the doc's standalone `$ARGUMENTS` line; later mentions
// keep the token (the preamble defines it), so a long request is not repeated.
function inlineArgumentsOnce(text, argument) {
  const at = text.search(/^\$ARGUMENTS$/m);
  if (at < 0) return text.split("$ARGUMENTS").join(argument);
  return text.slice(0, at) + argument + text.slice(at + "$ARGUMENTS".length);
}

// Native Task-seat sections (spawn, scribe, persist-seat) never run on Pi, where
// review-prep returns no Task seats. Each is cut to its heading plus a stub so
// later step references still resolve; an absent heading leaves the doc whole.
const PI_INAPPLICABLE_SECTIONS = {
  build: [["### Step 2b:", "### Step 2c.5:"]],
  "measure-twice": [["#### 3b ", "#### 3c.5 "]],
  review: [["## Step 4:", "## Step 6:"]],
  debate: [["## A3 ", "## A4 "]],
};

function omitTaskSeatSections(command, doc) {
  for (const [start, end] of PI_INAPPLICABLE_SECTIONS[command] || []) {
    const from = doc.indexOf(`\n${start}`);
    const to = from < 0 ? -1 : doc.indexOf(`\n${end}`, from + 1);
    if (to < 0) continue;
    const heading = doc.slice(from + 1, doc.indexOf("\n", from + 1));
    doc = `${doc.slice(0, from)}\n${heading}\n\nNot applicable on Pi (no Task seats); continue with the next step.\n${doc.slice(to)}`;
  }
  return doc;
}

const DISPATCHER_PREFIX = `'${CREW.replaceAll("'", "'\\''")}'`;

function fanoutInstructions(command, codemode) {
  if (!codemode) {
    return "Issue each pending seat's bash call in ONE assistant message, as separate foreground tool calls. Do not await one call before issuing the next.";
  }
  const crew = JSON.stringify(DISPATCHER_PREFIX);
  const outcomes = "return rs.map((r, i) => ({ seat: seats[i], status: r.status, exit_code: r.value?.exit_code, tail: (r.value?.output ?? String(r.reason)).slice(-400) }));";
  const lines = command === "debate"
    ? [
      "Use one codemode call with Promise.allSettled for each round's subprocess seats. For single-round section A, use DIR as .crew/debates/<dir-name> and SUF as the empty string. For every multi-round section B round, including round one, use DIR as .crew/debates/<run-id> and SUF as -r<n> (round one is -r1). Await all calls and report compact outcomes:",
      "", "```js", `const CREW = ${crew};`,
      'const DIR = ".crew/debates/<dir-name-or-run-id>"; const SUF = "<\'\' or -rN>";',
      "const seats = [/* subprocess_seats */];",
      'const rs = await Promise.allSettled(seats.map((s) => tools.bash({ command: `${CREW} run ${s} -f "${DIR}/.prompt-${s}${SUF}.txt" --json -o "${DIR}/${s}${SUF}.json"` })));',
      outcomes, "```", "",
      "Each launched command must match the shared doc's run command for that section exactly.",
    ]
    : [
      "Use one codemode call to launch every entry in pending_subprocess_seats concurrently. Await every call with Promise.allSettled; do not set a timer or timeout. Return compact outcomes:",
      "", "```js", `const CREW = ${crew};`,
      "const seats = [/* pending_subprocess_seats */];",
      'const rs = await Promise.allSettled(seats.map((s) => tools.bash({ command: `${CREW} run ${s} --session-id <session-id> --run-id <run_id> --json` })));',
      outcomes, "```", "",
      "The run argv must match the shared recipe, including --session-id and --run-id.",
    ];
  return lines.join("\n");
}

function recipeFile(root, command, session) {
  const segment = session.replace(/[^A-Za-z0-9_-]/g, "") || "nosession";
  return join(root, ".crew", `pi-recipe-${command}-${segment}.md`);
}

// Recipes paste the root into double-quoted shell arguments, where these characters
// would expand or end the quote.
function shellSafeRoot(ctx) {
  const root = projectRoot(ctx);
  if (/["$`\\\n\r]/.test(root)) {
    throw new Error(`Crew cannot run from a project path containing a quote, $, backtick, backslash, or newline: ${JSON.stringify(root)}`);
  }
  return root;
}

export async function renderCommandDoc(command, argument, session, ctx, { codemode = false } = {}) {
  // The id is pasted into shell recipes and the codemode script unquoted.
  if (!/^[A-Za-z0-9_-]+$/.test(session)) {
    throw new Error(`Crew cannot run with a session id outside [A-Za-z0-9_-]: ${JSON.stringify(session)}`);
  }
  let doc = await readFile(join(PLUGIN_ROOT, "commands", `${command}.md`), "utf8");
  doc = doc.replace(/^---\s*\n[\s\S]*?\n---\s*\n/, "");
  const root = shellSafeRoot(ctx);
  const recipePath = recipeFile(root, command, session);
  let preamble = await readFile(join(RECIPES, "pi-host-preamble.md"), "utf8");
  preamble = preamble.split("{{DISPATCHER_PREFIX}}").join(DISPATCHER_PREFIX)
    .split("{{FANOUT}}").join(fanoutInstructions(command, codemode));
  const renderTokens = (text) => [
    ['"${CLAUDE_PLUGIN_ROOT}/crew"', DISPATCHER_PREFIX],
    ["${CLAUDE_PLUGIN_ROOT}", PLUGIN_ROOT],
    ["<session-id>", session],
    ["<project-root>", root],
    ["<recipe-path>", recipePath],
  ].reduce((out, [token, value]) => out.split(token).join(value), text);
  doc = inlineArgumentsOnce(renderTokens(omitTaskSeatSections(command, doc)), argument);
  const rendered = `${renderTokens(preamble).trim()}\n\n${doc.trim()}\n`;
  await mkdir(join(root, ".crew"), { recursive: true });
  await writeFile(recipePath, rendered, "utf8");
  return { text: rendered, recipePath };
}

async function recipeText(command, argument, session, ctx, options) {
  if (WORKFLOW_COMMANDS.has(command)) {
    return (await renderCommandDoc(command, argument, session, ctx, options)).text;
  }
  const recipe = (await readFile(join(RECIPES, `${command}.md`), "utf8"))
    .split("<project-root>").join(shellSafeRoot(ctx));
  return argument.trim() ? `${recipe}\n\nUser request (verbatim):\n${argument}\n` : recipe;
}

// Codemode lets one model turn launch every seat concurrently; activate it once
// when Pi has it but it is off.
function activateCodemode(pi, ctx) {
  const codemode = (pi.getAllTools?.() ?? []).some((tool) => tool?.name === "codemode");
  const active = pi.getActiveTools?.() ?? [];
  if (codemode && !active.includes("codemode")) {
    pi.setActiveTools([...active, "codemode"]);
    if (!codemodeNotified) {
      show(ctx, "Crew workflows activated Pi codemode for concurrent seat fan-out.");
      codemodeNotified = true;
    }
  }
  return codemode;
}

async function runCommand(command, rawArgs, ctx, pi) {
  if (ROLE_COMMANDS.has(command)) {
    const role = ROLE_COMMANDS.get(command);
    show(ctx, `Crew running ${role}...`);
    const result = await runRole(role, roleTask(command, rawArgs), ctx, ctx.signal);
    showResult(ctx, pi, result.summary || "Role completed.");
    return;
  }
  if (command === "init") {
    show(ctx, await invoke(commandInvocation(command, rawArgs), "", ctx));
    return;
  }
  if (command === "dispatch") {
    if (!parseCommandArguments(command, rawArgs).task.trim()) {
      throw new Error(USAGE.dispatch);
    }
    showResult(ctx, pi, await invoke(commandInvocation(command, rawArgs), "", ctx));
    return;
  }
  const session = ctx.sessionManager.getSessionId();
  if (command === "status") {
    const outputs = await Promise.all(["bl", "mt"].map((loop) =>
      invoke(["state", "show", loop, "--session-id", session], "", ctx)
        .catch((error) => `${loop}: ${error.message}`)));
    show(ctx, outputs.join("\n\n"));
    return;
  }
  if (command === "cancel-build" || command === "cancel-measure-twice") {
    try {
      show(ctx, await invoke(cancelInvocation(command, session), "", ctx));
    } finally {
      await shutdownCrewChildren();
    }
    return;
  }
  if (command === "crew-config") {
    // A static notice: show it directly rather than spend a model turn echoing it.
    show(ctx, await readFile(join(RECIPES, "crew-config.md"), "utf8"));
    return;
  }
  // The rest (workflows, save-context, restore-context, deepinit) run as a model turn.
  const codemode = WORKFLOW_COMMANDS.has(command) && activateCodemode(pi, ctx);
  pi.sendUserMessage(await recipeText(command, rawArgs, session, ctx, { codemode }), { deliverAs: "followUp" });
}

// This session's active loop, read straight from its state file. Both run hooks land
// here, so an unresolvable root (python3 below 3.11, say) warns once per cwd, not every run.
async function currentLoop(ctx, { includeDone = false } = {}) {
  const owner = ctx.sessionManager.getSessionId();
  let root;
  try {
    root = join(projectRoot(ctx), ".crew");
  } catch (error) {
    if (!rootFailuresShown.has(error.message)) {
      rootFailuresShown.add(error.message);
      show(ctx, `Crew loop enforcement is off: ${error.message}`, "warning");
    }
    return null;
  }
  for (const prefix of ["build-state", "measure-twice-state"]) {
    const path = join(root, `${prefix}-${owner}.json`);
    let state;
    try {
      state = JSON.parse(await readFile(path, "utf8"));
      if (!state || typeof state !== "object" || Array.isArray(state)) throw new Error("state must be an object");
    } catch (error) {
      if (error?.code !== "ENOENT") {
        show(ctx, `Crew enforcement may have lapsed: could not read loop state ${path}: ${error.message}`, "warning");
      }
      continue;
    }
    if (state.session_id === owner && Boolean(state.active)
        && (includeDone || state.phase !== "done")) return state;
  }
  return null;
}

function loopCommand(state) {
  return state.loop === "mt" ? "measure-twice" : "build";
}

function loopRecipe(ctx, state) {
  return recipeFile(projectRoot(ctx), loopCommand(state), ctx.sessionManager.getSessionId());
}

async function lifecycleStopDecision(state, ctx, timeoutMs = 15000) {
  // null, not undefined: undefined would take runCrew's default, the run's abort signal.
  const result = await runCrew(["lifecycle", "stop"], JSON.stringify(state), ctx, null, timeoutMs);
  surfaceStderr(result, ctx);
  return JSON.parse(formatResult(result));
}

export default function crewExtension(pi) {
  // Crew's own Pi children (seats, dispatch, roles) can load a globally installed
  // copy of this extension; it must add no commands, tools, or hooks there.
  if (process.env.CREW_DELEGATED_CHILD) return;
  for (const command of COMMANDS) {
    pi.registerCommand(`crew:${command}`, {
      description: command.startsWith("cancel-")
        ? "Cancel the loop and stop Crew children started by the extension; engine commands started through Pi's shell tool keep running until they finish or are interrupted."
        : `Crew ${command} workflow`,
      handler: async (rawArgs, ctx) => {
        try { await runCommand(command, rawArgs, ctx, pi); }
        catch (error) { show(ctx, `Crew ${command}: ${error.message}`, "error"); }
      },
    });
  }

  pi.registerTool({
    name: "crew_agent",
    label: "Crew role agent",
    description: "Run one isolated Crew role through the Python engine as a Pi or claude CLI child. Role children cannot delegate recursively.",
    parameters: Type.Object({
      role: Type.Union(AGENT_ROLES.map((role) => Type.Literal(role))),
      task: Type.String({ minLength: 1, description: "Task text passed to the child over stdin." }),
    }),
    async execute(_id, params, signal, _update, ctx) {
      const result = await runRole(params.role, params.task, ctx, signal);
      return { content: [{ type: "text", text: result.summary || "Role completed." }],
        details: { role: result.role, model: result.model, ok: result.ok } };
    },
  });

  pi.on("before_agent_start", async (_event, ctx) => {
    const state = await currentLoop(ctx);
    if (!state) return;
    const session = ctx.sessionManager.getSessionId();
    // A new run means the human answered, so the loop stops waiting on them.
    if (state.awaiting_input === true) {
      try {
        await invoke(["state", "await", loopCommand(state), "--clear",
          "--session-id", session], "", ctx);
      } catch (error) {
        show(ctx, `Crew could not resume the human-waiting loop: ${error.message}`, "warning");
      }
    }
    const loopContext = `${loopCommand(state)}\0${state.phase || "drafting"}\0${state.started_at || state.run_id || ""}`;
    if (injectedLoopContext.get(session) === loopContext) return;
    injectedLoopContext.set(session, loopContext);
    return { message: { customType: "crew-loop-context", content:
      `Crew ${loopCommand(state)} loop is active in phase ${state.phase || "drafting"}. Continue the existing workflow; completion is controlled by Crew's Python engine. Re-read ${loopRecipe(ctx, state)} if you no longer have the workflow steps.`,
      display: true } };
  });

  // A completed run counts as one Stop fire. Crew only ever adds a continuation;
  // it never cancels one another handler or Pi proposed. Pi replaces the entries
  // with each handler's returned list, so Crew appends to the ones it was given.
  pi.on("agent_before_settle", async (event, ctx) => {
    if (event.outcome !== "completed") return;
    try {
      const state = await currentLoop(ctx, { includeDone: true });
      if (!state) return;
      const decision = await lifecycleStopDecision(state, ctx);
      if (decision.action === "continue") {
        return { entries: [...(event.entries ?? []), { type: "custom_message", customType: "crew-continuation",
          content: `Continue the active Crew workflow. Follow its current phase and use shared Crew engine commands. Re-read ${loopRecipe(ctx, state)} if you no longer have the workflow steps.`,
          display: true }], continue: true };
      }
      if (decision.action === "deactivate") {
        show(ctx, `Crew stopped because ${decision.reason}. This work was NOT approved by the panel.`, "warning");
      } else if (decision.action !== "allow" && decision.action !== "completed") {
        throw new Error(decision.error || `unexpected lifecycle action: ${decision.action}`);
      }
    } catch (error) {
      show(ctx, `Crew persistence enforcement lapsed: ${error.message}`, "warning");
    }
  });

  pi.on("session_shutdown", async () => { await shutdownCrewChildren(); });
}
