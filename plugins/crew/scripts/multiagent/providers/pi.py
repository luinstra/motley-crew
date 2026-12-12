"""PiProvider: drives the Pi coding agent (``pi``) as an external seat.

Read-only review/council argv::

    pi -p --no-session --no-approve --no-mcp --no-extensions --model <model> \\
       [--thinking <level>] --tools read,grep,find,ls

The prompt rides on stdin, never argv: a piped stdin is never a TTY (so ``-p``
cannot wait on a terminal) and a large ``--inline-diff`` prompt cannot hit
ARG_MAX. Pi has no invocation timeout of its own, so crew's wall clock
(``run_reaped``, which reaps the whole process group) is the only bound. Print
mode writes the final assistant text to stdout.

The read-only boundary is four flags together. ``--no-extensions`` keeps the
user's global Pi extensions out (extension code runs in-process and could
write regardless of ``--tools``), ``--no-approve`` ignores project-local Pi
resources, ``--no-mcp`` keeps MCP servers out, and the ``--tools`` allowlist
holds only built-in read tools. It has no ``bash``, so a read-only pi seat
cannot run the reference-mode ``git diff`` command: it reviews the frozen
``target.diff``/``target.md`` snapshot every review-prep flow stages, or an
``--inline-diff`` prompt. Context files (AGENTS.md, CLAUDE.md) stay on so a
reviewer sees the repo's own rules.

Workspace-write (``crew dispatch``, ``[build].executor``) drops all four, so
Pi's default tool set (read, bash, edit, write) and the user's own extensions
and MCP servers apply. No continuation: every run starts fresh with
``--no-session``.

``crew agent-run`` drives a role child through the same ``run``: a role's own
``--tools`` allowlist and ``--append-system-prompt`` file, with extensions,
project-local files and MCP kept out (extensions stay on only for a role whose
allowlist names a web tool, since only a user extension provides one).

Every Pi child carries ``CREW_DELEGATED_CHILD=1``, so a crew extension loaded
into it stays inert and it cannot start another role.
"""

from __future__ import annotations

import os
import re
import shutil
import time

from multiagent.child_env import clean_child_env
from state_discovery import crew_base

from . import Provider, ProviderContinuation, ProviderResult
from ._proc import TIMEOUT, run_reaped

READ_ONLY_TOOLS = "read,grep,find,ls"

# CSI (`ESC [` params, intermediates, one final byte: colors, cursor moves,
# private modes like `?25l`) and OSC (`ESC ]` up to BEL or `ESC \`: titles,
# OSC-8 hyperlinks).
_ANSI_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
)


def strip_ansi(text: str) -> str:
    """Remove terminal color/control sequences from CLI text."""
    return _ANSI_RE.sub("", text)


class PiProvider(Provider):
    """An external seat backed by the ``pi`` CLI."""

    # Pi has no OS sandbox: a write-mode seat runs bash/edit/write plus the
    # user's extensions and MCP unconfined (unlike codex workspace-write), so
    # route only trusted tasks to it.
    supports_workspace_write = True
    # Pi has session resume flags, but this adapter has no exact-ID capture, so
    # every round is fresh.
    supports_continuation = False
    DISPATCH_OPTIONS: dict = {}

    def __init__(
        self,
        name: str = "pi",
        default_model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        self.name = name
        self._default_model = default_model
        # Passed through verbatim as --thinking. Pi only warns on an unknown level
        # and runs at its default, and crew drops stderr on success, so a typo is
        # silent.
        self._reasoning_effort = reasoning_effort

    def is_available(self) -> tuple[bool, str]:
        """Check installation only; provider readiness is a run-time outcome."""
        if shutil.which("pi") is not None:
            return True, ""
        return False, "pi not found on PATH"

    def build_argv(self, *, sandbox: str, model: str | None, tools: str | None = None,
                   restricted: bool = False, web: bool = False) -> list[str]:
        """The argv for one run (the prompt is NOT part of it; it goes on stdin)."""
        read_only = sandbox != "workspace-write"
        argv = ["pi", "-p", "--no-session"]
        if read_only or restricted:
            argv += ["--no-approve", "--no-mcp"]
            if not web:
                argv.append("--no-extensions")
        if model:
            argv += ["--model", model]
        if self._reasoning_effort:
            argv += ["--thinking", self._reasoning_effort]
        if tools or read_only:
            argv += ["--tools", tools or READ_ONLY_TOOLS]
        return argv

    def run(
        self,
        prompt: str,
        *,
        sandbox: str = "read-only",
        model: str | None = None,
        timeout: int = 300,
        dispatch_options: dict | None = None,
        continuation: ProviderContinuation | None = None,
        system_prompt_file: str | None = None,
        tools: str | None = None,
        restricted: bool = False,
        web: bool = False,
        cwd: str | None = None,
        bare: bool = False,
        role_child: bool = False,
    ) -> ProviderResult:
        """Run one Pi turn and normalize its result.

        The keyword params after ``continuation`` serve ``crew agent-run`` only;
        a seat run passes none of them.
        """
        del dispatch_options, continuation
        start = time.monotonic()
        chosen_model = model or self._default_model

        def _fail(error: str) -> ProviderResult:
            return ProviderResult(
                name=self.name, model=chosen_model, ok=False, output="",
                error=error, elapsed=time.monotonic() - start,
            )

        argv = self.build_argv(sandbox=sandbox, model=chosen_model, tools=tools,
                               restricted=restricted, web=web)
        if system_prompt_file:
            argv += ["--append-system-prompt", system_prompt_file]
        if bare:
            # A mechanical text transform needs neither repo instructions nor skills.
            argv += ["--no-skills", "--no-context-files"]
        # A WORK seat edits CLAUDE_WORKING_DIRECTORY (the dispatch guard's tree);
        # a read-only seat pins to crew_base() so a divergent process cwd cannot
        # review the wrong repository.
        cwd = cwd or (
            (os.environ.get("CLAUDE_WORKING_DIRECTORY") or os.getcwd())
            if sandbox == "workspace-write"
            else str(crew_base())
        )
        # Set after the scrub, which removes both names.
        env = clean_child_env()
        env["CREW_DELEGATED_CHILD"] = "1"
        if role_child:
            env["CREW_HOST"] = "pi"
        try:
            result = run_reaped(argv, input_text=prompt, timeout=timeout, cwd=cwd, env=env)
        except OSError as exc:
            return _fail(f"pi launch failed: {exc}")

        if result is TIMEOUT:
            return _fail(f"pi timed out after {timeout}s")

        returncode, stdout, stderr = result
        output = strip_ansi(stdout or "").strip()
        error = strip_ansi(stderr or "").strip()
        if returncode != 0:
            return _fail(error or f"pi exited with status {returncode}")
        if not output:
            return _fail(f"pi returned no output: {error}" if error else "pi returned no output")
        return ProviderResult(
            name=self.name, model=chosen_model, ok=True, output=output,
            error=None, elapsed=time.monotonic() - start,
        )
