// Leading-option parsing for the Pi commands that call the engine directly. The
// workflow commands pass their arguments through whole: the shared docs parse them.
const VALUE_OPTIONS = { dispatch: new Set(["--seat", "--model", "--timeout"]) };
const BOOLEAN_OPTIONS = { init: new Set(["--repo"]) };
export const USAGE = {
  dispatch: "usage: /crew:dispatch [--seat <name>] [--model <model>] [--timeout <seconds>] <task>",
  init: "usage: /crew:init [--repo]",
};

// One shell-like token: quotes group, a backslash escapes outside single quotes.
function readToken(text, start) {
  let value = "";
  let quote = null;
  let escaped = false;
  let index = start;
  for (; index < text.length; index += 1) {
    const char = text[index];
    if (escaped) { value += char; escaped = false; continue; }
    if (char === "\\" && quote !== "'") { escaped = true; continue; }
    if (quote) {
      if (char === quote) quote = null;
      else value += char;
      continue;
    }
    if (char === "'" || char === '"') { quote = char; continue; }
    if (/\s/.test(char)) break;
    value += char;
  }
  if (quote || escaped) throw new Error("unterminated quote or escape in leading option");
  return { value, end: index };
}

// Known leading options are collected (a value option also as `--name=value`); any
// other leading `--option` is a usage error. The first other token starts the task
// text, which is kept verbatim.
export function parseCommandArguments(command, raw = "") {
  const valueOptions = VALUE_OPTIONS[command] || new Set();
  const booleanOptions = BOOLEAN_OPTIONS[command] || new Set();
  const options = [];
  let index = 0;
  while (index < raw.length) {
    while (index < raw.length && /\s/.test(raw[index])) index += 1;
    if (index >= raw.length || raw[index] !== "-") break;
    const flag = readToken(raw, index);
    if (flag.value === "--") { index = flag.end; break; }
    const eq = flag.value.indexOf("=");
    const name = eq > 0 && valueOptions.has(flag.value.slice(0, eq)) ? flag.value.slice(0, eq) : flag.value;
    if (!valueOptions.has(name) && !booleanOptions.has(name)) {
      if (name.startsWith("--")) throw new Error(`unknown option ${name}; ${USAGE[command]}`);
      break;
    }
    options.push(name);
    index = flag.end;
    if (booleanOptions.has(name)) continue;
    if (name !== flag.value) {
      const value = flag.value.slice(eq + 1);
      if (!value) throw new Error(`${name} requires a value`);
      options.push(value);
      continue;
    }
    while (index < raw.length && /\s/.test(raw[index])) index += 1;
    if (index >= raw.length) throw new Error(`${flag.value} requires a value`);
    const argument = readToken(raw, index);
    if (!argument.value) throw new Error(`${flag.value} requires a value`);
    options.push(argument.value);
    index = argument.end;
  }
  if (command === "init" && raw.slice(index).trim()) {
    throw new Error(USAGE.init);
  }
  return { options, task: raw.slice(index).trimStart() };
}

export function cancelInvocation(command, session) {
  const loop = command === "cancel-build" ? "bl" : "mt";
  return ["state", "deactivate", loop, "--cancel", "--reason", "Cancelled from Pi",
    "--session-id", session];
}

export function commandInvocation(command, raw = "") {
  const { options, task } = parseCommandArguments(command, raw);
  if (command === "init") return ["scaffold-config", ...options];
  return ["dispatch", ...options, "--", task];
}
