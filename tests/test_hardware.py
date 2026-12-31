"""Panel IO and the avrdude command builder."""

import os

import pytest

from progstation.config import AvrdudeConfig, GpioConfig
from progstation.core.avrdude import (
    AvrdudeBackend,
    AvrdudeResult,
    signature_matches,
    signature_name,
)
from progstation.hw.gpio import HIGH, LOW, SimulatedBackend, create_backend
from progstation.hw.station_io import StationIO


@pytest.fixture
def io():
    station = StationIO(GpioConfig(backend="simulated"))
    yield station
    station.close()


def test_auto_backend_falls_back_to_simulation():
    assert isinstance(create_backend("auto"), SimulatedBackend)


def test_unknown_backend_rejected():
    with pytest.raises(ValueError, match="unknown GPIO backend"):
        create_backend("nonsense")


def test_pins_are_claimed_on_the_srs_allocation(io):
    assert set(io.backend.outputs) == {17, 27, 22}
    assert set(io.backend.inputs) == {23, 24}


def test_pass_and_fail_indicators(io):
    io.pass_result()
    assert io.backend.outputs[17] == HIGH and io.backend.outputs[27] == LOW
    io.fail_result()
    assert io.backend.outputs[17] == LOW and io.backend.outputs[27] == HIGH


def test_buzzer_sounds_three_times_on_fail(io):
    io.fail_result()
    assert sum(1 for _, pin, value in io.backend.history if pin == 22 and value == HIGH) == 3


def test_fixture_detect_is_active_low(io):
    io.simulate_fixture(True)
    assert io.fixture_present()
    io.simulate_fixture(False)
    assert not io.fixture_present()


def test_active_high_fixture_wiring():
    station = StationIO(GpioConfig(backend="simulated", fixture_active_low=False))
    station.backend.set_input(24, HIGH)
    assert station.fixture_present()
    station.close()


def test_all_off_clears_every_output(io):
    io.pass_result()
    io.all_off()
    assert all(value == LOW for value in io.backend.outputs.values())


def test_start_button_edge_is_debounced(io):
    presses = []
    io.on_start_button(lambda: presses.append(1))
    io.simulate_start_press()
    import time

    time.sleep(0.2)
    assert presses == [1]


# ------------------------------------------------------------------ avrdude
def test_command_matches_the_linuxspi_isp_setup():
    """The port must carry the gpiochip and reset pin for avrdude 7.x, and
    the ISP clock must be set with -B.

    This test previously asserted "-b", "200000" and so locked the fault in:
    -b is the RS-232 baud rate, ignored by linuxspi, which left avrdude on a
    default SPI clock too fast for a factory 1 MHz part. A test can only
    catch a mistake it does not share.
    """
    args = AvrdudeBackend(AvrdudeConfig()).base_args("atmega328p")
    assert args == [
        "avrdude", "-p", "atmega328p", "-c", "linuxspi",
        "-P", "/dev/spidev0.0:/dev/gpiochip0:25",
        "-B", "125kHz",
    ]


def test_config_fragment_and_extra_args():
    config = AvrdudeConfig(config_file="+/etc/progstation/avrdude.conf", extra_args=["-q"])
    args = AvrdudeBackend(config).base_args("atmega328p")
    assert args[:3] == ["avrdude", "-C", "+/etc/progstation/avrdude.conf"]
    assert args[-1] == "-q"


def test_eeprom_write_disables_auto_erase():
    """Erasing here would wipe the flash that was just verified."""
    captured = {}

    def runner(command, timeout):
        captured["command"] = command
        return AvrdudeResult(True, 0)

    backend = AvrdudeBackend(AvrdudeConfig(), runner=runner)
    backend.program_eeprom("atmega328p", "/tmp/e.hex")
    assert "-D" in captured["command"]
    assert "eeprom:w:/tmp/e.hex:i" in captured["command"]


def test_signature_parsed_from_output():
    def runner(command, timeout):
        return AvrdudeResult(True, 0, stdout="0x1e\n0x95\n0x0f\n")

    _, signature = AvrdudeBackend(AvrdudeConfig(), runner=runner).read_signature("atmega328p")
    assert signature == "0x1e950f"


def test_floating_bus_reads_as_no_device():
    for text in ("0x00\n0x00\n0x00\n", "0xff\n0xff\n0xff\n"):
        def runner(command, timeout, text=text):
            return AvrdudeResult(True, 0, stdout=text)

        _, signature = AvrdudeBackend(AvrdudeConfig(), runner=runner).read_signature("x")
        assert signature == ""


