"""Back up the instrument over SWD without running a target init sequence."""

import argparse
import hashlib
import struct
import tempfile
from contextlib import chdir, contextmanager
from pathlib import Path

from pyocd.core import exceptions
from pyocd.core.helpers import ConnectHelper
from pyocd.coresight.ap import APv1Address, AccessPort, MEM_AP


REGIONS = (
    ("flash", 0x00000000, 0x100000),
    ("ficr", 0x10000000, 0x1000),
    ("uicr", 0x10001000, 0x1000),
)


def read_images(memory, output):
    output.mkdir(parents=True)
    for attempt in (1, 2):
        for name, address, size in REGIONS:
            print(f"Read {attempt}: {name} at 0x{address:08X}, {size} bytes", flush=True)
            data = bytearray()
            for offset in range(0, size, 0x4000):
                count = min(size - offset, 0x4000) // 4
                words = memory.read_memory_block32(address + offset, count)
                data.extend(struct.pack(f"<{count}I", *words))
            (output / f"{name}.read{attempt}.bin").write_bytes(data)

    checksums = []
    for name, _, size in REGIONS:
        first_name = f"{name}.read1.bin"
        second_name = f"{name}.read2.bin"
        first = (output / first_name).read_bytes()
        second = (output / second_name).read_bytes()
        if len(first) != size or first != second:
            raise RuntimeError(f"{name}: the two files do not match at the expected size")
        digest = hashlib.sha256(first).hexdigest()
        checksums.extend(f"{digest}  {filename}\n" for filename in (first_name, second_name))
        print(f"Verified {name}: {size} bytes, SHA-256 {digest}", flush=True)
    (output / "SHA256SUMS.txt").write_text("".join(checksums), encoding="ascii", newline="\n")


@contextmanager
def open_memory(probe_id, frequency):
    # An empty project directory prevents loading pyOCD config or user scripts.
    with tempfile.TemporaryDirectory(prefix="qicycle-swd-") as project_dir, chdir(Path.cwd()):
        session = ConnectHelper.session_with_chosen_probe(
            unique_id=probe_id,
            blocking=False,
            auto_open=False,
            project_dir=project_dir,
            no_config=True,
            target_override="cortex_m",
            dap_protocol="swd",
            connect_mode="attach",
            auto_unlock=False,
            frequency=frequency,
        )
        if session is None or session.probe.unique_id != probe_id:
            raise RuntimeError("The requested probe was not found")

        with session:
            session.open(init_board=False)
            dp = session.target.dp
            dp.connect()
            try:
                print(f"SWD DPIDR=0x{dp.dpidr.idr:08X}", flush=True)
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
            finally:
                dp.disconnect()


def dump(probe_id, frequency, output):
    output = output.resolve()
    if output.exists():
        raise RuntimeError(f"Output directory already exists: {output}")
    with open_memory(probe_id, frequency) as memory:
        read_images(memory, output)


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
