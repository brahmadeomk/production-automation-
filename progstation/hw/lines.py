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
        if self.consumer:
            return f"GPIO{self.line} is held by {self.consumer}"
        return (f"GPIO{self.line} is held, but the holder is not named "
                f"(try: sudo lsof /dev/gpiochip0)")


def _run(command: List[str], timeout: float = 5.0) -> str:
    if shutil.which(command[0]) is None:
        return ""
    try:
        done = subprocess.run(command, capture_output=True, text=True,
                              timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


#: libgpiod v2 names the consumer explicitly: consumer="avrdude"
_V2_CONSUMER = re.compile(r'consumer\s*=\s*"([^"]*)"')

#: libgpiod v1 is positional:
#:   line  25:  unnamed  "avrdude"  output  active-low [used]
#:   line  24:  unnamed  unused     input   active-high
_V1_LINE = re.compile(r"^\s*line\s+(?P<line>\d+):\s*(?P<rest>.*)$")


def _parse_line(row: str, wanted: int) -> Optional[LineHolder]:
    """One gpioinfo row, across libgpiod v1 and v2 output.

    Deliberately conservative about the consumer name. An earlier version
    took the third whitespace field, which on a row with no consumer is the
    direction -- so a held line was reported as "held by output", a holder
    that does not exist. An unknown holder is reported as unknown.
    """
    match = _V1_LINE.match(row)
    if not match or int(match.group("line")) != wanted:
        return None
    rest = match.group("rest")

    consumer = ""
    v2 = _V2_CONSUMER.search(rest)
    if v2:
        consumer = v2.group(1)
    else:
        # v1: quoted tokens are the line name then the consumer. "unused"
        # and "unnamed" are placeholders, never names.
        quoted = re.findall(r'"([^"]*)"', rest)
        if len(quoted) >= 2:
            consumer = quoted[1]
        elif len(quoted) == 1 and "unnamed" in rest:
            consumer = quoted[0]
    if consumer in ("unused", "unnamed", "-", "kernel"):
        consumer = ""

    used = "[used]" in rest or "unused" not in rest.split() and bool(consumer)
    if "unused" in rest.split():
        used = False
    return LineHolder(
        chip="", line=wanted, consumer=consumer,
        direction="output" if "output" in rest.split() else "input",
        used=used,
    )


def line_holder(line: int, chip: str = "gpiochip0") -> Optional[LineHolder]:
    """Who holds ``line``, via libgpiod's gpioinfo. None if it cannot tell.

    None means "cannot tell", never "free": reporting a line free because the
    tool is missing would rule out the one thing being looked for.
    """
    output = _run(["gpioinfo", chip]) or _run(["gpioinfo"])
    if not output:
        return None
    for row in output.splitlines():
        holder = _parse_line(row, line)
        if holder is not None:
            holder.chip = chip
            return holder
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
        words = [a for a in argv if a]
        if not words:
            continue
        joined = " ".join(words)
        # Only a process actually *running* the station counts. The kiosk's
        # xinit launcher carries "progstation gui" in its own command line
        # and was being reported as a second station: it is the same one,
        # and a false second copy sends a maintainer hunting a process that
        # is not there.
        running_station = any(
            os.path.basename(word) == "progstation" for word in words
        ) or any(word.endswith("/progstation") for word in words)
        launcher = os.path.basename(words[0]) in ("xinit", "startx", "sh", "bash",
                                                  "sudo", "systemd")
        if running_station and not launcher and "doctor" not in words:
            found.append(f"pid {pid}: {joined[:110]}")
    return found
