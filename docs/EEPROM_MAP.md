## EEPROM manufacturing block and Modbus register map

### RPi Sensor Programming & Manufacturing Traceability Station

This is the interface between the station and the sensor firmware. The station
writes the block; the firmware reads it and republishes it as Modbus holding
registers. **Once units ship, these offsets are a published interface** — change
them only by bumping `map_version`.

Authoritative definition: `recommended_map()` in `progstation/core/eeprom.py`.
The station prints the live map with `progstation project show <name>`, so a
firmware author can diff it against their register table rather than trusting
this page.

---

## 1. Layout (v2, 64 bytes at EEPROM 0x0000)

| Field | Offset | Len | Type | Modbus reg | Notes |
|---|---|---|---|---|---|
| `map_version` | 0x0000 | 2 | uint16 BE | 100 | Currently 2. `0xFFFF` means a v1 unit |
| `serial_number` | 0x0002 | 12 | ASCII | 101–106 | Prefix + counter, exactly as printed on the label |
| `hw_revision` | 0x000E | 4 | ASCII | 107–108 | NUL-padded |
| `product_variant` | 0x0012 | 8 | ASCII | 109–112 | NUL-padded |
| `mfg_date` | 0x001A | 4 | packed BCD | 113–114 | `YYYYMMDD`, e.g. `20 26 12 30` |
| `firmware_version` | 0x001E | 8 | ASCII | 115–118 | NUL-padded |
| *reserved* | 0x0026 | 24 | `0xFF` | 119–130 | Unwritten. Do not assume a value |
| `crc` | 0x003E | 2 | CRC-16/CCITT BE | 131 | Over bytes 0x0000–0x003D |

Block occupies **registers 100–131** (32 registers). The base is
`MODBUS_BASE_REGISTER` in `eeprom.py`; a field at byte offset *N* is at register
`100 + N // 2`.

Everything above is **even-aligned by design**: every field starts on an even
byte and has an even length, so no value straddles a register boundary and the
firmware never has to reassemble one from two reads.

Bytes beyond 0x003F are untouched by the station and are the firmware's to use.
An ATmega328P has 1024 bytes of EEPROM, so 960 remain.

---

## 2. Serial number format

`{prefix}{counter zero-padded to digits}` — configured per project in
**Settings → Projects**.

For this 12-byte field the intended split is a **4-character prefix** and an
**8-digit counter**, e.g. `ACME00000001`. The prefix is the user-settable part;
the counter advances only on a PASS.

The station does not force those widths, because a project may legitimately use
a different split. What matters is that the total is exactly 12:

| Prefix | Digits | Total | Result |
|---|---|---|---|
| `ACME` | 8 | 12 | Fills the field |
| `AC` | 8 | 10 | **Padded** with NULs — a note in project show |
| `ACMEX` | 8 | 13 | **Refused** — the project will not program |

A short serial still programs and still identifies the unit correctly, so it is
a note rather than a blocker — halting a line over padding would cost more than
it saves. But the register contents then vary in length between units, which
breaks a fixed-width Modbus contract. Fix it in Settings before a production run.

An oversized serial blocks, because the alternative is truncating it — and a
truncated serial means the EEPROM and the printed label disagree about which
unit this is.

---

## 3. The map as a picture and a header

Both are generated from `recommended_map()`, so neither can drift from the
station's own layout:

```bash
python3 tools/eeprom_map_png.py    docs/screenshots/eeprom-map.png
python3 tools/eeprom_map_header.py docs/eeprom_map.h
```

![EEPROM manufacturing block](screenshots/eeprom-map.png)

`docs/eeprom_map.h` is what the sensor firmware should compile against rather
than transcribing offsets by hand. It carries every offset, length and
register as a `#define`, a `mfg_block_t` struct that maps straight over the
block, and a compile-time assertion that the struct is exactly 64 bytes — so
a compiler that inserts padding fails the build instead of misreading every
field after the first.

A test regenerates the header and compares it with the committed copy, so a
change to the map that is not propagated fails the suite.

## 4. Reading it from firmware

```c
#define MFG_BLOCK_ADDR   0x0000
#define MFG_BLOCK_LEN    64
#define MFG_MAP_VERSION  2

/* Verify before trusting any field: an unprogrammed or part-written block
   must not be published as if it were real. */
uint16_t version = eeprom_read_word((uint16_t *)MFG_BLOCK_ADDR);
if (version != MFG_MAP_VERSION) {
    /* 0xFFFF: never programmed, or a v1 unit (uint32 serial at 0x0000). */
}

/* CRC-16/CCITT, poly 0x1021, init 0xFFFF, over bytes 0..61. */
```

Check the CRC before publishing any register. A block that fails it should
read as empty rather than as plausible-but-wrong data — a wrong serial on a
SCADA screen is worse than a blank one.

---

## 5. v1 units already in the field

Units programmed before this layout carry the 32-byte v1 block, where the
serial is a **uint32 at 0x0000**, not ASCII, and there is no `map_version` —
its first two bytes are part of the serial.

`manufacturing_map_v1()` keeps that layout so those units can still be decoded.
Firmware distinguishes them by the version word: a v2 block reads 2, a v1 block
reads the top half of its serial number (0x0000 for low serials), and an
unprogrammed one reads 0xFFFF.

> One unit, serial `000001`, was programmed under v1 during commissioning. It
> does not carry the 12-character serial and its EEPROM does not match this
> page. Re-program it before it is treated as production stock.

---

## 6. Changing this map

1. Edit `recommended_map()` and bump `MAP_VERSION`.
2. Update the table in section 1 and the register numbers.
3. Regenerate the picture and the header (section 3).
4. Run the tests — `tests/test_eeprom.py` pins the offsets, the register
   numbers, the even-alignment rule and the generated header, and will fail
   on an accidental change.
5. Tell whoever owns the sensor firmware. The register map is their interface.

Never reuse a `map_version` for a different layout. A field unit cannot be
asked which one it has.
