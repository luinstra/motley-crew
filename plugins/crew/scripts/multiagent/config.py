"""Layered crew config loaders + typed validating getters.

Small, optional, PERSONAL config files tune the default panel choice (when
the user names no panel), the panel ROSTER (``[panels]``: what's *in* a preset),
the SEAT catalog (``[seats.<name>]`` for availability, model pins, per-provider
tunes, and whole new seats: resolved in ``seats.py`` over ``raw_layers()``, not
by a getter here), the NON-DISPATCH (review/council/run/probe) seat wall-clock
``[tuning].timeout`` and dispatch-WORK ``[dispatch].timeout`` wall clocks.
Provider floors raise the effective timeout only when the resolved value is
below the floor; agy's floor is its print timeout plus grace, about 8 minutes
by default, so the 1800-second default is not floored. The persistence loops'
wall clock (``[tuning].deadline_minutes``), the ``/crew:build`` implement-step
executor seat (``[build].executor`` + ``[build].executor_retries`` +
``[build].resume_executor``), and the per-provider ``/crew:dispatch`` write-mode
tuning (``[dispatch.<kind>]``, keys declared by each provider class's
``DISPATCH_OPTIONS``). The layers, highest precedence first:

  * project   ``<project>/.crew/config.toml`` (resolved against the shared
    ``crew_base()`` root, ``CLAUDE_PROJECT_DIR`` first then cwd, except a fallback
    cwd that is itself a terminal ``.crew`` artifact dir re-anchors to its parent
    with a one-time stderr advisory: the ONE resolver every ``.crew/`` path in the
    codebase now derives from, state layer and review engine alike),
  * harness   the CURRENT host's own user file, ``~/.claude/crew-config.toml``,
    ``~/.codex/crew-config.toml`` or ``~/.pi/crew-config.toml`` (the host is
    ``channels.current_host()``; a Cursor or unknown host has no harness file,
    and another host's file is never read), and
  * shared    ``~/.crew-config.toml`` (resolved against ``$HOME`` via
    ``Path.home()``).

The harness file is hand-written: nothing here (``scaffold-config`` included)
creates it, and ``crew doctor`` reports which layers loaded.

This module is a PURE loader: it imports NOTHING from ``cli``/``providers`` at
module load (so the providers can import it without a cycle, and it stays
independently testable): the only ``seats``/``providers``/``channels`` imports
are LAZY, inside the functions that need them. Each file is loaded ONCE per
process (memoized per path), and every getter VALIDATES and returns
``None``/the default on a missing/invalid value so callers never see a raw
exception or a bad-typed value.

Precedence (enforced HERE, each getter resolves per-key, project first):

    explicit CLI flag  >  project  >  harness  >  shared  >  built-in

For ``[seats.<name>]`` tables the resolution is PER-SEAT-PER-KEY: a project
``[seats.sol].model`` wins over a harness or shared one, and a seat tuned only
in a lower layer still applies (no whole-table deep-merge, key-by-key resolution
is predictable). The ``CREW_MA_*`` env surface is RETIRED: it is consulted nowhere.

Error handling (a review seat must NEVER die because of a config typo):
  * Missing file → no-op; getters return ``None`` (callers use defaults).
  * Malformed TOML (``TOMLDecodeError``) → warn once naming the file, ignore the
    WHOLE file, so resolution falls through to the next layer.
  * Bad individual field (wrong type / out-of-range) → that getter drops the
    field and keeps the built-in default, warning once; siblings unaffected.
  * Unknown ``default_panel``/``[panels]`` name or unknown seat in a roster list
    → validated against ``known_panel_names()`` (panel keys plus channel group
    tokens) / the known seat names;
    returns ``None`` / drops the entry (with a one-time warn) so callers never hit
    a raw ``KeyError``.

ALL diagnostics go to STDERR (never stdout, the orchestrator parses stdout
JSON). Warnings fire AT MOST ONCE per process: each memoized load plus a
per-warning-key guard. Extractors receive the layer's file PATH as their layer
label, so the keys are LAYER-QUALIFIED (``<field>:<path>``: a bad value in one
file never swallows a legitimate warning from another) and every warning names
the file it came from (``(config file: <path>)``).
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomllib  # stdlib 3.11+; the dispatcher (plugins/crew/crew) enforces that floor

from state_discovery import crew_base  # the ONE `.crew` root resolver (leaf, no cycle)


@dataclass(frozen=True)
class ConfigLayer:
    """One config source. ``scope`` is ``project`` or ``user``; ``loaded`` is
    True only when the file exists and parsed."""
    name: str
    path: Path
    scope: str
    data: dict
    loaded: bool


# The hosts that own a user config file, and its dir under $HOME.
_HARNESS_DIRS = {"claude": ".claude", "codex": ".codex", "pi": ".pi"}

# Parsed files, keyed by path: (data, loaded).
_layer_cache: dict[Path, tuple[dict, bool]] = {}

# Every layer path raw_layers() has produced: a warn key naming one gets the
# path appended to its message.
_layer_paths: set[str] = set()

# Keys of warnings already emitted this process (one-time-note guard).
_warned: set[str] = set()


def _project_dir() -> Path:
    """Project dir: the shared ``crew_base()`` resolver (``CLAUDE_PROJECT_DIR`` →
    cwd, except a terminal ``.crew`` fallback cwd re-anchors to its parent with a
    one-time stderr advisory), the ONE source every ``.crew/`` path derives from."""
    return crew_base()


def _config_path() -> Path:
    return _project_dir() / ".crew" / "config.toml"


def _global_config_path() -> Path:
    """Shared per-user config: ``~/.crew-config.toml`` (a single home dotfile, NOT
    a ``~/.crew/`` dir, which would collide with a per-repo ``.crew/`` if crew were
    ever run from ``$HOME``). Resolved against ``$HOME`` via ``Path.home()``."""
    return Path.home() / ".crew-config.toml"


def harness_config_path(host: str) -> Path | None:
    """``host``'s own user config (``~/.claude/crew-config.toml``,
    ``~/.codex/crew-config.toml`` or ``~/.pi/crew-config.toml``), or ``None`` for
    a host without one."""
    directory = _HARNESS_DIRS.get(host)
    return Path.home() / directory / "crew-config.toml" if directory else None


# --- public target-path wrappers (single source of truth for WHERE) ----------
# The scaffolder (``crew scaffold-config``) resolves its write targets through
# THESE so init and the runtime loader can never disagree on the file location.
# Thin delegators — the private functions stay the canonical implementation.

def repo_config_path() -> Path:
    """Public wrapper for the per-repo ``.crew/config.toml`` target path.

    Delegates to ``_config_path()`` so the scaffolder writes EXACTLY where the
    project layer reads, no second copy of the path logic."""
    return _config_path()


def global_config_path() -> Path:
    """Public wrapper for the shared ``~/.crew-config.toml`` target path.

    Delegates to ``_global_config_path()`` so the scaffolder writes EXACTLY where
    the shared layer reads, no second copy of the path logic."""
    return _global_config_path()


def config_file_note(key: str, message: str) -> str:
    """``message`` plus ``(config file: <path>)`` when ``key`` names a layer's
    path. Shared with ``seats._warn_once``, whose keys carry the same labels.
    The file is found only through the key, so a new per-file warn key must
    include the layer path."""
    path = next((p for p in _layer_paths if p in key), None)
    return f"{message} (config file: {path})" if path and path not in message else message


def _warn_once(key: str, message: str) -> None:
    """Emit a one-time stderr note keyed by ``key`` (never to stdout)."""
    if key in _warned:
        return
    _warned.add(key)
    print(f"crew config: {config_file_note(key, message)}", file=sys.stderr)


def _load_uncached(path: Path) -> tuple[dict, bool]:
    """Read + parse the config file at ``path`` → ``(data, loaded)``.

    Shared by every layer so the parse/error posture (missing → ``({}, False)``;
    malformed → warn + ``({}, False)``) is written once. Warn keys are
    path-qualified so every file warns independently.
    """
    try:
        raw = path.read_bytes()
    except OSError:
        return {}, False

    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except ValueError:  # TOMLDecodeError, UnicodeDecodeError, and tomllib's int digit limit
        # tomllib cannot partially parse a syntactically broken file — drop the
        # whole file and fall back to the lower layers for everything.
        _warn_once(f"malformed:{path}", f"{path} is not valid TOML; ignoring the whole file")
        return {}, False

    return (data if isinstance(data, dict) else {}), True


def raw_layers() -> list[ConfigLayer]:
    """The config layers, HIGHEST precedence first: project, the current host's
    harness file (when the host has one), shared.

    The one way out of this module for un-validated config data. The seat catalog
    (``seats.py``) does its own per-seat-per-key resolution over these, because a
    seat's tunes belong to the seat, not to a getter per key.
    """
    # Lazy: channels imports seats, which imports this module.
    from multiagent import channels

    host = channels.current_host()
    sources = [("project", "project", _config_path())]
    harness = harness_config_path(host)
    if harness is not None:
        sources.append((host, "user", harness))
    sources.append(("shared", "user", _global_config_path()))

    layers = []
    for name, scope, path in sources:
        if path not in _layer_cache:
            _layer_cache[path] = _load_uncached(path)
        data, loaded = _layer_cache[path]
        _layer_paths.add(str(path))
        layers.append(ConfigLayer(name, path, scope, data, loaded))
    return layers


def _reset_cache_for_tests() -> None:
    """Clear the memoized configs + one-time-warning guards (TESTS ONLY).

    The ONE reset path: it also clears everything DERIVED from the config, since a
    stale derived cache outlives the config it was built from. That means the seat
    catalog + its own warn guard (``seats._reset_for_tests``) and the provider
    registry, whose factories are bound to the catalog's rows. The registry import
    is function-local so this module stays a leaf that providers can import.
    """
    _layer_cache.clear()
    _layer_paths.clear()
    _warned.clear()

    from multiagent import channels, providers, seats

    seats._reset_for_tests()
    channels.set_capabilities(None)
    providers._REGISTRY = None


def _resolve(extract: Callable[[dict, str], Any]) -> Any:
    """The first non-``None`` ``extract(data, path)`` over the layers, project
    first: the per-key combinator every scalar getter shares. Every layer is
    extracted, not just up to the winner, so a shadowed bad value still warns."""
    values = [extract(layer.data, str(layer.path)) for layer in raw_layers()]
    return next((v for v in values if v is not None), None)


def _is_user_layer(label: str) -> bool:
    """Whether ``label`` names a user (harness or shared) layer's file. Matched
    exactly against the labels ``raw_layers`` hands out, so anything else (the
    project file included) fails closed."""
    return any(layer.scope == "user" and str(layer.path) == label
               for layer in raw_layers())


# --- panel-name validation set (panels ∪ [panels] keys ∪ group tokens) ---

def known_panel_names() -> set[str]:
    """Valid panel names: the shipped panels ∪ the configured ``[panels]`` keys
    (what the catalog's ``merged_panels()`` resolves) ∪ the channel group tokens,
    which the panel resolver expands to that channel's seats. Lazy-imports
    ``seats`` so this module stays a pure leaf at load."""
    from multiagent import seats

    return set(seats.merged_panels()) | seats.group_token_names()


# --- default_panel ------------------------------------------------------------

def _extract_default_panel(data: dict, layer: str) -> str | None:
    val = data.get("default_panel")
    if val is None:
        return None
    if not isinstance(val, str) or val not in known_panel_names():
        _warn_once(
            f"default_panel:{layer}",
            f"default_panel={val!r} is not a known panel "
            f"({', '.join(sorted(known_panel_names()))}); ignoring",
        )
        return None
    return val


def default_panel() -> str | None:
    """The configured default panel name, validated against the resolved panel
    names (``seats.merged_panels()``) plus the channel group tokens
    (``known_panel_names()``). ``None`` when unset/invalid in every layer so
    the caller falls back to ``full`` and never hits a raw ``KeyError`` (project >
    harness > shared)."""
    return _resolve(_extract_default_panel)


# --- debate_panel -------------------------------------------------------------

def _extract_debate_panel(data: dict, layer: str) -> str | None:
    debate_tbl = data.get("debate")
    if not isinstance(debate_tbl, dict):
        return None
    val = debate_tbl.get("panel")
    if val is None:
        return None
    if not isinstance(val, str) or val not in known_panel_names():
        _warn_once(
            f"debate_panel:{layer}",
            f"[debate].panel={val!r} is not a known panel "
            f"({', '.join(sorted(known_panel_names()))}); ignoring",
        )
        return None
    return val


def debate_panel() -> str | None:
    """The configured ``/crew:debate`` default panel (``[debate].panel``), validated
    against the resolved panel names (``seats.merged_panels()``) plus the channel
    group tokens (``known_panel_names()``, project > harness > shared).
    ``None`` when unset/invalid so the caller falls back to ``default_panel()`` then
    ``full``."""
    return _resolve(_extract_debate_panel)


# --- dispatch seat ------------------------------------------------------------

def _extract_dispatch_seat(data: dict, layer: str) -> str | None:
    """Validate one layer's ``[dispatch].seat`` against the SEAT registry.

    ⚠ Mirrors ``_extract_debate_panel``'s SHAPE but NOT its validation TARGET:
    dispatch resolves to ONE concrete registered seat for external execution, so the value is
    checked against ``known_seat_names()`` (the seat registry) — NOT
    ``known_panel_names()``. A panel name or a group token like ``"cursor"`` is
    therefore INVALID here (warn once + ``None``), since dispatch is single-seat
    and a group token names no concrete seat.
    """
    dispatch_tbl = data.get("dispatch")
    if not isinstance(dispatch_tbl, dict):
        return None
    val = dispatch_tbl.get("seat")
    if val is None:
        return None
    # Lazy import (call-time) keeps this module a pure leaf at load (same pattern
    # as known_panel_names).
    from multiagent.providers import known_seat_names

    if not isinstance(val, str) or val not in known_seat_names():
        _warn_once(
            f"dispatch_seat:{layer}",
            f"[dispatch].seat={val!r} is not a known registered seat "
            f"({', '.join(known_seat_names())}); ignoring",
        )
        return None
    return val


def dispatch_seat() -> str | None:
    """The configured ``/crew:dispatch`` default seat (``[dispatch].seat``),
    validated against ``known_seat_names()`` (project > harness > shared). ``None``
    when unset/invalid in every layer so the caller falls back to the built-in
    ``luna``."""
    return _resolve(_extract_dispatch_seat)


# --- dispatch provider options ([dispatch.<kind>]) -----------------------------

def _extract_dispatch_options(
    data: dict, layer: str, kind: str, specs: dict, exec_kinds: set,
) -> dict:
    """One layer's validated ``[dispatch.<kind>]`` partial dict (may be empty).

    Two passes over the layer's ``[dispatch]`` table, warn-and-drop throughout
    (dispatch never aborts on config), each warn one-time per process under a
    DISTINCT ``_warn_once`` grammar so a table-level and a key-level warn can
    never collide with or suppress each other:

      * root grammar ``dispatch_options_root:{layer}`` — ``[dispatch]`` itself is
        not a table (``dispatch = "oops"``): the layer contributes nothing (the
        seat getter already returns None silently for this shape, so this warn
        has exactly one owner).
      * table grammar ``dispatch_options_table:{layer}:{name}`` — hygiene over
        EVERY key of ``[dispatch]``: ``"seat"`` and ``"timeout"`` are reserved and
        skipped silently
        (the other getter's key); a dict named after an executor-bearing kind is
        a provider table; anything else (unknown table like ``[dispatch.codx]``,
        a seat-name table like ``[dispatch.luna]``, scalar junk like
        ``codex = "oops"``) warns and is ignored.
      * key grammar ``dispatch_options:{layer}:{kind}:{key}`` — per-key type
        rules for the REQUESTED kind's table only (str: non-empty and
        non-whitespace; bool: a literal TOML boolean; unknown key: warn naming
        the valid key set, or the no-options-yet note for an empty declaration).
    """
    dispatch_tbl = data.get("dispatch")
    if dispatch_tbl is None:
        return {}
    if not isinstance(dispatch_tbl, dict):
        _warn_once(
            f"dispatch_options_root:{layer}",
            f"[dispatch] must be a table; ignoring {dispatch_tbl!r}",
        )
        return {}

    # Table-level hygiene runs over the WHOLE [dispatch] table on every call
    # (the _warn_once keys keep each note one-time per process).
    kinds_list = ", ".join(sorted(exec_kinds))
    for name, val in dispatch_tbl.items():
        if name in {"seat", "timeout"}:
            continue  # reserved: dispatch getter keys
        if name in exec_kinds and isinstance(val, dict):
            continue  # a provider table; key validation is lazy (requested kind only)
        if name in exec_kinds:
            _warn_once(
                f"dispatch_options_table:{layer}:{name}",
                f"[dispatch].{name} must be a table ([dispatch.{name}]); "
                f"ignoring {val!r}",
            )
        else:
            _warn_once(
                f"dispatch_options_table:{layer}:{name}",
                f"[dispatch.{name}] is not a provider options table: tables "
                f"under [dispatch] are keyed by provider kind ({kinds_list}), "
                f"not seat name; ignoring it",
            )

    tbl = dispatch_tbl.get(kind)
    if not isinstance(tbl, dict):
        # Absent, or scalar junk (which the hygiene pass above already warned on).
        return {}
    out: dict = {}
    for key, val in tbl.items():
        if key not in specs:
            if not specs:
                _warn_once(
                    f"dispatch_options:{layer}:{kind}:{key}",
                    f"provider {kind!r} supports no dispatch options yet; "
                    f"ignoring [dispatch.{kind}].{key}",
                )
            else:
                _warn_once(
                    f"dispatch_options:{layer}:{kind}:{key}",
                    f"[dispatch.{kind}].{key} is not a dispatch option; valid "
                    f"keys for [dispatch.{kind}]: {', '.join(sorted(specs))}",
                )
            continue
        expected = specs[key][0]
        if expected is str:
            # bool/int are not str, so one isinstance covers the wrong-type case;
            # empty/whitespace is rejected too (an empty --profile is a typo).
            if not isinstance(val, str) or not val.strip():
                _warn_once(
                    f"dispatch_options:{layer}:{kind}:{key}",
                    f"[dispatch.{kind}].{key} must be a non-empty string; "
                    f"ignoring {val!r}",
                )
                continue
        elif expected is bool:
            if not isinstance(val, bool):
                _warn_once(
                    f"dispatch_options:{layer}:{kind}:{key}",
                    f"[dispatch.{kind}].{key} must be a boolean; ignoring {val!r}",
                )
                continue
        else:
            # DISPATCH_OPTIONS declares str/bool only (the parity test pins it);
            # an undeclared type is dropped rather than half-validated.
            _warn_once(
                f"dispatch_options:{layer}:{kind}:{key}",
                f"[dispatch.{kind}].{key} has an unsupported declared type; "
                f"ignoring {val!r}",
            )
            continue
        out[key] = val
    return out


def dispatch_provider_options(kind: str) -> dict:
    """The validated ``[dispatch.<kind>]`` options for one provider KIND.

    Tables are keyed by provider kind, not seat name (sol and luna share
    invocation mechanics), and the valid keys per kind come from each provider
    class's ``DISPATCH_OPTIONS`` declaration (lazy call-time import,
    ``from multiagent.providers import dispatch_options_by_kind``, the same
    sanctioned pattern as ``_extract_dispatch_seat``).

    Key-level validation is LAZY: it fires at consumption time, for the
    REQUESTED kind's table only, so a wrong-typed key in another known kind's
    table (say ``[dispatch.cursor] force = "yes"`` while dispatching sol)
    warns only when THAT kind is dispatched. There is no whole-config lint pass;
    what does run on every call is the table-level hygiene scan over the whole
    ``[dispatch]`` table (unknown tables, scalar junk, a non-table
    ``[dispatch]``).

    Merge: each layer is validated into its own partial dict, and the partials
    are applied lowest precedence first, so the result is the per-key UNION
    (a higher layer wins per KEY, presence-based, never truthiness-based: a
    valid ``false`` beats a lower ``true``, while an invalid value is dropped
    from its layer's partial so the lower value survives). Returns ``{}`` when
    nothing valid is configured.

    An unknown ``kind`` returns ``{}`` silently with NO hygiene scan and NO warn
    (defensive: cmd_dispatch only passes catalog kinds; a future caller must not
    assume hygiene ran).
    """
    from multiagent.providers import dispatch_options_by_kind

    by_kind = dispatch_options_by_kind()
    if kind not in by_kind:
        return {}
    specs = by_kind[kind]
    # Registered provider kinds supply the valid-kind set for this hygiene scan.
    exec_kinds = set(by_kind)
    merged: dict = {}
    for layer in reversed(raw_layers()):
        merged.update(_extract_dispatch_options(
            layer.data, str(layer.path), kind, specs, exec_kinds))
    return merged


# --- build executor -----------------------------------------------------------

def _extract_build_executor(data: dict, layer: str) -> str | None:
    """Validate one layer's ``[build].executor`` as a RAW string seat name.

    Deliberately does NOT check known-ness or write-capability: the sentinel
    ``crew:executor`` is a legitimate value that is NOT a registered subprocess
    seat, so a ``known_seat_names()`` gate here would reject the default. The
    loud exit-2 rejection of an unknown / off-host Claude / read-only seat belongs to the
    ``build-executor`` command, which also applies the resolution precedence a
    config getter never sees (an active build loop's stamped executor, then the
    ``--executor`` flag, then this config value, then the builtin). Only the TYPE
    is checked here: a non-string warns once + ``None``.
    """
    build_tbl = data.get("build")
    if not isinstance(build_tbl, dict):
        return None
    val = build_tbl.get("executor")
    if val is None:
        return None
    if not isinstance(val, str):
        _warn_once(
            f"build_executor:{layer}",
            f"[build].executor must be a string seat name; ignoring {val!r}",
        )
        return None
    return val


def build_executor() -> str | None:
    """The configured ``/crew:build`` implement-step executor (``[build].executor``),
    a RAW string (project > harness > shared). ``None`` when unset in every layer so the caller
    falls back to the built-in ``crew:executor`` sentinel. Known-ness and
    write-capability are the command's to validate, not this getter's."""
    return _resolve(_extract_build_executor)


def _extract_build_executor_retries(data: dict, layer: str) -> int | None:
    """Validate one layer's ``[build].executor_retries`` as an int in 0..2.

    Mirrors ``_extract_default_timeout``'s posture: bool is an int subclass, so
    reject it explicitly; out-of-range / non-int warns once + ``None`` (the command
    treats ``None`` as the safe default 0, so ``= 3`` warns and falls to 0, never
    silently clamps to 2). The cap is 2 because a retry stacks on the failed
    attempt's partial edits (see the seam's failure policy)."""
    build_tbl = data.get("build")
    if not isinstance(build_tbl, dict):
        return None
    val = build_tbl.get("executor_retries")
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int) or val < 0 or val > 2:
        _warn_once(
            f"build_executor_retries:{layer}",
            f"[build].executor_retries must be an integer between 0 and 2; "
            f"ignoring {val!r}",
        )
        return None
    return val


def build_executor_retries() -> int | None:
    """``[build].executor_retries``, the seam's bounded retry count (project >
    harness > shared), validated 0..2. ``None`` when unset/invalid so the command uses its
    safe default 0."""
    return _resolve(_extract_build_executor_retries)


def _extract_build_resume_executor(data: dict, layer: str) -> bool | None:
    """Validate one layer's ``[build].resume_executor`` as a boolean."""
    build_tbl = data.get("build")
    if not isinstance(build_tbl, dict):
        return None
    val = build_tbl.get("resume_executor")
    if val is None:
        return None
    if not isinstance(val, bool):
        _warn_once(
            f"build_resume_executor:{layer}",
            f"[build].resume_executor must be a boolean; ignoring {val!r}",
        )
        return None
    return val


