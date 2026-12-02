"""Back up a 64 KiB STM32F100 over SWD without unlocking or resetting it."""

import argparse
import struct
from pathlib import Path

from pyocd.core import exceptions
from pyocd.coresight.ap import APv1Address, AccessPort, MEM_AP

from swd_readback import open_debug_port, read_images


DBGMCU_IDCODE = 0xE0042000
FLASH_SIZE = 0x1FFFF7E0
FLASH_OBR = 0x4002201C

REGIONS = (
    ("flash", 0x08000000, 64 * 1024),
    ("option-bytes", 0x1FFFF800, 16),
)


def check_target(memory):
    idcode = memory.read32(DBGMCU_IDCODE)
    if idcode & 0xFFF != 0x420:
        raise RuntimeError(f"Unexpected STM32 device ID (DBGMCU_IDCODE=0x{idcode:08X})")

    options = memory.read32(FLASH_OBR)
    if options & 0x02:
        raise RuntimeError(f"Flash read protection is enabled (FLASH_OBR=0x{options:08X})")
    flash_kib = memory.read16(FLASH_SIZE)
    if flash_kib != 64:
        raise RuntimeError(f"Unexpected Flash size: {flash_kib} KiB")
    print(f"STM32F100 DEV_ID=0x420, REV_ID=0x{idcode >> 16:04X}, Flash={flash_kib} KiB", flush=True)
    print(f"FLASH_OBR=0x{options:08X}, read protection off", flush=True)
    if options & 0x01:
        print("FLASH_OBR reports an option byte load error", flush=True)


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
    parser.add_argument("--frequency", type=int, default=500_000, help="SWD clock in Hz")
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