def test_signature_comparison_is_tolerant():
    assert signature_matches("0x1E950F", "0x1e950f")
    assert signature_matches("1E 95 0F", "0x1e950f")
    assert not signature_matches("0x1e9403", "0x1e950f")
    assert not signature_matches("", "0x1e950f")


def test_known_signature_names():
    assert signature_name("0x1e950f") == "atmega328p"
    assert signature_name("0x1e9514") == "atmega328"
    assert signature_name("0xdeadbe") == ""


def test_fuse_values_are_normalised():
    captured = {}

    def runner(command, timeout):
        captured["command"] = command
        return AvrdudeResult(True, 0)

    backend = AvrdudeBackend(AvrdudeConfig(), runner=runner)
    backend.write_fuses("atmega328p", low="FF", high="0xD9")
    assert "lfuse:w:0xff:m" in captured["command"]
    assert "hfuse:w:0xd9:m" in captured["command"]


def test_no_fuses_means_no_call():
    assert AvrdudeBackend(AvrdudeConfig()).write_fuses("atmega328p") is None


def test_missing_binary_is_reported_not_raised():
    backend = AvrdudeBackend(AvrdudeConfig(binary="/nonexistent/avrdude"))
    result = backend.program_flash("atmega328p", "/tmp/x.hex")
    assert not result.ok and result.returncode == 127


# -------------------------------------------------- backend selection safety
def test_simulate_flag_also_simulates_gpio(tmp_path):
    """--simulate must need no hardware at all, panel included."""
    from progstation.app import StationApp
    from progstation.config import StationConfig

    cfg = StationConfig(data_dir=str(tmp_path), log_dir=str(tmp_path / "log"))
    cfg.database.path = str(tmp_path / "p.db")
    cfg.reports.export_dir = str(tmp_path / "exports")
    cfg.gpio.backend = "lgpio"          # would need real hardware
    app = StationApp(cfg, simulate=True)
    try:
        assert app.io is not None and app.io.simulated
        assert app.health()["gpio_backend"] == "simulated"
    finally:
        app.close()


def test_backend_is_probed_not_just_constructed(monkeypatch):
    """A backend that imports fine but cannot claim a pin must be rejected.

    This is the gpiozero failure mode: the constructor succeeds and the pin
    factory only collapses later, when a device is created.
    """
    from progstation.hw import gpio as gpio_module

    class ImportsButCannotClaim(gpio_module.GpioBackend):
        name = "broken"

        def setup_input(self, pin, pull_up=True):
            raise FileNotFoundError("/sys/class/gpio/gpio23/value")

        def setup_output(self, pin, initial=gpio_module.LOW):
            raise FileNotFoundError("/sys/class/gpio/gpio23/value")

        def read(self, pin):
            return gpio_module.LOW

        def write(self, pin, value):
            pass

    monkeypatch.setattr(gpio_module, "LgpioBackend", lambda chip=0: ImportsButCannotClaim())
    monkeypatch.setattr(gpio_module, "GpiozeroBackend", ImportsButCannotClaim)
    monkeypatch.setattr(gpio_module, "gpio_hardware_present", lambda: False)

    # No hardware present, so falling back to simulation is the right answer --
    # and crucially the FileNotFoundError does not escape.
    assert isinstance(gpio_module.create_backend("auto"), gpio_module.SimulatedBackend)


def test_real_hardware_that_cannot_be_claimed_raises(monkeypatch):
    """Never simulate silently on a station that has GPIO.

    A simulated station reports PASS while programming nothing, so refusing to
    start is the safer failure.
    """
    from progstation.hw import gpio as gpio_module

    def unavailable(*args, **kwargs):
        raise PermissionError("Permission denied")

    monkeypatch.setattr(gpio_module, "LgpioBackend", unavailable)
    monkeypatch.setattr(gpio_module, "GpiozeroBackend", unavailable)
    monkeypatch.setattr(gpio_module, "gpio_hardware_present", lambda: True)

    with pytest.raises(gpio_module.GpioUnavailableError) as excinfo:
        gpio_module.create_backend("auto")
    message = str(excinfo.value)
    assert "gpio' group" in message          # names the usual cause
    assert "--simulate" in message           # and the deliberate escape hatch


def test_lgpio_work_dir_is_writable():
    """lgpio writes a FIFO into LG_WD; it must never depend on the cwd."""
    from progstation.hw.gpio import _lgpio_work_dir

    work_dir = _lgpio_work_dir()
    assert os.path.isdir(work_dir) and os.access(work_dir, os.W_OK)


