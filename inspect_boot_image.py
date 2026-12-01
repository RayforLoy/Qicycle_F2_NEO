"""Inspect application and Nordic v1 bootloader CRCs in a QiCycle F2 Flash dump."""

import argparse
import json
from binascii import crc32
from pathlib import Path
from struct import Struct


FLASH_SIZE = 0x100000
PAGE_SIZE = 0x1000
APP_BASE = 0x26000
BOOTLOADER_BASE = 0xF1000
SETTINGS_PAGES = (0xFF000, 0xFE000)
SETTINGS_CRC_END = 0x5C
SETTINGS_COMPARE_SPANS = ((4, 0x58), (0x5C, 0x15C))
SETTINGS_HEADER = Struct("<12I")
SOFTDEVICE_INFO = Struct("<II")


def read_settings(flash, address):
    page = flash[address:address + PAGE_SIZE]
    stored, version, app_version, bootloader_version, bank_layout, bank_current, *banks = SETTINGS_HEADER.unpack_from(page)
    calculated = crc32(page[4:SETTINGS_CRC_END])
    return {
        "address": address,
        "stored_crc32": stored,
        "computed_crc32": calculated,
        "valid_for_v1": version == 1 and stored == calculated,
        "settings_version": version,
        "app_version_raw": app_version,
        "bootloader_version_raw": bootloader_version,
        "bank_layout_raw": bank_layout,
        "bank_current_raw": bank_current,
        "bank_0": dict(zip(("size", "crc32", "code"), banks[:3], strict=True)),
        "bank_1": dict(zip(("size", "crc32", "code"), banks[3:], strict=True)),
    }


def inspect_image(flash):
    if len(flash) != FLASH_SIZE:
        raise ValueError("expected a full 1 MiB Flash dump")
    if SOFTDEVICE_INFO.unpack_from(flash, 0x3004) != (0x51B1E5DB, APP_BASE):
        raise ValueError("unexpected SoftDevice or application layout")

    primary, backup = (read_settings(flash, address) for address in SETTINGS_PAGES)
    main, copy = SETTINGS_PAGES
    compared_settings_match = all(
        flash[main + start:main + end] == flash[copy + start:copy + end] for start, end in SETTINGS_COMPARE_SPANS
    )
    settings = primary if primary["valid_for_v1"] else None
    if backup["valid_for_v1"] and (settings is None or not compared_settings_match):
        settings = backup
    app = None
    if settings:
        size = settings["bank_0"]["size"]
        if 0 < size <= BOOTLOADER_BASE - APP_BASE:
            app_bytes = flash[APP_BASE:APP_BASE + size]
            app_crc = crc32(app_bytes)
            stage_base = (APP_BASE + size + PAGE_SIZE - 1) // PAGE_SIZE * PAGE_SIZE
            app = {
                "base": APP_BASE,
                "size": size,
                "computed_crc32": app_crc,
                "valid_bank_0_crc": settings["bank_0"]["code"] == 1 and app_crc == settings["bank_0"]["crc32"],
                "next_bank_base": stage_base,
                "next_bank_payload_matches": stage_base + size <= BOOTLOADER_BASE
                and flash[stage_base:stage_base + size] == app_bytes,
            }
    return {
        "primary": primary,
        "backup": backup,
        "settings_pages_identical": flash[main:main + PAGE_SIZE] == flash[copy:copy + PAGE_SIZE],
        "boot_compared_fields_match": compared_settings_match,
        "selected_settings_address": settings["address"] if settings else None,
        "application": app,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flash", type=Path)
    args = parser.parse_args()
    try:
        report = inspect_image(args.flash.read_bytes())
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2))
    if not (report["application"] and report["application"]["valid_bank_0_crc"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
