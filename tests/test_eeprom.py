from datetime import date

import pytest

from progstation.core.eeprom import (
    EepromField,
    EepromMap,
    crc16_ccitt,
    crc8,
    legacy_map,
    recommended_map,
)
from progstation.errors import ConfigurationError

CONTEXT = {
    "serial": 1234,
    "serial_text": "ACME00001234",
    "hw_revision": "RevC",
    "product_variant": "TS-100",
    "firmware_version": "1.4.0",
    "mfg_date": date(2026, 8, 24),
    "operator": "op1",
    "station_id": "STN-1",
    "project_name": "TempSensor",
}


def test_recommended_block_layout():
    from progstation.core.eeprom import MAP_VERSION

    block = recommended_map().build(CONTEXT)
    assert len(block) == 64
    assert block[0:2] == MAP_VERSION.to_bytes(2, "big")
    assert block[2:14] == b"ACME00001234"            # ASCII, prefix included
    assert block[14:18] == b"RevC"
    assert block[18:26] == b"TS-100\x00\x00"
    assert block[26:30].hex() == "20260824"          # packed BCD date
    assert block[38:62] == b"\xFF" * 24              # reserved, untouched
    assert block[62:64] == crc16_ccitt(block[0:62]).to_bytes(2, "big")


def test_v1_block_layout_is_unchanged():
    """Units already in the field were programmed under this one."""
    from progstation.core.eeprom import manufacturing_map_v1

    block = manufacturing_map_v1().build(CONTEXT)
    assert len(block) == 32
    assert block[0:4] == (1234).to_bytes(4, "big")
    assert block[4:8] == b"RevC"
    assert block[16:20].hex() == "20260824"
    assert block[30:32] == crc16_ccitt(block[0:30]).to_bytes(2, "big")


def test_json_round_trip_is_byte_identical():
    original = recommended_map()
    restored = EepromMap.from_json(original.to_json())
    assert restored.build(CONTEXT) == original.build(CONTEXT)


def test_legacy_map_spans_only_the_two_fields():
    eeprom = legacy_map(sn_address=0, mfg_address=8)
    assert eeprom.base_address == 0 and eeprom.size == 12
    block = eeprom.build(CONTEXT)
    assert block[0:4] == (1234).to_bytes(4, "big")
    assert block[4:8] == b"\xFF\xFF\xFF\xFF"         # gap keeps the fill byte
    assert block[8:12].hex() == "20260824"


def test_legacy_map_with_offset_base():
    eeprom = legacy_map(sn_address=16, mfg_address=24)
    assert eeprom.base_address == 16 and eeprom.size == 12


def test_legacy_map_rejects_overlap():
    with pytest.raises(ConfigurationError, match="overlap"):
        legacy_map(sn_address=0, mfg_address=2)


def test_overlapping_fields_rejected():
    eeprom = EepromMap(
        size=8,
        fields=[
            EepromField("a", 0, 4, "uint32", source="serial"),
            EepromField("b", 2, 4, "uint32", source="serial"),
        ],
    )
    with pytest.raises(ConfigurationError, match="overlap"):
        eeprom.validate()


def test_field_past_end_rejected():
    eeprom = EepromMap(size=4, fields=[EepromField("a", 2, 4, "uint32", source="serial")])
    with pytest.raises(ConfigurationError, match="past the"):
        eeprom.validate()


def test_value_too_large_for_field():
    eeprom = EepromMap(size=2, fields=[EepromField("a", 0, 2, "uint16", source="serial")])
    with pytest.raises(ConfigurationError, match="does not fit"):
        eeprom.build({**CONTEXT, "serial": 70000})


def test_ascii_overflow_rejected_unless_truncating():
    field = EepromField("v", 0, 4, "ascii", source="product_variant")
    eeprom = EepromMap(size=4, fields=[field])
    with pytest.raises(ConfigurationError, match="needs 6 bytes"):
        eeprom.build(CONTEXT)
    field.truncate = True
    assert eeprom.build(CONTEXT) == b"TS-1"


def test_little_endian_serial():
    eeprom = EepromMap(
        size=4, fields=[EepromField("s", 0, 4, "uint32", source="serial", endian="little")]
    )
    assert eeprom.build(CONTEXT) == (1234).to_bytes(4, "little")


