"""Naming who holds a GPIO line.

avrdude reports "device not responding" whether the target is absent or the
station cannot drive RESET, and nothing in its output separates the two. A
station that only programs after a restart is describing a held line without
naming it -- which is how this was chased through three wrong theories.
"""
from __future__ import annotations

from progstation.hw import lines as lines_module
from progstation.hw.lines import LineHolder, line_holder, station_processes

GPIOINFO = """gpiochip0 - 54 lines:
\tline   0:  unnamed  unused  input  active-high
\tline  17:  unnamed  "progstation"  output  active-high [used]
\tline  24:  unnamed  unused  input  active-high
\tline  25:  unnamed  "avrdude"  output  active-low [used]
"""


def _with_gpioinfo(monkeypatch, output):
    monkeypatch.setattr(lines_module, "_run", lambda *a, **k: output)


def test_a_held_line_names_its_holder(monkeypatch):
    _with_gpioinfo(monkeypatch, GPIOINFO)
    holder = line_holder(25)
    assert holder is not None
    assert holder.used
    assert holder.consumer == "avrdude"
    assert "held by avrdude" in holder.describe()


def test_a_free_line_says_so(monkeypatch):
    _with_gpioinfo(monkeypatch, GPIOINFO)
    holder = line_holder(24)
    assert holder is not None and not holder.used
    assert "free" in holder.describe()


def test_the_station_holding_reset_is_visible(monkeypatch):
    """The case that cost days: the station itself holding the line avrdude
    needs, which looks exactly like an empty fixture."""
    _with_gpioinfo(monkeypatch, GPIOINFO.replace('"avrdude"', '"progstation"'))
    holder = line_holder(25)
    assert holder.consumer == "progstation"
    assert holder.used


def test_no_gpioinfo_is_unknown_not_a_guess(monkeypatch):
    """Reporting 'free' when the tool is missing would be worse than silence:
    it would rule out the very thing being looked for."""
    _with_gpioinfo(monkeypatch, "")
    assert line_holder(25) is None


def test_an_unlisted_line_is_unknown(monkeypatch):
    _with_gpioinfo(monkeypatch, GPIOINFO)
    assert line_holder(99) is None


def test_a_second_station_process_is_found(monkeypatch, tmp_path):
    """A service running plus a copy started by hand to test: the second
    holds the same pins as the first."""
    import glob

    proc = tmp_path / "proc"
    (proc / "4242").mkdir(parents=True)
    (proc / "4242" / "cmdline").write_bytes(
        b"/opt/progstation/venv/bin/python\x00/opt/progstation/venv/bin/progstation\x00gui\x00"
    )
    monkeypatch.setattr(glob, "glob", lambda pattern: [str(proc / "4242")])
    found = station_processes()
    assert found and "4242" in found[0]
    assert "progstation" in found[0]


def test_doctor_itself_is_not_reported_as_a_second_station(monkeypatch, tmp_path):
    import glob

    proc = tmp_path / "proc"
    (proc / "4243").mkdir(parents=True)
    (proc / "4243" / "cmdline").write_bytes(
        b"/opt/progstation/venv/bin/progstation\x00doctor\x00"
    )
    monkeypatch.setattr(glob, "glob", lambda pattern: [str(proc / "4243")])
    assert station_processes() == []


def test_describe_is_readable():
    assert "free" in LineHolder("gpiochip0", 25).describe()
    assert "unnamed consumer" in LineHolder(
        "gpiochip0", 25, used=True
    ).describe()
