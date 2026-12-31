"""Programming workflow and serial-number rules (SRS sections 9 and 10)."""

from datetime import date

import pytest

from progstation.core.eeprom import recommended_map
from progstation.errors import StationError


def test_successful_cycle_writes_expected_eeprom(engine, project, backend, db):
    result = engine.run_cycle(project, "op1", mfg_date=date(2026, 8, 24))
    assert result.ok, result.error_message
    assert result.serial_no == "000100"

    expected = recommended_map().build(
        {
            "serial": 100,
            "serial_text": "000100",
            "hw_revision": "RevA",
            "product_variant": "TS-1",
            "firmware_version": "1.0.0",
            "mfg_date": date(2026, 8, 24),
            "operator": "op1",
            "station_id": "TEST-STN",
            "project_name": "TestSensor",
        }
    )
    assert backend.last_eeprom == expected
    assert result.eeprom_hex == expected.hex().upper()


def test_workflow_runs_steps_in_srs_order(engine, project, backend):
    engine.run_cycle(project, "op1")
    assert backend.calls == [
        "signature", "flash", "flash_verify", "eeprom", "eeprom_verify"
    ]


def test_serial_does_not_advance_on_failure(engine, project, db, backend):
    backend.fail_on = {"eeprom_verify"}
    result = engine.run_cycle(project, "op1")
    assert not result.ok
    assert result.error_code == "E_EEPROM_VERIFY"
    assert db.next_serial_value(int(project["ProjectId"])) == 100


def test_failed_unit_does_not_consume_the_serial(engine, project, db, backend):
    backend.fail_on = {"flash"}
    engine.run_cycle(project, "op1")
    backend.fail_on = set()
    result = engine.run_cycle(project, "op1")
    assert result.serial_no == "000100"          # the number was reused
    assert db.next_serial_value(int(project["ProjectId"])) == 101


def test_fail_record_stores_no_serial(engine, project, db, backend):
    backend.fail_on = {"flash_verify"}
    engine.run_cycle(project, "op1")
    row = db.search_production(result="FAIL")[0]
    assert row["SerialNo"] == ""
    assert row["SerialValue"] is None
    assert row["ErrorCode"] == "E_FLASH_VERIFY"


def test_serial_advances_once_per_pass(engine, project, db):
    for expected in ("000100", "000101", "000102"):
        project = db.get_project(int(project["ProjectId"]))
        assert engine.run_cycle(project, "op1").serial_no == expected
    assert db.next_serial_value(int(project["ProjectId"])) == 103


def test_missing_device_is_reported(engine, project, backend):
    backend.device_present = False
    result = engine.run_cycle(project, "op1")
    assert result.error_code == "E_NO_DEVICE"
    assert "fixture" in result.operator_hint.lower()


def test_signature_mismatch_aborts_before_programming(engine, project, backend):
    backend.signature = "0x1e9403"                # an ATmega16 in an ATmega328P fixture
    result = engine.run_cycle(project, "op1")
    assert result.error_code == "E_SIGNATURE_MISMATCH"
    assert "flash" not in backend.calls


def test_missing_firmware_file(engine, project, db, tmp_path):
    db.upsert_project(
        {"HexPath": str(tmp_path / "gone.hex")}, project_id=int(project["ProjectId"])
    )
    result = engine.run_cycle(db.get_project(int(project["ProjectId"])), "op1")
    assert result.error_code == "E_FIRMWARE_MISSING"


def test_serial_range_exhaustion(engine, project, db):
    db.set_next_serial(int(project["ProjectId"]), 200)     # SerialEnd is 199
    result = engine.run_cycle(db.get_project(int(project["ProjectId"])), "op1")
    assert result.error_code == "E_SERIAL_RANGE"


def test_every_cycle_is_logged(engine, project, db, backend):
    engine.run_cycle(project, "op1")
    backend.fail_on = {"eeprom"}
    engine.run_cycle(db.get_project(int(project["ProjectId"])), "op2")
    rows = db.search_production()
    assert len(rows) == 2
    assert {r["Result"] for r in rows} == {"PASS", "FAIL"}
    assert {r["Operator"] for r in rows} == {"op1", "op2"}


def test_progress_callback_reports_each_step(engine, project):
    seen = []
    engine.run_cycle(project, "op1", progress=lambda s, m, ok: seen.append((s, ok)))
    steps = [s for s, ok in seen if ok is True]
    assert steps == [
        "fixture", "signature", "flash", "flash_verify", "eeprom", "eeprom_verify", "log"
    ]


def test_progress_callback_failure_does_not_break_the_cycle(engine, project):
    def broken(step, message, ok):
        raise RuntimeError("the GUI blew up")

    assert engine.run_cycle(project, "op1", progress=broken).ok


