"""Exercise the original BLE session and business dispatch at the GATT boundary."""

from binascii import crc_hqx
from struct import pack, unpack
from unittest import TestCase

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2

from decode_capture import decode_frames
from simulation.machine import SOURCE, cpu, initialize_ram, read_flash, run
from simulation.recovery_image import build_candidate
from simulation.test_vehicle import BMS, MOTOR, Instrument, light_request, uart_reply


SERVICE = 0x200057B0
LINK_STATE = 0x200032E0
SESSION_VALUE, SESSION_CCCD = 18, 19
UPDATE_VALUE, UPDATE_CCCD = 21, 22
BUSINESS_VALUE, BUSINESS_CCCD = 24, 25
RANDOM_SAMPLE = b"\xC0\xDBF2-demo!"
SESSION_DIGEST = 0x20005A6B


def wire(body, *, corrupt=False):
    crc = crc_hqx(body, 0xFFFF) ^ int(corrupt)
    frame = body + pack(">H", crc)
    return frame.replace(b"\xDB", b"\xDB\xDD").replace(b"\xC0", b"\xDB\xDC") + b"\xC0"


class SessionGatt:
    def __init__(self, flash):
        self.uc = cpu(flash)
        initialize_ram(self.uc)
        run(self.uc, 0x393EC)  # Session receive state.
        run(self.uc, 0x390F0)  # Business and update receive state.
        self.uc.mem_write(0x200032D2, pack("<H", 20))
        self.uc.mem_write(LINK_STATE, b"\x02")  # Connected, business CCCD not enabled.
        for offset, value, cccd in ((4, SESSION_VALUE, SESSION_CCCD), (12, UPDATE_VALUE, UPDATE_CCCD),
                                    (20, BUSINESS_VALUE, BUSINESS_CCCD)):
            self.uc.mem_write(SERVICE + offset, pack("<HHHH", value, 0, cccd, 0))
        self.uc.mem_write(SERVICE + 0x1C, b"\x01\x00\x00\x00\x00")
        self.uc.mem_write(SERVICE + 0x24, pack("<I", 0x39625))
        self.uc.mem_write(0x200032D0, b"\x01\x00")
        self.replies = []
        self.disconnects = []
        for svc in (0x289F4, 0x292D2, 0x29348):
            self.uc.hook_add(UC_HOOK_CODE, self.transmit, begin=svc, end=svc)
        self.uc.hook_add(UC_HOOK_CODE, self.random_bytes, begin=0x34E04, end=0x34E04)
        self.uc.hook_add(UC_HOOK_CODE, self.disconnect, begin=0x39202, end=0x39202)

    def gatt_write(self, handle, payload):
        event = bytes(6) + pack("<H", handle) + bytes(8) + pack("<H", len(payload)) + payload
        self.uc.mem_write(SOURCE, event)
        run(self.uc, 0x37F44, SERVICE, SOURCE, instruction_limit=500_000)

    def byte(self, address):
        return self.uc.mem_read(address, 1)[0]

    def transmit(self, uc, address, _size, _data):
        params = uc.reg_read(UC_ARM_REG_R1)
        value, kind, _, length_ptr, buffer_ptr = unpack("<HBxH2xII", uc.mem_read(params, 16))
        count, = unpack("<H", uc.mem_read(length_ptr, 2))
        record, = decode_frames(bytes(uc.mem_read(buffer_ptr, count)), "ble")
        if not record.get("crc_ok"):
            raise AssertionError(record)
        self.replies.append((value, kind, bytes.fromhex(record["body"])))
        self.finish_svc(uc, address)

    def random_bytes(self, uc, _address, _size, _data):
        if uc.reg_read(UC_ARM_REG_R1) != len(RANDOM_SAMPLE):
            raise AssertionError("expected a ten-byte challenge")
        uc.mem_write(uc.reg_read(UC_ARM_REG_R0), RANDOM_SAMPLE)
        uc.reg_write(UC_ARM_REG_R0, 0)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def disconnect(self, uc, address, _size, _data):
        self.disconnects.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)))
        self.finish_svc(uc, address)

    @staticmethod
    def finish_svc(uc, address):
        uc.reg_write(UC_ARM_REG_R0, 0)
        uc.reg_write(UC_ARM_REG_PC, (address + 2) | 1)


class BleSessionTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stock = read_flash()
        cls.recovery = build_candidate(cls.stock)

    def test_session_indications_follow_the_session_cccd_on_recovery(self):
        for flash, repaired in ((self.stock, False), (self.recovery, True)):
            with self.subTest(repaired=repaired):
                gatt = SessionGatt(flash)
                gatt.gatt_write(SESSION_CCCD, b"\x01\x00")  # Notification bit is not indication.
                gatt.gatt_write(SESSION_VALUE, wire(b"\x00\xA2"))
                self.assertFalse(gatt.replies)
                gatt.gatt_write(UPDATE_CCCD, b"\x01\x00")
                gatt.gatt_write(BUSINESS_CCCD, b"\x01\x00")
                self.assertEqual(gatt.byte(SERVICE + 0x20), 1)
                self.assertEqual(gatt.byte(LINK_STATE), 5)
                gatt.gatt_write(SESSION_CCCD, b"\x02\x00")
                self.assertEqual(gatt.byte(SERVICE + 0x1F), repaired)
                gatt.gatt_write(SESSION_CCCD, b"\x00")  # A partial CCCD write changes nothing.
                gatt.gatt_write(SESSION_VALUE, wire(b"\x00\xA2"))
                self.assertEqual(gatt.replies, [(SESSION_VALUE, 2, b"\x01\xA2\x01")] if repaired else [])
                gatt.gatt_write(SESSION_CCCD, b"\x00\x00")
                self.assertEqual(gatt.byte(SERVICE + 0x1F), 0)
                self.assertEqual(gatt.byte(LINK_STATE), 5)

    def test_session_challenge_keeps_its_own_receive_stream(self):
        gatt = SessionGatt(self.recovery)
        gatt.gatt_write(SESSION_CCCD, b"\x02\x00")
        gatt.gatt_write(BUSINESS_CCCD, b"\x01\x00")
        challenge = wire(b"\x00\xA0")
        gatt.gatt_write(SESSION_VALUE, challenge[:-1])
        self.assertFalse(gatt.replies)
        gatt.gatt_write(BUSINESS_VALUE, wire(b"\x00\x81\x02"))
        gatt.gatt_write(SESSION_VALUE, challenge[-1:])
        gatt.gatt_write(SESSION_VALUE, wire(b"\x00\xA2", corrupt=True))
        self.assertEqual(gatt.replies, [(BUSINESS_VALUE, 1, b"\x01\x81\x01"),
                                       (SESSION_VALUE, 2, b"\x01\xA0" + RANDOM_SAMPLE),
                                       (SESSION_VALUE, 2, b"\x08\xA2")])

    def test_business_subscription_recovers_after_session_verification(self):
        gatt = SessionGatt(self.recovery)
        gatt.gatt_write(SESSION_CCCD, b"\x02\x00")
        gatt.gatt_write(BUSINESS_CCCD, b"\x01\x00")
        digest = bytes(range(16))
        gatt.uc.mem_write(SESSION_DIGEST, digest)  # Synthetic session verification data.
        gatt.gatt_write(SESSION_VALUE, wire(b"\x00\xA1" + digest))
        self.assertEqual(gatt.replies, [(SESSION_VALUE, 2, b"\x01\xA1\x01")])
        self.assertEqual(gatt.byte(LINK_STATE), 4)
        request = wire(b"\x00\x81\x02")
        gatt.gatt_write(BUSINESS_VALUE, request)
        self.assertEqual(len(gatt.replies), 1)
        gatt.gatt_write(BUSINESS_CCCD, b"\x00\x00")
        gatt.gatt_write(BUSINESS_CCCD, b"\x01\x00")
        gatt.gatt_write(BUSINESS_VALUE, request)
        self.assertEqual(gatt.replies[-1], (BUSINESS_VALUE, 1, b"\x01\x81\x01"))
        gatt.gatt_write(SESSION_VALUE, wire(b"\x00\xA1" + digest[::-1]))
        self.assertEqual(gatt.replies[-1], (SESSION_VALUE, 2, b"\x01\xA1\x00"))
        self.assertEqual(gatt.byte(LINK_STATE), 2)
        self.assertEqual(gatt.disconnects, [(1, 0x13)])

    def test_update_capacity_query_is_read_only_on_the_update_characteristic(self):
        for flash in (self.stock, self.recovery):
            gatt = SessionGatt(flash)
            uart_bytes = []

            def record_uart(uc, _address, _size, _data):
                uart_bytes.append(uc.reg_read(UC_ARM_REG_R0))
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

            gatt.uc.hook_add(UC_HOOK_CODE, record_uart, begin=0x27FDC, end=0x27FDC)
            gatt.gatt_write(UPDATE_CCCD, b"\x01\x00")
            for requested in (20, 244):
                body = b"\x00\xD1" + pack(">H", requested)
                gatt.gatt_write(UPDATE_VALUE, wire(body))
            gatt.gatt_write(UPDATE_VALUE, wire(b"\x00\xD1\x00"))
            gatt.gatt_write(UPDATE_VALUE, wire(b"\x00\xD1\x00\xF4", corrupt=True))
            self.assertEqual(gatt.replies, [(UPDATE_VALUE, 1, b"\x01\xD1\x00\x78")] * 2 +
                             [(UPDATE_VALUE, 1, b"\x04\xD1\x00"), (UPDATE_VALUE, 1, b"\x08\xD1\x00\xF4")])
            self.assertFalse(uart_bytes)
            self.assertEqual(gatt.byte(0x2000328C), 0)

    def test_body_update_chunk_limit_is_smaller_than_the_advertised_capacity(self):
        for length in (117, 118, 120):
            with self.subTest(length=length):
                gatt = SessionGatt(self.stock)
                gatt.gatt_write(UPDATE_CCCD, b"\x01\x00")
                gatt.uc.mem_write(0x20003200, b"\x02")  # Synthesize the BMS update mode from its 22 reply.
                header = b"mc_2_3_0_1_0_"
                gatt.gatt_write(UPDATE_VALUE, wire(b"\x00\xD0" + pack(">IB", 120, len(header)) + header))
                self.assertEqual(gatt.replies.pop(), (UPDATE_VALUE, 1, b"\x01\xD0\x00\x00"))
                self.assertEqual(gatt.byte(0x2000328C), 1)
                payload = b"\xC0\xDB" + bytes(range(length - 2))
                packet = wire(b"\x00\xD2" + pack(">IH", 0, length) + payload)
                for start in range(0, len(packet), 20):
                    gatt.gatt_write(UPDATE_VALUE, packet[start:start + 20])
                if length > 117:
                    self.assertFalse(gatt.replies)
                    self.assertEqual(bytes(gatt.uc.mem_read(0x200032E8, 4)), bytes(4))
                    continue
                self.assertEqual(gatt.replies.pop(), (UPDATE_VALUE, 1, b"\x01\xD2" + pack(">IHH", 0, 117, 0)))
                self.assertEqual(bytes(gatt.uc.mem_read(0x20005068, 117)), payload)

                # The reply reports the offset and status, and a retry must use the expected offset.
                packet = wire(b"\x00\xD2" + pack(">IH", 116, 3) + b"xyz")
                gatt.gatt_write(UPDATE_VALUE, packet)
                self.assertEqual(gatt.replies.pop(), (UPDATE_VALUE, 1, b"\x01\xD2" + pack(">IHH", 116, 3, 1)))
                packet = wire(b"\x00\xD2" + pack(">IH", 117, 3) + b"xyz")
                gatt.gatt_write(UPDATE_VALUE, packet)
                self.assertEqual(gatt.replies.pop(), (UPDATE_VALUE, 1, b"\x01\xD2" + pack(">IHH", 117, 3, 0)))
                self.assertEqual(bytes(gatt.uc.mem_read(0x20005068 + 117, 3)), b"xyz")

    def test_recovery_debug_reuses_the_business_characteristic_and_frame_crc(self):
        gatt = SessionGatt(self.recovery)
        request = wire(b"\x00\x8D\x00")
        gatt.gatt_write(BUSINESS_VALUE, request)
        self.assertFalse(gatt.replies)
        gatt.gatt_write(BUSINESS_CCCD, b"\x01\x00")
        gatt.gatt_write(BUSINESS_VALUE, request[:4])
        self.assertFalse(gatt.replies)
        gatt.gatt_write(BUSINESS_VALUE, request[4:])
        gatt.gatt_write(BUSINESS_VALUE, wire(b"\x00\x8D\x01\x01", corrupt=True))
        gatt.gatt_write(BUSINESS_VALUE, wire(b"\x00\x8D"))
        gatt.gatt_write(BUSINESS_VALUE, wire(b"\x00\x8D\x01\x02"))
        gatt.gatt_write(BUSINESS_VALUE, wire(b"\x00\x8D\xFF"))
        gatt.gatt_write(BUSINESS_VALUE, wire(b"\x00\x8E\xAA\x55"))
        self.assertEqual(gatt.replies, [(BUSINESS_VALUE, 1, bytes.fromhex(body)) for body in (
            "01 8D 00 01 00 00 00 00 00 00", "08 8D 01 01", "04 8D", "04 8D 01", "02 8D FF", "02 8E AA 55",
        )])

    def test_recovery_debug_lamp_write_and_status_use_normal_vehicle_requests(self):
        device = Instrument(flash=self.recovery)
        device.uc.mem_write(0x2000328C, b"\x01")
        device.ble_command(b"\x00\x8D\x01\x01")
        self.assertEqual(device.notifications.pop(), b"\x05\x8D\x01")
        self.assertFalse(device.serial_output)
        device.uc.mem_write(0x2000328C, b"\x00")

        for level in (1, 0):
            device.ble_command(b"\x00\x8D\x01" + bytes((level,)))
            self.assertEqual(device.notifications.pop(), b"\x01\x8D\x01" + bytes((level,)))
            for target in (MOTOR, BMS):
                self.assertEqual(device.take_request(), light_request(target, level))
                device.receive(uart_reply(target, 0x21))
            device.ble_command(b"\x00\x8D\x00")
            self.assertEqual(device.notifications.pop(), bytes((1, 0x8D, 0, 1, 0, 0, 0, 1, level, 0)))

    def test_recovery_debug_reads_the_rtc_in_the_stock_write_field_order(self):
        device = Instrument(flash=self.recovery)
        replies = iter((None, bytes(7), bytes(7), bytes.fromhex("59 47 23 01 02 12 26"),
                        bytes.fromhex("59 47 23 01 02 12 26")))

        def read_clock(uc, _address, _size, _data):
            reply = next(replies)
            if reply is not None:
                uc.mem_write(uc.reg_read(UC_ARM_REG_R2), reply)
            uc.reg_write(UC_ARM_REG_R0, int(reply is not None))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

        device.uc.hook_add(UC_HOOK_CODE, read_clock, begin=0x3B934, end=0x3B934)
        for expected in ("05 8D 02", "05 8D 02", "01 8D 02 1A 0C 02 01 17 2F 3B"):
            device.ble_command(b"\x00\x8D\x02")
            self.assertEqual(device.notifications.pop(), bytes.fromhex(expected))