def build_resume_executor() -> bool:
    """Resolve ``[build].resume_executor``, project > harness > shared.

    Unlike ``build_executor_retries``, whose safe default is 0, this toggle is
    default-ON: unset or invalid configuration resolves to ``True``.
    """
    resolved = _resolve(_extract_build_resume_executor)
    return True if resolved is None else resolved


# --- default timeout ----------------------------------------------------------

def _extract_default_timeout(data: dict, layer: str) -> int | None:
    tuning = data.get("tuning")
    if not isinstance(tuning, dict):
        return None
    val = tuning.get("timeout")
    if val is None:
        return None
    # bool is a subclass of int — reject it explicitly so `timeout = true`
    # doesn't sneak through as 1.
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        _warn_once(
            f"timeout:{layer}",
            f"[tuning].timeout must be a positive integer; ignoring {val!r}",
        )
        return None
    return val


def default_timeout() -> int | None:
    """Resolve the NON-DISPATCH (review/council/run/probe) seat wall-clock from
    ``[tuning].timeout`` (project > harness > shared), or return ``None`` so the caller
    keeps its built-in default."""
    return _resolve(_extract_default_timeout)


# --- dispatch timeout --------------------------------------------------------

def _extract_dispatch_timeout(data: dict, layer: str) -> int | None:
    dispatch = data.get("dispatch")
    if not isinstance(dispatch, dict):
        return None
    val = dispatch.get("timeout")
    if val is None:
        return None
    # bool is a subclass of int, reject it explicitly so `timeout = true`
    # doesn't sneak through as 1.
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        _warn_once(
            f"dispatch_timeout:{layer}",
            f"[dispatch].timeout must be a positive integer; ignoring {val!r}",
        )
        return None
    return val


