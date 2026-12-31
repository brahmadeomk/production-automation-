"""Refuse fuse settings that would make a part unreachable by ISP.

Fuses are the one thing the station writes that can destroy its own access to
the target. A board programs perfectly, the fuse write lands, and from that
moment the part cannot be reached again -- the station reports "no device" and
an operator reasonably concludes the fixture is faulty.

Three ways that happens, in descending order of how badly:

* **SPIEN unprogrammed** turns serial programming off. Nothing short of a
  high-voltage programmer brings it back.
* **RSTDISBL programmed** turns RESET into a GPIO, so ISP has no way to halt
  the part. Same recovery.
* **A clock the board does not have, or one too slow for the ISP clock.**
  ISP is synchronous to the target's own clock and needs SCK below F_CPU/4,
  so selecting an absent crystal or a 128 kHz oscillator leaves a part that
  is electrically fine and still unreachable.

The first two are refused outright. The third is refused when it can be
computed and warned about when it depends on the board, because the station
cannot know whether a crystal is fitted.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

#: hfuse bits (ATmega48/88/168/328 family).
_RSTDISBL = 0x80       # 0 = programmed = RESET disabled
_DWEN = 0x40           # 0 = programmed = debugWIRE enabled
_SPIEN = 0x20          # 0 = programmed = ISP enabled

#: lfuse CKSEL3..0 -> (description, F_CPU in Hz, needs external part)
_CLOCK_SOURCES = {
    0b0000: ("external clock on XTAL1", None, True),
    0b0010: ("internal 8 MHz oscillator", 8_000_000, False),
    0b0011: ("internal 128 kHz oscillator", 128_000, False),
    0b0100: ("32.768 kHz crystal", 32_768, True),
    0b0101: ("32.768 kHz crystal", 32_768, True),
    0b0110: ("full-swing crystal", None, True),
    0b0111: ("full-swing crystal", None, True),
}


def parse_fuse(value) -> Optional[int]:
    """Read 0xFF / FF / 255 / 0b11111111 into an int, or None."""
    if value is None or value == "":
        return None
    if isinstance(value, int):
        return value & 0xFF
    text = str(value).strip().lower().replace("_", "")
    try:
        if text.startswith("0x"):
            return int(text, 16) & 0xFF
        if text.startswith("0b"):
            return int(text, 2) & 0xFF
        if len(text) == 2 and all(c in "0123456789abcdef" for c in text):
            return int(text, 16) & 0xFF
        return int(text, 10) & 0xFF
    except ValueError:
        return None


def clock_from_lfuse(low: int) -> Tuple[str, Optional[int], bool]:
    """(description, F_CPU or None if it depends on the board, needs_external)."""
    cksel = low & 0x0F
    if cksel >= 0b1000:
        source, hz, external = "low-power crystal", None, True
    else:
        source, hz, external = _CLOCK_SOURCES.get(
            cksel, ("an unrecognised clock source", None, True)
        )
    if not low & 0x80:          # CKDIV8 programmed
        source += " divided by 8"
        if hz is not None:
            hz //= 8
    return source, hz, external


def fuse_problems(low=None, high=None, extended=None, *,
                  isp_hz: int = 200_000) -> List[str]:
    """Settings that would leave the part unreachable. These block a project."""
    problems: List[str] = []

    h = parse_fuse(high)
    if h is not None:
        if h & _SPIEN:
            problems.append(
                f"high fuse 0x{h:02X} leaves SPIEN unprogrammed, which turns "
                f"serial programming off. The part would be unreachable by ISP "
                f"after this write and would need a high-voltage programmer"
            )
        if not h & _RSTDISBL:
            problems.append(
                f"high fuse 0x{h:02X} programs RSTDISBL, which turns RESET into "
                f"a GPIO. ISP cannot halt the part without RESET, so it would "
                f"be unreachable after this write"
            )
        if not h & _DWEN:
            problems.append(
                f"high fuse 0x{h:02X} enables debugWIRE, which takes over the "
                f"RESET pin and blocks ISP"
            )

    low_byte = parse_fuse(low)
    if low_byte is not None:
        source, hz, _ = clock_from_lfuse(low_byte)
        if hz is not None and isp_hz >= hz / 4:
            problems.append(
                f"low fuse 0x{low_byte:02X} selects the {source} ({hz:,} Hz), "
                f"but ISP needs a clock below a quarter of that "
                f"({hz // 4:,} Hz) and the station runs at {isp_hz:,} Hz. "
                f"The part would not answer after this write"
            )
    return problems


def fuse_warnings(low=None, high=None, *, isp_hz: int = 200_000) -> List[str]:
    """Settings whose safety depends on the board, not on the bytes."""
    warnings: List[str] = []
    low_byte = parse_fuse(low)
    if low_byte is None:
        return warnings
    source, hz, external = clock_from_lfuse(low_byte)
    if external:
        warnings.append(
            f"low fuse 0x{low_byte:02X} selects the {source}. The station "
            f"cannot tell whether that part is fitted and oscillating. If it "
            f"is not, the target has no clock once this is written: it will "
            f"program once and never answer again. Prove it on one board and "
            f"re-read its signature before running a batch"
        )
    # Deliberately no "tight margin" warning for internal clocks. The hard
    # limit is F_CPU/4 and fuse_problems already refuses anything past it;
    # warning about the factory default -- 1 MHz against a 200 kHz clock, the
    # configuration every station ships with and runs on -- would be noise on
    # every project, which is how warnings stop being read.
    return warnings
