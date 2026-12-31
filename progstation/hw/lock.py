"""One owner of the programming hardware at a time.

The station is normally running on the panel while an engineer is also on
SSH. Both can reach the same SPI bus, the same RESET line and the same
avrdude, and when they overlap the loser reports "AVR device not responding"
-- which is indistinguishable from an empty fixture, so the overlap is
invisible and gets blamed on the board.

An advisory lock makes the second one say so instead. ``flock`` is used
rather than a PID file because the kernel releases it when the holder exits,
however it exits: there is no stale lock to clean up after a crash or a
``kill -9``.
"""
from __future__ import annotations

import fcntl
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from ..errors import StationError

LOCK_NAME = "hardware.lock"


class HardwareBusyError(StationError):
    code = "E_HARDWARE_BUSY"
    operator_hint = "The programming hardware is already in use."


def _describe_holder(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return text


def lock_path(data_dir: str) -> Path:
    return Path(data_dir) / LOCK_NAME


@contextmanager
def hardware_lock(data_dir: str, *, what: str = "", enabled: bool = True):
    """Hold the programming hardware for the duration of the block.

    Raises :class:`HardwareBusyError` naming the current holder rather than
    waiting: a second station that blocks silently looks identical to one
    that has hung.
    """
    if not enabled:
        yield None
        return

    path = lock_path(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a+", encoding="utf-8")
    except OSError:
        # Nowhere to put the lock is not a reason to refuse to program; the
        # station still works, it just cannot detect a second copy.
        yield None
        return

    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            holder = _describe_holder(path)
            raise HardwareBusyError(
                "the programming hardware is already in use by "
                + (holder or "another progstation process")
                + ". Stop it first, or wait for it to finish -- running two "
                "copies at once makes one of them fail with 'device not "
                "responding' on a board that is perfectly good. "
                "If that is the station service: sudo systemctl stop "
                "progstation-kiosk"
            ) from None

        handle.seek(0)
        handle.truncate()
        handle.write(f"pid {os.getpid()}: {what or ' '.join(sys.argv)}\n")
        handle.flush()
        try:
            yield handle
        finally:
            handle.seek(0)
            handle.truncate()
            handle.flush()
    finally:
        try:
            handle.close()      # releases the flock
        except OSError:
            pass
