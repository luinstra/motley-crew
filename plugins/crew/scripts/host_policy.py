"""The one host-detection policy, shared by the hook entry points and the engine.

Stdlib-only: the hooks import it without loading the engine.
"""

from collections.abc import Callable, Mapping

# Two independent Codex-host captures agreed on these exact names (see
# docs/codex-host.md); neither appears in a genuine Claude host env.
# CODEX_COMPANION_* names are deliberately not included: genuine Claude hosts
# carry those companion vars. CODEX_CI was observed too but not adopted (a
# CI-flavored name is the likeliest future collision).
CODEX_HOST_MARKERS: tuple[str, ...] = (
    "CODEX_THREAD_ID",
    "CODEX_SANDBOX_NETWORK_DISABLED",
)
CURSOR_HOST_MARKERS: tuple[str, ...] = ()
# Pi sets this in its own process env, so every child of a Pi session sees it.
PI_HOST_MARKERS: tuple[str, ...] = ("PI_CODING_AGENT",)
CLAUDE_HOST_MARKERS: tuple[str, ...] = (
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
)
KNOWN_HOSTS = ("claude", "codex", "cursor", "pi")


def detect_host(env: Mapping[str, str], warn: Callable[[str, str], None]) -> str:
    """Resolve ``CREW_HOST`` first, else markers in Pi > Codex > Cursor > Claude order.

    Empty-valued markers count as absent. ``warn(key, message)`` reports an
    invalid override. A Claude or Codex session launched from inside Pi
    inherits Pi's marker and detects as pi; ``CREW_HOST`` overrides that.
    """
    override = env.get("CREW_HOST", "")
    if override:
        normalized = override.casefold()
        if normalized in KNOWN_HOSTS:
            return normalized
        warn(
            "invalid-crew-host",
            f"crew: CREW_HOST={override!r} is not a known host ({', '.join(KNOWN_HOSTS)}); "
            "treating the host as unknown (no native channel)",
        )
        return "unknown"

    for host, markers in (
        ("pi", PI_HOST_MARKERS),
        ("codex", CODEX_HOST_MARKERS),
        ("cursor", CURSOR_HOST_MARKERS),
        ("claude", CLAUDE_HOST_MARKERS),
    ):
        if any(env.get(marker) for marker in markers):
            return host
    return "unknown"
