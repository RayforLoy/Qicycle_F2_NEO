"""Build the experimental F2 recovery image in memory for simulation."""

from binascii import crc32
from struct import pack_into

from inspect_boot_image import APP_BASE, SETTINGS_CRC_END, SETTINGS_PAGES, inspect_image
from simulation.gear4 import GEAR4_PATCHES, GEAR4_TAIL
from simulation.link_freshness import LINK_PATCHES, LINK_TAIL


STOCK_SIZE = 0x20644
STAGING_BASE = 0x47000

# Fixed Thumb edits with their expected stock bytes. The longer replacement
# routines use the formerly erased tail before the staging bank.
PATCHES = (
    (0x288AA, "05 46 0D B1 28 46 5C E7", "08 28 10 D0 00 B1 5C E7"),  # Previously tested BLE retry fix.
    (0x2ABDA, "52 48 40 7F", "1B F0 BE FD"),  # BL 0x4675A, brake diagnostic sample.
    (0x2ACBC, "19 48 40 7F", "1B F0 4D FD"),  # BL 0x4675A, brake release sample.
    (0x2AFB4, "01 F0 C2 FF", "1B F0 46 FB"),  # BL 0x46644, automatic zero-gear submission.
    (0x2B494, "05 49 08 81", "02 E0 00 BF"),  # Render the converted speed without changing the cache.
    (0x2BC96, "15 48 00 78", "1A F0 03 BD"),  # B.W 0x466A0, steady poll dispatch.
    (0x2BF02, "48 77 08 46", "1A F0 1D FC"),  # BL 0x46740, retain brake sample and clear visible cache.
    (0x37F86, "29 88 20 8A", "0E F0 47 BC"),  # B.W 0x46818, recognize the session CCCD.
)

# Send zero immediately on a changed missing-device flag, nonzero local gear,
# or a queued nonzero gear. Otherwise omit only redundant odd ticks.
ZERO_GEAR_CODE = (
    "0C 4A 12 78 92 B9 0C 4A 12 88 09 9B 5A 40 12 F4 40 5F 0B D1 "
    "09 4A 92 F8 84 30 1B B1 D2 78 01 3A {queued_gear_limit:02X} 2A 03 D9 06 4A 12 78 D2 07 "
    "01 D4 E6 F7 64 BC 70 47 00 BF 35 34 00 20 46 32 00 20 8C 4B 00 20 3C 32 00 20"
)

TAIL_CODE = (
    # Advance the round-robin counter only when the UART transaction is idle.
    # If identity is still missing, use every sixteenth slot for controller 23.
    (0x466A0,
     "09 48 00 78 08 B1 E5 F7 A4 BA 08 48 00 78 00 F0 0F 01 0F 29 06 D1 "
     "06 49 09 78 19 B9 E6 F7 B1 FC E5 F7 F3 BA E5 F7 E9 BA "
     "88 4B 00 20 4C 32 00 20 6E 49 00 20"),
    # Keep the stock cached byte at zero after startup. While the mode flag
    # is active, use its upper bits to distinguish release, press and other.
    (0x46740,
     "0A 4A 13 78 33 B1 4B 7F 01 2B 00 D9 02 23 5B 00 01 33 13 70 48 77 08 46 "
     "70 47 04 49 08 7B 10 B1 08 78 40 08 70 47 02 48 00 78 70 47 "
     "08 32 00 20 9A 49 00 20"),
    # A two-byte write to the 0002 CCCD updates its indication flag from bit 1.
    # All other writes resume the stock handler with the original registers.
    (0x46818,
     "29 88 20 89 81 42 08 D1 68 89 02 28 05 D1 28 7B 80 07 C0 0F E0 77 "
     "F1 F7 F6 BB 20 8A F1 F7 A9 BB"),
)


GEAR4_WARNING_PATCH = (0x2B7BC, "FE F7 7E F9", "1A F0 90 FF")  # BL 0x466E0.
GEAR4_WARNING_CODE = (
    0x466E0,
    # Keep the normal buzzer call in every other gear. In gear 4, cancel an
    # existing speed warning by matching its original 32767-repeat setting.
    "07 4B 1B 78 04 2B 01 D0 E3 F7 E8 B9 05 4B 1B 68 93 42 04 D1 00 20 "
    "01 46 02 46 E3 F7 DF B9 70 47 35 34 00 20 40 33 00 20",
)


def build_candidate(flash, *, experimental_gear4=False):
    report = inspect_image(flash)
    app = report["application"]
    if (
        not report["settings_pages_identical"] or not app or not app["valid_bank_0_crc"]
        or app["size"] != STOCK_SIZE or app["computed_crc32"] != 0xD8F8F485
        or not app["next_bank_payload_matches"] or report["primary"]["bank_1"]["code"] != 0
    ):
        raise ValueError("expected the verified stock F2 application and idle staging bank")

    candidate = bytearray(flash)
    patches = (*PATCHES, *LINK_PATCHES)
    if experimental_gear4:
        patches = (*patches, GEAR4_WARNING_PATCH, *GEAR4_PATCHES)
    for address, previous_hex, code_hex in sorted(patches):
        previous = bytes.fromhex(previous_hex)
        code = bytes.fromhex(code_hex)
        if len(previous) != len(code) or flash[address:address + len(previous)] != previous:
            raise ValueError(f"unexpected stock instructions at 0x{address:05X}")
        candidate[address:address + len(code)] = code

    # The Thumb comparison runs after subtracting one from the queued gear byte.
    queued_gear_limit = 3 if experimental_gear4 else 2
    zero_gear_code = (0x46644, ZERO_GEAR_CODE.format(queued_gear_limit=queued_gear_limit))
    tail_code = (zero_gear_code, *TAIL_CODE, *LINK_TAIL)
    if experimental_gear4:
        tail_code = (*tail_code, GEAR4_WARNING_CODE, *GEAR4_TAIL)
    end = APP_BASE + STOCK_SIZE
    for address, code_hex in sorted(tail_code):
        code = bytes.fromhex(code_hex)
        if address % 4 or address < end or address + len(code) > STAGING_BASE:
            raise ValueError(f"invalid patch assignment at 0x{address:05X}")
        if any(octet != 0xFF for octet in flash[address:address + len(code)]):
            raise ValueError(f"expected erased application tail at 0x{address:05X}")
        candidate[address:address + len(code)] = code
        end = address + len(code)

    end = (end + 3) & ~3
    application_crc = crc32(candidate[APP_BASE:end])
    for address in SETTINGS_PAGES:
        pack_into("<II", candidate, address + 0x18, end - APP_BASE, application_crc)
        pack_into("<I", candidate, address, crc32(candidate[address + 4:address + SETTINGS_CRC_END]))
    return bytes(candidate)
