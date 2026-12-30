#!/usr/bin/env python3
"""Draw the EEPROM manufacturing block as a picture, from the live map.

Generated rather than drawn by hand so the picture cannot drift from
``recommended_map()``. Re-run it whenever the map changes:

    python3 tools/eeprom_map_png.py docs/screenshots/eeprom-map.png
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from progstation.core.eeprom import (  # noqa: E402
    MAP_VERSION, MODBUS_BASE_REGISTER, modbus_registers, recommended_map,
)

MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
MONO_B = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
SANS = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
SANS_B = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

#: One colour per field, plus the reserved fill. Chosen to stay distinguishable
#: in greyscale, because this gets printed and taped to a bench.
PALETTE = [
    ("#1f4e79", "#ffffff"),   # map_version
    ("#2e7d32", "#ffffff"),   # serial_number
    ("#8e24aa", "#ffffff"),   # hw_revision
    ("#0277bd", "#ffffff"),   # product_variant
    ("#ef6c00", "#ffffff"),   # mfg_date
    ("#5d4037", "#ffffff"),   # firmware_version
    ("#b71c1c", "#ffffff"),   # crc
]
RESERVED = ("#e0e0e0", "#616161")

CELL = 46          # byte cell, px
GUTTER = 64        # left margin for row offsets
PAD = 28


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def build(destination: Path) -> Path:
    emap = recommended_map()
    registers = {n: (f, l) for n, f, l, _, _ in modbus_registers(emap)}

    sample = emap.build({
        "serial": 1, "serial_text": "ACME00000001", "hw_revision": "RevC",
        "product_variant": "NT-130", "firmware_version": "1.4.0",
        "mfg_date": date(2026, 12, 30),
    })

    fields = sorted(emap.fields, key=lambda f: f.offset)
    colour_of: dict[int, tuple[str, str]] = {}
    owner: dict[int, str] = {}
    for index, field in enumerate(fields):
        pair = PALETTE[index % len(PALETTE)]
        for byte in range(field.offset, field.offset + field.length):
            colour_of[byte] = pair
            owner[byte] = field.name

    rows = (emap.size + 15) // 16
    grid_w = GUTTER + 16 * CELL
    legend_h = 34 * (len(fields) + 2) + 30
    width = max(grid_w + 2 * PAD, 1180)
    height = PAD + 108 + rows * CELL + 54 + legend_h + PAD

    img = Image.new("RGB", (width, height), "white")
    d = ImageDraw.Draw(img)

    f_title = font(SANS_B, 26)
    f_sub = font(SANS, 15)
    f_hdr = font(MONO_B, 15)
    f_byte = font(MONO, 13)
    f_leg = font(MONO, 15)
    f_leg_b = font(MONO_B, 15)
    f_note = font(SANS, 14)

    y = PAD
    d.text((PAD, y), "EEPROM manufacturing block", font=f_title, fill="#111111")
    y += 34
    d.text((PAD, y),
           f"map_version {MAP_VERSION}   ·   {emap.size} bytes at 0x"
           f"{emap.base_address:04X}   ·   Modbus holding registers "
           f"{MODBUS_BASE_REGISTER}\u2013{MODBUS_BASE_REGISTER + emap.size // 2 - 1}",
           font=f_sub, fill="#444444")
    y += 26
    d.text((PAD, y),
           "Every field starts on an even byte and has an even length, so no "
           "value straddles a register.",
           font=f_sub, fill="#444444")
    y += 40

    # column headers: low nibble of the offset
    for col in range(16):
        cx = PAD + GUTTER + col * CELL + CELL // 2
        d.text((cx, y), f"{col:X}", font=f_hdr, fill="#666666", anchor="mm")
    y += 22

    grid_top = y
    for row in range(rows):
        ry = grid_top + row * CELL
        d.text((PAD + GUTTER - 10, ry + CELL // 2), f"0x{row * 16:04X}",
               font=f_byte, fill="#666666", anchor="rm")
        for col in range(16):
            offset = row * 16 + col
            if offset >= emap.size:
                continue
            x0 = PAD + GUTTER + col * CELL
            bg, fg = colour_of.get(offset, RESERVED)
            d.rectangle([x0, ry, x0 + CELL, ry + CELL], fill=bg, outline="white", width=2)
            d.text((x0 + CELL // 2, ry + CELL // 2 - 7),
                   f"{sample[offset]:02X}", font=f_byte, fill=fg, anchor="mm")
            reg = MODBUS_BASE_REGISTER + offset // 2
            d.text((x0 + CELL // 2, ry + CELL // 2 + 9), str(reg),
                   font=font(MONO, 10), fill=fg, anchor="mm")

    y = grid_top + rows * CELL + 16
    d.text((PAD, y),
           "Each cell: byte value (example) above, Modbus register below. "
           "Two bytes share one register.",
           font=f_note, fill="#666666")
    y += 38

    # legend
    cols = [0, 210, 300, 372, 468, 620, 790]
    heads = ["field", "offset", "bytes", "type", "registers", "example"]
    for cx, text in zip(cols, heads):
        d.text((PAD + 34 + cx, y), text, font=f_leg_b, fill="#111111")
    y += 10
    d.line([PAD, y + 12, width - PAD, y + 12], fill="#cccccc", width=1)
    y += 22

    for index, field in enumerate(fields):
        bg, _ = PALETTE[index % len(PALETTE)]
        d.rectangle([PAD, y + 3, PAD + 22, y + 21], fill=bg, outline="#ffffff")
        first, last = registers[field.name]
        regs = str(first) if first == last else f"{first}\u2013{last}"
        raw = sample[field.offset:field.offset + field.length]
        if field.type == "ascii":
            shown = repr(raw.rstrip(b"\x00").decode("ascii", "replace"))
        elif field.type == "date_bcd":
            shown = raw.hex().upper()
        else:
            shown = raw.hex().upper()
        if len(shown) > 26:
            shown = shown[:25] + "\u2026"
        values = [field.name, f"0x{field.offset:04X}", str(field.length),
                  field.type, regs, shown]
        for cx, text in zip(cols, values):
            d.text((PAD + 34 + cx, y), text, font=f_leg, fill="#222222")
        y += 32

    d.rectangle([PAD, y + 3, PAD + 22, y + 21], fill=RESERVED[0], outline="#ffffff")
    used = max(f.offset + f.length for f in fields if f.name != "crc")
    crc = next(f for f in fields if f.name == "crc")
    for cx, text in zip(cols, ["(reserved)", f"0x{used:04X}",
                               str(crc.offset - used), "0xFF fill",
                               f"{MODBUS_BASE_REGISTER + used // 2}\u2013"
                               f"{MODBUS_BASE_REGISTER + crc.offset // 2 - 1}",
                               "unwritten"]):
        d.text((PAD + 34 + cx, y), text, font=f_leg, fill="#222222")
    y += 40

    d.text((PAD, y),
           f"CRC-16/CCITT (poly 0x1021, init 0xFFFF, big-endian) over bytes "
           f"0x0000\u2013 0x{crc.offset - 1:04X}.  Check it before publishing any "
           f"register.",
           font=f_note, fill="#333333")
    y += 22
    d.text((PAD, y),
           "A v1 unit (32-byte block, uint32 serial, no version word) reads "
           "0xFFFF or a serial fragment at register "
           f"{MODBUS_BASE_REGISTER}.",
           font=f_note, fill="#333333")

    destination.parent.mkdir(parents=True, exist_ok=True)
    img.save(destination)
    return destination


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1
                  else "docs/screenshots/eeprom-map.png")
    print("wrote", build(target))
