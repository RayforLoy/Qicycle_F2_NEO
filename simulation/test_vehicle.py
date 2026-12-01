"""Exercise the original instrument's vehicle transport with simulated I/O."""

from binascii import crc32, crc_hqx
from struct import pack, unpack
from unittest import TestCase

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
from unicorn.arm_const import (
    UC_ARM_REG_C1_C0_2,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
)

from decode_capture import decode_frames
from simulation.machine import SOURCE, STOP, cpu, initialize_ram, run


MOTOR = 0x02
BMS = 0x04
MOTOR_CACHE = 0x2000497F
BMS_CACHE = 0x200049B1
UART_FLAGS = 0x20004B84
UART_WAITING = 0x20004B88
UART_TIMEOUT_MS = 0x20003284
RX_FIFO_WRITE_COUNT = 0x200042DC
SOC = BMS_CACHE + 5
GPIO_INPUT = 0x50000510
RTC_COUNTER = 0x40024504
STARTUP_FLAG = 0x20003214
BLE_LINK_STATE = 0x200032E0
BRAKE_TEST_FLAGS = 0x2000325C
POLL = 0x2BBD4
BOOT_PROBES = (
    (MOTOR, 0x22, 5),
    (BMS, 0x22, 5),
    (MOTOR, 0x23, 15),
    (BMS, 0x23, 15),
    (BMS, 0x24, 18),
)


def encode_frame(body, byteorder, *, bad_crc=False):
    checksum = crc_hqx(body, 0xFFFF) ^ int(bad_crc)
    packet = body + checksum.to_bytes(2, byteorder)
    return packet.replace(b"\xDB", b"\xDB\xDD").replace(b"\xC0", b"\xDB\xDC") + b"\xC0"


def uart_reply(target, opcode=0x24, payload=b"", *, status=1):
    return bytes((0x60, target, opcode, status)) + payload


def assist_request(level):
    return bytes((MOTOR, 0x21, 0xFF, level)) + b"\xFF" * 6


def light_request(target, state):
    return bytes((target, 0x21, state)) + b"\xFF" * 7


class Instrument:
    def __init__(self, *, p016_high=True, flash=None):
        self.uc = cpu(flash)
        initialize_ram(self.uc)
        self.uc.mem_map(0x40024000, 0x1000)
        self.uc.mem_map(0x50000000, 0x1000)
        self.set_p016(p016_high)
        run(self.uc, 0x2E974)  # Sample the mode pin.
        run(self.uc, 0x2C8B8)  # Set up the UART frame decoder.
        run(self.uc, 0x27B7A, 0, 0x20004DBC, 256, 0x200042D0)
        run(self.uc, 0x390F0)  # Set up the BLE frame decoder.
        self.uc.mem_write(0x20003168, pack("<I", 0x2CDDD))  # RX FIFO handler.
        self.uc.mem_write(0x20003438, b"\x01")  # Display awake.
        self.uc.mem_write(0x20003435, b"\x01")  # Initial assist level.
        self.serial_output = bytearray()
        self.notifications = []
        self.timer_ticks = []
        self.factory_lines = []
        for address in (0x27FDC, 0x35150, 0x27E48, 0x27DF4, 0x27BC0, 0x39224):
            self.uc.hook_add(UC_HOOK_CODE, self.peripheral_boundary, begin=address, end=address)

    def set_p016(self, high):
        self.uc.mem_write(GPIO_INPUT, pack("<I", int(high) << 16))

    def peripheral_boundary(self, uc, address, _size, _data):
        if address == 0x27FDC:
            # Record each encoded byte sent to the UART driver.
            self.serial_output.append(uc.reg_read(UC_ARM_REG_R0))
        elif address == 0x27DF4:
            self.timer_ticks.append(uc.reg_read(UC_ARM_REG_R1))
        elif address == 0x27BC0 and uc.reg_read(UC_ARM_REG_R2) == 0x2836D:
            ptr = uc.reg_read(UC_ARM_REG_R0)
            length, = unpack("<H", uc.mem_read(ptr, 2))
            self.factory_lines.append(bytes(uc.mem_read(0x20004A70, length)))
        elif address == 0x39224:
            header = bytes((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)))
            ptr, length = uc.reg_read(UC_ARM_REG_R2), uc.reg_read(UC_ARM_REG_R3)
            self.notifications.append(header + bytes(uc.mem_read(ptr, length)))
        uc.reg_write(UC_ARM_REG_R0, 0)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def input_bytes(self, data):
        self.uc.mem_write(SOURCE, pack("<II", 1, SOURCE + 8))
        for octet in data:
            self.uc.mem_write(SOURCE + 8, bytes((octet,)))
            run(self.uc, 0x3BF64, SOURCE, 0)

    def receive(self, body, *, bad_crc=False):
        self.input_bytes(encode_frame(body, "little", bad_crc=bad_crc))

    def query(self, target, opcode=0x24):
        run(self.uc, 0x2C090, target, opcode, 0, 0)

    def take_wire_frame(self):
        end = self.serial_output.index(0xC0) + 1
        wire = bytes(self.serial_output[:end])
        del self.serial_output[:end]
        return wire

    def take_request(self):
        record, = decode_frames(self.take_wire_frame(), "uart")
        if not record.get("crc_ok"):
            raise AssertionError(record)
        return bytes.fromhex(record["body"])

    def read32(self, address):
        return unpack("<I", self.uc.mem_read(address, 4))[0]

    def ble_command(self, body, *, bad_crc=False):
        packet = encode_frame(body, "big", bad_crc=bad_crc)
        self.uc.mem_write(SOURCE, packet)
        self.uc.mem_write(SOURCE + 0x100, b"\x01" + bytes(15) + pack("<IH", SOURCE, len(packet)))
        run(self.uc, 0x39624, SOURCE + 0x100, skip=(0x3851E, 0x3853A, 0x32FB4, 0x31698))


