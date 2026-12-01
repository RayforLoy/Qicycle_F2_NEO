"""Read recent F2 vehicle UART bytes from the running firmware's SWD FIFOs."""

import argparse
import json
from math import isfinite
from pathlib import Path
from time import monotonic_ns, sleep

from pyocd.core import exceptions

from dump_nrf52840 import open_memory


FIFO_CAPACITY = 256
COUNTER_MASK = 0xFFFFFFFF
FIFOS = {"rx": (0x200042D0, 0x20004DBC), "tx": (0x200042E0, 0x20004EBC)}
STATE_REGISTERS = {
    "p0_in": 0x50000510,
    "p0_06_config": 0x50000718,
    "p0_08_config": 0x50000720,
    "p0_16_config": 0x50000740,
    "uart_enable": 0x40002500,
    "uart_baudrate": 0x40002524,
    "rx_mode_latched": 0x2000327C,
    "rx_mode_current": 0x20003278,
    "dashboard_ticks": 0x2000323C,
}


def write_position(memory, fifo, buffer):
    pointer, mask, _, write = memory.read_memory_block32(fifo, 4)
    if pointer != buffer or mask & 0xFFFF != FIFO_CAPACITY - 1:
        raise RuntimeError(f"Unexpected FIFO descriptor at 0x{fifo:08X}")
    return write


def new_bytes(memory, fifo, buffer, previous):
    write = write_position(memory, fifo, buffer)
    count = (write - previous) & COUNTER_MASK
    if not count:
        return write, b""
    if count > FIFO_CAPACITY:
        raise RuntimeError(f"FIFO at 0x{fifo:08X} advanced by {count} bytes or reset")

    offset = previous % FIFO_CAPACITY
    first = min(count, FIFO_CAPACITY - offset)
    data = bytes(memory.read_memory_block8(buffer + offset, first))
    if count > first:
        data += bytes(memory.read_memory_block8(buffer, count - first))

    after = write_position(memory, fifo, buffer)
    # One more producer store may already be in progress before its counter update.
    if ((after - previous) & COUNTER_MASK) >= FIFO_CAPACITY:
        raise RuntimeError(f"FIFO at 0x{fifo:08X} may have overwritten unread bytes during sampling")
    return write, data


def sample(memory, seconds, output, *, on_chunk=None, should_stop=None):
    positions = {name: write_position(memory, *layout) for name, layout in FIFOS.items()}
    captured = {name: bytearray() for name in FIFOS}
    report = {
        "initial_write_positions": positions.copy(),
        "initial_state": {name: memory.read32(addr) for name, addr in STATE_REGISTERS.items()},
    }
    output.mkdir(parents=True, exist_ok=False)
    start = monotonic_ns()
    end = start + int(seconds * 1_000_000_000)
    try:
        while monotonic_ns() < end and not (should_stop and should_stop()):
            for name, layout in FIFOS.items():
                positions[name], data = new_bytes(memory, *layout, positions[name])
                if data and on_chunk is not None:
                    on_chunk(name, monotonic_ns(), len(captured[name]), len(data))
                captured[name].extend(data)
            sleep(0.005)
    except (OSError, RuntimeError, exceptions.Error, KeyboardInterrupt) as error:
        report["interrupted"] = str(error) or type(error).__name__
        raise
    finally:
        finished = monotonic_ns()
        report["elapsed_seconds"] = round((finished - start) / 1_000_000_000, 3)
        if on_chunk is not None:
            report["start_monotonic_ns"] = start
            report["end_monotonic_ns"] = finished
        report["final_write_positions"] = positions
        report["captured_bytes"] = {name: len(data) for name, data in captured.items()}
        for name, data in captured.items():
            (output / f"{name}.bin").write_bytes(data)
        (output / "capture.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    for name, count in report["captured_bytes"].items():
        print(f"{name}: {count} bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", required=True, help="Full CMSIS-DAP probe ID")
    parser.add_argument("--frequency", type=int, default=500_000, help="SWD clock in Hz")
    parser.add_argument("--seconds", type=float, default=5.0, help="Capture duration")
    parser.add_argument("--output", type=Path, required=True, help="New directory for binary captures")
    args = parser.parse_args()
    if args.frequency <= 0 or not isfinite(args.seconds) or args.seconds <= 0:
        parser.error("frequency and duration must be positive")
    output = args.output.resolve()
    if output.exists():
        parser.error("output directory already exists")

    try:
        with open_memory(args.probe, args.frequency) as memory:
            sample(memory, args.seconds, output)
    except (OSError, RuntimeError, exceptions.Error, KeyboardInterrupt) as error:
        parser.exit(1, f"Capture stopped: {error or type(error).__name__}\n")


if __name__ == "__main__":
    main()
