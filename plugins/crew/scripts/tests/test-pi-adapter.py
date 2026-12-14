#!/usr/bin/env python3
"""Tests for crew on a Pi host: host detection, the provider child env, the Pi
harness config file, the dispatcher's Pi bash identity and project root, the
engine bridges (`agent-run`, `lifecycle stop`), swab's Pi recipe files, and the
Pi extension under `plugins/crew/pi/` (run with node).

Run from project root: python3 plugins/crew/scripts/tests/test-pi-adapter.py

Stdlib-only, same check/log style as the other suites; exits nonzero on failure.
Every dispatcher run gets a temp HOME and an explicit host, so neither the
user's config files nor the calling shell's host identity leak in. Never runs
``pi`` itself: a fake ``pi`` on PATH stands in.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

GREEN = "\033[0;32m"
RED = "\033[0;31m"
YELLOW = "\033[0;33m"
NC = "\033[0m"

PASS_COUNT = 0
FAIL_COUNT = 0

# test lives at plugins/crew/scripts/tests/: scripts/ is parents[1].
SCRIPT_DIR = Path(__file__).resolve().parents[1]
CREW = SCRIPT_DIR.parent / "crew"
sys.path.insert(0, str(SCRIPT_DIR))

import host_detect  # noqa: E402
import host_policy  # noqa: E402
import pi_context  # noqa: E402
from multiagent import channels, config  # noqa: E402
from multiagent.child_env import clean_child_env  # noqa: E402

EXTENSION = CREW.parent / "pi" / "index.js"
ENGINE_JS = CREW.parent / "pi" / "engine.js"


def _resolve_node():
    """The real node binary. An asdf shim resolves versions through $HOME, so it
    is resolved here, before any test swaps HOME for a temp dir."""
    node = shutil.which("node")
    asdf = shutil.which("asdf")
    if node and asdf:
        found = subprocess.run([asdf, "which", "node"], capture_output=True, text=True)
        if found.returncode == 0 and found.stdout.strip():
            node = found.stdout.strip()
    return node


NODE = _resolve_node()

# Names that would make a dispatcher run detect or map a host on their own.
_HOST_IDENTITY = ("PI_SESSION_ID", "PI_CODING_AGENT", "CLAUDE_SESSION_ID",
                  "CLAUDE_PROJECT_DIR", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT",
                  "CODEX_THREAD_ID", "CODEX_SANDBOX_NETWORK_DISABLED", "CREW_HOST",
                  "CLAUDE_WORKING_DIRECTORY")


def log_pass(name: str) -> None:
    global PASS_COUNT
    print(f"{GREEN}✓ PASS{NC}: {name}")
    PASS_COUNT += 1


def log_fail(name: str, expected: str, got: str) -> None:
    global FAIL_COUNT
    print(f"{RED}✗ FAIL{NC}: {name}")
    print(f"  Expected: {expected}")
    print(f"  Got: {got}")
    FAIL_COUNT += 1


def log_section(name: str) -> None:
    print()
    print(f"{YELLOW}=== {name} ==={NC}")


def check(name: str, cond: bool, expected: str = "", got: str = "") -> None:
    if cond:
        log_pass(name)
    else:
        log_fail(name, expected, got)


def base_env(home: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _HOST_IDENTITY}
    env.update({"HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1"})
    return env


def run_crew(args, *, env, cwd, stdin=None):
    # sys.executable, not the shebang: a PATH python3 shim may not survive a temp HOME.
    return subprocess.run([sys.executable, str(CREW), *args], text=True, input=stdin,
                          capture_output=True, env=env, cwd=cwd, timeout=60)


def git_init(path: Path, env: dict) -> None:
    subprocess.run(["git", "init", "-q"], cwd=path, env=env, check=True)


def git_commit_empty(path: Path, env: dict) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-q", "--allow-empty", "-m", "init"],
                   cwd=path, env=env, check=True)


# A fake `pi` that records its argv, stdin, cwd, appended system prompt and the
# two crew env names into $PI_LOG, commits in $PI_COMMIT_REPO when set, and
# prints a result. With $PI_HANG_DIR it writes `ready` there and runs until a
# SIGTERM, which it records as `term`.
_FAKE_PI = """\
import json, os, signal, subprocess, sys, time
argv = sys.argv[1:]
system_prompt = ""
if "--append-system-prompt" in argv:
    with open(argv[argv.index("--append-system-prompt") + 1], encoding="utf-8") as fh:
        system_prompt = fh.read()
record = {"argv": argv, "stdin": sys.stdin.read(), "cwd": os.getcwd(),
          "system_prompt": system_prompt,
          "delegated": os.environ.get("CREW_DELEGATED_CHILD"),
          "host": os.environ.get("CREW_HOST")}
with open(os.environ["PI_LOG"], "w", encoding="utf-8") as fh:
    json.dump(record, fh)