class VehicleTransportTests(TestCase):
    def test_update_header_selects_the_component_for_the_uart_version_query(self):
        for header, target in ((b"mc_2_0_0_0_0_", MOTOR), (b"bms_1_0_0_0_0_", BMS)):
            with self.subTest(target=target):
                device = Instrument()
                device.uc.mem_write(SOURCE, header)
                run(device.uc, 0x2E034, 0, len(header), SOURCE)
                self.assertEqual(device.uc.reg_read(UC_ARM_REG_R0), 1)
                self.assertEqual(device.uc.mem_read(0x20005004, 1), bytes((target,)))
                run(device.uc, 0x2D5D4)
                self.assertEqual(device.take_request(), bytes((target, 0x22)))

    def test_body_update_forwards_received_bytes_and_checks_target_crc32(self):
        firmware = bytes(range(118)) + b"\xC0\xDB"
        machine = 0x2D6A4
        state = 0x2000328C
        for target, header, pages, mode in ((MOTOR, b"mc_2_3_0_1_0_", 16, 3), (BMS, b"bms_1_4_0_1_1_", 4, 4)):
            for mismatch in (None, "length", "crc"):
                with self.subTest(target=target, mismatch=mismatch):
                    device = Instrument()
                    uc = device.uc

                    def step(op=None, data=b"", reply=None):
                        run(uc, machine, skip=(0x27D5C, 0x27B40, 0x333D8, 0x3851E), instruction_limit=500_000)
                        if op is None:
                            self.assertFalse(device.serial_output)
                            return
                        self.assertEqual(device.take_request(), bytes((target, op)) + data)
                        if reply is not None:
                            device.receive(uart_reply(target, op, reply))

                    uc.mem_write(SOURCE, header)
                    run(uc, 0x2E034, len(firmware), len(header), SOURCE)
                    self.assertEqual(uc.reg_read(UC_ARM_REG_R0), 1)
                    run(uc, 0x2D670)
                    uc.mem_write(SOURCE, firmware)
                    run(uc, 0x2D110, SOURCE, len(firmware))
                    step()
                    step(0x22, reply=b"\x00\x01\x00\x02\x00")
                    step()
                    step()
                    step(0x02, pack("<H", pages), b"")
                    step(0x07, reply=pack("<H", 64))
                    step()
                    step(0x01, bytes((mode,)) + pack("<I", len(firmware)), b"")
                    for start in (0, 64):
                        step(0x08, firmware[start:start + 64], b"")
                        run(uc, 0x2E1C8, 0)  # Continue the paced data writes on the stock timer.
                    step()
                    reported_length = len(firmware) - int(mismatch == "length")
                    reported_crc = crc32(firmware) ^ int(mismatch == "crc")
                    step(0x03, reply=pack("<II", reported_length, reported_crc))
                    step()
                    if mismatch:
                        self.assertEqual(uc.mem_read(state, 1), b"\x12")
                    else:
                        step(0x04, reply=b"")
                        step()
                        self.assertEqual(device.read32(0x20005058), len(firmware))

    def test_startup_component_records_are_reported_through_ble(self):
        device = Instrument()
        reports = (
            (MOTOR, "motor_controller", b"LAB-MOTOR-00001", bytes.fromhex("12 34 56 02 78")),
            (BMS, "bms", b"LAB-BMS-0000002", bytes.fromhex("23 45 67 01 89")),
        )
        for target, name, identifier, details in reports:
            for opcode, payload, fields in (
                (0x22, details, {"detail_hex": details[:3].hex(), "ota_mode_raw": details[3],
                                 "payload_04_raw": details[4]}),
                (0x23, identifier, {"identifier_hex": identifier.hex()}),
            ):
                with self.subTest(target=name, opcode=opcode):
                    device.query(target, opcode)
                    query, = decode_frames(device.take_wire_frame(), "uart")
                    self.assertEqual(query["uart_component"], {"kind": "query", "target": name, "opcode": opcode})
                    reply = uart_reply(target, opcode, payload)
                    frame, = decode_frames(encode_frame(reply, "little"), "uart")
                    self.assertEqual(frame["uart_component"], {"kind": "reply", "target": name, "opcode": opcode,
                                                              **fields})
                    device.receive(reply)

                    device.query(target, opcode)
                    self.assertEqual(device.take_request(), bytes((target, opcode)))
                    malformed = uart_reply(target, opcode, b"\x7A" * (len(payload) - 1))
                    frame, = decode_frames(encode_frame(malformed, "little"), "uart")
                    self.assertNotIn("uart_component", frame)
                    device.receive(malformed)

        device.ble_command(b"\x00\x22")
        device.ble_command(b"\x00\x89\x00\x00")
        identity, values = device.notifications
        self.assertEqual(len(identity), 65)
        self.assertEqual(identity[23:], b"\x00\xA0\x02" + reports[0][2] + reports[0][3][:3] +
                         b"\x00\xB0\x01" + reports[1][2] + reports[1][3][:3])
        self.assertEqual(values, bytes.fromhex("01 89 03 01 00 00 5D 02 0C 22 56 01 17 2D 67"))
        self.assertFalse(device.serial_output)

    def test_ble_2c_passes_parameters_to_a_shared_uart_slot(self):
        device = Instrument()
        first = bytes.fromhex("00 01 02 03 04 05 06 07 08 09 0A 0B 0C DB C0")
        latest = first[::-1]
        motor_command = b"\x00\x2C\x00\xA0" + first
        bms_command = b"\x00\x2C\x00\xB0" + latest
        device.ble_command(motor_command, bad_crc=True)
        device.ble_command(motor_command[:-1])
        device.ble_command(b"\x00\x2C\x00\xC0" + first)
        self.assertEqual(device.notifications, [b"\x08" + motor_command[1:], b"\x04\x2C\x00\x00",
                                                b"\x04\x2C\x00\x00"])
        self.assertFalse(device.serial_output)
        device.notifications.clear()

        device.ble_command(motor_command)
        frame = device.take_wire_frame()
        self.assertEqual(frame, bytes.fromhex("02 31 00 01 02 03 04 05 06 07 08 09 0A 0B 0C DB DD DB DC 83 37 C0"))
        record, = decode_frames(frame, "uart")
        self.assertEqual(record["uart_component"], {"kind": "request", "target": "motor_controller", "opcode": 0x31,
                                                  "parameter_hex": first.hex()})
        device.ble_command(motor_command)
        device.ble_command(bms_command)
        self.assertEqual(device.notifications, [b"\x01\x2C\x00\x01"] * 3)
        self.assertFalse(device.serial_output)

        device.receive(uart_reply(MOTOR, 0x31))
        self.assertEqual(device.take_request(), b"\x04\x31" + latest)
        ack = uart_reply(BMS, 0x31, b"\x17")
        record, = decode_frames(encode_frame(ack, "little"), "uart")
        self.assertEqual(record["uart_component"], {"kind": "reply", "target": "bms", "opcode": 0x31,
                                                  "payload_hex": "17"})
        device.receive(ack)
        self.assertEqual(device.uc.mem_read(UART_WAITING, 1), b"\x00")
        self.assertFalse(device.serial_output)
        self.assertEqual(device.notifications, [b"\x01\x2C\x00\x01"] * 3)

    def test_telemetry_requests_match_wire_bytes_observed_at_the_bench(self):
        device = Instrument()
        for target, expected, length in (
            (MOTOR, "02 24 8B 1F C0", 31),
            (BMS, "04 24 2D B5 C0", 18),
        ):
            with self.subTest(target=target):
                device.query(target)
                self.assertEqual(device.take_wire_frame(), bytes.fromhex(expected))
                device.receive(uart_reply(target, payload=bytes(length)))

    def test_receive_mode_is_latched_from_gpio_at_initialization(self):
        for high in (False, True):
            with self.subTest(p016_high=high):
                device = Instrument(p016_high=high)
                device.set_p016(not high)
                device.input_bytes(b"AT^VER\r\n")
                self.assertEqual(device.factory_lines, [] if high else [b"AT^VER\r\n"])
                self.assertEqual(device.uc.mem_read(0x20003278, 8), pack("<II", high, high))

    def test_factory_read_queries_emit_plain_serial_responses(self):
        cases = (
            (b"AT^VER\r\n", b"\r\n+XBVER:9.8.7\r\nOK\r\n"),
            (b"AT^VER?\r\n", b"\r\n+XBVER:9.8.7\r\nOK\r\n"),
            (b"AT^BLE?\r\n", b"\r\n+BLE:AABBCCDDEEFF\r\nOK\r\n"),
            (b"AT^BLE=?\r\n", b"\r\n+BLE:AABBCCDDEEFF\r\nOK\r\n"),
            (b"AT^BLE\r\n", b"\r\n+BLE:PASS\r\nOK\r\n"),
            (b"AT^SHUTDOWN?\r\n", b"\r\n+SHUTDOWN:OK\r\nOK\r\n"),
            (b"AT^EXAMPLE\r\n", b"OK"),
            (b"AT^UNKNOWN\r\n", b""),
            (b"at^ver\r\n", b""),
            (b"AT^VER\n", b""),
        )
        for request, response in cases:
            with self.subTest(request=request):
                device = Instrument(p016_high=False)
                device.uc.mem_write(0x2000335A, b"9.8.7\0")
                device.input_bytes(request[:-1])
                self.assertEqual(device.factory_lines, [])
                device.input_bytes(request[-1:])
                self.assertEqual(device.factory_lines, [request])
                device.uc.mem_write(SOURCE, pack("<H", len(request)))
                run(device.uc, 0x2836C, SOURCE, 2)
                self.assertEqual(device.serial_output, response)

    def test_factory_error_query_checks_slot_one_instead_of_the_fault_index(self):
        request = b"AT^ERRCODE?\r\n"
        fault = bytes((1, 2, 3, 4, 5, 6, 7, 1, 0, 0, 0, 0, 0, 50, 0, 0))
        for slot_one_present in (False, True):
            with self.subTest(slot_one_present=slot_one_present):
                device = Instrument(p016_high=False)
                records = {(0xF006, 1): pack("<4H", 2, 3, 2, 3), (0xF007, 3): fault}
                if slot_one_present:
                    records[0xF007, 1] = fault
                requests = []

                def finish_fds_call(uc, result):
                    uc.reg_write(UC_ARM_REG_R0, result)
                    uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

                def find_record(uc, _address, _size, _data):
                    requests.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)))
                    finish_fds_call(uc, 0 if requests[-1] in records else 10)

                def open_record(uc, _address, _size, _data):
                    dest = uc.reg_read(UC_ARM_REG_R1)
                    uc.mem_write(SOURCE + 0x100, records[requests[-1]])
                    uc.mem_write(dest + 4, pack("<I", SOURCE + 0x100))
                    finish_fds_call(uc, 0)

                def close_record(uc, _address, _size, _data):
                    finish_fds_call(uc, 0)

                for address, hook in ((0x30FC4, find_record), (0x30FDC, open_record), (0x30F64, close_record)):
                    device.uc.hook_add(UC_HOOK_CODE, hook, begin=address, end=address)
                device.input_bytes(request)
                device.uc.mem_write(SOURCE, pack("<H", len(request)))
                run(device.uc, 0x2836C, SOURCE, 2)
                expected_lookups = [(0xF006, 1)] + [(0xF007, 1)] * (1 if slot_one_present else 2)
                self.assertEqual(requests, expected_lookups)
                record = b"\x07\x06\x05\x04\x03\x02\x01\x01" if slot_one_present else b"\r\n\r\n"
                self.assertEqual(device.serial_output, b"\r\n+ERRCODE:," + record + b"OK\r\n")

    def test_escaped_replies_update_the_two_caches_only_after_delimiter(self):
        for target, length, cache in ((MOTOR, 31, MOTOR_CACHE), (BMS, 18, BMS_CACHE)):
            with self.subTest(target=target):
                device = Instrument()
                device.query(target)
                self.assertEqual(device.take_request(), bytes((target, 0x24)))
                payload = b"\xC0\xDB" + bytes(range(2, length))
                wire = encode_frame(uart_reply(target, payload=payload), "little")
                self.assertIn(b"\xDB\xDC\xDB\xDD", wire)
                device.input_bytes(wire[:-1])
                self.assertEqual(device.uc.mem_read(cache, length), bytes(length))
                device.input_bytes(wire[-1:])
                self.assertEqual(device.uc.mem_read(cache, length), payload)
                self.assertEqual(device.uc.mem_read(UART_WAITING, 1), b"\x00")
                self.assertEqual(device.read32(RX_FIFO_WRITE_COUNT), len(wire))

    def test_motor_reply_normalization_and_ble_passthrough(self):
        offsets = (0x0F, 0x16, 0x1A, 0x1B)
        payload = bytearray(31)
        wire_values = (1, 0x11, 0xA7, 1)
        for offset, value in zip(offsets, wire_values, strict=True):
            payload[offset] = value
        for started, expected in ((0, wire_values), (1, (0, 1, 0xA7, 0))):
            with self.subTest(started=started):
                device = Instrument()
                device.uc.mem_write(STARTUP_FLAG, bytes((started,)))
                device.query(MOTOR)
                self.assertEqual(device.take_request(), b"\x02\x24")
                device.receive(uart_reply(MOTOR, payload=bytes(payload)))
                cache = device.uc.mem_read(MOTOR_CACHE, 31)
                self.assertEqual(tuple(cache[offset] for offset in offsets), expected)

                device.ble_command(bytes.fromhex("00 24 00 A0"))
                notification, = device.notifications
                self.assertEqual(notification[:4], bytes.fromhex("01 24 00 A0"))
                self.assertEqual(tuple(notification[4 + offset] for offset in offsets), expected)

                device.uc.mem_write(BLE_LINK_STATE, b"\x05")
                run(device.uc, 0x29EAC)
                self.assertEqual(device.notifications[-1], bytes.fromhex("00 86 00 00 00 A7"))

    def test_reply_validation_clears_waiting_transaction_without_updating_cache(self):
        payload = bytes(range(31))
        valid = uart_reply(MOTOR, payload=payload)
        for label, body, bad_crc, flag in (
            ("wrong target", uart_reply(BMS, payload=bytes(18)), False, 0x80),
            ("wrong opcode", uart_reply(MOTOR, 0x22, bytes(5)), False, 0x100),
            ("bad CRC", valid, True, 0x200),
            ("invalid status", uart_reply(MOTOR, payload=payload, status=2), False, 0x400),
            ("truncated reply", valid[:3], False, 0x08),
        ):
            with self.subTest(case=label):
                device = Instrument()
                device.receive(valid)  # No matching transaction yet.
                self.assertEqual(device.uc.mem_read(MOTOR_CACHE, 31), bytes(31))
                device.query(MOTOR)
                self.assertEqual(device.take_request(), b"\x02\x24")
                device.receive(body, bad_crc=bad_crc)
                self.assertEqual(device.uc.mem_read(MOTOR_CACHE, 31), bytes(31))
                self.assertEqual(device.uc.mem_read(BMS_CACHE, 18), bytes(18))
                self.assertEqual(device.read32(UART_FLAGS), flag)
                self.assertEqual(device.uc.mem_read(UART_WAITING, 1), b"\x00")
                device.receive(valid)
                self.assertEqual(device.uc.mem_read(MOTOR_CACHE, 31), bytes(31))
                device.query(MOTOR)
                self.assertEqual(device.take_request(), b"\x02\x24")
                device.receive(valid)
                self.assertEqual(device.uc.mem_read(MOTOR_CACHE, 31), payload)

    def test_180_ms_timeout_discards_reply_without_another_waiting_request(self):
        device = Instrument()
        device.uc.mem_write(UART_TIMEOUT_MS, pack("<I", 180))
        device.query(MOTOR)
        self.assertEqual(device.timer_ticks[-1], 5898)
        run(device.uc, 0x2CEFC, 0)  # Deliver the timeout event.
        self.assertEqual(device.read32(UART_FLAGS), 0x20)
        self.assertEqual(device.uc.mem_read(UART_WAITING, 1), b"\x00")
        device.receive(uart_reply(MOTOR, payload=bytes(range(31))))
        self.assertEqual(device.uc.mem_read(MOTOR_CACHE, 31), bytes(31))

    def test_startup_then_polls_motor_three_times_per_bms_request(self):
        device = Instrument()
        for target, opcode, length in BOOT_PROBES:
            run(device.uc, POLL)
            self.assertEqual(device.take_request(), bytes((target, opcode)))
            device.receive(uart_reply(target, opcode, b"\x01" + bytes(length - 1)))
        run(device.uc, POLL)
        self.assertEqual(device.take_request(), b"\x02\x24")
        device.receive(uart_reply(MOTOR, payload=bytes(31)))
        device.uc.mem_write(0x20003214, b"\x01")  # Display initialized.
        for target in (MOTOR, BMS, MOTOR, MOTOR, MOTOR, BMS):
            run(device.uc, POLL)
            self.assertEqual(device.take_request(), bytes((target, 0x24)))
            device.receive(uart_reply(target, payload=bytes(31 if target == MOTOR else 18)))

    def test_poll_function_retries_then_alternates_without_replies(self):
        device = Instrument()
        device.uc.mem_write(UART_TIMEOUT_MS, pack("<I", 180))
        device.uc.mem_write(0x20003214, b"\x01")  # Started by subscribing to BLE.
        retries = [bytes((target, opcode)) for target, opcode, _ in BOOT_PROBES for _ in range(3)]
        repeat = [b"\x02\x24"] * 3 + [b"\x04\x24"]
        observed = []
        for _ in range(len(retries) + 4 * len(repeat)):
            run(device.uc, POLL)
            observed.append(device.take_request())
            self.assertEqual(device.uc.mem_read(UART_WAITING, 1), b"\x01")
            run(device.uc, 0x2CEFC, 0)
            self.assertEqual(device.read32(UART_FLAGS), 0x20)
        self.assertEqual(observed, retries + repeat * 4)
        self.assertEqual(device.read32(RX_FIFO_WRITE_COUNT), 0)

    def test_dashboard_missing_devices_can_starve_polls_with_zero_gear_requests(self):
        device = Instrument()
        uc = device.uc
        uc.reg_write(UC_ARM_REG_C1_C0_2, 0x00F00000)
        uc.mem_write(STARTUP_FLAG, b"\x01")
        uc.mem_write(0x20003270, b"\x01")  # Display initialized.
        uc.mem_write(0x20003268, pack("<I", 20))  # Initial reply grace period elapsed.
        uc.mem_write(0x20003260, pack("<I", 1))  # Keep these cycles outside the FDS housekeeping interval.
        uc.mem_write(0x2000323C, pack("<I", 300))
        uc.mem_write(UART_TIMEOUT_MS, pack("<I", 180))
        uc.hook_add(UC_HOOK_CODE, device.peripheral_boundary, begin=0x3B934, end=0x3B934)  # RTC unavailable.
        for target, opcode, _ in BOOT_PROBES:
            for _ in range(3):
                run(uc, POLL)
                self.assertEqual(device.take_request(), bytes((target, opcode)))
                run(uc, 0x2CEFC, 0)

        def dashboard_tick():
            calls = run(
                uc, 0x2B88C, 0, 0,
                skip=(0x3851E, 0x3852A, 0x3853A, 0x3B1A8, 0x2B52C, 0x32E0C, 0x330A8, 0x29ABC),
                instruction_limit=5_000_000,
            )
            return [code for address, code, _ in calls if address == 0x32E0C]

        self.assertEqual(dashboard_tick(), [])
        self.assertEqual(device.read32(0x2000323C), 301)
        self.assertEqual(device.take_request(), b"\x02\x24")
        run(uc, 0x2CEFC, 0)
        self.assertFalse(device.serial_output)

        self.assertEqual(dashboard_tick(), [0x3000])
        self.assertEqual(device.take_request(), b"\x02\x24")
        zero_gear = encode_frame(assist_request(0), "little")
        run(uc, 0x2CEFC, 0)
        self.assertEqual(device.take_wire_frame(), zero_gear)
        for _ in range(3):
            self.assertEqual(uc.mem_read(0x20003435, 1), b"\x00")
            self.assertEqual(dashboard_tick(), [0x3000])
            self.assertFalse(device.serial_output)
            run(uc, 0x2CEFC, 0)
            self.assertEqual(device.take_wire_frame(), zero_gear)
            self.assertEqual(uc.mem_read(UART_WAITING, 1), b"\x01")

        self.assertEqual(dashboard_tick(), [0x3000])
        self.assertFalse(device.serial_output)
        device.receive(uart_reply(MOTOR, 0x21))
        self.assertEqual(device.take_wire_frame(), zero_gear)  # The tick already queued another one.
        device.receive(uart_reply(MOTOR, 0x21))
        self.assertEqual(uc.mem_read(UART_WAITING, 1), b"\x00")
        self.assertFalse(device.serial_output)
        dashboard_tick()
        self.assertIn(device.take_request(), (b"\x02\x24", b"\x04\x24"))

    def test_received_speed_and_bms_status_are_used_by_application(self):
        device = Instrument()
        motor = bytearray(31)
        motor[6:8] = pack("<H", 2734)
        bms = bytearray(18)
        bms[5] = 63
        bms[9:11] = pack("<H", 0x0400)
        for target, payload in ((MOTOR, motor), (BMS, bms)):
            device.query(target)
            self.assertEqual(device.take_request(), bytes((target, 0x24)))
            device.receive(uart_reply(target, payload=bytes(payload)))
        metric_display, = run(device.uc, 0x2B478, skip=(0x334FC,))
        self.assertEqual(metric_display[:2], (0x334FC, 27))
        device.uc.mem_write(0x20003434, b"\x01")
        imperial_display, = run(device.uc, 0x2B478, skip=(0x334FC,))
        self.assertEqual(imperial_display[:2], (0x334FC, 16))
        self.assertEqual(device.uc.mem_read(0x2000321A, 1), b"\x01")
        self.assertIn((0x328E0, 0, 0), run(device.uc, 0x2B400, skip=(0x328E0,)))
        device.uc.mem_write(BMS_CACHE + 9, pack("<H", 0x0C00))
        run(device.uc, 0x2B4EC)
        self.assertEqual(device.uc.mem_read(SOC, 1), b"\x64")
        self.assertIn((0x328E0, 100, 0), run(device.uc, 0x2B400, skip=(0x328E0,)))