def dispatch_timeout() -> int | None:
    """Resolve the dispatch-WORK wall-clock from ``[dispatch].timeout``
    (project > harness > shared), or return ``None`` for builtin 1800. Provider floors
    raise the effective timeout only when the resolved value is
    below the floor; agy's floor is its print timeout plus grace, about 8
    minutes by default, so the 1800-second default is not floored."""
    return _resolve(_extract_dispatch_timeout)


# --- loop deadline ------------------------------------------------------------

def _extract_deadline_minutes(data: dict, layer: str) -> int | None:
    tuning = data.get("tuning")
    if not isinstance(tuning, dict):
        return None
    val = tuning.get("deadline_minutes")
    if val is None:
        return None
    # Lazy import (call-time) keeps this module a pure leaf at load, and keeps the
    # policy ceiling single-sourced with the one `crew state init` enforces.
    from models import MAX_DEADLINE_MINUTES, NO_DEADLINE

    # bool is an int subclass: reject it explicitly. The bounds are the same
    # ones `--deadline-minutes` is policed by. Exactly 0 is the deliberate
    # clock-off opt-out (the stop-fires cap keeps bounding the loop), honored
    # from the USER layers only (the harness file and the shared file): they
    # live outside the project and take an out-of-band edit, while the project
    # .crew/config.toml sits in the tree the bounded agent writes to routinely,
    # which would make the opt-out one Write away from the thing it bounds.
    # The harness file (~/.claude, ~/.codex or ~/.pi crew-config.toml, selected
    # by the detected host or CREW_HOST) is a user file, so it can honor 0.
    #
    # This closes the ROUTINE channels (templated CLI, in-tree config), which is
    # the whole promise: like every bound here, it is a convention, not a
    # sandbox. A caller that fakes HOME or hand-writes the state marker has left
    # the sanctioned paths as deliberately and visibly as one that edits the
    # real user file, and no config-layer logic can attest filesystem
    # identity.
    if (not isinstance(val, bool) and isinstance(val, int)
            and val == NO_DEADLINE):
        if _is_user_layer(layer):
            return NO_DEADLINE
        _warn_once(
            f"deadline_minutes:{layer}",
            f"[tuning].deadline_minutes = 0 (no deadline) is honored only in "
            f"a user file (the current host's ~/.claude, ~/.codex or ~/.pi "
            f"crew-config.toml, or the shared ~/.crew-config.toml); "
            f"ignoring it here",
        )
        return None
    if (isinstance(val, bool) or not isinstance(val, int)
            or val <= 0 or val > MAX_DEADLINE_MINUTES):
        _warn_once(
            f"deadline_minutes:{layer}",
            f"[tuning].deadline_minutes must be an integer between 1 and "
            f"{MAX_DEADLINE_MINUTES} (or 0, in the harness or shared user file "
            f"only); ignoring {val!r}",
        )
        return None
    return val


