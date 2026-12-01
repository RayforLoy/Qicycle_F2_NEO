"""Capture F2 SWD UART and BLE telemetry together on the host clock."""

import argparse
import asyncio
import json
from binascii import crc_hqx
from bisect import bisect_left
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from threading import Event
from time import monotonic_ns

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError
from pyocd.core import exceptions

from capture_swd_uart import sample
from decode_capture import END, decode_frames
from dump_nrf52840 import open_memory
from extract_history import fds_records


SERVICE = "aa210001-2a75-43c8-9d6f-d757468c80e9"
TELEMETRY = "aa210004-2a75-43c8-9d6f-d757468c80e9"
QUERIES = (b"\x00\x24\x00\xa0", b"\x00\x24\x00\xb0")
STREAMS = {
    "uart_rx": ("uart", "uart/rx.bin"),
    "uart_tx": ("uart", "uart/tx.bin"),
    "ble_rx": ("ble", "ble-rx.bin"),
    "ble_tx": ("ble", "ble-tx.bin"),
}


def instrument_identity(flash):
    records = [(record_id, value[:6]) for file_id, key, record_id, value in fds_records(flash)
               if file_id == 0xF001 and key == 1 and len(value) == 244]
    if not records:
        raise ValueError("no active F2 identity record found in this backup")
    return max(records)[1][::-1]


def encode_query(body):
    packet = body + crc_hqx(body, 0xFFFF).to_bytes(2, "big")
    return packet.replace(b"\xdb", b"\xdb\xdd").replace(b"\xc0", b"\xdb\xdc") + b"\xc0"


async def find_instrument(identity):
    def matches(_device, advertisement):
        vendor = advertisement.manufacturer_data.get(0x0352, b"")
        return advertisement.local_name == "F2" and len(vendor) == 10 and vendor[:6] == identity

    instrument = await BleakScanner.find_device_by_filter(matches, timeout=15)
    if instrument is None:
        raise RuntimeError("no F2 BLE advertisement matched the backup")
    return instrument


def timed_frames(raw, link, chunks):
    ends = []
    cursor = 0
    for chunk in chunks:
        if chunk["offset"] != cursor or chunk["length"] <= 0:
            raise ValueError("capture chunks are out of order or overlap")
        cursor += chunk["length"]
        ends.append(cursor)
    if cursor != len(raw):
        raise ValueError("capture chunks do not cover the binary stream")
    for frame in decode_frames(raw, link):
        delimiter = raw.find(bytes((END,)), frame["offset"])
        end = len(raw) if delimiter == -1 else delimiter + 1
        chunk = chunks[bisect_left(ends, end)]
        yield {"elapsed_ns": chunk["elapsed_ns"], "stream": chunk["stream"], **frame}


def write_jsonl(path, records):
    with path.open("w", encoding="utf-8", newline="\n") as output:
        for record in records:
            output.write(json.dumps(record) + "\n")


async def capture(probe, frequency, identity, seconds, interval, output):
    output.mkdir(parents=True, exist_ok=False)
    origin = monotonic_ns()
    chunks = {name: [] for name in STREAMS}
    ble = {name: bytearray() for name in ("ble_rx", "ble_tx")}
    stop = Event()
    report = {"started_utc": datetime.now(timezone.utc).isoformat(), "monotonic_origin_ns": origin}

    def record_chunk(stream, timestamp, offset, length):
        chunks[stream].append({"elapsed_ns": timestamp - origin, "stream": stream,
                               "offset": offset, "length": length})

    def record_ble(stream, data):
        if data:
            record_chunk(stream, monotonic_ns(), len(ble[stream]), len(data))
            ble[stream].extend(data)

    def sample_uart():
        with open_memory(probe, frequency) as memory:
            sample(memory, seconds, output / "uart", should_stop=stop.is_set,
                   on_chunk=lambda name, timestamp, offset, length:
                   record_chunk("uart_" + name, timestamp, offset, length))

    try:
        instrument = await find_instrument(identity)
        async with BleakClient(instrument, services=[SERVICE], timeout=16,
                               winrt={"use_cached_services": True}) as client:
            await client.start_notify(TELEMETRY, lambda _, data: record_ble("ble_rx", data))
            uart_task = asyncio.create_task(asyncio.to_thread(sample_uart))
            try:
                query = 0
                while not uart_task.done():
                    if not client.is_connected:
                        raise RuntimeError("BLE disconnected during capture")
                    packet = encode_query(QUERIES[query])
                    record_ble("ble_tx", packet)
                    async with asyncio.timeout(4):
                        await client.write_gatt_char(TELEMETRY, packet, response=True)
                    await asyncio.wait((uart_task,), timeout=interval)
                    query = (query + 1) % len(QUERIES)
            finally:
                stop.set()
                await uart_task
    except (BleakError, OSError, RuntimeError, TimeoutError, exceptions.Error, asyncio.CancelledError) as error:
        report["interrupted"] = str(error) or type(error).__name__
        raise
    finally:
        report["elapsed_seconds"] = round((monotonic_ns() - origin) / 1_000_000_000, 3)
        for name, buffer in ble.items():
            (output / STREAMS[name][1]).write_bytes(buffer)
        events = sorted((chunk for stream in chunks.values() for chunk in stream), key=lambda row: row["elapsed_ns"])
        write_jsonl(output / "chunks.jsonl", events)
        frames = []
        counts = {}
        for name, (link, filename) in STREAMS.items():
            path = output / filename
            if path.exists():
                stream_frames = list(timed_frames(path.read_bytes(), link, chunks[name]))
                frames.extend(stream_frames)
                counts[name] = sum(bool(frame.get("crc_ok")) for frame in stream_frames)
        write_jsonl(output / "frames.jsonl", sorted(frames, key=lambda row: row["elapsed_ns"]))
        report["valid_frames"] = counts
        (output / "capture.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print("CRC-valid frames:", counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", required=True, help="Full CMSIS-DAP probe ID")
    parser.add_argument("--flash", required=True, type=Path, help="Full Flash backup of this instrument")
    parser.add_argument("--output", required=True, type=Path, help="New capture directory")
    parser.add_argument("--seconds", type=float, default=12.0, help="SWD UART capture duration")
    parser.add_argument("--query-interval", type=float, default=0.75, help="Time between BLE telemetry queries")
    parser.add_argument("--frequency", type=int, default=500_000, help="SWD clock in Hz")
    args = parser.parse_args()
    if args.frequency <= 0 or not all(isfinite(value) and value > 0 for value in (args.seconds, args.query_interval)):
        parser.error("frequency, duration and query interval must be positive")
    try:
        identity = instrument_identity(args.flash.read_bytes())
        asyncio.run(capture(args.probe, args.frequency, identity, args.seconds,
                            args.query_interval, args.output.resolve()))
    except (BleakError, OSError, RuntimeError, TimeoutError, ValueError, exceptions.Error, KeyboardInterrupt) as error:
        parser.exit(1, f"Capture stopped: {error or type(error).__name__}\n")


if __name__ == "__main__":
    main()
