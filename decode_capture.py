"""Decode captured QiCycle F2 frames from a binary file."""

import argparse
import binascii
import json
from pathlib import Path

from extract_history import decode_fault_record, decode_ride_record


END = 0xC0
ESC = 0xDB
UNESCAPE = {0xDC: END, 0xDD: ESC}
CRC_ORDER = {"uart": "little", "ble": "big"}
VEHICLE_TARGETS = {0x02: "motor_controller", 0x04: "bms"}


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


def telemetry_fields(target, payload, link):
    byteorder = CRC_ORDER[link]
    if target == 0x02 and len(payload) == 31:
        speed = int.from_bytes(payload[6:8], byteorder)
        fields = {
            "source": "motor_controller",
            "speed_raw": speed,
            "distance_counter": int.from_bytes(payload[8:12], byteorder),
            "controller_payload_0f": payload[0x0F],
            "fault_raw": payload[0x15],
            "state_raw": payload[0x16],
            "controller_payload_1a": payload[0x1A],
            "diagnostic_brake_state": payload[0x1B],
        }
        if link == "uart":
            fields["metric_display_tenths"] = speed // 100
        return fields
    if target == 0x04 and len(payload) == 18:
        flags = int.from_bytes(payload[9:11], byteorder)
        return {
            "source": "bms",
            "soc_percent_raw": payload[5],
            "flags_raw": flags,
            "charging_bit": bool(flags & 0x0400),
            "full_charge_bit": bool(flags & 0x0800),
        }
    return None


def vehicle_telemetry(body, link):
    if len(body) < 4:
        return None
    if link == "uart" and body[0] == 0x60 and body[2:4] == b"\x24\x01":
        return telemetry_fields(body[1], body[4:], link)
    if link == "ble" and body[:3] == b"\x01\x24\x00":
        target = {0xA0: 0x02, 0xB0: 0x04}.get(body[3])
        return telemetry_fields(target, body[4:], link)
    if link == "ble" and len(body) == 6 and body[:2] == b"\x00\x86":
        return {
            "source": "periodic_status",
            "soc_percent_raw": body[2],
            "speed_raw": int.from_bytes(body[3:5], "big"),
            "controller_payload_1a": body[5],
        }
    return None


def uart_control(body):
    if len(body) == 10 and body[0] in VEHICLE_TARGETS and body[1] == 0x21:
        target, _, lights, gear, power = body[:5]
        fields = {"kind": "request", "target": VEHICLE_TARGETS[target]}
        if lights in (0, 1):
            fields["lights_on"] = bool(lights)
        if target == 0x02:
            if gear in range(5):
                fields["assist_level_requested"] = gear
            if power == 0x02:
                fields["shutdown_requested"] = True
        return fields
    if len(body) == 4 and body[0] == 0x60 and body[1] in VEHICLE_TARGETS and body[2:] == b"\x21\x01":
        return {"kind": "reply", "target": VEHICLE_TARGETS[body[1]]}
    return None


def uart_component(body):
    if body[0] in VEHICLE_TARGETS:
        target, opcode = body[:2]
        if opcode in (0x22, 0x23) and len(body) == 2:
            return {"kind": "query", "target": VEHICLE_TARGETS[target], "opcode": opcode}
        if opcode == 0x31 and len(body) == 17:
            return {"kind": "request", "target": VEHICLE_TARGETS[target], "opcode": opcode,
                    "parameter_hex": body[2:].hex()}

    if len(body) < 4 or body[0] != 0x60 or body[1] not in VEHICLE_TARGETS or body[3] != 0x01:
        return None
    target, opcode = body[1:3]
    fields = {"kind": "reply", "target": VEHICLE_TARGETS[target], "opcode": opcode}
    payload = body[4:]
    if opcode == 0x22 and len(payload) == 5:
        return {**fields, "detail_hex": payload[:3].hex(), "ota_mode_raw": payload[3],
                "payload_04_raw": payload[4]}
    if opcode == 0x23 and len(payload) == 15:
        return {**fields, "identifier_hex": payload.hex()}
    if opcode == 0x31:
        return {**fields, "payload_hex": payload.hex()}
    return None


def decode_ble_records(body, record):
    header = body[:2]
    payload = body[2:]
    if header == b"\x01\x22" and len(payload) == 63:
        fields = []
        for start in range(0, len(payload), 21):
            part = payload[start:start + 21]
            fields.append({
                "selector": int.from_bytes(part[:2], "big"),
                "type_raw": part[2],
                "identifier_hex": part[3:18].hex(),
                "detail_hex": part[18:].hex(),
            })
        record["device_records"] = fields
    elif header == b"\x01\x89" and len(payload) == 13 and (payload[0], payload[5], payload[9]) == (3, 2, 1):
        record["component_values"] = {
            "display": list(payload[1:5]),
            "motor_controller": list(payload[6:9]),
            "bms": list(payload[10:13]),
        }
    elif header == b"\x01\x8d" and len(payload) == 8 and payload[:2] == b"\x00\x01":
        _, version, seen, timeout, ready, gear, lamp, update = payload
        record["debug"] = {"version": version, "telemetry_seen": seen, "uart_timeout_flags": timeout,
                           "assist_ready": bool(ready), "selected_gear": gear, "lamp_requested": bool(lamp),
                           "body_update_state": update}
    elif header == b"\x01\x8d" and len(payload) == 8 and payload[0] == 2:
        year, month, weekday, day, hour, minute, second = payload[1:]
        record["clock"] = {"year": 2000 + year, "month": month, "day": day, "weekday_raw": weekday,
                           "hour": hour, "minute": minute, "second": second}
    elif header in (b"\x00\x84", b"\x00\x8b") and len(payload) >= 2:
        ride_batch = header[1] == 0x84
        size, decode = (13, decode_ride_record) if ride_batch else (14, decode_fault_record)
        count = int.from_bytes(payload[:2], "big")
        if count <= 8 and len(payload) == 2 + count * size:
            record["history"] = {
                "type": "rides" if ride_batch else "faults",
                "records": [decode(payload[start:start + size], ble=True)
                            for start in range(2, len(payload), size)],
            }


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
            else:
                telemetry = vehicle_telemetry(body, link)
                if telemetry is not None:
                    record["telemetry"] = telemetry
                if link == "ble":
                    decode_ble_records(body, record)
                else:
                    control = uart_control(body)
                    if control is not None:
                        record["uart_control"] = control
                    component = uart_component(body)
                    if component is not None:
                        record["uart_component"] = component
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