class VehicleControlTests(TestCase):
    def test_shutdown_detaches_bus_and_button_pins_before_requesting_system_off(self):
        uc = Instrument().uc
        system_off = 0x40000500
        pin_configuration = 0x50000700
        uc.mem_map(0x40000000, 0x1000)
        run(uc, 0x35D50)  # Initialize the shutdown callbacks.
        gpio_writes = []
        power_writes = []

        def record_gpio(_uc, _access, address, _size, value, _data):
            gpio_writes.append((address, value))

        def record_power(_uc, _access, _address, _size, value, _data):
            power_writes.append((value, tuple(gpio_writes)))

        def stop_after_power_write(emulator, _address, _size, _data):
            # The real firmware loops forever after requesting System OFF.
            emulator.reg_write(UC_ARM_REG_PC, STOP | 1)

        uc.hook_add(UC_HOOK_MEM_WRITE, record_gpio, begin=0x50000000, end=0x50000FFF)
        uc.hook_add(UC_HOOK_MEM_WRITE, record_power, begin=system_off, end=system_off + 3)
        uc.hook_add(UC_HOOK_CODE, stop_after_power_write, begin=0x3AE80, end=0x3AE80)
        run(uc, 0x3B4F2, skip=(0x279C4, 0x37204, 0x27E78))
        self.assertEqual(len(power_writes), 1)
        value, prior_gpio_writes = power_writes[0]
        self.assertEqual(value, 1)
        self.assertIn((0x5000050C, 1 << 6), prior_gpio_writes)  # UART TX OUTCLR.
        final_configurations = dict(prior_gpio_writes)
        for pin in (6, 8, 24, 25, 26, 27):
            self.assertEqual(final_configurations[pin_configuration + 4 * pin], 2)
        self.assertNotIn(pin_configuration + 4 * 16, final_configurations)

    def test_brake_diagnostic_cannot_progress_from_normal_post_start_replies(self):
        skipped_io = (0x333D8, 0x2CF3C, 0x2AAB4, 0x3ACE8, 0x3ADD8)
        for started in (0, 1):
            with self.subTest(started=started):
                device = Instrument()
                device.uc.mem_write(STARTUP_FLAG, bytes((started,)))
                run(device.uc, 0x2AAF4, skip=(0x333D8,))  # Enter the diagnostic.
                self.assertEqual(device.uc.mem_read(STARTUP_FLAG, 1), bytes((started,)))
                for value, flags in ((1, b"\x01\x00"), (0, b"\x01\x00"), (1, b"\x01\x01")):
                    device.query(MOTOR)
                    self.assertEqual(device.take_request(), b"\x02\x24")
                    payload = bytearray(31)
                    payload[0x1B] = value
                    device.receive(uart_reply(MOTOR, payload=bytes(payload)))
                    self.assertEqual(device.uc.mem_read(MOTOR_CACHE + 0x1B, 1), bytes((0 if started else value,)))
                    run(device.uc, 0x2AB98, skip=skipped_io)
                    self.assertEqual(device.uc.mem_read(BRAKE_TEST_FLAGS, 2), b"\x00\x00" if started else flags)

    def test_bench_ble_assist_and_light_transactions(self):
        device = Instrument()
        device.uc.mem_write(0x20003435, b"\x02")
        for operation, expected in ((1, 3), (2, 2)):
            device.ble_command(bytes((0, 0x26, operation, 1)))
            self.assertEqual(device.notifications[-1], bytes((1, 0x26, operation, 1)))
            self.assertEqual(device.take_request(), assist_request(expected))
            device.receive(uart_reply(MOTOR, 0x21))
        for light_state in (1, 0):
            device.ble_command(b"\x00\x26\x04\x01")
            self.assertEqual(device.notifications[-1], b"\x01\x26\x04\x01")
            self.assertEqual(device.take_request(), light_request(MOTOR, light_state))
            self.assertFalse(device.serial_output)
            device.receive(uart_reply(MOTOR, 0x21))
            self.assertEqual(device.take_request(), light_request(BMS, light_state))
            device.receive(uart_reply(BMS, 0x21))
            self.assertFalse(device.serial_output)

    def test_physical_short_release_and_both_long_press_handlers(self):
        device = Instrument()
        device.uc.mem_write(RTC_COUNTER, pack("<I", 20000))
        run(device.uc, 0x29934, skip=(0x27D5C, 0x27A24, 0x279F8, 0x27B40))
        skipped_io = (0x3851E, 0x32FB4)
        run(device.uc, 0x2982C, 0x19, 1, skip=skipped_io)
        self.assertFalse(device.serial_output)
        self.assertEqual(device.timer_ticks[-1], 49152)
        run(device.uc, 0x2982C, 0x19, 0, skip=skipped_io)
        self.assertEqual(device.take_request(), assist_request(2))
        device.receive(uart_reply(MOTOR, 0x21))
        for key, timer_callback, expected in ((0x18, 0x29720, 1), (0x19, 0x297CC, 0)):
            run(device.uc, 0x2982C, key, 1, skip=skipped_io)
            run(device.uc, timer_callback, 0, skip=skipped_io)
            self.assertEqual(device.take_request(), light_request(MOTOR, expected))
            run(device.uc, 0x2982C, key, 0, skip=skipped_io)
            device.receive(uart_reply(MOTOR, 0x21))
            self.assertEqual(device.take_request(), light_request(BMS, expected))
            device.receive(uart_reply(BMS, 0x21))
            self.assertFalse(device.serial_output)

    def test_pending_same_target_control_is_replaced_by_latest(self):
        device = Instrument()
        device.ble_command(bytes.fromhex("00 26 01 01 01 01 02 01"))
        self.assertEqual(device.notifications, [bytes.fromhex("01 26 01 01 01 01 02 01")])
        self.assertEqual(device.take_request(), assist_request(2))
        self.assertFalse(device.serial_output)
        device.receive(uart_reply(MOTOR, 0x21))
        self.assertEqual(device.take_request(), assist_request(2))
        device.receive(uart_reply(MOTOR, 0x21))
        self.assertFalse(device.serial_output)

    def test_ble_rejects_bad_frames_and_success_can_be_only_an_echo(self):
        device = Instrument()
        device.ble_command(bytes.fromhex("00 26 01"))
        device.ble_command(bytes.fromhex("00 26 01 01"), bad_crc=True)
        self.assertEqual(device.notifications, [bytes.fromhex("04 26 01"), bytes.fromhex("08 26 01 01")])
        self.assertFalse(device.serial_output)
        for address, value in ((0x20003438, 0), (0x2000328C, 1), (MOTOR_CACHE + 0x0F, 1)):
            with self.subTest(address=hex(address)):
                device = Instrument()
                device.uc.mem_write(address, bytes((value,)))
                device.ble_command(bytes.fromhex("00 26 01 01"))
                self.assertEqual(device.notifications, [bytes.fromhex("01 26 01 01")])
                self.assertFalse(device.serial_output)

    def test_firmware_gates_assist_on_valid_low_battery_charging_and_faults(self):
        for valid, soc, flags, fault, expected in (
            (False, 5, 0, 0, 2),
            (True, 5, 0, 0, 0),
            (True, 6, 0, 0, 2),
            (True, 50, 0x0400, 0, 0),
            (True, 50, 0x0010, 0, 0),
            (True, 50, 0x0040, 0, 2),
            (True, 50, 0xFFFF, 0, 0),  # Charging is checked before the low-byte mask.
            (True, 50, 0, 7, 0),
            (True, 50, 0, 0xFF, 2),
        ):
            with self.subTest(valid=valid, soc=soc, flags=flags, fault=fault):
                device = Instrument()
                device.uc.mem_write(0x2000321A, bytes((valid,)))
                device.uc.mem_write(SOC, bytes((soc,)))
                device.uc.mem_write(BMS_CACHE + 9, pack("<H", flags))
                device.uc.mem_write(MOTOR_CACHE + 0x15, bytes((fault,)))
                device.ble_command(bytes.fromhex("00 26 01 01"))
                self.assertEqual(device.take_request(), assist_request(expected))
