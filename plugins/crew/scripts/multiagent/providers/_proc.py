"""Shared subprocess runner that ties a provider CLI's whole process GROUP to crew.

A seat's CLI commonly spawns its OWN children (billable API calls, MCP servers);
killing only the direct child leaves those grandchildren running. Two ways a run
can end early are covered:

- Timeout: the child leads its own process group (``start_new_session``), and
  :func:`terminate_process_group` escalates SIGTERM → SIGKILL across that whole
  group up to a hard deadline, so a hung invocation can neither orphan
  grandchildren nor pin its worker thread.
- crew itself is killed: the session boundary that makes the group reapable also
  detaches it from crew's own group, so a SIGKILL of crew would leave the
  provider running and billing. On POSIX a small supervisor therefore leads the
  group and launches the provider, watching a pipe only crew holds open; EOF on
  it means crew is gone, so the supervisor kills the group. A timeout closes
  that pipe first, so while the provider is still running the supervisor owns
  the escalation there too and finishes it even if crew dies mid-grace; crew's
  own group reap is the backstop, and the only reap once the provider has
  already exited (the supervisor exits with it).
"""

from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import time


# Hard deadline (seconds) for reaping after SIGTERM/SIGKILL so a hung invocation
# can't pin its worker thread indefinitely. Split half/half across the two
# escalation waits (matches agy's original REAP_DEADLINE_SECONDS behavior).
REAP_DEADLINE_SECONDS = 10


class ReapedTimeout:
    """Sentinel returned by :func:`run_reaped` when the wall-clock timeout
    fired and the child's process group has been reaped."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debug aid only
        return "<ReapedTimeout>"


# Singleton sentinel — callers compare with ``is TIMEOUT``.
TIMEOUT = ReapedTimeout()


# Run as ``python -I -S -c _SUPERVISOR_SRC <live_r> <status_w> -- <argv...>``. It
# ignores TERM/INT so a group-wide SIGTERM cannot stop it before it escalates,
# and resets both to default in the provider (an ignored disposition survives
# exec). It stays single-threaded, which is what makes ``preexec_fn`` safe. The
# provider keeps the default ``close_fds``: a provider holding ``status_w`` would
# hide the launch EOF crew waits on. A launch error is written to the status pipe
# as ``<errno>:<text>``; a provider killed by a signal is re-raised on the
# supervisor, so crew sees the same negative returncode as a direct launch.
_SUPERVISOR_SRC = r"""
import errno, os, select, signal, subprocess, sys, time
live_r, status_w = int(sys.argv[1]), int(sys.argv[2])
argv = sys.argv[4:]

def kill_group():
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(os.getpgrp(), sig)
        except OSError:
            pass
        time.sleep(3)
    raise SystemExit(1)

def child_signals():
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_DFL)

signal.signal(signal.SIGTERM, signal.SIG_IGN)
signal.signal(signal.SIGINT, signal.SIG_IGN)
try:
    provider = subprocess.Popen(argv, preexec_fn=child_signals)
except Exception as exc:
    code = getattr(exc, "errno", None) or errno.EIO
    text = getattr(exc, "strerror", None) or str(exc)
    os.write(status_w, f"{code}:{text}".encode("utf-8", "replace"))
    raise SystemExit(127)
os.close(status_w)
while True:
    # Poll first: crew closes the lifeline before its timeout TERM, so a provider
    # that died of that TERM still finds EOF here and the escalation stays ours.
    rc = provider.poll()
    wait = 0.1 if rc is None else 0
    if select.select([live_r], [], [], wait)[0] and os.read(live_r, 1) == b"":
        kill_group()
    if rc is not None:
        break
if rc < 0:
    if -rc != signal.SIGKILL:
        signal.signal(-rc, signal.SIG_DFL)
    os.kill(os.getpid(), -rc)
