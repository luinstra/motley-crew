"""Session, host and project root for a crew call made from Pi's bash tool.

Pi's bash tool drops any inherited ``PI_SESSION_ID`` and sets the live session
id on every spawn, so the variable marks a crew call from a Pi session and names
that session correctly across ``/new`` and concurrent Pi processes.
``apply_bash_context`` maps it onto the identity the engine and ``crew state``
already read, so a Pi recipe needs no env prefix.

Stdlib only: the dispatcher runs this before importing the engine.
"""
from __future__ import annotations

import os
import subprocess
from collections.abc import MutableMapping
from pathlib import Path

# Identity inherited from an outer Claude, Codex or Pi process; none of it
# describes this call once the Pi session is known.
FOREIGN_IDENTITY = (
    "CLAUDE_WORKING_DIRECTORY",
    "CODEX_SESSION_ID",
    "PI_CODING_AGENT_SESSION_ID",
    "PI_SESSION_ID",
)


def project_root(start: Path) -> Path:
    """The nearest dir holding ``.crew`` from ``start`` up to the git top, else
    the git top, else ``start``.

    Outside git the walk stops at ``$HOME``, so a stray ``~/.crew`` is never
    adopted. Inside git a symlinked cwd climbs its real path once its logical
    parent leaves the repo, so it never reaches an unrelated tree.
    """
    start = Path(os.path.abspath(start))
    try:
        top = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        top = ""
    home = os.path.realpath(Path.home())
    candidate = start
    while True:
        # git prints resolved paths (/private/var on macOS), so compare real paths.
        real = os.path.realpath(candidate)
        at_fs_root = candidate.parent == candidate
        if not top and (real == home or at_fs_root):
            break
        if (candidate / ".crew").is_dir():
            return candidate
        if real == top:
            return candidate
        if at_fs_root:
            break
        parent = candidate.parent
        up = os.path.realpath(parent)
        # A symlinked cwd: once the logical parent leaves the repo, climb the real path.
        if top and up != top and not up.startswith(top.rstrip(os.sep) + os.sep):
            parent = Path(real).parent
        candidate = parent
    return Path(top) if top else start


def logical_cwd() -> Path:
    """The shell's ``PWD`` when it names the real cwd, else ``os.getcwd()``, so a
    root keeps the spelling the caller sees (``/var`` vs ``/private/var``)."""
    cwd = os.getcwd()
    pwd = os.environ.get("PWD", "")
    if pwd and os.path.isabs(pwd) and os.path.realpath(pwd) == os.path.realpath(cwd):
        return Path(pwd)
    return Path(cwd)


def apply_bash_context(env: MutableMapping[str, str]) -> None:
    """Rewrite ``env`` for a crew call from Pi's bash tool; a no-op anywhere else.

    An explicit non-Pi ``CREW_HOST`` wins, so the host override still works, and
    an explicit ``--session-id`` still outranks the env downstream. An inherited
    ``CLAUDE_PROJECT_DIR`` is replaced: inside Pi it can only come from an outer host.
    """
    session = env.get("PI_SESSION_ID", "").strip()
    if not session or (env.get("CREW_HOST") or "pi").casefold() != "pi":
        return
    root = project_root(logical_cwd())
    for name in FOREIGN_IDENTITY:
        env.pop(name, None)
    env.update({
        "CREW_HOST": "pi",
        "CLAUDE_SESSION_ID": session,
        "CLAUDE_PROJECT_DIR": str(root),
    })
