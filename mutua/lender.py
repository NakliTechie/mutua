"""Run an explicitly configured worker while the owner is idle on macOS."""
import os
import re
import signal
import subprocess as sp
from pathlib import Path
from threading import Event
from time import monotonic
from math import isfinite


def idle_seconds():
    def read(*cmd):
        return sp.check_output(cmd, timeout=2, text=True)
    if int(read("/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level")) != 1:
        return -1
    tree = read("/usr/sbin/ioreg", "-r", "-c", "IOHIDSystem", "-d", "1")
    values = re.findall(r'"HIDIdleTime"\s*=\s*(\d+)', tree)
    return min(map(int, values)) / 1e9 if values else -1


def _signal_group(group, sig):
    try:
        os.killpg(group, sig)
    except PermissionError:
        # Darwin can report EPERM while a process group is disappearing.
        # Only treat it as gone if no live member remains.
        rows = sp.check_output(["/bin/ps", "-axo", "pgid=,stat="], text=True, timeout=2)
        if any(int(g) == group and not state.startswith("Z")
               for g, state in (line.split() for line in rows.splitlines())):
            raise
        raise ProcessLookupError(group) from None


def stop_group(child, grace=3):
    """Signal only the dedicated session, including descendants of a dead leader."""
    try:
        _signal_group(child.pid, signal.SIGTERM)
        end = monotonic() + grace
        while monotonic() < end:
            child.poll()
            _signal_group(child.pid, 0)
            Event().wait(0.05)
        _signal_group(child.pid, signal.SIGKILL)
        deadline = monotonic() + 5
        while monotonic() < deadline:
            child.poll()
            _signal_group(child.pid, 0)
            Event().wait(.05)
        child.poll()
        _signal_group(child.pid, 0)
        raise TimeoutError("Worker group has not exited")
    except ProcessLookupError:
        pass
    child.wait(timeout=5)


def serve(command, stop: Event, *, idle=60, cooldown=15, poll=1, pause=None,
          sample=idle_seconds, notify=print, cooldown_during_pause=False):
    """Supervise one worker. A missing sensor or memory pressure revokes the loan."""
    if (not command or not all(isfinite(x) and x >= 0 for x in (idle, cooldown, poll))
            or poll == 0):
        raise ValueError("Invalid worker or timing")
    if cooldown_during_pause and not pause:
        raise ValueError("Overlapping cooldown requires a pause file")
    marker = Path(pause) if pause else None
    child = None
    healthy_since = None
    eligible_at = 0
    try:
        while not stop.is_set():
            paused = False
            try:
                paused = bool(marker and marker.exists())
                # Revoke immediately. Only sample under pause once the worker is gone.
                monitor = cooldown_during_pause and child is None
                allowed = (not paused or monitor) and sample() >= idle
                if allowed and not paused and marker and marker.exists():
                    # The owner may pause while the sensors are being read.
                    paused = True
                    allowed = monitor
            except (OSError, ValueError, sp.SubprocessError):
                allowed = False
            if stop.is_set():
                break
            if child and child.poll() is not None:
                raise ChildProcessError(f"worker exited {child.returncode}")
            now = monotonic()
            if not allowed:
                healthy_since = None
                eligible_at = None if paused and cooldown_during_pause else now + cooldown
                if child:
                    stop_group(child)
                    child = None
                    notify("withdrawing")
                    notify("released")
            elif child is None:
                # Ordinary recovery counts from the last failed poll. A manual
                # pause can credit only observed healthy time without a worker.
                if healthy_since is None:
                    healthy_since = now
                if paused or eligible_at is None:
                    eligible_at = healthy_since + cooldown
                if not paused and now >= eligible_at:
                    child = sp.Popen(command, start_new_session=True, stdin=sp.DEVNULL)
                    notify(f"started {child.pid}")
            stop.wait(poll)
    finally:
        if child:
            stop_group(child)
            notify("released")