repo = os.environ.get("PI_COMMIT_REPO")
if repo:
    with open(os.path.join(repo, "by-pi.txt"), "w") as fh:
        fh.write("x")
    subprocess.run(["git", "add", "by-pi.txt"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-q", "-m", "by pi"], cwd=repo, check=True)
hang = os.environ.get("PI_HANG_DIR")
if hang:
    def on_term(*_):
        open(os.path.join(hang, "term"), "w").close()
        sys.exit(0)
    signal.signal(signal.SIGTERM, on_term)
    open(os.path.join(hang, "ready"), "w").close()
    # Bounded, so a failed test cannot leave this running for the role's timeout.
    for _ in range(120):
        time.sleep(1)
    sys.exit(1)
print("fake role result")
"""

# A fake `claude` that records its argv, stdin, cwd and the two crew env names
# into $CLAUDE_LOG and prints a result, so no test reaches the real, billing CLI.
_FAKE_CLAUDE = """\
import json, os, sys
record = {"argv": sys.argv[1:], "stdin": sys.stdin.read(), "cwd": os.getcwd(),
          "delegated": os.environ.get("CREW_DELEGATED_CHILD"),
          "host": os.environ.get("CREW_HOST")}
with open(os.environ["CLAUDE_LOG"], "w", encoding="utf-8") as fh:
    json.dump(record, fh)
print("fake claude result")
"""

PI_MODEL = "provider/model-id"


def pi_sandbox(td: str):
    """``(env, project, log)``: an isolated HOME and project, fake ``pi`` and
    ``claude`` first on PATH (the claude record lands at ``env["CLAUDE_LOG"]``),
    and CREW_HOST=pi."""
    root = Path(td)
    home, project, bin_dir = root / "home", root / "project", root / "bin"
    for d in (home, project, bin_dir):
        d.mkdir()
    for name, source in (("pi", _FAKE_PI), ("claude", _FAKE_CLAUDE)):
        fake = bin_dir / name
        fake.write_text(f"#!{sys.executable}\n" + source, encoding="utf-8")
        fake.chmod(0o755)
    log = root / "pi-log.json"
    env = base_env(home)
    env.pop("CREW_DELEGATED_CHILD", None)
    env.update({"PATH": str(bin_dir) + os.pathsep + env.get("PATH", os.defpath),
                "CREW_HOST": "pi", "CLAUDE_PROJECT_DIR": str(project),
                "PI_LOG": str(log), "CLAUDE_LOG": str(root / "claude-log.json")})
    for name in ("pi", "claude"):
        # A fake PATH would skip (a noexec temp dir) must fail here, not bill.
        assert shutil.which(name, path=env["PATH"]) == str(bin_dir / name), name
    return env, project, log


def read_log(log: Path):
    return json.loads(log.read_text(encoding="utf-8")) if log.exists() else None


def one_json(stdout: str):
    """The single JSON object stdout must be, or None when it is anything else."""
    try:
        value = json.loads(stdout)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


# ---------------------------------------------------------------------------


def test_host_precedence():
    log_section("host detection: Pi > Codex > Cursor > Claude")
    warnings = []

    def detect(env):
        return host_policy.detect_host(env, lambda key, msg: warnings.append(msg))

    marker = host_policy.PI_HOST_MARKERS[0]
    all_markers = {marker: "true", "CODEX_THREAD_ID": "1", "CLAUDECODE": "1"}
    check("a Pi marker beats Codex and Claude markers",
          detect(all_markers) == "pi", "pi", detect(all_markers))
    check("an empty Pi marker counts as absent",
          detect({**all_markers, marker: ""}) == "codex",
          "codex", detect({**all_markers, marker: ""}))
    check("CREW_HOST=PI is case-insensitive",
          detect({"CREW_HOST": "PI"}) == "pi", "pi", detect({"CREW_HOST": "PI"}))
    check("an explicit CREW_HOST beats the Pi marker",
          detect({"CREW_HOST": "claude", marker: "true"}) == "claude",
          "claude", detect({"CREW_HOST": "claude", marker: "true"}))
    check("no warning for a valid override", warnings == [], "[]", repr(warnings))
    check("Pi has no native channel, so every seat runs external",
          channels.native_channel("pi") is None,
          "None", repr(channels.native_channel("pi")))

    with mock.patch.dict(os.environ, all_markers, clear=True):
        both = (host_detect.detect_host(), channels.current_host())
    check("hook-side and engine-side detection agree on a Pi env",
          both == ("pi", "pi"), "('pi', 'pi')", repr(both))


def test_child_env_strips_pi_names():
    log_section("provider child env: Pi identity scrubbed")
    pi_names = ("PI_CODING_AGENT", "PI_SESSION_ID", "PI_SESSION_FILE",
                "PI_CODING_AGENT_SESSION_ID", "CREW_DELEGATED_CHILD")
    outer = {name: "outer" for name in pi_names}
    outer["OPENAI_API_KEY"] = "sk-test"
    with mock.patch.dict(os.environ, outer):
        env = clean_child_env()
    leaked = [name for name in pi_names if name in env]
    check("clean_child_env drops every Pi name and keeps PATH and billing vars",
          not leaked and env.get("OPENAI_API_KEY") == "sk-test"
          and env.get("PATH") == os.environ.get("PATH"),
          "no Pi names; PATH and OPENAI_API_KEY kept", f"leaked={leaked}")


def test_pi_harness_config_path():
    log_section("config: the Pi harness file")
    with tempfile.TemporaryDirectory() as td:
        home = Path(td) / "home"
        project = Path(td) / "project"
        (home / ".pi").mkdir(parents=True)
        project.mkdir()
        (home / ".pi" / "crew-config.toml").write_text('default_panel = "lite"\n')
        env = {"HOME": str(home), "CLAUDE_PROJECT_DIR": str(project), "CREW_HOST": "pi"}
        config._reset_cache_for_tests()
        try:
            with mock.patch.dict(os.environ, env):
                path = config.harness_config_path("pi")
                layers = [(layer.name, layer.path, layer.loaded)
                          for layer in config.raw_layers()]
                panel = config.default_panel()
        finally:
            config._reset_cache_for_tests()
    expected = home / ".pi" / "crew-config.toml"
    check("harness_config_path('pi') is ~/.pi/crew-config.toml",
          path == expected, str(expected), str(path))
    check("CREW_HOST=pi reads layers project, pi, shared, and the pi file loads",
          [name for name, _, _ in layers] == ["project", "pi", "shared"]
          and layers[1][1:] == (expected, True) and panel == "lite",
          "project/pi/shared, pi loaded, default_panel lite", f"{layers} panel={panel}")


def test_apply_bash_context_no_ops():
    log_section("apply_bash_context: a no-op outside Pi's bash tool")
    base = {"CLAUDE_SESSION_ID": "outer", "CLAUDE_PROJECT_DIR": "/outer/root",
            "CODEX_SESSION_ID": "codex-sid", "PATH": "/bin"}
    cases = (
        ("no PI_SESSION_ID", dict(base)),
        ("whitespace-only PI_SESSION_ID", {**base, "PI_SESSION_ID": "  "}),
        ("PI_SESSION_ID with CREW_HOST=codex", {**base, "PI_SESSION_ID": "pi-sid",
                                                "CREW_HOST": "codex"}),
    )
    for label, env in cases:
        before = dict(env)
        pi_context.apply_bash_context(env)
        check(f"{label}: env is unchanged", env == before, repr(before), repr(env))


def test_apply_bash_context_maps_identity():
    log_section("apply_bash_context: Pi session maps to crew identity")
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td) / "repo"
        nested = repo / "src"
        nested.mkdir(parents=True)
        (repo / ".crew").mkdir()
        env = {"PI_SESSION_ID": "pi-sid", "CLAUDE_SESSION_ID": "outer",
               "CLAUDE_WORKING_DIRECTORY": "/outer", "CODEX_SESSION_ID": "codex-sid",
               "PI_CODING_AGENT_SESSION_ID": "old", "PATH": "/bin"}
        with mock.patch.dict(os.environ, {"PWD": str(nested)}), \
                mock.patch("os.getcwd", lambda: str(nested)):
            pi_context.apply_bash_context(env)
    expected = {"CREW_HOST": "pi", "CLAUDE_SESSION_ID": "pi-sid",
                "CLAUDE_PROJECT_DIR": str(repo), "PATH": "/bin"}
    check("session, host and root mapped; foreign identity dropped; no extra names",
          env == expected, repr(expected), repr(env))


def test_project_root():
    log_section("crew pi-root: the project root rule")
    with tempfile.TemporaryDirectory() as td:
        home = Path(td) / "home"
        home.mkdir()
        env = base_env(home)

        mono = Path(td) / "monorepo"
        app = mono / "packages" / "app"
        (mono / ".crew").mkdir(parents=True)
        (app / ".crew").mkdir(parents=True)
        (app / "src").mkdir()
        git_init(mono, env)
        got = [run_crew(["pi-root", str(d)], env=env, cwd=td) for d in (app / "src", mono)]
        roots = [Path(r.stdout.strip()).resolve() for r in got]
        check("the nearest .crew wins over the git top",
              all(r.returncode == 0 for r in got)
              and roots == [app.resolve(), mono.resolve()],
              repr([app.resolve(), mono.resolve()]),
              repr(roots) + "".join(r.stderr for r in got))

        (home / ".crew").mkdir()
        repo = home / "new-repo"
        (repo / "src").mkdir(parents=True)
        git_init(repo, env)
        plain = home / "scratch" / "deep"
        plain.mkdir(parents=True)
        got = [run_crew(["pi-root", str(d)], env=env, cwd=td) for d in (repo / "src", plain)]
        roots = [Path(r.stdout.strip()).resolve() for r in got]
        check("a .crew above the repo, or above a non-git dir under HOME, is ignored",
              all(r.returncode == 0 for r in got)
              and roots == [repo.resolve(), plain.resolve()],
              repr([repo.resolve(), plain.resolve()]),
              repr(roots) + "".join(r.stderr for r in got))

        # A symlinked cwd into a repo subdir must not climb its logical parents
        # out of the repo onto an unrelated .crew; the git top keeps the caller's
        # spelling when no .crew is found.
        outside = Path(td) / "outside"
        (outside / ".crew").mkdir(parents=True)
        link = outside / "link"
        link.symlink_to(repo / "src")
        top_link = outside / "toplink"
        top_link.symlink_to(repo)
        pkg = repo / "pkg"
        (pkg / ".crew").mkdir(parents=True)
        (pkg / "src").mkdir()
        pkg_link = outside / "pkglink"
        pkg_link.symlink_to(pkg / "src")
        got = [run_crew(["pi-root", str(d)], env=env, cwd=td)
               for d in (link, top_link, pkg_link)]
        roots = [r.stdout.strip() for r in got]
        check("a symlinked cwd stays in its repo, finds a nested .crew, and the git top "
              "keeps the logical spelling",
              all(r.returncode == 0 for r in got)
              and Path(roots[0]).resolve() == repo.resolve()
              and roots[1] == str(top_link)
              and Path(roots[2]).resolve() == pkg.resolve(),
              repr([repo.resolve(), str(top_link), pkg.resolve()]),
              repr(roots) + "".join(r.stderr for r in got))


def test_dispatcher_takes_pi_bash_identity_and_root_without_a_prefix():
    log_section("dispatcher: Pi bash identity and root without a prefix")
    with tempfile.TemporaryDirectory() as td:
        home = Path(td) / "home"
        home.mkdir()
        repo = Path(td) / "bash-repo"
        nested = repo / "src" / "deep"
        nested.mkdir(parents=True)
        (repo / ".crew").mkdir()
        decoy = Path(td) / "decoy"
        decoy.mkdir()
        env = base_env(home)
        git_init(repo, env)
        env.update({"PI_SESSION_ID": "pi-sid", "CLAUDE_SESSION_ID": "outer-claude",
                    "CLAUDE_PROJECT_DIR": str(decoy), "PWD": str(nested)})
        init = ["state", "init", "bl", "--prompt", "x"]

        result = run_crew(init, env=env, cwd=nested)
        check("from Pi's bash: state lands under the .crew root, named by the Pi session",
              result.returncode == 0
              and (repo / ".crew" / "build-state-pi-sid.json").is_file()
              and not (decoy / ".crew").exists()
              and not (repo / ".crew" / "build-state-outer-claude.json").exists(),
              "repo/.crew/build-state-pi-sid.json only", result.stderr)

        # Outside Pi's bash tool (no PI_SESSION_ID) nothing changes.
        no_pi = {k: v for k, v in env.items() if k != "PI_SESSION_ID"}
        no_pi["CREW_HOST"] = "claude"
        result = run_crew(init, env=no_pi, cwd=nested)
        check("without PI_SESSION_ID the inherited session and project dir are used",
              result.returncode == 0
              and (decoy / ".crew" / "build-state-outer-claude.json").is_file(),
              "decoy/.crew/build-state-outer-claude.json", result.stderr)

        # An explicit non-Pi host override wins over PI_SESSION_ID.
        overridden = {**no_pi, "PI_SESSION_ID": "pi-sid-2", "CLAUDE_SESSION_ID": "outer-2"}
        result = run_crew(init, env=overridden, cwd=nested)
        check("a non-pi CREW_HOST wins over PI_SESSION_ID",
              result.returncode == 0
              and (decoy / ".crew" / "build-state-outer-2.json").is_file()
              and not (repo / ".crew" / "build-state-pi-sid-2.json").exists(),
              "decoy/.crew/build-state-outer-2.json only", result.stderr)


def test_agent_run_role_via_stdin():
    log_section("agent-run: a role runs as an isolated pi child")
    with tempfile.TemporaryDirectory() as td:
        env, project, log = pi_sandbox(td)
        task = "keep this task exact; $HOME `x`\nsecond line"
        result = run_crew(["agent-run", "executor", "--parent-model", PI_MODEL,
                           "--parent-thinking", "low", "--json"],
                          env=env, cwd=project, stdin=task)
        payload = one_json(result.stdout)
        rec = read_log(log)
        prompt_path = rec and rec["argv"][rec["argv"].index("--append-system-prompt") + 1]
    check("executor exits 0 with ok, the inherited model and the child's output",
          result.returncode == 0 and payload is not None and payload["ok"] is True
          and payload["model"] == PI_MODEL and payload["summary"] == "fake role result",
          "exit 0, ok, model, summary", result.stdout + result.stderr)
    check("the task rides on stdin byte for byte", rec is not None and rec["stdin"] == task,
          repr(task), repr(rec and rec["stdin"]))
    expected = ["-p", "--no-session", "--no-approve", "--no-mcp", "--no-extensions",
                "--model", PI_MODEL, "--thinking", "low",
                "--tools", "read,grep,find,write,edit,bash", "--append-system-prompt"]
    check("argv: restricted, the role's tool allowlist, its system prompt file",
          rec is not None and rec["argv"][:-1] == expected, repr(expected),
          repr(rec and rec["argv"]))
    check("the system prompt is the executor file's body plus the Pi and guard notes, then removed",
          rec is not None and "# Executor Agent" in rec["system_prompt"]
          and "You run as a Pi CLI child" in rec["system_prompt"]
          and "UNCOMMITTED and UNSTAGED" in rec["system_prompt"]
          and "name: executor" not in rec["system_prompt"]
          and not Path(prompt_path).exists(),
          "body + note, temp file gone", repr(rec and rec["system_prompt"][:120]))
    check("a role child runs in the work tree with CREW_HOST=pi and the delegated marker",
          rec is not None and rec["host"] == "pi" and rec["delegated"] == "1"
          and os.path.realpath(rec["cwd"]) == os.path.realpath(project),
          "host=pi delegated=1 cwd=project", repr(rec and (rec["host"], rec["delegated"])))


def test_agent_run_models():
    log_section("agent-run: model resolution and the claude route")
    with tempfile.TemporaryDirectory() as td:
        env, project, log = pi_sandbox(td)
        claude_log = Path(env["CLAUDE_LOG"])

        def agent_run(role, *flags, run_env=None):
            """One run with both logs cleared first: ``(result, payload, claude record)``."""
            log.unlink(missing_ok=True)
            claude_log.unlink(missing_ok=True)
            result = run_crew(["agent-run", role, *flags, "--json"], env=run_env or env,
                              cwd=project, stdin="task")
            return result, one_json(result.stdout) or {}, read_log(claude_log)

        def value(argv, flag):
            return argv[argv.index(flag) + 1] if flag in argv[:-1] else None

        reader, payload, rec = agent_run("reader", "--parent-thinking", "low")
        argv = rec["argv"] if rec else []
        expected = ["-p", "--restricted", "--no-session-persistence", "--model", "sonnet",
                    "--tools", "Read,Grep,Glob,WebSearch,WebFetch,Bash",
                    "--permission-mode", "manual", "--strict-mcp-config",
                    "--allowedTools", "Read,Grep,Glob,WebSearch,WebFetch",
                    "--append-system-prompt"]
        check("a role pinned to a Claude alias runs a restricted claude child at that alias, "
              "with no thinking flag",
              reader.returncode == 0 and payload.get("ok") is True
              and payload.get("model") == "sonnet"
              and payload.get("summary") == "fake claude result" and argv[:-1] == expected,
              repr(expected), repr(argv) + reader.stdout + reader.stderr)
        check("its system prompt is the reader body plus the claude note, not the Pi note",
              bool(argv) and "# Reader" in argv[-1]
              and "You run as a restricted claude CLI child" in argv[-1]
              and "UNCOMMITTED and UNSTAGED" in argv[-1]
              and "Pi CLI child" not in argv[-1] and "name: reader" not in argv[-1],
              "body + claude note + guard note", repr(argv[-1:])[:200])
        check("the task rides on stdin; the child has the marker, no host, the project cwd; "
              "no pi run",
              rec is not None and rec["stdin"] == "task" and rec["delegated"] == "1"
              and rec["host"] is None
              and os.path.realpath(rec["cwd"]) == os.path.realpath(project)
              and not log.exists(),
              "stdin task, delegated 1, host None, cwd project, no pi log", repr(rec))

        scribe, _, rec = agent_run("scribe")
        scribe_argv = rec["argv"] if rec else []
        formatter, _, rec = agent_run("formatter")
        formatter_argv = rec["argv"] if rec else []
        check("haiku roles: scribe and formatter run at haiku with their own tools",
              scribe.returncode == 0 and formatter.returncode == 0
              and value(scribe_argv, "--model") == "haiku"
              and value(scribe_argv, "--tools") == "Write"
              and value(scribe_argv, "--allowedTools") == "Write"
              and value(formatter_argv, "--model") == "haiku"
              and value(formatter_argv, "--tools") == "Read",
              "haiku, Write/Write; haiku, Read", repr((scribe_argv, formatter_argv)))

        empty = Path(td) / "empty"
        empty.mkdir()
        missing, payload, rec = agent_run("reader", run_env={**env, "PATH": str(empty)})
        err = payload.get("error", "")
        check("a pinned role with no claude on PATH exits 2 naming the role and the claude CLI",
              missing.returncode == 2 and "'reader'" in err and "claude CLI" in err
              and rec is None and not log.exists(),
              "exit 2, error names reader and the claude CLI, nothing run",
              missing.stdout + missing.stderr)

        inherit, payload, _ = agent_run("advisor")
        check("an inherit role with no --parent-model exits 2",
              inherit.returncode == 2 and "--parent-model" in payload.get("error", ""),
              "exit 2 naming --parent-model", inherit.stdout + inherit.stderr)
        aliased, payload, rec = agent_run("advisor", "--parent-model", "sonnet")
        err = payload.get("error", "")
        check("an inherited bare alias exits 2: the parent model must be a Pi provider/model-id",
              aliased.returncode == 2 and "'sonnet'" in err and "provider/model-id" in err
              and rec is None and not log.exists(),
              "exit 2, error names sonnet and provider/model-id, nothing run",
              aliased.stdout + aliased.stderr)

        advisor, _, rec = agent_run("advisor", "--parent-model", PI_MODEL)
        pi_rec = read_log(log)
        argv = pi_rec["argv"] if pi_rec else []
        check("a web role keeps extensions (they provide the web tools) but not MCP, "
              "with its frontmatter tools and CREW_HOST=pi",
              advisor.returncode == 0 and rec is None
              and "--no-extensions" not in argv and "--no-mcp" in argv
              and value(argv, "--tools") == "read,grep,find,web_search,web_fetch,write,bash"
              and pi_rec["host"] == "pi",
              "no --no-extensions, --no-mcp, advisor tools, host pi", repr(argv))

        git_init(project, env)
        git_commit_empty(project, env)
        (project / ".crew").mkdir()
        (project / ".crew" / "config.toml").write_text(
            '[pi.models]\nsonnet = "x/y"\n', encoding="utf-8")
        writer, payload, rec = agent_run("document-writer")
        argv = rec["argv"] if rec else []
        check("a leftover Pi model table is ignored, and the guard wraps a claude role",
              writer.returncode == 0 and value(argv, "--model") == "sonnet"
              and payload.get("head_before") is not None
              and payload.get("guard_warnings") == []
              and "crew config:" not in writer.stderr,
              "exit 0, --model sonnet, head_before set, no warnings, no config warn",
              writer.stdout + writer.stderr)


def test_agent_run_git_guard():
    log_section("agent-run: the git guard")
    with tempfile.TemporaryDirectory() as td:
        env, project, log = pi_sandbox(td)
        git_init(project, env)
        git_commit_empty(project, env)
        result = run_crew(["agent-run", "executor", "--parent-model", PI_MODEL, "--json"],
                          env={**env, "PI_COMMIT_REPO": str(project)}, cwd=project,
                          stdin="commit this")
        payload = one_json(result.stdout) or {}
    check("an executor role that commits fails the guard (exit 1, ok false, warnings)",
          result.returncode == 1 and payload.get("ok") is False
          and payload.get("head_moved") is True and payload.get("branch_changed") is False
          and payload.get("guard_warnings")
          and payload.get("summary") == "fake role result",
          "exit 1, head_moved, warnings", result.stdout + result.stderr)


def test_agent_run_refuses_delegated_child():
    log_section("agent-run: a delegated child cannot start a role")
    with tempfile.TemporaryDirectory() as td:
        env, project, log = pi_sandbox(td)
        result = run_crew(["agent-run", "advisor", "--parent-model", PI_MODEL, "--json"],
                          env={**env, "CREW_DELEGATED_CHILD": "1"}, cwd=project,
                          stdin="task")
    check("CREW_DELEGATED_CHILD refuses with exit 2 and runs no pi",
          result.returncode == 2
          and "cannot start another role" in (one_json(result.stdout) or {}).get("error", "")
          and not log.exists(),
          "exit 2, refusal, no pi run", result.stdout + result.stderr)


def test_role_profiles_and_run_settings():
    log_section("agent-run: role profiles, sandbox, flags and timeouts")
    from multiagent import cli

    expected = {
        "advisor": ("read,grep,find,web_search,web_fetch,write,bash", "inherit"),
        "analyze": ("read,grep,find,web_search,web_fetch,write,bash", "inherit"),
        "plan": ("read,grep,find,web_search,web_fetch,write,bash", "inherit"),
        "executor": ("read,grep,find,write,edit,bash", "inherit"),
        "reader": ("read,grep,find,web_search,web_fetch,bash", "sonnet"),
        "document-writer": ("read,grep,find,write,edit,bash", "sonnet"),
        "formatter": ("read", "haiku"),
        "scribe": ("write", "haiku"),
    }
    profiles = {role: cli._agent_profile(role)[1:3] for role in cli._PI_ROLES}
    check("each role's Pi tools and model match its agents/*.md frontmatter",
          profiles == expected, repr(expected), repr(profiles))

    def run_roles(project: Path, home: Path) -> dict:
        captured = {}

        def fake_run(self, prompt, **kwargs):
            captured[self.name] = kwargs
            return cli.ProviderResult(self.name, kwargs.get("model"), True, "ok", None, 0)

        env = {"HOME": str(home), "CREW_HOST": "pi", "CLAUDE_PROJECT_DIR": str(project),
               "CLAUDE_WORKING_DIRECTORY": str(project)}
        config._reset_cache_for_tests()
        try:
            with mock.patch.dict(os.environ, env), \
                    mock.patch("multiagent.providers.pi.PiProvider.run", fake_run), \
                    mock.patch("multiagent.providers.claude.ClaudeProvider.run", fake_run), \
                    mock.patch("multiagent.providers.claude.ClaudeProvider.is_available",
                               lambda self: (True, "")), \
                    contextlib.redirect_stdout(io.StringIO()):
                os.environ.pop("CREW_DELEGATED_CHILD", None)
                for role in cli._PI_ROLES:
                    with mock.patch("sys.stdin", io.StringIO("task")):
                        cli.main(["agent-run", role, "--parent-model", PI_MODEL, "--json"])
        finally:
            config._reset_cache_for_tests()
        return {name.split(":", 1)[1]: kw for name, kw in captured.items()}

    with tempfile.TemporaryDirectory() as td:
        home, project = Path(td) / "home", Path(td) / "project"
        (project / ".crew").mkdir(parents=True)
        home.mkdir()
        runs = run_roles(project, home)
        (project / ".crew" / "config.toml").write_text(
            "[dispatch]\ntimeout = 47\n", encoding="utf-8")
        tuned = run_roles(project, home)

    timeouts = {role: kw["timeout"] for role, kw in runs.items()}
    check("timeouts: 1800 for executor and document-writer, 600 for the rest",
          timeouts == {role: 1800 if role in ("executor", "document-writer") else 600
                       for role in cli._PI_ROLES},
          "1800/600 split", repr(timeouts))
    check("[dispatch].timeout replaces 1800 for the long roles only",
          tuned.get("executor", {}).get("timeout") == 47
          and tuned.get("document-writer", {}).get("timeout") == 47
          and tuned.get("advisor", {}).get("timeout") == 600,
          "executor 47, document-writer 47, advisor 600",
          repr({r: kw["timeout"] for r, kw in tuned.items()}))
    inherit_roles = ("advisor", "analyze", "plan", "executor")
    shape = {role: (kw.get("sandbox"), kw.get("web"), kw.get("restricted"),
                    kw.get("role_child"))
             for role, kw in runs.items() if role in inherit_roles}
    want = {role: ("workspace-write" if role in ("executor", "plan") else "read-only",
                   role != "executor", True, True)
            for role in inherit_roles}
    check("sandbox, web, restricted and role_child per pi role",
          shape == want, repr(want), repr(shape))


def test_seat_child_carries_delegated_marker():
    log_section("seat children: the delegated marker on pi only, no host")
    from multiagent.providers.claude import ClaudeProvider
    from multiagent.providers.pi import PiProvider

    with tempfile.TemporaryDirectory() as td:
        env, project, log = pi_sandbox(td)
        marks = {}
        with mock.patch.dict(os.environ, {"PATH": env["PATH"], "PI_LOG": env["PI_LOG"],
                                          "CLAUDE_LOG": env["CLAUDE_LOG"],
                                          "CLAUDE_PROJECT_DIR": str(project),
                                          "CLAUDE_WORKING_DIRECTORY": str(project)}):
            os.environ.pop("CREW_DELEGATED_CHILD", None)
            for sandbox in ("read-only", "workspace-write"):
                result = PiProvider("p1", PI_MODEL).run("x", sandbox=sandbox, timeout=20)
                rec = read_log(log)
                marks[sandbox] = (result.ok, rec and rec["delegated"], rec and rec["host"])
            claude_result = ClaudeProvider("s").run("x", timeout=20)
            claude_rec = read_log(Path(env["CLAUDE_LOG"]))
    check("read-only and write seat children get CREW_DELEGATED_CHILD=1 and no CREW_HOST",
          marks == {"read-only": (True, "1", None), "workspace-write": (True, "1", None)},
          "(True, '1', None) for both", repr(marks))
    check("a claude seat child stays marker-free",
          claude_result.ok and claude_rec is not None and claude_rec["delegated"] is None,
          "ok, delegated None", repr((claude_result, claude_rec)))


def test_lifecycle_stop():
    log_section("lifecycle stop: the Stop hook's bounds for a Pi settle")
    with tempfile.TemporaryDirectory() as td:
        env, project, _ = pi_sandbox(td)

        def init(session, **fields):
            result = run_crew(["state", "init", "bl", "--prompt", "t", "--session-id", session],
                              env=env, cwd=project)
            path = project / ".crew" / f"build-state-{session}.json"
            state = json.loads(path.read_text()) if path.exists() else {}
            if fields:
                state.update(fields)
                path.write_text(json.dumps(state))
            return result, path, state

        def stop(state):
            result = run_crew(["lifecycle", "stop"], env=env, cwd=project,
                              stdin=state if isinstance(state, str) else json.dumps(state))
            return result, one_json(result.stdout)

        made, path, state = init("cap")
        check("crew state init records loop=bl, which the payload carries",
              made.returncode == 0 and state.get("loop") == "bl", "loop=bl",
              made.stderr + repr(state.get("loop")))
        result, first = stop(state)
        on_disk = json.loads(path.read_text())
        check("a runnable loop continues and costs one stop fire",
              result.returncode == 0 and first is not None
              and first == {"event": "stop", "action": "continue",
                            "reason": "loop remains runnable"}
              and on_disk["stop_fires"] == 1 and on_disk["active"] is True,
              "continue, stop_fires=1", result.stdout + result.stderr)
        on_disk["max_stop_fires"] = 2
        path.write_text(json.dumps(on_disk))
        result, second = stop(on_disk)
        ended = json.loads(path.read_text())
        check("the fire that reaches the cap force-exits the loop",
              result.returncode == 0 and second is not None
              and second["action"] == "deactivate" and "circuit breaker" in second["reason"]
              and ended["active"] is False and ended["stop_fires"] == 2
              and ended["exit_kind"] == "force_exit",
              "deactivate, force_exit at 2", result.stdout + repr(ended.get("exit_kind")))

        _, path, state = init("deadline", started_at="2000-01-01T00:00:00+00:00",
                              deadline_minutes=1)
        result, decision = stop(state)
        ended = json.loads(path.read_text())
        check("a loop past its deadline is deactivated",
              decision is not None and decision["action"] == "deactivate"
              and "deadline" in decision["reason"] and ended["active"] is False
              and ended["exit_kind"] == "force_exit",
              "deactivate past deadline", result.stdout + result.stderr)

        _, path, state = init("nodeadline", started_at="2000-01-01T00:00:00+00:00",
                              deadline_minutes=0, no_deadline=True, max_stop_fires=2)
        first, a = stop(state)
        second, b = stop(json.loads(path.read_text()))
        check("a no-deadline loop ignores the clock but still trips the stop-fire cap",
              a is not None and a["action"] == "continue"
              and b is not None and b["action"] == "deactivate"
              and json.loads(path.read_text())["active"] is False,
              "continue then deactivate", first.stdout + second.stdout)

        _, path, state = init("await", awaiting_input=True)
        result, decision = stop(state)
        on_disk = json.loads(path.read_text())
        check("a loop awaiting the human is allowed and parks instead of costing a fire",
              decision is not None and decision["action"] == "allow"
              and on_disk["stop_fires"] == 0 and on_disk["parked_fires"] == 1,
              "allow, parked_fires=1", result.stdout + result.stderr)

        _, path, state = init("done", phase="done", last_verdict="APPROVED")
        result, decision = stop(state)
        ended = json.loads(path.read_text())
        restarted = run_crew(["state", "init", "bl", "--prompt", "next", "--session-id",
                              "done"], env=env, cwd=project)
        check("a done loop deactivates as approved through the state gate",
              result.returncode == 0 and decision is not None
              and decision["action"] == "completed"
              and ended["active"] is False and ended["exit_kind"] == "approved"
              and ended["reason"] == "Panel approved" and restarted.returncode == 0,
              "completed, approved, restartable", result.stdout + result.stderr)

        _, path, state = init("forced", phase="done", last_verdict="APPROVED",
                              last_verdict_overrides=["quorum"])
        result, decision = stop(state)
        check("a completion forced over advisories is named as such",
              decision is not None and decision["action"] == "completed"
              and json.loads(path.read_text())["reason"] == "Completion forced over advisories",
              "Completion forced over advisories", result.stdout + result.stderr)

        _, path, state = init("delegated")
        result = run_crew(["lifecycle", "stop"], env={**env, "CREW_DELEGATED_CHILD": "1"},
                          cwd=project, stdin=json.dumps(state))
        decision = one_json(result.stdout)
        check("a delegated child is refused with one JSON error object and no state write",
              result.returncode == 2 and decision is not None
              and decision.get("action") == "error"
              and "delegated" in decision.get("error", "")
              and json.loads(path.read_text())["stop_fires"] == 0,
              "exit 2, action=error, stop_fires 0", result.stdout + result.stderr)

        errors = {
            "no state file": {"loop": "bl", "session_id": "missing"},
            "bad loop": {"loop": "zz", "session_id": "cap"},
            "not an object": "[1, 2]",
            "not JSON": "{oops",
        }
        bad = {}
        for label, payload in errors.items():
            result, decision = stop(payload)
            if not (result.returncode == 2 and decision is not None
                    and decision.get("action") == "error" and decision.get("error")):
                bad[label] = result.stdout + result.stderr
        check("every error path exits 2 with exactly one JSON error object",
              not bad, "action=error JSON, exit 2", repr(bad))


def test_swab_pi_recipes():
    log_section("swab: aged Pi recipe recovery files only")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        home, project, outside = root / "home", root / "project", root / "outside"
        crew_dir = project / ".crew"
        for d in (home, crew_dir / "sub", outside):
            d.mkdir(parents=True)
        aged = crew_dir / "pi-recipe-build-s1.md"
        fresh = crew_dir / "pi-recipe-review-s2.md"
        foreign = [crew_dir / name for name in (
            "pi-recipe-plan-s3.md", "pi-recipe-build-s4.md.bak",
            "x-pi-recipe-build-s5.md", "pi-recipe-build-.md",
            "pi-recipe-build-s9.md\n", "notes.md")] + [crew_dir / "sub" / "pi-recipe-build-s6.md"]
        target = outside / "pi-recipe-debate-s7.md"
        link = crew_dir / "pi-recipe-debate-s7.md"
        a_dir = crew_dir / "pi-recipe-measure-twice-s8.md"
        for path in (aged, fresh, target, *foreign):
            path.write_text("x", encoding="utf-8")
        link.symlink_to(target)
        a_dir.mkdir()
        old = time.time() - 8 * 86400
        for path in (aged, target, a_dir, *foreign):
            os.utime(path, (old, old))
        os.utime(link, (old, old), follow_symlinks=False)

        env = {**base_env(home), "CLAUDE_PROJECT_DIR": str(project), "CREW_HOST": "claude"}
        listed = run_crew(["swab", "--json"], env=env, cwd=project)
        payload = one_json(listed.stdout) or {}
        names = [(it["kind"], it["name"]) for it in payload.get("prunable", [])]
        check("dry-run lists exactly the aged, anchored, regular recipe file",
              listed.returncode == 0 and names == [("pi-recipe", aged.name)]
              and aged.exists(),
              repr([("pi-recipe", aged.name)]), listed.stdout + listed.stderr)
        human = run_crew(["swab"], env=env, cwd=project)
        check("the human listing names the recipe group",
              human.returncode == 0 and "Pi recipe recovery files" in human.stdout
              and str(aged) in human.stdout, "grouped listing", human.stdout + human.stderr)

        removed = run_crew(["swab", "--yes"], env=env, cwd=project)
        missing = [p.name for p in (fresh, target, a_dir, *foreign) if not p.exists()]
        check("--yes unlinks only that file; fresh, foreign, symlinked and dir names survive",
              removed.returncode == 0 and not aged.exists() and not missing
              and link.is_symlink() and a_dir.is_dir(),
              "only the aged recipe removed", f"missing={missing} {removed.stderr}")


# ---------------------------------------------------------------------------
# Pi extension (node). The extension imports `Type` from Pi's host-provided
# `typebox`; outside Pi this resolve hook stands it in.
_TYPEBOX_STUB = """\
import { registerHooks } from "node:module";
const source = "export const Type = {Object: x => x, Union: x => x, Literal: x => x, String: x => x};";
registerHooks({ resolve(specifier, context, nextResolve) {
  if (specifier === "typebox") {
    return { url: "data:text/javascript," + encodeURIComponent(source), shortCircuit: true };
  }
  return nextResolve(specifier, context);
} });
"""

# Loads the extension against a recording stand-in for Pi's extension API.
_PRELUDE = """\
import extension, { renderCommandDoc } from __EXTENSION__;
import { runCrew } from __ENGINE__;
import { existsSync, rmSync } from "node:fs";
const commands = {}, handlers = {}, tools = [], sent = [], notices = [], activeCalls = [];
let active = [];
const pi = {
  registerCommand: (name, command) => { commands[name] = command.handler; },
  registerTool: (tool) => tools.push(tool.name),
  on: (name, handler) => { handlers[name] = handler; },
  sendUserMessage: (text, options) => sent.push({ text, options }),
  sendMessage() {},
  getAllTools: () => [{ name: "codemode" }],
  getActiveTools: () => active,
  setActiveTools: (names) => { active = [...names]; activeCalls.push(names); },
};
extension(pi);
const ctx = (cwd, session = "S-1") => ({ cwd, hasUI: true,
  model: { provider: "provider", id: "model-id" },
  ui: { notify: (text, level) => notices.push([text, level]) },
  sessionManager: { getSessionId: () => session } });
const waitFor = async (path, ms = 20000) => {
  const until = Date.now() + ms;
  while (!existsSync(path) && Date.now() < until) await new Promise((r) => setTimeout(r, 25));
  return existsSync(path);
};
"""


def node_sandbox(td: str):
    """``(env, project, log, stub)``: the fake-pi sandbox, plus a real python3
    first on PATH (crew runs by its shebang there, and a HOME-bound shim would
    fail), billing CLIs stubbed to exit 97, and the typebox stub."""
    env, project, log = pi_sandbox(td)
    env.pop("CLAUDE_PROJECT_DIR")
    bin_dir = Path(td) / "bin"
    (bin_dir / "python3").symlink_to(sys.executable)
    for name in ("claude", "codex", "agy", "agent"):
        fake = bin_dir / name
        fake.write_text(f"#!{sys.executable}\nraise SystemExit(97)\n", encoding="utf-8")
        fake.chmod(0o755)
    stub = Path(td) / "typebox-stub.mjs"
    stub.write_text(_TYPEBOX_STUB, encoding="utf-8")
    return env, project, log, stub


def run_node(body: str, *, env, stub, cwd, **consts):
    """Run the prelude plus ``body``; each keyword becomes a JSON ``const``."""
    script = (_PRELUDE.replace("__EXTENSION__", json.dumps(EXTENSION.as_uri()))
              .replace("__ENGINE__", json.dumps(ENGINE_JS.as_uri()))
              + "".join(f"const {k} = {json.dumps(v)};\n" for k, v in consts.items())
              + body)
    try:
        result = subprocess.run([NODE, "--import", str(stub), "--input-type=module", "-e", script],
                                text=True, capture_output=True, env=env, cwd=cwd, timeout=120)
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(exc.cmd, -1, "", f"node timed out: {exc}"), None
    lines = result.stdout.strip().splitlines()
    try:
        payload = json.loads(lines[-1]) if lines else None
    except ValueError:
        payload = None
    return result, payload


def test_extension_renders_shared_docs():
    log_section("pi extension: shared command docs rendered for Pi")
    request = "REQ $&$'$1 \"q\" `x` " + "x" * 2000
    with tempfile.TemporaryDirectory() as td:
        env, project, _, stub = node_sandbox(td)
        result, out = run_node("""
const out = {};
for (const command of ["review", "debate", "build", "measure-twice"]) {
  for (const codemode of [false, true]) {
    out[`${command}-${codemode}`] = (await renderCommandDoc(command, REQUEST, "S-1", ctx(ROOT), { codemode })).text;
  }
}
try { await renderCommandDoc("build", "task", "../a b", ctx(ROOT)); out.badSession = "rendered"; }
catch (error) { out.badSession = error.message; }
console.log(JSON.stringify(out));
""", env=env, stub=stub, cwd=project, REQUEST=request, ROOT=str(project))
        saved = {c: (project / ".crew" / f"pi-recipe-{c}-S-1.md").read_text(encoding="utf-8")
                 for c in ("review", "debate", "build", "measure-twice")
                 if (project / ".crew" / f"pi-recipe-{c}-S-1.md").exists()}
        recipes = sorted(p.name for p in (project / ".crew").glob("pi-recipe-*"))
    if out is None:
        check("the renderer runs", False, "JSON on stdout", result.stdout + result.stderr)
        return
    prefix = "'" + str(CREW) + "'"
    bad = {}
    for command in ("review", "debate", "build", "measure-twice"):
        for codemode in ("false", "true"):
            text = out[f"{command}-{codemode}"]
            problems = [token for token in ('"${CLAUDE_PLUGIN_ROOT}/crew"', "${CLAUDE_PLUGIN_ROOT}",
                                            "<session-id>", "<project-root>", "<recipe-path>",
                                            "{{", 'subagent_type="crew:reviewer"',
                                            'subagent_type="crew:scribe"')
                        if token in text]
            if text.count(request) != 1:
                problems.append(f"request inlined {text.count(request)} times")
            if text.count("## Pi host instructions") != 1 or prefix not in text:
                problems.append("preamble or dispatcher prefix missing")
            # The stub renders only when both the start and end headings are found.
            if text.count("Not applicable on Pi (no Task seats)") != 1 \
                    or "continue with the next step.\n\n#" not in text:
                problems.append("Task-seat section not cut, or its end heading lost")
            if codemode == "true":
                if f"const CREW = {json.dumps(prefix)};" not in text:
                    problems.append("codemode CREW literal")
                if command == "review" and \
                        "run ${s} --session-id S-1 --run-id <run_id> --json" not in text:
                    problems.append("codemode review run argv")
                if command == "debate" and ('run ${s} -f "${DIR}/.prompt-${s}${SUF}.txt" --json '
                                            '-o "${DIR}/${s}${SUF}.json"') not in text:
                    problems.append("codemode debate run argv")
            elif "Issue each pending seat's bash call" not in text:
                problems.append("fallback fan-out")
            if problems:
                bad[f"{command}-{codemode}"] = problems
    check("each workflow renders tokens, inlines the request once, cuts Task seats, and fans out",
          not bad, "no problems", repr(bad))
    check("the recovery copy is the rendered text, and a session id unsafe in a shell "
          "recipe is refused before anything is written",
          saved == {c: out[f"{c}-true"] for c in ("review", "debate", "build", "measure-twice")}
          and "Crew cannot run with a session id" in out.get("badSession", "")
          and recipes == sorted(f"pi-recipe-{c}-S-1.md"
                                for c in ("review", "debate", "build", "measure-twice")),
          "four saved copies, the bad id refused", repr(out.get("badSession")) + repr(recipes))


def test_extension_project_root():
    log_section("pi extension: project root and unsafe paths")
    with tempfile.TemporaryDirectory() as td:
        env, _, _, stub = node_sandbox(td)
        repo = Path(td) / "root-repo"
        subdir = repo / "nested" / "work"
        subdir.mkdir(parents=True)
        git_init(repo, env)
        unsafe = [Path(td) / name for name in ("$(touch pwned)", "a`b`", 'q"r', "back\\slash")]
        for d in unsafe:
            d.mkdir()
        result, out = run_node("""
const built = await renderCommandDoc("build", "task", "S-1", ctx(SUBDIR));
const refused = [];
for (const dir of UNSAFE) {
  try { await renderCommandDoc("build", "task", "S-1", ctx(dir)); refused.push("rendered"); }
  catch (error) { refused.push(error.message); }
}
console.log(JSON.stringify({ recipePath: built.recipePath, text: built.text, refused }));
""", env=env, stub=stub, cwd=td, SUBDIR=str(subdir), UNSAFE=[str(d) for d in unsafe])
        out = out or {}
        recipe = Path(os.path.realpath(out.get("recipePath", "/missing")))
        root_line = f"Project root: `{out.get('recipePath', '').rsplit('/.crew/', 1)[0]}`"
        check("the recovery copy lands at the repo root, not the nested cwd",
              recipe == Path(os.path.realpath(repo)) / ".crew" / "pi-recipe-build-S-1.md"
              and recipe.is_file() and not (subdir / ".crew").exists()
              and root_line in out.get("text", ""),
              "repo/.crew/pi-recipe-build-S-1.md", str(recipe) + result.stderr)
        refused = out.get("refused", [])
        check("a root unsafe inside double quotes is refused before anything is written",
              len(refused) == 4
              and all("Crew cannot run from a project path" in m for m in refused)
              and not any((d / ".crew").exists() for d in unsafe),
              "four refusals, no .crew", repr(refused))


def test_extension_commands():
    log_section("pi extension: command registration and direct commands")
    expected = sorted(f"crew:{p.stem}" for p in (CREW.parent / "commands").glob("*.md"))
    with tempfile.TemporaryDirectory() as td:
        env, project, log, stub = node_sandbox(td)
        result, out = run_node("""
const registered = Object.keys(commands).sort();
const handlerNames = Object.keys(handlers).sort();
await commands["crew:init"]("--rep", ctx(ROOT));
const crewAfterBadInit = existsSync(ROOT + "/.crew");
await commands["crew:init"]("--repo", ctx(ROOT));
await commands["crew:dispatch"]("  ", ctx(ROOT));
await commands["crew:crew-config"]("", ctx(ROOT));
await commands["crew:deepinit"]("--dry-run", ctx(ROOT));
await commands["crew:review"]("--seats x working-tree", ctx(ROOT));
await commands["crew:build"]("fix it", ctx(ROOT));
console.log(JSON.stringify({ registered, handlerNames, tools, crewAfterBadInit, notices,
  sent, activeCalls }));
""", env=env, stub=stub, cwd=project, ROOT=str(project))
        scaffolded = (project / ".crew" / "config.toml").is_file()
        pi_ran = log.exists()
        inert, quiet = run_node(
            "console.log(JSON.stringify([Object.keys(commands).length, tools.length, "
            "Object.keys(handlers).length]));\n",
            env={**env, "CREW_DELEGATED_CHILD": "1"}, stub=stub, cwd=project)
    out = out or {}
    check("every commands/*.md has a crew: registration, plus crew_agent and three hooks",
          out.get("registered") == expected and out.get("tools") == ["crew_agent"]
          and out.get("handlerNames") == ["agent_before_settle", "before_agent_start",
                                          "session_shutdown"],
          repr(expected), repr(out.get("registered")) + result.stderr)
    notices = [text for text, _ in out.get("notices", [])]
    check("init rejects an unknown argument before running anything; --repo scaffolds",
          any("usage: /crew:init [--repo]" in n for n in notices)
          and out.get("crewAfterBadInit") is False and scaffolded and not pi_ran,
          "usage notice, no .crew, then .crew/config.toml", repr(notices))
    check("dispatch with no task reports its usage; crew-config is a static notice",
          any("usage: /crew:dispatch" in n for n in notices)
          and any("does not apply on Pi" in n for n in notices), "both notices", repr(notices))
    sent = out.get("sent", [])
    check("deepinit, review and build each send one follow-up; review carries codemode, "
          "activated once",
          len(sent) == 3 and all(s["options"] == {"deliverAs": "followUp"} for s in sent)
          and "User request (verbatim):\n--dry-run" in sent[0]["text"]
          and "<project-root>" not in sent[0]["text"]
          and "--seats x working-tree" in sent[1]["text"] and "const CREW = " in sent[1]["text"]
          and len(out.get("activeCalls", [])) == 1
          and sum("activated Pi codemode" in n for n in notices) == 1,
          "3 follow-ups, one codemode activation", repr([s["text"][:80] for s in sent]))
    check("under CREW_DELEGATED_CHILD the extension registers nothing",
          inert.returncode == 0 and quiet == [0, 0, 0], "[0, 0, 0]",
          repr(quiet) + inert.stderr)


def test_extension_dispatch_arguments():
    log_section("pi extension: dispatch leading options")
    script = """
import { commandInvocation } from __ARGS__;
const attempt = (raw) => { try { return commandInvocation("dispatch", raw); } catch (e) { return e.message; } };
console.log(JSON.stringify([attempt("--seat=sol --timeout=5 fix it"), attempt("--sat sol fix it"),
  attempt("--seat= fix it"), attempt('--model="x fix it')]));
""".replace("__ARGS__", json.dumps((CREW.parent / "pi" / "arguments.mjs").as_uri()))
    result = subprocess.run([NODE, "--input-type=module", "-e", script],
                            text=True, capture_output=True, timeout=60)
    try:
        equals, unknown, empty, unterminated = json.loads(result.stdout)
    except ValueError:
        equals = unknown = empty = unterminated = None
    check("the equals form is an option; any other leading --option is a usage error",
          equals == ["dispatch", "--seat", "sol", "--timeout", "5", "--", "fix it"]
          and isinstance(unknown, str) and unknown.startswith("unknown option --sat;")
          and "usage: /crew:dispatch" in unknown and empty == "--seat requires a value"
          and isinstance(unterminated, str) and unterminated.startswith("unterminated quote"),
          "parsed argv, usage error, requires a value, unterminated refused",
          result.stdout + result.stderr)


def test_extension_settle_bridge():
    log_section("pi extension: the settle bridge drives lifecycle stop")
    with tempfile.TemporaryDirectory() as td:
        env, project, _, stub = node_sandbox(td)
        crew_env = {**env, "CLAUDE_PROJECT_DIR": str(project)}
        cases = {"go": {}, "wait": {"awaiting_input": True},
                 "cap": {"max_stop_fires": 1, "stop_fires": 1},
                 "done": {"phase": "done", "last_verdict": "APPROVED"}, "aborted": {}}
        paths = {}
        for session, fields in cases.items():
            run_crew(["state", "init", "bl", "--prompt", "t", "--session-id", session],
                     env=crew_env, cwd=project)
            path = project / ".crew" / f"build-state-{session}.json"
            state = json.loads(path.read_text(encoding="utf-8"))
            state.update(fields)
            path.write_text(json.dumps(state), encoding="utf-8")
            paths[session] = path
        result, out = run_node("""
const out = {};
for (const session of ["go", "wait", "cap", "done", "aborted"]) {
  notices.length = 0;
  const outcome = session === "aborted" ? "aborted" : "completed";
  const entries = session === "go" ? [{ type: "custom_message", customType: "other" }] : [];
  const settled = await handlers.agent_before_settle({ outcome, entries }, ctx(ROOT, session));
  out[session] = { settled: settled ?? null, notices: [...notices] };
}
const first = await handlers.before_agent_start({}, ctx(ROOT, "wait"));
const second = await handlers.before_agent_start({}, ctx(ROOT, "wait"));
out.start = { first: first?.message?.content ?? null, second: second ?? null };
console.log(JSON.stringify(out));
""", env=env, stub=stub, cwd=project, ROOT=str(project))
        states = {s: json.loads(p.read_text(encoding="utf-8")) for s, p in paths.items()}
    out = out or {}
    go = out.get("go", {}).get("settled") or {}
    check("a runnable loop continues, appending one entry naming the recovery recipe after "
          "another handler's, one fire spent",
          go.get("continue") is True and len(go.get("entries", [])) == 2
          and go["entries"][0].get("customType") == "other"
          and "pi-recipe-build-go.md" in go["entries"][1]["content"]
          and states["go"]["stop_fires"] == 1,
          "continue, stop_fires 1", repr(out.get("go")) + result.stderr)
    check("a loop awaiting the human settles and parks instead of spending a fire",
          out.get("wait", {}).get("settled") is None and states["wait"]["stop_fires"] == 0
          and states["wait"]["parked_fires"] == 1, "settled, parked_fires 1",
          repr(out.get("wait")))
    cap = out.get("cap", {}).get("notices", [])
    check("a safety deactivation settles and warns that the panel did not approve",
          out.get("cap", {}).get("settled") is None and states["cap"]["active"] is False
          and len(cap) == 1 and cap[0][1] == "warning"
          and "NOT approved by the panel" in cap[0][0] and "circuit breaker" in cap[0][0],
          "one warning naming the bound", repr(cap))
    check("a done loop completes as approved, silently",
          out.get("done") == {"settled": None, "notices": []}
          and states["done"]["active"] is False and states["done"]["exit_kind"] == "approved",
          "settled, approved", repr(out.get("done")))
    check("an aborted run is not a Stop fire",
          out.get("aborted") == {"settled": None, "notices": []}
          and states["aborted"]["stop_fires"] == 0, "no fire", repr(out.get("aborted")))
    start = out.get("start", {})
    check("a new run clears the human wait and injects the loop context once",
          "Crew build loop is active" in (start.get("first") or "")
          and "pi-recipe-build-wait.md" in start["first"] and start.get("second") is None
          and states["wait"]["awaiting_input"] is False,
          "context once, awaiting_input cleared", repr(start) + repr(states["wait"].get(
              "awaiting_input")))


def test_extension_cancel_and_abort():
    log_section("pi extension: cancel and abort reap the engine and its provider")
    with tempfile.TemporaryDirectory() as td:
        env, project, _, stub = node_sandbox(td)
        hang = Path(td) / "hang"
        hang.mkdir()
        result, out = run_node("""
const running = commands["crew:execute"]("task", ctx(ROOT));
const ready = await waitFor(HANG + "/ready");
await commands["crew:cancel-build"]("", ctx(ROOT));
await running;
const cancelTerm = await waitFor(HANG + "/term");
rmSync(HANG + "/ready", { force: true });
rmSync(HANG + "/term", { force: true });
const controller = new AbortController();
const pending = runCrew(["agent-run", "executor", "--json", "--parent-model", "provider/model-id"],
  "task", ctx(ROOT), controller.signal);
const abortReady = await waitFor(HANG + "/ready");
controller.abort();
const aborted = await pending;
const abortTerm = await waitFor(HANG + "/term");
console.log(JSON.stringify({ ready, cancelTerm, abortReady, signal: aborted.signal, abortTerm }));
""", env={**env, "PI_HANG_DIR": str(hang)}, stub=stub, cwd=project,
            ROOT=str(project), HANG=str(hang))
    out = out or {}
    check("cancel stops a running role: its provider gets SIGTERM",
          out.get("ready") is True and out.get("cancelTerm") is True,
          "ready, then term", repr(out) + result.stderr[-400:])
    check("abort is graceful before kill: the engine ends on SIGTERM and the provider "
          "records its own TERM",
          out.get("abortReady") is True and out.get("signal") == "SIGTERM"
          and out.get("abortTerm") is True, "SIGTERM, term", repr(out))


def main():
    test_host_precedence()
    test_child_env_strips_pi_names()
    test_pi_harness_config_path()
    test_apply_bash_context_no_ops()
    test_apply_bash_context_maps_identity()
    test_project_root()
    test_dispatcher_takes_pi_bash_identity_and_root_without_a_prefix()
    test_agent_run_role_via_stdin()
    test_agent_run_models()
    test_agent_run_git_guard()
    test_agent_run_refuses_delegated_child()
    test_role_profiles_and_run_settings()
    test_seat_child_carries_delegated_marker()
    test_lifecycle_stop()
    test_swab_pi_recipes()
    if NODE:
        test_extension_renders_shared_docs()
        test_extension_project_root()
        test_extension_commands()
        test_extension_dispatch_arguments()
        test_extension_settle_bridge()
        test_extension_cancel_and_abort()
    else:
        print(f"{YELLOW}SKIP{NC}: no node binary found; the Pi extension tests did not run")

    print()
    print("===========================================")
    if FAIL_COUNT:
        print(f"Results: {GREEN}{PASS_COUNT} passed{NC}, {RED}{FAIL_COUNT} failed{NC}")
        print("===========================================")
        sys.exit(1)
    print(f"Results: {GREEN}{PASS_COUNT} passed{NC}, 0 failed")
    print("===========================================")


if __name__ == "__main__":
    main()