def test_crc_field_inside_its_own_range_rejected():
    eeprom = EepromMap(
        size=4,
        fields=[EepromField("c", 0, 2, "crc16", source="crc", crc_from=0, crc_to=4)],
    )
    with pytest.raises(ConfigurationError, match="inside its own range"):
        eeprom.validate()


def test_crc8_and_checksum8():
    eeprom = EepromMap(
        size=4,
        fields=[
            EepromField("s", 0, 2, "uint16", source="serial"),
            EepromField("c", 2, 1, "crc8", source="crc", crc_from=0, crc_to=2),
            EepromField("k", 3, 1, "checksum8", source="crc", crc_from=0, crc_to=2),
        ],
    )
    block = eeprom.build(CONTEXT)
    assert block[2] == crc8(block[0:2])
    assert block[3] == sum(block[0:2]) & 0xFF


def test_date_ymd_and_const_and_bytes():
    eeprom = EepromMap(
        size=8,
        fields=[
            EepromField("d", 0, 3, "date_ymd", source="mfg_date"),
            EepromField("c", 3, 2, "bytes", source="const", value="DEAD"),
            EepromField("n", 5, 1, "uint8", source="const", value=7),
            EepromField("b", 6, 2, "bcd", source="const", value="1234"),
        ],
    )
    block = eeprom.build(CONTEXT)
    assert block[0:3] == bytes([26, 8, 24])
    assert block[3:5] == b"\xDE\xAD"
    assert block[5] == 7
    assert block[6:8] == b"\x12\x34"


def test_describe_is_human_readable():
    fields = {f["name"]: f for f in recommended_map().describe(CONTEXT)}
    assert fields["serial_number"]["text"] == "ACME00001234"
    assert fields["mfg_date"]["text"] == "2026-08-24"
    assert fields["hw_revision"]["offset"] == 114   # absolute: base 100 + 14


# ------------------------------------------- 12-char ASCII serial, Modbus map
def test_serial_is_ascii_and_reads_back_as_printed():
    """The sensor republishes this block as Modbus registers, so the serial
    has to read as text in a register dump, not as a packed integer."""
    from datetime import date

    from progstation.core.eeprom import recommended_map

    blob = recommended_map().build({
        "serial": 1, "serial_text": "ACME00000001",
        "hw_revision": "RevC", "product_variant": "TS-100",
        "firmware_version": "1.4.0", "mfg_date": date(2026, 12, 30),
    })
    assert blob[2:14].decode("ascii") == "ACME00000001"


def test_block_carries_a_layout_version():
    """Without it, a unit on the old 32-byte layout and one on this layout are
    indistinguishable to the firmware reading them back."""
    from progstation.core.eeprom import MAP_VERSION, recommended_map

    blob = recommended_map().build({"serial": 1, "serial_text": "ACME00000001"})
    assert int.from_bytes(blob[0:2], "big") == MAP_VERSION
    assert MAP_VERSION >= 2, "v1 is the 32-byte uint32-serial layout"


def test_no_field_straddles_a_modbus_register():
    """A register is two bytes. A field starting on an odd byte splits across
    two registers and the firmware has to reassemble it."""
    from progstation.core.eeprom import recommended_map

    for field in recommended_map().fields:
        assert field.offset % 2 == 0, (
            f"{field.name} starts at 0x{field.offset:04X}, an odd byte"
        )
        assert field.length % 2 == 0, (
            f"{field.name} is {field.length} bytes, so the next field is misaligned"
        )


def test_the_block_is_written_at_eeprom_100():
    """Bytes below 100 belong to the sensor firmware."""
    from progstation.core.eeprom import BLOCK_BASE_ADDRESS, recommended_map

    emap = recommended_map()
    assert BLOCK_BASE_ADDRESS == 100
    assert emap.base_address == 100
    # describe() reports absolute addresses, which is what firmware reads at.
    described = {f["name"]: f["offset"] for f in emap.describe(CONTEXT)}
    assert described["map_version"] == 100
    assert described["serial_number"] == 102
    assert described["crc"] == 162


def test_the_station_does_not_define_a_register_map():
    """The Modbus register map belongs to the sensor firmware. Publishing one
    from here would be a second source of truth that nothing keeps in step."""
    import progstation.core.eeprom as eeprom

    assert not hasattr(eeprom, "MODBUS_BASE_REGISTER")
    assert not hasattr(eeprom, "modbus_registers")