def deadline_minutes() -> int | None:
    """``[tuning].deadline_minutes``, the persistence loops' wall-clock bound
    (project > harness > shared), or ``None`` so `crew state init` keeps its
    built-in default. An explicit ``--deadline-minutes`` flag still wins over
    every layer."""
    return _resolve(_extract_deadline_minutes)


# --- [pi.models] ----------------------------------------------------------------

def pi_models() -> dict[str, str]:
    """``[pi.models]``: a role's model alias (the ``model:`` an agent file pins)
    to the exact Pi ``provider/id`` that ``crew agent-run`` passes. Merged per
    key, project > harness > shared; a non-string or blank value is dropped with
    a warn so a lower layer's mapping still applies."""
    merged: dict[str, str] = {}
    for layer in reversed(raw_layers()):
        pi = layer.data.get("pi")
        models = pi.get("models") if isinstance(pi, dict) else None
        if not isinstance(models, dict):
            continue
        for alias, model in models.items():
            if isinstance(model, str) and model.strip():
                merged[alias] = model.strip()
            else:
                _warn_once(
                    f"pi_models:{layer.path}:{alias}",
                    f"[pi.models].{alias} must be a non-empty string; ignoring {model!r}",
                )
    return merged


# --- [panels] roster (new) ----------------------------------------------------

