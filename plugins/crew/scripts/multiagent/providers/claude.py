"""ClaudeProvider -- drives the Claude CLI as a read-only subprocess seat.

The adapter intentionally uses ``--permission-mode plan`` as its sole
read-only boundary. Prompt text is delivered through stdin and the CLI's
default text output is normalized into the shared ProviderResult contract.

A separate role path serves ``crew agent-run`` only: it runs ``--restricted``
with the role's own tool list, which may hold ``Write``.
"""

from __future__ import annotations

import re
import shutil
import time

from multiagent.child_env import clean_child_env
from state_discovery import crew_base

from . import Provider, ProviderContinuation, ProviderResult
from ._proc import TIMEOUT, run_reaped


_ALLOWED_TOOLS = (
    "Read,Grep,Glob,Bash(git diff:*),Bash(git --no-pager diff:*),"
    "Bash(git show:*),Bash(git log:*),Bash(git status:*),Bash(git ls-files:*)"
)
# Module-local ANSI stripping pattern for provider output.
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[mGKHF]")


def strip_ansi(text: str) -> str:
    """Remove terminal color/control sequences from CLI text."""
    return _ANSI_RE.sub("", text)


class ClaudeProvider(Provider):
    """A read-only review seat backed by the ``claude`` CLI. Its ``crew
    agent-run`` role path runs restricted and may hold ``Write``."""

    # Seats are read-only by design; write support stays a non-goal for seats.
    supports_workspace_write = False
    # The CLI exposes resume flags, but continuation is deliberately not driven
    # by this adapter.
    supports_continuation = False
    DISPATCH_OPTIONS: dict = {}

    def __init__(self, name: str = "claude", default_model: str | None = None) -> None:
        self.name = name
        self._default_model = default_model

    def is_available(self) -> tuple[bool, str]:
        """Check installation only; authentication is a run-time outcome."""
        if shutil.which("claude") is not None:
            return True, ""
        return False, "claude not found on PATH"

    def run(
        self,
        prompt: str,
        *,
        sandbox: str = "read-only",
        model: str | None = None,
        timeout: int = 300,
        dispatch_options: dict | None = None,
        continuation: ProviderContinuation | None = None,
        system_prompt: str | None = None,
        tools: str | None = None,
        cwd: str | None = None,
    ) -> ProviderResult:
        """Run one Claude turn and normalize its result.

        The keyword params after ``continuation`` serve ``crew agent-run`` only:
        ``tools`` selects the role path, which runs ``--restricted`` with that
        tool list (``Write`` included when the role holds it). A seat run passes
        none of them.
        """
        del dispatch_options, continuation
        start = time.monotonic()
        chosen_model = model or self._default_model

        if sandbox == "workspace-write":
            return ProviderResult(
                name=self.name,
                model=chosen_model,
                ok=False,
                output="",
                error="claude seat does not support workspace-write in this build",
                elapsed=time.monotonic() - start,
            )

        env = clean_child_env()
        if tools:
            if not chosen_model or system_prompt is None:
                return ProviderResult(
                    name=self.name,
                    model=chosen_model,
                    ok=False,
                    output="",
                    error="a claude role run needs a model and a system prompt",
                    elapsed=time.monotonic() - start,
                )
            # --tools and --allowedTools take several values, so each must be
            # followed by another option. Bash stays unapproved: only the
            # read-only commands the CLI admits without a prompt run.
            argv = [
                "claude", "-p", "--restricted", "--no-session-persistence",
                "--model", chosen_model, "--tools", tools,
                "--permission-mode", "manual", "--strict-mcp-config",
                "--allowedTools", ",".join(t for t in tools.split(",") if t != "Bash"),
                "--append-system-prompt", system_prompt,
            ]
            # Set after the scrub, which removes it; a seat stays marker-free.
            env["CREW_DELEGATED_CHILD"] = "1"
        else:
            argv = [
                "claude",
                "-p",
                "--permission-mode",
                "plan",
                "--allowedTools",
                _ALLOWED_TOOLS,
            ]
            if chosen_model:
                argv += ["--model", chosen_model]

        try:
            result = run_reaped(
                argv,
                input_text=prompt,
                timeout=timeout,
                cwd=cwd or str(crew_base()),
                env=env,
            )
        except OSError as exc:
            return ProviderResult(
                name=self.name,
                model=chosen_model,
                ok=False,
                output="",
                error=f"claude launch failed: {exc}",
                elapsed=time.monotonic() - start,
            )

        if result is TIMEOUT:
            return ProviderResult(
                name=self.name,
                model=chosen_model,
                ok=False,
                output="",
                error=f"claude timed out after {timeout}s",
                elapsed=time.monotonic() - start,
            )

        returncode, stdout, stderr = result
        output = strip_ansi(stdout or "").strip()
        if returncode != 0:
            # A print-mode failure (sign-in, API) can arrive on stdout alone.
            error = strip_ansi(stderr or "").strip() or output
            return ProviderResult(
                name=self.name,
                model=chosen_model,
                ok=False,
                output="",
                error=error or f"claude exited with status {returncode}",
                elapsed=time.monotonic() - start,
            )
        if not output:
            return ProviderResult(
                name=self.name,
                model=chosen_model,
                ok=False,
                output="",
                error="claude returned no output",
                elapsed=time.monotonic() - start,
            )
        return ProviderResult(
            name=self.name,
            model=chosen_model,
            ok=True,
            output=output,
            error=None,
            elapsed=time.monotonic() - start,
        )
