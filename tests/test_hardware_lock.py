"""One owner of the programming hardware at a time.

The station runs on the panel while an engineer is on SSH. Both reach the
same SPI bus, the same RESET line and the same avrdude, and when they overlap
the loser reports "AVR device not responding" -- which is what an empty
fixture reports too. The overlap is invisible and gets blamed on the board.
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import textwrap

import pytest

from progstation.hw.lock import HardwareBusyError, hardware_lock, lock_path


def test_a_second_holder_is_refused_not_queued(tmp_path):
    """Blocking would look identical to a station that has hung."""
    with hardware_lock(str(tmp_path), what="the panel"):
        with pytest.raises(HardwareBusyError):
            with hardware_lock(str(tmp_path), what="an ssh session"):
                pass


def test_the_refusal_names_the_holder_and_the_way_out(tmp_path):
    with hardware_lock(str(tmp_path), what="progstation gui --kiosk"):
        with pytest.raises(HardwareBusyError) as caught:
            with hardware_lock(str(tmp_path), what="progstation doctor"):
                pass
    message = str(caught.value)
    assert "progstation gui --kiosk" in message, "the holder is not named"
    assert str(os.getpid()) in message
    assert "systemctl stop progstation-kiosk" in message


def test_the_lock_is_released_when_the_block_ends(tmp_path):
    with hardware_lock(str(tmp_path), what="first"):
        pass
    with hardware_lock(str(tmp_path), what="second"):
        pass            # no exception: the first released


def test_a_killed_holder_leaves_no_stale_lock(tmp_path):
    """flock is released by the kernel however the process exits, which is
    why it is used instead of a PID file."""
    import progstation

    root = str(pathlib.Path(progstation.__file__).resolve().parent.parent)
    script = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {root!r})
        from progstation.hw.lock import hardware_lock
        with hardware_lock({str(tmp_path)!r}, what="doomed"):
            print("held", flush=True)
            time.sleep(60)
    """)
    source = tmp_path / "holder.py"
    source.write_text(script)
    child = subprocess.Popen(
        [sys.executable, str(source)], stdout=subprocess.PIPE, text=True,
    )
    try:
        assert child.stdout.readline().strip() == "held"
        with pytest.raises(HardwareBusyError):
            with hardware_lock(str(tmp_path), what="blocked"):
                pass
        child.kill()
        child.wait(timeout=10)
    finally:
        if child.poll() is None:      # pragma: no cover
            child.kill()
    # The kernel dropped it with the process.
    with hardware_lock(str(tmp_path), what="after the kill"):
        pass


def test_an_unwritable_data_dir_does_not_stop_the_station(tmp_path):
    """Nowhere to put the lock is not a reason to refuse to program."""
    with hardware_lock("/proc/nonexistent-and-unwritable", what="x") as handle:
        assert handle is None


def test_the_lock_can_be_disabled(tmp_path):
    with hardware_lock(str(tmp_path), what="a", enabled=False):
        with hardware_lock(str(tmp_path), what="b", enabled=False):
            pass


def test_the_station_holds_it_while_it_owns_the_hardware(tmp_path):
    """gui, program and selftest open GPIO; each must exclude the others."""
    from progstation.app import StationApp
    from progstation.config import StationConfig

    config = StationConfig(data_dir=str(tmp_path), log_dir=str(tmp_path / "log"))
    config.database.path = str(tmp_path / "s.db")
    config.reports.export_dir = str(tmp_path / "e")
    config.gpio.backend = "simulated"

    app = StationApp(config, simulate=True, with_io=True)
    try:
        with pytest.raises(HardwareBusyError):
            with hardware_lock(str(tmp_path), what="a second copy"):
                pass
    finally:
        app.close()

    # Released on close, so the next run starts cleanly.
    with hardware_lock(str(tmp_path), what="after close"):
        pass


def test_a_read_only_command_does_not_take_the_lock(tmp_path):
    """status and project show must work while the panel is running."""
    from progstation.app import StationApp
    from progstation.config import StationConfig

    config = StationConfig(data_dir=str(tmp_path), log_dir=str(tmp_path / "log"))
    config.database.path = str(tmp_path / "s.db")
    config.reports.export_dir = str(tmp_path / "e")
    config.gpio.backend = "simulated"

    with hardware_lock(str(tmp_path), what="the panel"):
        app = StationApp(config, simulate=True, with_io=False)
        try:
            assert app.health()["station_id"]
        finally:
            app.close()