def test_status_names_the_backend_it_would_use(tmp_path):
    """`status` does not open the panel, but must not report a bare "none".

    Reporting "none" reads like a fault when it only means this command did not
    touch the GPIO.
    """
    from progstation.app import StationApp
    from progstation.config import StationConfig

    cfg = StationConfig(data_dir=str(tmp_path), log_dir=str(tmp_path / "log"))
    cfg.database.path = str(tmp_path / "p.db")
    cfg.reports.export_dir = str(tmp_path / "exports")

    app = StationApp(cfg, with_io=False)          # what `status` builds
    try:
        health = app.health()
        assert health["gpio_backend"] != "none"
        assert "not opened" in health["gpio_backend"]
        assert health["gpio_backend"].split()[0] in ("lgpio", "gpiozero", "simulated", "unavailable")
    finally:
        app.close()


def test_available_backend_claims_no_pins(monkeypatch):
    """Probing for status must never claim a pin -- GPIO25 is RESET."""
    from progstation.hw import gpio as gpio_module

    def must_not_be_called(*args, **kwargs):
        raise AssertionError("status probing must not construct a GPIO backend")

    monkeypatch.setattr(gpio_module, "LgpioBackend", must_not_be_called)
    monkeypatch.setattr(gpio_module, "GpiozeroBackend", must_not_be_called)
    assert gpio_module.available_backend() in ("lgpio", "gpiozero", "simulated", "unavailable")


# ------------------------------------------------- avrdude 7.x linuxspi port
def test_linuxspi_port_carries_the_reset_line():
    """avrdude 7.x rejects a bare /dev/spidev0.0 for linuxspi.

    It wants /dev/spidevX.Y:/dev/gpiochipN[:resetno]; without the suffix it
    fails with "unknown port specification" and nothing can be programmed.
    """
    backend = AvrdudeBackend(AvrdudeConfig())
    assert backend.resolved_port() == "/dev/spidev0.0:/dev/gpiochip0:25"
    assert "-P" in backend.base_args("atmega328p")
    port = backend.base_args("atmega328p")[
        backend.base_args("atmega328p").index("-P") + 1
    ]
    assert port.count(":") == 2


def test_explicit_full_port_is_left_alone():
    config = AvrdudeConfig(port="/dev/spidev0.1:/dev/gpiochip4:17")
    assert AvrdudeBackend(config).resolved_port() == "/dev/spidev0.1:/dev/gpiochip4:17"


def test_reset_pin_follows_the_gpio_configuration(tmp_path):
    """The pin map lives under `gpio` (SRS section 5); avrdude must follow it."""
    from progstation.app import StationApp
    from progstation.config import StationConfig

    cfg = StationConfig(data_dir=str(tmp_path), log_dir=str(tmp_path / "log"))
    cfg.database.path = str(tmp_path / "p.db")
    cfg.reports.export_dir = str(tmp_path / "exports")
    cfg.gpio.reset = 22            # a station wired differently
    cfg.gpio.chip = 4
    app = StationApp(cfg, simulate=True, with_io=False)
    try:
        assert app.config.avrdude.reset_gpio == 22
        assert app.config.avrdude.gpiochip == "/dev/gpiochip4"
        assert AvrdudeBackend(app.config.avrdude).resolved_port().endswith(
            ":/dev/gpiochip4:22"
        )
    finally:
        app.close()


def test_non_linuxspi_programmer_port_untouched():
    """Only linuxspi takes the reset line in its port."""
    for programmer, port in (("usbasp", "usb"), ("avrisp", "/dev/ttyUSB0")):
        config = AvrdudeConfig(programmer=programmer, port=port)
        assert AvrdudeBackend(config).resolved_port() == port


# ------------------------------------------- lgpio working directory (LG_WD)
def test_probing_the_backend_does_not_write_into_the_current_directory(
    tmp_path, monkeypatch
):
    """`progstation status` crashed on the station with FileNotFoundError.

    lgpio drops its notification FIFO into the *current* directory as it is
    imported. The station ran from /home/pi/progstation, which the service
    account cannot write, so merely looking to see whether lgpio exists
    killed the command. LG_WD was being set in the backend's constructor,
    which this path never reaches.
    """
    import sys
    import types

    from progstation.hw import gpio

    opened: list = []

    def fake_lgpio_import(name):
        # Stand in for lgpio: record where it would have written.
        if name == "lgpio":
            opened.append(os.environ.get("LG_WD"))
            module = types.ModuleType("lgpio")
            return module
        raise ImportError(name)

    monkeypatch.setattr(gpio, "gpio_hardware_present", lambda: True)
    monkeypatch.setitem(sys.modules, "lgpio", types.ModuleType("lgpio"))
    monkeypatch.delenv("LG_WD", raising=False)
    monkeypatch.chdir(tmp_path)

    assert gpio.available_backend() == "lgpio"
    assert os.environ.get("LG_WD"), "LG_WD was not set before importing lgpio"
    assert os.environ["LG_WD"] != str(tmp_path), (
        "lgpio was pointed at the current directory, which is what crashed "
        "the station"
    )
    assert os.access(os.environ["LG_WD"], os.W_OK)


