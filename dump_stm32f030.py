"""Read the F2's STM32F030C8 over SWD without resetting it or changing protection."""

import argparse
import struct
from pathlib import Path

from pyocd.core import exceptions
from pyocd.coresight.ap import APv1Address, AccessPort, MEM_AP

from swd_readback import open_debug_port, read_images


DBGMCU_IDCODE = 0x40015800
FLASH_OBR = 0x4002201C
FLASH_SIZE = 0x1FFFF7CC
OPTION_BYTES = 0x1FFFF800
FLASH_START = 0x08000000
FLASH_KIB = 64

REGIONS = (
    ("flash", FLASH_START, FLASH_KIB * 1024),
    ("option-bytes", OPTION_BYTES, 16),
)


def check_target(memory):
    idcode = memory.read32(DBGMCU_IDCODE)
    if idcode & 0xFFF != 0x440:
        raise RuntimeError(f"Unexpected STM32 device ID (DBGMCU_IDCODE=0x{idcode:08X})")

    options = memory.read32(FLASH_OBR)
    if options & 0x06:
        raise RuntimeError(f"Flash read protection is enabled or unknown (FLASH_OBR=0x{options:08X})")
    rdp_option = memory.read16(OPTION_BYTES)
    if rdp_option != 0x55AA:
        raise RuntimeError(f"Raw read protection option does not match level 0 (0x{rdp_option:04X})")

    flash_kib = memory.read16(FLASH_SIZE)
    if flash_kib != FLASH_KIB:
        raise RuntimeError(f"Unexpected Flash size: {flash_kib} KiB")
    print(f"STM32F030x8 DEV_ID=0x440, REV_ID=0x{idcode >> 16:04X}, Flash={flash_kib} KiB", flush=True)
    print(f"FLASH_OBR=0x{options:08X}, read protection level 0", flush=True)


def dump(probe_id, frequency, output):
    output = output.resolve()
    if output.exists():
        raise RuntimeError(f"Output directory already exists: {output}")
    with open_debug_port(probe_id, frequency) as dp:
        memory = AccessPort.create(dp, APv1Address(0))
        if not isinstance(memory, MEM_AP):
            raise RuntimeError("AP 0 is not a memory access port")
        check_target(memory)
        read_images(memory, output, REGIONS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", required=True, help="Full CMSIS-DAP probe ID")
    parser.add_argument("--frequency", type=int, default=100_000, help="SWD clock in Hz")
    parser.add_argument("--output", type=Path, required=True, help="New directory for dump files")
    args = parser.parse_args()
    if args.frequency <= 0:
        parser.error("--frequency must be positive")
    try:
        dump(args.probe, args.frequency, args.output)
    except (OSError, RuntimeError, struct.error, exceptions.Error) as error:
        parser.exit(1, f"Dump stopped: {error}\n")


if __name__ == "__main__":
    main()