def test_block_is_64_bytes_with_room_reserved():
    """Offsets become a published interface the moment units ship."""
    from progstation.core.eeprom import recommended_map

    emap = recommended_map()
    assert emap.size == 64
    used = max(f.offset + f.length for f in emap.fields if f.name != "crc")
    assert emap.size - used >= 24, "too little reserved for a later field"


def test_only_an_oversized_serial_blocks_production():
    """A serial too long cannot be written at all, so it blocks. A short one
    is padded and the unit is still correctly identified, so halting a line
    over it would cost more than it saves."""
    from progstation.core.eeprom import serial_width_problems

    assert serial_width_problems("ACME", 8) == []            # exact fit
    assert serial_width_problems("AC", 8) == []              # short: not blocking
    assert serial_width_problems("ACMEX", 8), "a 13-character serial was accepted"


def test_a_padded_serial_is_warned_about_where_it_is_fixed():
    """Padding breaks a fixed-width Modbus contract even though it programs."""
    from progstation.core.eeprom import serial_width_warnings

    assert serial_width_warnings("ACME", 8) == []
    assert serial_width_warnings("ACMEX", 8) == []           # that one blocks instead
    for prefix, digits in (("AC", 8), ("ACME", 6), ("", 6)):
        warnings = serial_width_warnings(prefix, digits)
        assert warnings, f"{prefix!r}/{digits} was not flagged"
        assert "padded" in warnings[0]


def test_an_oversized_serial_says_so_rather_than_truncating():
    """Truncation would mislabel the unit: the EEPROM and the label disagree."""
    from datetime import date

    import pytest as _pytest

    from progstation.errors import StationError
    from progstation.core.eeprom import recommended_map

    with _pytest.raises(StationError):
        recommended_map().build({
            "serial": 1, "serial_text": "ACME000000001",   # 13 characters
            "mfg_date": date(2026, 12, 30),
        })


def test_the_old_layout_still_decodes_units_already_programmed():
    from progstation.core.eeprom import manufacturing_map_v1

    emap = manufacturing_map_v1()
    emap.validate()
    assert emap.size == 32
    serial = next(f for f in emap.fields if f.name == "serial_number")
    assert serial.type == "uint32" and serial.offset == 0


def test_project_preflight_blocks_only_an_unwritable_serial(db, config, firmware):
    """An administrator sees this in Settings, not on a programmed board."""
    from progstation.core.avrdude import SimulatedAvrdude
    from progstation.core.eeprom import recommended_map
    from progstation.core.programmer import ProgrammingEngine

    engine = ProgrammingEngine(db, config, SimulatedAvrdude(), io=None)
    project_id = db.upsert_project({
        "ProjectName": "Widget", "MCU": "atmega328p", "HexPath": str(firmware),
        "EepromMap": recommended_map().to_dict(),
        "SerialPrefix": "AC", "SerialStart": 1, "SerialEnd": 99999999,
        "SerialDigits": 8,
    })
    # Short: padded, so production is not blocked.
    assert engine.validate_project(db.get_project(project_id)) == []

    # Too long: cannot be written, so it is.
    db.execute("UPDATE Projects SET SerialPrefix = ? WHERE ProjectId = ?",
               ("ACMEX", project_id))
    problems = engine.validate_project(db.get_project(project_id))
    assert any("EEPROM field holds 12" in p for p in problems), problems

    db.execute("UPDATE Projects SET SerialPrefix = ? WHERE ProjectId = ?",
               ("ACME", project_id))
    assert engine.validate_project(db.get_project(project_id)) == []


# -------------------------------------------- generated firmware artefacts
def test_the_committed_c_header_matches_the_live_map(tmp_path):
    """The header is what the sensor firmware compiles against. If it drifts
    from the station's map, the firmware reads the wrong offsets and nothing
    reports it -- the values simply come out wrong."""
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(root / "tools"))
    import eeprom_map_header

    committed = root / "docs" / "eeprom_map.h"
    assert committed.is_file(), "docs/eeprom_map.h is missing"

    regenerated = eeprom_map_header.build(tmp_path / "eeprom_map.h")
    assert regenerated.read_text() == committed.read_text(), (
        "docs/eeprom_map.h is out of date -- run "
        "python3 tools/eeprom_map_header.py docs/eeprom_map.h"
    )


