"""Who currently holds a GPIO line.

ISP fails identically whether the target is absent or the station cannot
drive RESET, and the second case is invisible from avrdude's output -- it
reports "device not responding" either way. A line is held by the *process*
that requested it and released only when that process exits, so a station
that cannot program until it is restarted is describing a held line without
naming it.

This names it. Everything here is read-only and needs no privileges.
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import List, Optional


@dataclass
class LineHolder:
    chip: str
    line: int
    consumer: str = ""
    direction: str = ""
    used: bool = False

    def describe(self) -> str:
        if not self.used:
            return f"GPIO{self.line} is free"
        who = self.consumer or "an unnamed consumer"
        return f"GPIO{self.line} is held by {who}"


def _run(command: List[str], timeout: float = 5.0) -> str:
    if shutil.which(command[0]) is None:
        return ""
    try:
        done = subprocess.run(command, capture_output=True, text=True,
                              timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


#: gpioinfo prints e.g.
#:   line  25:  unnamed  "avrdude"  output  active-low [used]
_GPIOINFO = re.compile(
    r"^\s*line\s+(?P<line>\d+):\s+(?P<name>\S+)\s+(?P<consumer>\"[^\"]*\"|\S+)"
    r"(?P<rest>.*)$"
)


def line_holder(line: int, chip: str = "gpiochip0") -> Optional[LineHolder]:
    """Who holds ``line``, via libgpiod's gpioinfo. None if it cannot tell."""
    output = _run(["gpioinfo", chip]) or _run(["gpioinfo"])
    if not output:
        return None
    for row in output.splitlines():
        match = _GPIOINFO.match(row)
        if not match or int(match.group("line")) != line:
            continue
        consumer = match.group("consumer").strip('"')
        if consumer in ("unused", "unnamed", "-"):
            consumer = ""
        rest = match.group("rest")
        return LineHolder(
            chip=chip, line=line, consumer=consumer,
            direction="output" if "output" in rest else "input",
            used="[used]" in rest or bool(consumer),
        )
    return None


def station_processes() -> List[str]:
    """Other progstation processes that could be holding lines.

    Two stations in one container is not a configuration anyone chooses; it
    happens when a service is running and someone starts a second copy by
    hand to test, and the second one holds pins the first needs.
    """
    found: List[str] = []
    me = os.getpid()
    for entry in glob.glob("/proc/[0-9]*"):
        try:
            pid = int(os.path.basename(entry))
            if pid == me:
                continue
            with open(f"{entry}/cmdline", "rb") as handle:
                argv = handle.read().decode("utf-8", "replace").split("\x00")
        except (OSError, ValueError):
            continue
        joined = " ".join(a for a in argv if a)
        if not joined:
            continue
        if "progstation" in joined and "doctor" not in joined:
            found.append(f"pid {pid}: {joined[:110]}")
    return found
