"""Read and verify flash through a CoreSight memory access port."""

import hashlib
import struct
import tempfile
from contextlib import chdir, contextmanager
from pathlib import Path

from pyocd.core.helpers import ConnectHelper


@contextmanager
def open_debug_port(probe_id, frequency):
    # pyOCD changes the process directory. Restore it before removing the project.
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
                yield dp
            finally:
                dp.disconnect()


def read_images(memory, output, regions):
    output.mkdir(parents=True)
    for attempt in (1, 2):
        for name, address, size in regions:
            print(f"Read {attempt}: {name} at 0x{address:08X}, {size} bytes", flush=True)
            data = bytearray()
            for offset in range(0, size, 0x4000):
                count = min(size - offset, 0x4000) // 4
                words = memory.read_memory_block32(address + offset, count)
                data.extend(struct.pack(f"<{count}I", *words))
            (output / f"{name}.read{attempt}.bin").write_bytes(data)

    checksums = []
    for name, _, size in regions:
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