def _extract_panels(data: dict, layer: str) -> dict[str, list[str]] | None:
    """Validate one layer's ``[panels]`` table → ``{name: [seat, ...]}`` or ``None``.

    Each entry must be a list of KNOWN seat names (registry subprocess seats ∪ the
    catalog's Task seats ∪ the group tokens, for parity with ``--seats``); unknown
    names are dropped (warn once). An entry that isn't a list, or whose every
    element drops, is omitted. A present-but-non-table ``[panels]`` → ``None``
    (warn once)."""
    tbl = data.get("panels")
    if tbl is None:
        return None
    if not isinstance(tbl, dict):
        _warn_once(f"panels:{layer}", f"[panels] must be a table; ignoring {tbl!r}")
        return None

    # Lazy import (call-time) keeps this module a pure leaf at load.
    from multiagent import seats
    from multiagent.providers import known_seat_names

    seat_names = set(known_seat_names()) | set(seats.task_seats())
    valid = seat_names | set(seats.group_tokens())
    out: dict[str, list[str]] = {}
    for name, members in tbl.items():
        if not isinstance(members, list):
            _warn_once(
                f"panels:{layer}:{name}",
                f"[panels].{name} must be a list of seat names; ignoring {members!r}",
            )
            continue
        # Panel names and SEAT names are one namespace (--panel vs --seats would
        # otherwise resolve the same word to two different rosters). The seat
        # wins: a panel row named after a live seat is dropped. Group tokens are
        # deliberately NOT in this check: `cursor` is both a group token and a
        # built-in preset name, and redefining the built-in presets via [panels]
        # is a documented capability (no seat can bear a group-token name, so no
        # real collision is possible there).
        if name in seat_names:
            _warn_once(
                f"panels:{layer}:{name}:seat-collision",
                f"[panels].{name} collides with a seat of the same name; "
                f"ignoring the panel (the seat wins)",
            )
            continue
        kept: list[str] = []
        for m in members:
            if isinstance(m, str) and m in valid:
                kept.append(m)
            else:
                _warn_once(
                    f"panels:{layer}:{name}:{m!r}",
                    f"[panels].{name} names unknown seat {m!r}; dropping it",
                )
        if kept:
            out[name] = kept
    return out or None


def panels() -> dict[str, list[str]] | None:
    """The resolved ``[panels]`` roster (a higher layer overrides a lower one PER
    NAME: whole list per name, no deep-merge of list contents), or ``None`` when
    no layer defines a valid ``[panels]`` table."""
    merged: dict[str, list[str]] = {}
    for layer in reversed(raw_layers()):
        merged.update(_extract_panels(layer.data, str(layer.path)) or {})
    return merged or None