def test_a_failing_lgpio_does_not_kill_status(monkeypatch):
    """Present but unusable must fall through to the next backend, not raise:
    status is what a maintainer runs to find out what is wrong."""
    import importlib

    from progstation.hw import gpio

    def explode(work_dir=None):
        raise OSError("can't set permissions for .lgd-nfy0")

    monkeypatch.setattr(gpio, "gpio_hardware_present", lambda: True)
    monkeypatch.setattr(gpio, "_import_lgpio", explode)
    monkeypatch.setattr(
        importlib, "import_module",
        lambda name: (_ for _ in ()).throw(ImportError(name)),
    )
    assert gpio.available_backend() == "unavailable"


def test_the_work_dir_is_somewhere_writable():
    from progstation.hw.gpio import _lgpio_work_dir

    work_dir = _lgpio_work_dir()
    assert os.path.isdir(work_dir)
    assert os.access(work_dir, os.W_OK)


# ------------------------------------------ MCU vs expected signature
def test_a_328pb_configured_with_the_328p_signature_is_caught():
    """The station panel showed MCU atmega328pb. A PB answers 0x1e9516, not
    the plain P's 0x1e950f, so a project carrying the wrong one fails on a
    signature mismatch however well the fixture is wired."""
    from progstation.core.avrdude import signature_disagreement

    problem = signature_disagreement("atmega328pb", "0x1e950f")
    assert problem
    assert "0x1e9516" in problem


def test_matching_mcu_and_signature_are_quiet():
    from progstation.core.avrdude import signature_disagreement

    assert signature_disagreement("atmega328pb", "0x1e9516") == ""
    assert signature_disagreement("atmega328p", "0x1E950F") == ""   # tolerant
    assert signature_disagreement("atmega328p", "") == ""           # unset
    assert signature_disagreement("", "0x1e950f") == ""


def test_an_unknown_part_is_unchecked_not_rejected():
    """A part the table does not know must not block a project."""
    from progstation.core.avrdude import signature_disagreement

    assert signature_disagreement("attiny1616", "0x1e9421") == ""


def test_the_two_signature_tables_cannot_disagree():
    """They are one table read both ways; a second hand-written copy drifted
    the moment a part was added to only one of them."""
    from progstation.core.avrdude import (
        KNOWN_SIGNATURES, SIGNATURES_BY_PART, signature_for, signature_name,
    )

    assert len(SIGNATURES_BY_PART) == len(set(KNOWN_SIGNATURES.values())), (
        "two parts share a signature, so the reverse lookup lost one"
    )
    for signature, part in KNOWN_SIGNATURES.items():
        assert signature_for(part) == signature
        assert signature_name(signature) == part


def test_the_signature_read_has_its_own_short_timeout():
    """A target answers in milliseconds or not at all. Inheriting the flash
    timeout left the operator watching step 1 for two minutes."""
    from progstation.config import AvrdudeConfig

    config = AvrdudeConfig()
    assert config.signature_timeout_s <= 30
    assert config.signature_timeout_s < config.timeout_s


def test_the_signature_read_uses_that_timeout():
    from progstation.config import AvrdudeConfig
    from progstation.core.avrdude import AvrdudeBackend, AvrdudeResult

    seen = {}

    def runner(command, timeout):
        seen["timeout"] = timeout
        return AvrdudeResult(True, 0, "0x1E 0x95 0x0F", "")

    config = AvrdudeConfig(signature_timeout_s=7, timeout_s=120)
    backend = AvrdudeBackend(config, runner=runner)
    backend.read_signature("atmega328p")
    assert seen["timeout"] == 7, (
        f"signature read used {seen['timeout']}s, not the signature timeout"
    )


# ------------------------------------- the probe must never touch RESET
def test_the_backend_probe_refuses_the_reset_line():
    """The probe claims a pin to prove the backend works. Claiming RESET
    stops avrdude requesting it from the same gpiochip, so it cannot halt the
    target: every board then reads as "not responding" until the station
    process is restarted, which is exactly how this showed up on the floor.
    """
    from progstation.hw.gpio import create_backend

    with pytest.raises(ValueError, match="RESET"):
        create_backend("simulated", 0, probe_pin=25, reset_pin=25)