def test_fuses_are_written_when_configured(engine, project, db, backend):
    db.upsert_project(
        {"FuseLow": "0xFF", "FuseHigh": "0xD9"}, project_id=int(project["ProjectId"])
    )
    engine.run_cycle(db.get_project(int(project["ProjectId"])), "op1")
    assert "fuses" in backend.calls
    assert backend.calls.index("fuses") < backend.calls.index("flash")


def test_validate_project_reports_problems(engine, project, db, tmp_path):
    assert engine.validate_project(project) == []
    db.upsert_project(
        {"HexPath": str(tmp_path / "missing.hex")}, project_id=int(project["ProjectId"])
    )
    problems = engine.validate_project(db.get_project(int(project["ProjectId"])))
    assert any("not found" in p for p in problems)


def test_legacy_project_without_map_still_programs(db, engine, firmware):
    project_id = db.upsert_project(
        {
            "ProjectName": "LegacyProduct",
            "MCU": "atmega32",
            "HexPath": str(firmware),
            "SNAddress": 0,
            "MFGAddress": 8,
            "SerialStart": 1,
        }
    )
    result = engine.run_cycle(db.get_project(project_id), "op1", mfg_date=date(2026, 1, 2))
    assert result.ok
    assert result.eeprom_hex == "00000001FFFFFFFF20260102"


# ------------------------------------- configuration faults vs a missing board
def test_unusable_part_id_is_a_config_error_not_no_device(engine, project, backend):
    """A wrong MCU id must not tell the operator to reseat the board.

    avrdude returns no signature for a bad part id exactly as it does for an
    empty fixture, so without classification the operator hunts hardware for a
    fault only an administrator can fix.
    """
    from progstation.core.avrdude import AvrdudeResult

    def bad_part(mcu):
        return AvrdudeResult(False, 1, "", f"AVR Part {mcu} not found"), ""

    backend.read_signature = bad_part
    result = engine.run_cycle(project, "op1")
    assert result.error_code == "E_CONFIG"
    assert "part id" in result.error_message
    assert "TestSensor" not in result.operator_hint          # not a fixture problem


def test_bad_port_specification_is_a_config_error(engine, project, backend):
    from progstation.core.avrdude import AvrdudeResult

    backend.read_signature = lambda mcu: (
        AvrdudeResult(False, 1, "", "linuxspi_open() error: unknown port specification"), ""
    )
    result = engine.run_cycle(project, "op1")
    assert result.error_code == "E_CONFIG"
    assert "/dev/spidev" in result.error_message


def test_missing_avrdude_binary_is_a_config_error(engine, project, backend):
    from progstation.core.avrdude import AvrdudeResult

    backend.read_signature = lambda mcu: (AvrdudeResult(False, 127, "", "not found"), "")
    result = engine.run_cycle(project, "op1")
    assert result.error_code == "E_CONFIG"


def test_a_genuinely_empty_fixture_is_still_no_device(engine, project, backend):
    """A floating bus must keep reporting E_NO_DEVICE, pointing at the fixture."""
    from progstation.core.avrdude import AvrdudeResult

    backend.read_signature = lambda mcu: (
        AvrdudeResult(False, 1, "", "Device signature = 0x000000"), ""
    )
    result = engine.run_cycle(project, "op1")
    assert result.error_code == "E_NO_DEVICE"
    assert "fixture" in result.operator_hint.lower()


# ------------------------------------------------ unreadable firmware handling
def _lock_directory(path):
    import os
    os.chmod(path, 0o000)


def test_unreadable_firmware_is_reported_not_raised(engine, db, project, tmp_path, monkeypatch):
    """Path.is_file() propagates PermissionError; validation must not crash.

    Firmware left in an operator's home directory is routinely unreadable by
    the station's service account.
    """
    from pathlib import Path
    import progstation.core.programmer as programmer_module

    def deny(self, *args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "is_file", deny)
    problems = programmer_module._firmware_problems(Path("/home/pi/Desktop/fw.hex"))
    assert problems and "cannot be read" in problems[0]
    assert "/var/lib/progstation/firmware" in problems[0]