def test_the_header_struct_covers_the_whole_block():
    """A gap would silently shift every field after it."""
    from pathlib import Path

    from progstation.core.eeprom import recommended_map

    header = (Path(__file__).resolve().parent.parent
              / "docs" / "eeprom_map.h").read_text()
    emap = recommended_map()
    assert f"#define MFG_BLOCK_LEN          {emap.size}u" in header
    assert f"#define MFG_BLOCK_ADDR         {emap.base_address}u" in header
    for field in emap.fields:
        name = field.name.upper()
        absolute = emap.base_address + field.offset
        assert f"#define MFG_{name}_OFFSET".ljust(38) + f"{field.offset}u" \
            in header, f"{field.name} offset missing or wrong in the header"
        assert f"#define MFG_{name}_ABS".ljust(38) + f"{absolute}u" \
            in header, f"{field.name} absolute address missing or wrong"
    assert "_Static_assert" in header, "no compile-time size check"


def test_firmware_decodes_a_real_block_through_the_header(tmp_path):
    """Compile the generated header against bytes the station actually wrote
    and check every field comes back right.

    This exists because it did not. The header declared map_version as a
    native uint16_t; an AVR is little-endian, so the station's big-endian
    0x00 0x02 read back as 0x0200 and the example in EEPROM_MAP.md rejected
    every valid unit. A firmware author found it, not this suite.
    """
    import shutil
    import subprocess
    from datetime import date
    from pathlib import Path

    import pytest as _pytest

    if shutil.which("gcc") is None:
        _pytest.skip("no C compiler")

    from progstation.core.eeprom import MAP_VERSION, recommended_map

    block = recommended_map().build({
        "serial": 1, "serial_text": "ACME00000001", "hw_revision": "RevC",
        "product_variant": "NT-130", "firmware_version": "1.4.0",
        "mfg_date": date(2026, 12, 30),
    })
    literal = ", ".join(f"0x{b:02X}" for b in block)

    source = tmp_path / "decode.c"
    source.write_text(f"""
#include "eeprom_map.h"
#include <stdio.h>
#include <string.h>

static const unsigned char raw[MFG_BLOCK_LEN] = {{{literal}}};

int main(void) {{
    mfg_block_t b;
    memcpy(&b, raw, MFG_BLOCK_LEN);
    printf("version=%u\\n", (unsigned)MFG_MAP_VERSION_GET(&b));
    printf("serial=%.12s\\n", b.serial_number);
    printf("hw=%.4s\\n", b.hw_revision);
    printf("variant=%.6s\\n", b.product_variant);
    printf("fw=%.5s\\n", b.firmware_version);
    printf("date=%02X%02X%02X%02X\\n", b.mfg_date[0], b.mfg_date[1],
           b.mfg_date[2], b.mfg_date[3]);
    printf("crc=%04X\\n", (unsigned)MFG_CRC_GET(&b));
    return 0;
}}
""")
    binary = tmp_path / "decode"
    headers = Path(__file__).resolve().parent.parent / "docs"
    subprocess.run(
        ["gcc", "-std=c99", "-Wall", "-Wextra", "-Werror",
         f"-I{headers}", "-o", str(binary), str(source)],
        check=True, capture_output=True, text=True,
    )
    out = dict(
        line.split("=", 1)
        for line in subprocess.run([str(binary)], check=True, capture_output=True,
                                   text=True).stdout.strip().splitlines()
    )

    assert int(out["version"]) == MAP_VERSION, (
        f"map_version decoded as {out['version']}, not {MAP_VERSION} -- the "
        f"header is reading the station's big-endian bytes as a native int"
    )
    assert out["serial"] == "ACME00000001"
    assert out["hw"] == "RevC"
    assert out["variant"] == "NT-130"
    assert out["fw"] == "1.4.0"
    assert out["date"] == "20261230"
    assert int(out["crc"], 16) == int.from_bytes(block[-2:], "big")


def test_the_header_declares_no_native_multibyte_integers():
    """A uint16_t or uint32_t member would byte-swap the station's
    big-endian values on a little-endian MCU."""
    from pathlib import Path

    header = (Path(__file__).resolve().parent.parent
              / "docs" / "eeprom_map.h").read_text()
    struct = header[header.index("typedef struct"):header.index("} mfg_block_t")]
    for banned in ("uint16_t ", "uint32_t ", "int16_t ", "int32_t "):
        assert banned not in struct, (
            f"struct declares a native {banned.strip()} member; big-endian "
            f"fields must be byte arrays read through their _GET macro"
        )