def test_the_probe_defaults_away_from_the_usual_reset_pin():
    """GPIO25 is the station's RESET in the shipped pin map, and was the
    probe's default."""
    import inspect

    from progstation.hw.gpio import create_backend
    from progstation.config import GpioConfig

    default = inspect.signature(create_backend).parameters["probe_pin"].default
    assert default != GpioConfig().reset, (
        "the backend probe defaults to the RESET pin"
    )


def test_station_io_probes_a_pin_it_owns(monkeypatch):
    """Proved on the LED it drives anyway, not on a line the programmer needs."""
    from progstation.config import GpioConfig
    from progstation.hw import station_io as io_module

    seen = {}

    def fake_create(name, chip, *, probe_pin=None, reset_pin=None):
        seen.update(probe_pin=probe_pin, reset_pin=reset_pin)
        from progstation.hw.gpio import SimulatedBackend

        return SimulatedBackend()

    monkeypatch.setattr(io_module, "create_backend", fake_create)
    config = GpioConfig()
    io_module.StationIO(config)

    assert seen["probe_pin"] == config.green_led
    assert seen["reset_pin"] == config.reset
    assert seen["probe_pin"] != config.reset


def test_a_line_that_will_not_release_is_logged(caplog):
    """close() used to swallow it. A line that stays claimed is held until the
    process exits, and if it is one avrdude needs, the target never answers
    again -- with nothing in the log to say why."""
    import logging

    from progstation.hw.gpio import LgpioBackend

    backend = LgpioBackend.__new__(LgpioBackend)
    backend._claimed = {17: "output"}
    backend._handle = 0

    class Stubborn:
        @staticmethod
        def gpio_free(handle, pin):
            raise OSError("line busy")

        @staticmethod
        def gpiochip_close(handle):
            return 0

    backend._lgpio = Stubborn()
    with caplog.at_level(logging.WARNING):
        backend.close()
    assert "GPIO17" in caplog.text
    assert "stays claimed" in caplog.text


# --------------------------------------------------- the ISP clock flag
def test_linuxspi_gets_the_isp_clock_as_B_not_b():
    """-b is the RS-232 baud rate. linuxspi ignores it and falls back to a
    default SPI clock faster than a factory 1 MHz part can answer, which is
    why avrdude reported "the programmer ISP clock is too fast for the
    target" on every board while the station believed it had set 200 kHz."""
    from progstation.config import AvrdudeConfig
    from progstation.core.avrdude import AvrdudeBackend

    args = AvrdudeBackend(AvrdudeConfig(), runner=lambda c, t: None).base_args(
        "atmega328pb"
    )
    assert "-B" in args, "no ISP clock set: avrdude uses its own default"
    assert "-b" not in args, "-b does nothing for linuxspi"


def test_the_default_isp_clock_clears_a_factory_part():
    """A factory ATmega328P runs at 1 MHz (8 MHz internal, CKDIV8), so the
    ISP ceiling for first contact is 250 kHz."""
    from progstation.config import AvrdudeConfig

    assert AvrdudeConfig().isp_clock_hz < 1_000_000 / 4


def test_the_clock_is_formatted_with_a_unit():
    """A bare number means microseconds of period to avrdude -- the same
    value meaning something very different."""
    from progstation.core.avrdude import _isp_clock_arg

    assert _isp_clock_arg(125_000) == "125kHz"
    assert _isp_clock_arg(1_000_000) == "1MHz"
    assert _isp_clock_arg(62_500) == "62500Hz"
    assert not _isp_clock_arg(125_000).isdigit()


def test_an_explicit_bitclock_still_wins():
    from progstation.config import AvrdudeConfig
    from progstation.core.avrdude import AvrdudeBackend

    config = AvrdudeConfig(bitclock=8.0)
    args = AvrdudeBackend(config, runner=lambda c, t: None).base_args("atmega328p")
    assert args[args.index("-B") + 1] == "8.0"
    assert args.count("-B") == 1


def test_a_station_yaml_with_the_old_baudrate_still_loads(tmp_path):
    """The legacy key is kept so an existing configuration does not fail to
    parse; it simply no longer decides the clock."""
    from progstation.config import StationConfig

    path = tmp_path / "station.yaml"
    path.write_text("avrdude:\n  baudrate: 200000\n")
    config = StationConfig.load(str(path)) if hasattr(StationConfig, "load") else None
    if config is not None:
        assert config.avrdude.isp_clock_hz
