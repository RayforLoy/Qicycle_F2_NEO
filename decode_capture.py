"""Decode captured QiCycle F2 frames from a binary file."""

import argparse
import binascii
import json
from pathlib import Path


END = 0xC0
ESC = 0xDB
UNESCAPE = {0xDC: END, 0xDD: ESC}
CRC_ORDER = {"uart": "little", "ble": "big"}


def unescape(frame):
    decoded = bytearray()
    encoded = iter(frame)
    for byte in encoded:
        if byte == ESC:
            code = next(encoded, None)
            if code not in UNESCAPE:
                raise ValueError("invalid or truncated escape sequence")
            byte = UNESCAPE[code]
        decoded.append(byte)
    return decoded


def vehicle_telemetry(body):
    """Decode fields traced from a normal UART reply to the instrument UI."""
    if len(body) < 4 or body[0] != 0x60 or body[2:4] != b"\x24\x01":
        return None
    payload = body[4:]
    if body[1] == 0x02 and len(payload) == 31:
        return {
            "source": "motor_controller",
            "speed_centi_kph": int.from_bytes(payload[6:8], "little"),
            "distance_counter": int.from_bytes(payload[8:12], "little"),
            "diagnostic_brake_state": payload[0x1B],
        }
    if body[1] == 0x04 and len(payload) == 18:
        flags = int.from_bytes(payload[9:11], "little")
        return {
            "source": "bms",
            "soc_percent_raw": payload[5],
            "flags_raw": flags,
            "charging_bit": bool(flags & 0x0400),
            "full_charge_bit": bool(flags & 0x0800),
        }
    return None


def decode_frames(capture, link):
    offset = 0
    *frames, tail = capture.split(bytes((END,)))
    for frame in frames:
        start = offset
        offset += len(frame) + 1
        if not frame:
            continue
        record = {"offset": start}
        try:
            decoded = unescape(frame)
            if len(decoded) < 4:
                raise ValueError("frame contains fewer than two header and two CRC bytes")
            body = decoded[:-2]
            actual = int.from_bytes(decoded[-2:], CRC_ORDER[link])
            expected = binascii.crc_hqx(body, 0xFFFF)
            record.update(body=body.hex(" "), crc=f"{actual:04x}", crc_ok=actual == expected)
            if actual != expected:
                record["expected_crc"] = f"{expected:04x}"
            elif link == "uart" and (telemetry := vehicle_telemetry(body)) is not None:
                record["telemetry"] = telemetry
        except ValueError as error:
            record.update(raw=frame.hex(" "), error=str(error))
        yield record
    if tail:
        yield {"offset": offset, "raw": tail.hex(" "), "error": "missing frame terminator"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--link", required=True, choices=CRC_ORDER)
    parser.add_argument("capture", type=Path, help="Raw bytes from a single direction and channel")
    args = parser.parse_args()
    try:
        capture = args.capture.read_bytes()
    except OSError as error:
        parser.error(str(error))
    for record in decode_frames(capture, args.link):
        print(json.dumps(record))


if __name__ == "__main__":
    main()
