"""Back up the instrument over SWD without running a target init sequence."""

import argparse
import struct
from contextlib import contextmanager
from pathlib import Path

from pyocd.core import exceptions
from pyocd.coresight.ap import APv1Address, AccessPort, MEM_AP

from swd_readback import open_debug_port, read_images


REGIONS = (
    ("flash", 0x00000000, 0x100000),
    ("ficr", 0x10000000, 0x1000),
    ("uicr", 0x10001000, 0x1000),
)


@contextmanager
def open_memory(probe_id, frequency):
    with open_debug_port(probe_id, frequency) as dp:
        ctrl_ap = APv1Address(1).address
        ctrl_id = dp.read_ap(ctrl_ap + 0xFC)
        if ctrl_id & 0x0FFFFFFF != 0x02880000:
            raise RuntimeError(f"Unexpected CTRL-AP IDR 0x{ctrl_id:08X}")
        status = dp.read_ap(ctrl_ap + 0x0C)
        print(f"CTRL-AP IDR=0x{ctrl_id:08X}, APPROTECTSTATUS=0x{status:08X}", flush=True)
        if status != 1:
            raise RuntimeError("Debug read access is protected or returned an unknown status")

        memory = AccessPort.create(dp, APv1Address(0))
        if not isinstance(memory, MEM_AP):
            raise RuntimeError("AP 0 is not a memory access port")
        page_size, pages = memory.read_memory_block32(0x10000010, 2)
        part, variant, package = memory.read_memory_block32(0x10000100, 3)
        if (part, page_size, pages) != (0x52840, 4096, 256):
            raise RuntimeError(
                f"Unexpected FICR geometry: part=0x{part:X}, page_size={page_size}, pages={pages}"
            )
        variant_text = variant.to_bytes(4, "big").decode("ascii", errors="replace")
        print(
            f"nRF{part:X} variant={variant_text}, package=0x{package:X}, "
            f"flash={pages} x {page_size} bytes",
            flush=True,
        )
        yield memory


def dump(probe_id, frequency, output):
    output = output.resolve()
    if output.exists():
        raise RuntimeError(f"Output directory already exists: {output}")
    with open_memory(probe_id, frequency) as memory:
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
