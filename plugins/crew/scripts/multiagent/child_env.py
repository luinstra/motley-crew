"""The environment every external provider child is launched with."""

from __future__ import annotations

import os

from host_policy import (
    CLAUDE_HOST_MARKERS,
    CODEX_HOST_MARKERS,
    CURSOR_HOST_MARKERS,
    PI_HOST_MARKERS,
)

# Host and session identity a provider child must not inherit, so a nested crew
# call re-detects its own host. Auth, billing, provider settings and PATH are
# kept; CLAUDE_PLUGIN_ROOT and CODEX_COMPANION_* are not identity and stay too.
IDENTITY_ENV_NAMES = frozenset({
    *CLAUDE_HOST_MARKERS,
    *CODEX_HOST_MARKERS,
    *CURSOR_HOST_MARKERS,
    *PI_HOST_MARKERS,
    "AI_AGENT",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_EXECPATH",
    "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS",
    "CLAUDE_CODE_MESSAGING_SOCKET",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_EFFORT",
    "CLAUDE_PID",
    "CLAUDE_PLUGIN_DATA",
    "CLAUDE_PROJECT_DIR",
    "CLAUDE_SESSION_ID",
    "CLAUDE_WORKING_DIRECTORY",
    "CODEX_SESSION_ID",
    "CREW_DELEGATED_CHILD",
    "CREW_HOST",
    # Cursor's agent-shell identity, scrubbed even while its marker table is empty.
    "CURSOR_AGENT",
    "CURSOR_CONVERSATION_ID",
    "CURSOR_INVOKED_AS",
    "PI_CODING_AGENT_SESSION_ID",
    # Pi's bash sets this to the parent session's transcript path.
    "PI_SESSION_FILE",
    "PI_SESSION_ID",
})


def clean_child_env() -> dict[str, str]:
    """Copy ``os.environ`` minus ``IDENTITY_ENV_NAMES``.

    The project-dir names go too: each provider pins its child's cwd from the
    parent env before launching.
    """
    return {name: value for name, value in os.environ.items() if name not in IDENTITY_ENV_NAMES}
