## EEPROM manufacturing block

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

## 1. Layout (v2, 64 bytes at EEPROM 100)

The block is written at **EEPROM address 100 (0x0064)** and spans **100–163**.
Everything below 100 belongs to the sensor firmware; the station never touches
it.

| Field | EEPROM addr | Offset | Len | Type | Notes |
|---|---|---|---|---|---|
| `map_version` | 100 (0x0064) | +0 | 2 | uint16 BE | Currently 2. `0xFFFF` means unprogrammed |
| `serial_number` | 102 (0x0066) | +2 | 12 | ASCII | Prefix + counter, exactly as printed on the label |
| `hw_revision` | 114 (0x0072) | +14 | 4 | ASCII | NUL-padded |
| `product_variant` | 118 (0x0076) | +18 | 8 | ASCII | NUL-padded |
| `mfg_date` | 126 (0x007E) | +26 | 4 | packed BCD | `YYYYMMDD`, e.g. `20 26 12 30` |
| `firmware_version` | 130 (0x0082) | +30 | 8 | ASCII | NUL-padded |
| *reserved* | 138 (0x008A) | +38 | 24 | `0xFF` | Unwritten. Do not assume a value |
| `crc` | 162 (0x00A2) | +62 | 2 | CRC-16/CCITT BE | Over block offsets +0…+61 |

**The Modbus register map is the firmware's, not the station's.** The station
defines the bytes and their EEPROM addresses and nothing more — publishing a
register map from here would be a second source of truth that nothing keeps in
step with the firmware. A test asserts the station exposes no register map.

What the station does guarantee, so the firmware can map the block to 16-bit
registers without special cases: **every field starts on an even offset and
has an even length**, so no value straddles a register boundary.

Bytes beyond 163 are untouched and are the firmware's to use. An ATmega328P
has 1024 bytes of EEPROM, so 100 below the block and 860 above it remain.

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
than transcribing offsets by hand. For each field it gives `_OFFSET` (within
the block), `_ABS` (the EEPROM address to read at) and `_LEN`, plus a
`mfg_block_t` struct that maps straight over the block and a compile-time
assertion that the struct is exactly 64 bytes — so a compiler that inserts
padding fails the build instead of misreading every field after the first.
It compiles clean under c99 and c11.

A test regenerates the header and compares it with the committed copy, so a
change to the map that is not propagated fails the suite.

## 4. Reading it from firmware

```c
#include "eeprom_map.h"      /* generated; do not retype the offsets */

mfg_block_t block;
eeprom_read_block(&block, (const void *)MFG_BLOCK_ADDR, MFG_BLOCK_LEN);

/* Verify before trusting any field: an unprogrammed or part-written block
   must not be published as if it were real. */
if (MFG_MAP_VERSION_GET(&block) != MFG_MAP_VERSION) {
    /* 0xFFFF: never programmed. Anything else: a layout this build
       does not know. Either way, do not publish the fields. */
}

/* Then the CRC: poly 0x1021, init 0xFFFF, over block offsets 0..61.
   MFG_CRC_GET(&block) is the stored value to compare against. */
```

> **Integer fields are big-endian and must be read through their `_GET`
> macro.** The station writes `map_version` 2 as `00 02`. An AVR is
> little-endian, so reading those bytes as a native `uint16_t` yields
> `0x0200` and rejects every valid unit. The struct therefore declares
> integer fields as byte arrays, and a test compiles the header against a
> real station-written block and checks each field decodes — because an
> earlier version of this header got exactly this wrong.

Check the CRC before publishing anything. A block that fails it should read as
empty rather than as plausible-but-wrong data — a wrong serial on a SCADA
screen is worse than a blank one.

---

## 5. `firmware_version` is a manufacturing record, not a measurement

The station writes whatever the project's **Firmware version** field says. It
is typed in Settings; the station cannot read a version out of an Intel HEX
file, because there is nothing in one to read.

So this field asserts *what the operator said was loaded*, not what the
firmware reports about itself. If the firmware also exposes its own version,
the two are independent and will disagree the moment the `.hex` is updated
without the project being updated with it.

Whoever changes the firmware owns both halves:

1. Point the project at the new `.hex`.
2. Set **Firmware version** to match what that build reports.
3. Program one board and read the block back to confirm.

A mismatch is not detectable by the station, and it is not detectable from the
block alone — it looks like valid data. It surfaces only when someone compares
the block against the running firmware, which is usually during a failure
investigation, when a wrong answer costs the most.

## 6. v1 units already in the field

Units programmed before this layout carry the 32-byte v1 block **at EEPROM 0**,
where the serial is a uint32, not ASCII, and there is no `map_version` — its
first two bytes are part of the serial. It does not overlap this block at all,
so a v2 unit simply reads 0xFF across the old region.

`manufacturing_map_v1()` keeps that layout so those units can still be decoded.
Firmware distinguishes them by reading address 100: a v2 unit reads 2, and a
v1 or unprogrammed unit reads 0xFFFF there.

> One unit, serial `000001`, was programmed under v1 during commissioning. It
> does not carry the 12-character serial and its EEPROM does not match this
> page. Re-program it before it is treated as production stock.

---

## 7. Changing this map

1. Edit `recommended_map()` and bump `MAP_VERSION`.
2. Update the table in section 1 and the register numbers.
3. Regenerate the picture and the header (section 3).
4. Run the tests — `tests/test_eeprom.py` pins the offsets, the register
   numbers, the even-alignment rule and the generated header, and will fail
   on an accidental change.
5. Tell whoever owns the sensor firmware. The register map is their interface.

Never reuse a `map_version` for a different layout. A field unit cannot be
asked which one it has.