def test_validate_project_survives_an_unreadable_firmware(engine, project, monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(
        Path, "is_file",
        lambda self, *a, **k: (_ for _ in ()).throw(PermissionError(13, "Permission denied")),
    )
    problems = engine.validate_project(project)       # must not raise
    assert any("cannot be read" in p for p in problems)


def test_cycle_reports_unreadable_firmware_as_a_clean_failure(engine, project, monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(
        Path, "is_file",
        lambda self, *a, **k: (_ for _ in ()).throw(PermissionError(13, "Permission denied")),
    )
    result = engine.run_cycle(project, "op1")
    assert result.error_code == "E_FIRMWARE_MISSING"
    assert "cannot be read" in result.error_message


def test_existing_but_unreadable_firmware_is_caught(engine, project, tmp_path, monkeypatch):
    """A file that stats fine but cannot be opened must still be rejected."""
    import progstation.core.programmer as programmer_module
    from pathlib import Path

    monkeypatch.setattr(programmer_module.os, "access", lambda p, mode: False)
    problems = programmer_module._firmware_problems(Path(project["HexPath"]))
    assert problems and "not readable by this account" in problems[0]


# ------------------------------------------- contact settling on re-seating
class _FlakyContact:
    """A backend whose first N signature reads fail, as a re-seated part does."""

    def __init__(self, inner, failures: int):
        self._inner = inner
        self._failures = failures
        self.attempts = 0

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def read_signature(self, mcu):
        from progstation.core.avrdude import AvrdudeResult

        self.attempts += 1
        if self.attempts <= self._failures:
            return AvrdudeResult(
                False, 1, "",
                "avrdude error: AVR device not responding\n"
                "avrdude error: initialization failed, rc=-2"
            ), ""
        return self._inner.read_signature(mcu)


def test_a_part_that_needs_a_moment_to_settle_still_passes(db, config, project):
    """Same board reprograms fine while left in the fixture, and fails when
    lifted out and put back. That is contact, not the part: the first read
    after re-seating can fail on a board that is present and good."""
    from progstation.core.avrdude import SimulatedAvrdude
    from progstation.core.programmer import ProgrammingEngine

    config.avrdude.signature_retries = 2
    config.avrdude.contact_settle_ms = 0        # keep the test quick
    backend = _FlakyContact(SimulatedAvrdude(), failures=1)
    engine = ProgrammingEngine(db, config, backend, io=None)

    result = engine.run_cycle(project, "op1", skip_fixture_check=True)
    assert result.ok, result.error_message
    assert backend.attempts == 2


def test_the_retry_is_reported_not_absorbed(db, config, project):
    """A board needing three goes is a board whose contact is marginal. The
    count is the only warning before it starts failing outright."""
    from progstation.core.avrdude import SimulatedAvrdude
    from progstation.core.programmer import ProgrammingEngine

    config.avrdude.signature_retries = 2
    config.avrdude.contact_settle_ms = 0
    engine = ProgrammingEngine(
        db, config, _FlakyContact(SimulatedAvrdude(), failures=2), io=None
    )
    result = engine.run_cycle(project, "op1", skip_fixture_check=True)
    assert result.ok
    messages = " ".join(s.get("message", "") for s in result.steps)
    assert "attempt 3" in messages, messages


def test_retries_are_bounded(db, config, project):
    """An empty fixture must still fail promptly, not three times over."""
    from progstation.core.avrdude import SimulatedAvrdude
    from progstation.core.programmer import ProgrammingEngine

    config.avrdude.signature_retries = 2
    config.avrdude.contact_settle_ms = 0
    backend = _FlakyContact(SimulatedAvrdude(), failures=99)
    engine = ProgrammingEngine(db, config, backend, io=None)

    result = engine.run_cycle(project, "op1", skip_fixture_check=True)
    assert not result.ok
    assert result.error_code == "E_NO_DEVICE"
    assert backend.attempts == 3, "retried more often than configured"


def test_a_configuration_fault_is_not_retried(db, config, project):
    """It answers the same way every time; retrying only makes the operator
    wait longer for the same verdict."""
    from progstation.core.avrdude import AvrdudeResult, SimulatedAvrdude
    from progstation.core.programmer import ProgrammingEngine

    class BadPart:
        def __init__(self, inner):
            self._inner = inner
            self.attempts = 0

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def read_signature(self, mcu):
            self.attempts += 1
            return AvrdudeResult(
                False, 1, "", "avrdude error: AVR Part 'nonsense' not found"
            ), ""

    config.avrdude.signature_retries = 2
    config.avrdude.contact_settle_ms = 0
    backend = BadPart(SimulatedAvrdude())
    engine = ProgrammingEngine(db, config, backend, io=None)

    result = engine.run_cycle(project, "op1", skip_fixture_check=True)
    assert not result.ok
    assert backend.attempts == 1, "retried a fault that cannot change"


def test_retries_can_be_turned_off(db, config, project):
    from progstation.core.avrdude import SimulatedAvrdude
    from progstation.core.programmer import ProgrammingEngine

    config.avrdude.signature_retries = 0
    backend = _FlakyContact(SimulatedAvrdude(), failures=1)
    engine = ProgrammingEngine(db, config, backend, io=None)

    result = engine.run_cycle(project, "op1", skip_fixture_check=True)
    assert not result.ok
    assert backend.attempts == 1
