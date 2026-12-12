// Runs the crew dispatcher for the Pi extension: one process group per call, so
// cancel, abort and session shutdown can reap the engine and the provider under it.
import { execFileSync, spawn } from "node:child_process";
import { once } from "node:events";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export const CREW = resolve(dirname(fileURLToPath(import.meta.url)), "..", "crew");
const DISPATCHER_REAP_GRACE_MS = 15000;
const activeChildren = new Set();
// Holds the root or the Error that resolving it raised. Never invalidated: a `.crew`
// or repo created mid-session, or a fixed python3, is picked up after a Pi restart.
const projectRoots = new Map();

export function projectRoot(ctx) {
  const start = resolve(ctx.cwd);
  if (!projectRoots.has(start)) {
    // One rule, in Python (scripts/pi_context.py), so recipe paths and engine paths agree.
    let root;
    try {
      root = execFileSync(CREW, ["pi-root", start], { cwd: start, encoding: "utf8",
        stdio: ["ignore", "pipe", "pipe"] }).trim()
        || new Error(`crew could not resolve the project root for ${start}`);
    } catch (error) {
      root = new Error(`crew could not resolve the project root for ${start}: ${String(error.stderr || error.message).trim()}`);
    }
    projectRoots.set(start, root);
  }
  const root = projectRoots.get(start);
  if (root instanceof Error) throw root;
  return root;
}

function signalGroup(child, signal) {
  if (!child.pid) return;
  try { process.kill(-child.pid, signal); } catch {}
}

function exited(child) {
  return child.exitCode !== null || child.signalCode !== null;
}

// TERM every running crew group, then KILL whatever outlives the grace period.
export async function shutdownCrewChildren() {
  const children = [...activeChildren];
  for (const child of children) signalGroup(child, "SIGTERM");
  await Promise.all(children.map(async (child) => {
    let timer;
    await Promise.race([
      exited(child) ? Promise.resolve() : once(child, "close"),
      new Promise((done) => { timer = setTimeout(done, DISPATCHER_REAP_GRACE_MS); timer.unref(); }),
    ]);
    clearTimeout(timer);
    if (!exited(child)) {
      signalGroup(child, "SIGKILL");
      await Promise.race([once(child, "close"), new Promise((done) => setTimeout(done, 1000))]);
    }
  }));
}

export function piModel(ctx) {
  const model = ctx.model;
  return model ? `${model.provider}/${model.id}` : "";
}

export function runCrew(args, input, ctx, signal = ctx.signal, timeoutMs = 0) {
  return new Promise((resolveResult, reject) => {
    const root = projectRoot(ctx);
    const env = { ...process.env, CREW_HOST: "pi",
      CLAUDE_SESSION_ID: ctx.sessionManager.getSessionId(), CLAUDE_PROJECT_DIR: root };
    // Identity inherited from an outer host would otherwise outrank this session's.
    for (const key of ["CLAUDE_WORKING_DIRECTORY", "PI_SESSION_ID", "PI_CODING_AGENT_SESSION_ID",
      "CODEX_SESSION_ID"]) delete env[key];
    const child = spawn(CREW, args, { cwd: root, env, shell: false,
      stdio: ["pipe", "pipe", "pipe"], detached: true });
    activeChildren.add(child);
    let stdout = "";
    let stderr = "";
    let escalationTimer;
    let timeoutTimer;
    let timedOut = false;
    child.stdout.setEncoding("utf8").on("data", (chunk) => { stdout += chunk; });
    child.stderr.setEncoding("utf8").on("data", (chunk) => { stderr += chunk; });
    // An engine that exits before reading all of stdin must keep its own diagnostics.
    child.stdin.on("error", (error) => {
      if (error.code !== "EPIPE") stderr += `${stderr ? "\n" : ""}${error.message}`;
    });
    const terminate = (graceMs = DISPATCHER_REAP_GRACE_MS) => {
      signalGroup(child, "SIGTERM");
      // One escalation per child: a second timer would outlive finish() and could KILL a reused pgid.
      if (escalationTimer) return;
      escalationTimer = setTimeout(() => signalGroup(child, "SIGKILL"), graceMs);
      escalationTimer.unref();
    };
    // The wrapper keeps the abort Event from landing in graceMs.
    const onAbort = () => terminate();
    signal?.addEventListener("abort", onAbort, { once: true });
    if (timeoutMs > 0) {
      timeoutTimer = setTimeout(() => { timedOut = true; terminate(1000); }, timeoutMs);
    }
    if (signal?.aborted) terminate();
    const finish = () => {
      signal?.removeEventListener("abort", onAbort);
      activeChildren.delete(child);
      clearTimeout(escalationTimer);
      clearTimeout(timeoutTimer);
    };
    child.on("error", (error) => { finish(); reject(error); });
    child.on("close", (code, childSignal) => {
      finish();
      if (timedOut) reject(new Error(`crew command timed out after ${timeoutMs}ms`));
      else resolveResult({ code: code ?? 1, signal: childSignal, stdout, stderr });
    });
    child.stdin.end(input || "", "utf8");
  });
}

// stdout on success; on failure, the engine's JSON `error` when it printed one.
export function formatResult(result) {
  const output = result.stdout.trim();
  const error = result.stderr.trim();
  if (result.code !== 0) {
    let message;
    try {
      const payload = JSON.parse(output);
      if (typeof payload.error === "string" && payload.error) message = payload.error;
    } catch {}
    throw new Error(message || error || output || `crew exited ${result.code}`);
  }
  return output || error || "Crew completed without textual output.";
}
