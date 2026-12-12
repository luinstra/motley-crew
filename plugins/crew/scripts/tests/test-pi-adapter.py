#!/usr/bin/env python3
"""Tests for crew on a Pi host: host detection, the provider child env, the Pi
harness config file, and the dispatcher's Pi bash identity and project root.

Run from project root: python3 plugins/crew/scripts/tests/test-pi-adapter.py

Stdlib-only, same check/log style as the other suites; exits nonzero on failure.
Every dispatcher run gets a temp HOME and an explicit host, so neither the
user's config files nor the calling shell's host identity leak in. Never runs
``pi`` itself.
"""

import os
import subprocess
import sys
import tempfile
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

# Names that would make a dispatcher run detect or map a host on their own.
_HOST_IDENTITY = ("PI_SESSION_ID", "PI_CODING_AGENT", "CLAUDE_SESSION_ID",
                  "CLAUDE_PROJECT_DIR", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT",
                  "CODEX_THREAD_ID", "CODEX_SANDBOX_NETWORK_DISABLED", "CREW_HOST")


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


def run_crew(args, *, env, cwd):
    # sys.executable, not the shebang: a PATH python3 shim may not survive a temp HOME.
    return subprocess.run([sys.executable, str(CREW), *args], text=True,
                          capture_output=True, env=env, cwd=cwd, timeout=60)


def git_init(path: Path, env: dict) -> None:
    subprocess.run(["git", "init", "-q"], cwd=path, env=env, check=True)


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


def main():
    test_host_precedence()
    test_child_env_strips_pi_names()
    test_pi_harness_config_path()
    test_apply_bash_context_no_ops()
    test_apply_bash_context_maps_identity()
    test_project_root()
    test_dispatcher_takes_pi_bash_identity_and_root_without_a_prefix()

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