raise SystemExit(rc if rc >= 0 else 128 - rc)
"""


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        # EPERM: a member exists but is not ours to signal; treat as alive.
        return True
    return True


def terminate_process_group(proc: subprocess.Popen) -> None:
    """SIGTERM → SIGKILL → hard-deadline reap of ``proc``'s process GROUP.

    Requires ``proc`` to have been started with ``start_new_session=True``, so
    the group id IS ``proc.pid``. The group is signalled by that known id even
    when the leader has already exited: a grandchild that still holds the
    output pipes is exactly what made ``communicate()`` time out, and the group
    outlives its leader. Escalation waits on the GROUP emptying, not on the
    leader, so a TERM-trapping descendant still gets SIGKILL.
    """
    # shortcut: once the group empties and its leader is reaped, the pgid can be
    # reused before a late signal lands, a narrow window a sole user won't hit;
    # revisit if the reaper ever runs long-lived.
    pgid = proc.pid

    def _signal(sig: int) -> None:
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, OSError):
            pass

    def _wait_group_empty(limit: float) -> bool:
        deadline = time.monotonic() + limit
        while True:
            # Reap the leader if it exited: an unreaped zombie keeps the group
            # looking non-empty until the full deadline.
            proc.poll()
            if not _group_alive(pgid):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)

    _signal(signal.SIGTERM)
    if not _wait_group_empty(REAP_DEADLINE_SECONDS / 2):
        _signal(signal.SIGKILL)
        _wait_group_empty(REAP_DEADLINE_SECONDS / 2)
    # Last resort: don't block the worker thread forever on the leader.
    try:
        proc.wait(timeout=0.1)
    except subprocess.TimeoutExpired:
        pass
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def run_reaped(
    argv,
    *,
    input_text: str | None = None,
    timeout: float,
    cwd: str | None = None,
    env: dict | None = None,
):
    """Run ``argv`` and return ``(returncode, stdout, stderr)`` or :data:`TIMEOUT`.

    stdout/stderr are captured as text. ``input_text`` (when not None) is fed on
    stdin (else stdin is DEVNULL). On timeout the child's whole process group is
    reaped (SIGTERM → SIGKILL) and the :data:`TIMEOUT` sentinel is returned. On
    POSIX the provider runs under the supervisor described above, which keeps
    its output, returncode, and launch errors (``FileNotFoundError`` included)
    identical to a direct launch; elsewhere it is launched directly.
    """
    deadline = time.monotonic() + timeout
    launch_argv, pass_fds = argv, ()
    # Pipe ends still open, by name. Each is popped as it closes, so none closes
    # twice (seats run on threads: a second close could hit another thread's
    # reused fd), and the finally closes the rest on any exit.
    fds = {}
    try:
        if os.name == "posix":
            import fcntl
            fds["live_r"], fds["live_w"] = os.pipe()
            fds["status_r"], fds["status_w"] = os.pipe()
            for name, fd in fds.items():
                # A crew started with fd 0-2 closed gets them back from os.pipe(),
                # and the supervisor's stdio dup2 would clobber its ends there.
                if fd <= 2:
                    fds[name] = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 3)
                    os.close(fd)
            launch_argv = [sys.executable, "-I", "-S", "-c", _SUPERVISOR_SRC,
                           str(fds["live_r"]), str(fds["status_w"]), "--", *argv]
            pass_fds = (fds["live_r"], fds["status_w"])
        try:
            proc = subprocess.Popen(
                launch_argv,
                stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,  # own process group → reap children on timeout
                cwd=cwd,
                env=env,
                pass_fds=pass_fds,
            )
        finally:
            for name in ("live_r", "status_w"):  # the supervisor's ends
                if name in fds:
                    os.close(fds.pop(name))
        try:
            if "status_r" in fds:
                status = b""
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select(
                            [fds["status_r"]], [], [], remaining)[0]:
                        raise subprocess.TimeoutExpired(argv, timeout)
                    chunk = os.read(fds["status_r"], 4096)
                    if not chunk:
                        break
                    status += chunk
                if status:
                    # The supervisor exits right after reporting: reap it and close the pipes.
                    proc.communicate()
                    number, _, detail = status.decode("utf-8", "replace").partition(":")
                    raise OSError(int(number), detail, argv[0])
            stdout, stderr = proc.communicate(
                input=input_text, timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            if "live_w" in fds:
                # Closing the lifeline BEFORE the backstop's TERM hands the TERM,
                # grace, KILL escalation to the supervisor, which then finishes it
                # even if crew is killed mid-grace.
                os.close(fds.pop("live_w"))
            terminate_process_group(proc)
            return TIMEOUT
        # shortcut: a grandchild that outlives a provider which exited normally
        # is not reaped (the supervisor exits with the provider); revisit if a
        # provider is ever seen leaving daemons behind.
        return proc.returncode, stdout, stderr
    finally:
        # Any exit from above, an exception included, closes live_w: a
        # supervisor still running reads that EOF and kills the group.
        for fd in fds.values():
            os.close(fd)
