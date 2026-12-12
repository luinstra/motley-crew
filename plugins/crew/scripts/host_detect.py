"""Stdlib-only host detection for the hook entry points."""

from collections.abc import Mapping
import os
import sys

from host_policy import detect_host as _policy_detect_host

_warned: set[str] = set()


def _warn_once(key: str, message: str) -> None:
    if key in _warned:
        return
    _warned.add(key)
    print(message, file=sys.stderr)


def _detect_host(env: Mapping[str, str]) -> str:
    """Apply the shared host policy without importing the engine."""
    return _policy_detect_host(env, _warn_once)


def detect_host() -> str:
    """Return the current host, defaulting to ``unknown`` on no markers."""
    return _detect_host(os.environ)
