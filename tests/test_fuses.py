"""Fuses are the one thing the station writes that can destroy its own access.

A board programmed cleanly a few minutes earlier could not be reached again.
The station was writing whatever fuse bytes the project carried, with no
check: a clock the board does not have, or SPIEN turned off, leaves a part
that is electrically fine and permanently unreachable by ISP.
"""
from __future__ import annotations

import pytest

from progstation.core.fuses import (
    clock_from_lfuse, fuse_problems, fuse_warnings, parse_fuse,
)


# --------------------------------------------------------------- parsing
@pytest.mark.parametrize("value, expected", [
    ("0xFF", 0xFF), ("FF", 0xFF), ("ff", 0xFF), ("0b11111111", 0xFF),
    ("255", 0xFF), (0xD9, 0xD9), ("0xD9", 0xD9),
])
def test_fuse_values_are_read_in_the_forms_people_type(value, expected):
    assert parse_fuse(value) == expected


@pytest.mark.parametrize("value", [None, "", "not a fuse", "0xZZ"])
def test_unreadable_fuse_values_are_none_not_an_exception(value):
    assert parse_fuse(value) is None


# ------------------------------------------------------- unreachable parts
def test_spien_unprogrammed_is_refused():
    """Turns serial programming off. Only a high-voltage programmer recovers."""
    problems = fuse_problems(high="0xF9")
    assert problems and "SPIEN" in problems[0]
    assert "high-voltage" in problems[0]


def test_rstdisbl_programmed_is_refused():
    """RESET becomes a GPIO and ISP has nothing to halt the part with."""
    problems = fuse_problems(high="0x59")
    assert any("RSTDISBL" in p for p in problems)


def test_debugwire_is_refused():
    problems = fuse_problems(high="0x99")
    assert any("debugWIRE" in p for p in problems)


def test_a_clock_too_slow_for_the_isp_rate_is_refused():
    """ISP is synchronous to the target's clock and needs SCK below F_CPU/4.
    The 128 kHz oscillator cannot be reached at the station's 200 kHz."""
    problems = fuse_problems(low="0xE3", isp_hz=200_000)
    assert problems and "128 kHz" in problems[0]
    assert "32,000" in problems[0]


def test_the_same_clock_is_fine_at_a_low_enough_isp_rate():
    assert fuse_problems(low="0xE3", isp_hz=20_000) == []


def test_the_factory_default_is_accepted():
    """1 MHz internal: ISP ceiling 250 kHz, station runs at 200 kHz."""
    assert fuse_problems(low="0x62", high="0xD9", extended="0xFF") == []


def test_the_16mhz_crystal_settings_are_accepted():
    assert fuse_problems(low="0xFF", high="0xD9", extended="0xFD") == []


# -------------------------------------------------------------- warnings
def test_an_external_crystal_is_warned_about_because_the_bytes_cannot_say():
    """This is what bricked the boards: the fuse is correct for a board that
    has a crystal, and fatal for one that does not."""
    warnings = fuse_warnings(low="0xFF")
    assert warnings
    assert "program once and never answer again" in warnings[0]


def test_an_internal_clock_needs_no_such_warning():
    assert fuse_warnings(low="0x62") == []


def test_clock_decoding_handles_ckdiv8():
    source, hz, external = clock_from_lfuse(0x62)
    assert hz == 1_000_000 and not external
    assert "divided by 8" in source

    source, hz, external = clock_from_lfuse(0xE2)
    assert hz == 8_000_000 and "divided by 8" not in source


# ------------------------------------------------- the station refuses them
def test_a_project_with_unreachable_fuses_will_not_validate(db, config, firmware):
    from progstation.core.avrdude import SimulatedAvrdude
    from progstation.core.programmer import ProgrammingEngine

    engine = ProgrammingEngine(db, config, SimulatedAvrdude(), io=None)
    project_id = db.upsert_project({
        "ProjectName": "Bricker", "MCU": "atmega328p", "HexPath": str(firmware),
        "FuseLow": "0xE3",            # 128 kHz internal
        "FuseHigh": "0xD9",
    })
    problems = engine.validate_project(db.get_project(project_id))
    assert any("128 kHz" in p for p in problems), problems


def test_the_cycle_refuses_them_even_if_the_project_changed_underneath(
    db, config, firmware
):
    """A fuse write cannot be undone over ISP, so it is checked again at the
    moment of writing, not only when the project was saved."""
    from progstation.core.avrdude import SimulatedAvrdude
    from progstation.core.programmer import ProgrammingEngine

    engine = ProgrammingEngine(db, config, SimulatedAvrdude(), io=None)
    project_id = db.upsert_project({
        "ProjectName": "Bricker2", "MCU": "atmega328p", "HexPath": str(firmware),
        "FuseHigh": "0xF9",           # SPIEN off
    })
    result = engine.run_cycle(db.get_project(project_id), "op1",
                              skip_fixture_check=True)
    assert not result.ok
    assert "unreachable" in result.error_message.lower()
    assert "SPIEN" in (result.detail or "") + result.error_message


def test_a_safe_project_still_programs(db, config, firmware):
    from progstation.core.avrdude import SimulatedAvrdude
    from progstation.core.programmer import ProgrammingEngine

    engine = ProgrammingEngine(db, config, SimulatedAvrdude(), io=None)
    project_id = db.upsert_project({
        "ProjectName": "Safe", "MCU": "atmega328p", "HexPath": str(firmware),
        "FuseLow": "0xFF", "FuseHigh": "0xD9", "FuseExtended": "0xFD",
    })
    result = engine.run_cycle(db.get_project(project_id), "op1",
                              skip_fixture_check=True)
    assert result.ok, result.error_message
