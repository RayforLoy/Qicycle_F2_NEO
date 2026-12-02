"""Read and service a QiCycle F2 over BLE using the matching Flash backup."""

import argparse
import asyncio
import json
from binascii import crc_hqx
from datetime import datetime, timedelta
from pathlib import Path

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError

from decode_capture import END, decode_frames
from extract_history import fds_records


SERVICE = "aa210001-2a75-43c8-9d6f-d757468c80e9"
UPDATE = "aa210003-2a75-43c8-9d6f-d757468c80e9"
TELEMETRY = "aa210004-2a75-43c8-9d6f-d757468c80e9"
QUERIES = (b"\x00\x24\x00\xa0", b"\x00\x24\x00\xb0")
STATUS_REQUEST = b"\x00\x8D\x00"
CLOCK_REQUEST = b"\x00\x8D\x02"


def instrument_identity(flash):
    records = [(record_id, value[:6]) for file_id, key, record_id, value in fds_records(flash)
               if file_id == 0xF001 and key == 1 and len(value) == 244]
    if not records:
        raise ValueError("no active F2 identity record found in this backup")
    return max(records)[1][::-1]


def encode_query(body):
    packet = body + crc_hqx(body, 0xFFFF).to_bytes(2, "big")
    return packet.replace(b"\xdb", b"\xdb\xdd").replace(b"\xc0", b"\xdb\xdc") + bytes((END,))


async def find_instrument(identity):
    def matches(_device, advertisement):
        vendor = advertisement.manufacturer_data.get(0x0352, b"")
        return advertisement.local_name == "F2" and len(vendor) == 10 and vendor[:6] == identity

    instrument = await BleakScanner.find_device_by_filter(matches, timeout=15)
    if instrument is None:
        raise RuntimeError("no F2 BLE advertisement matched the backup")
    return instrument


def calendar_payload(time):
    if not 2000 <= time.year <= 2099:
        raise ValueError("the F2 calendar supports years 2000–2099")
    return bytes((time.year - 2000, time.month, (time.weekday() + 1) % 7, time.day,
                  time.hour, time.minute, time.second))


async def diagnose(identity, command, value):
    instrument = await find_instrument(identity)
    partial = bytearray()
    replies = asyncio.Queue()
    characteristic = UPDATE if command == "update-capacity" else TELEMETRY

    def receive(_characteristic, data):
        partial.extend(data)
        while (delimiter := partial.find(bytes((END,)))) >= 0:
            packet = bytes(partial[:delimiter + 1])
            del partial[:delimiter + 1]
            for frame in decode_frames(packet, "ble"):
                if frame.get("crc_ok"):
                    replies.put_nowait(frame)

    async with BleakClient(instrument, services=[SERVICE], timeout=16,
                           winrt={"use_cached_services": True}) as client:
        # The original application uses 0004 subscription to finish startup.
        if characteristic == UPDATE:
            await client.start_notify(TELEMETRY, lambda *_: None)
        await client.start_notify(characteristic, receive)

        async def request(body, *, errors=()):
            async with asyncio.timeout(5):
                await client.write_gatt_char(characteristic, encode_query(body), response=True)
                while True:
                    frame = await replies.get()
                    header = bytes.fromhex(frame["body"])[:2]
                    if header[0] != 0 and header[1] == body[1]:
                        if header[0] != 1 and header[0] not in errors:
                            raise RuntimeError(f"F2 rejected {body.hex(' ')} with {frame['body']}")
                        return frame

        if command == "inspect":
            return {"status": await request(STATUS_REQUEST, errors=(2,)),
                    "identity": await request(b"\x00\x22"),
                    "versions": await request(b"\x00\x89\x00\x00"),
                    "controller": await request(QUERIES[0], errors=(4,)),
                    "bms": await request(QUERIES[1], errors=(4,)),
                    "clock": await request(CLOCK_REQUEST, errors=(2, 5))}
        if command == "set-clock":
            # Probe readback before changing the clock so unsupported devices keep their time.
            before = await request(CLOCK_REQUEST, errors=(5,))
            selected = value or datetime.now().astimezone()
            payload = calendar_payload(selected)
            await request(b"\x00\x82" + payload)
            after = await request(CLOCK_REQUEST)
            expected_time = selected.replace(tzinfo=None, microsecond=0)
            actual_time = datetime(**{key: item for key, item in after["clock"].items() if key != "weekday_raw"})
            if not expected_time <= actual_time <= expected_time + timedelta(seconds=7):
                raise RuntimeError(f"RTC readback was {actual_time.isoformat()} after writing {expected_time.isoformat()}")
            return {"before": before, "after": after}
        if command == "lamp":
            frame = await request(bytes((0, 0x8D, 1, value)))
            return {"request_ack": frame, "status": await request(STATUS_REQUEST)}
        return await request(b"\x00\xD1\x00\x78")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flash", required=True, type=Path, help="Full Flash backup of this instrument")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("inspect", help="Read vehicle identity, telemetry, link state and clock")
    clock = commands.add_parser("set-clock", help="Set the calendar and verify it over BLE")
    clock.add_argument("time", nargs="?", type=datetime.fromisoformat, help="Local ISO time, default is this computer's clock")
    lamp = commands.add_parser("lamp", help="Set the vehicle lamp request and read it back")
    lamp.add_argument("state", choices=("on", "off"))
    commands.add_parser("update-capacity", help="Read the body update capacity on characteristic 0003")
    args = parser.parse_args()
    value = int(args.state == "on") if args.command == "lamp" else getattr(args, "time", None)
    try:
        result = asyncio.run(diagnose(instrument_identity(args.flash.read_bytes()), args.command, value))
    except (BleakError, OSError, RuntimeError, TimeoutError, ValueError, KeyboardInterrupt) as error:
        parser.exit(1, f"BLE operation stopped: {error or type(error).__name__}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
