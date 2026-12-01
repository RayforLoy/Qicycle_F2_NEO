"""Verify fourth-level selection through the original dashboard entry points."""

from struct import pack, unpack
from unittest import TestCase

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
)

from decode_capture import decode_frames
from simulation.machine import SOURCE, STOP, cpu, read_flash, run
from simulation.recovery_image import build_candidate
from simulation.test_vehicle import (
    BMS_CACHE, MOTOR, MOTOR_CACHE, RTC_COUNTER, SOC, UART_WAITING, Instrument, assist_request, uart_reply,
)


LOCAL_GEAR = 0x20003435


class Gear4Tests(TestCase):
    @classmethod
    def setUpClass(cls):
        stock = read_flash()
        cls.recovery = build_candidate(stock)
        cls.experimental = build_candidate(stock, experimental_gear4=True)

    def test_short_press_and_ble_share_the_experimental_upper_bound(self):
        for image, maximum in ((self.recovery, 3), (self.experimental, 4)):
            with self.subTest(maximum=maximum):
                device = Instrument(flash=image)
                uc = device.uc
                uc.mem_write(LOCAL_GEAR, b"\x03")
                uc.mem_write(RTC_COUNTER, pack("<I", 20000))
                run(uc, 0x29934, skip=(0x27D5C, 0x27A24, 0x279F8, 0x27B40))
                for _ in range(2):
                    run(uc, 0x2982C, 0x19, 1, skip=(0x3851E, 0x32FB4))
                    self.assertFalse(device.serial_output)
                    run(uc, 0x2982C, 0x19, 0, skip=(0x3851E, 0x32FB4))
                    self.assertEqual(device.take_request(), assist_request(maximum))
                    self.assertEqual(uc.mem_read(LOCAL_GEAR, 1)[0], maximum)
                    device.receive(uart_reply(MOTOR, 0x21))
                device.ble_command(b"\x00\x26\x02\x01")
                self.assertEqual(device.notifications, [b"\x01\x26\x02\x01"])
                self.assertEqual(device.take_request(), assist_request(maximum - 1))
                self.assertEqual(uc.mem_read(LOCAL_GEAR, 1)[0], maximum - 1)

    def test_level_four_ack_leaves_telemetry_unchanged(self):
        device = Instrument(flash=self.experimental)
        device.uc.mem_write(LOCAL_GEAR, b"\x03")
        device.ble_command(b"\x00\x26\x01\x01")
        wire = device.take_wire_frame()
        self.assertEqual(wire, bytes.fromhex("02 21 FF 04 FF FF FF FF FF FF 3A B1 C0"))
        record, = decode_frames(wire, "uart")
        self.assertEqual(record["uart_control"]["assist_level_requested"], 4)
        self.assertEqual(device.uc.mem_read(UART_WAITING, 1), b"\x01")
        cache = device.uc.mem_read(MOTOR_CACHE, 31)
        device.receive(uart_reply(MOTOR, 0x21, payload=b"\x04"))
        self.assertEqual(device.uc.mem_read(UART_WAITING, 1), b"\x00")
        self.assertEqual(device.uc.mem_read(MOTOR_CACHE, 31), cache)

    def test_protections_prevent_selecting_four_even_before_the_next_tick(self):
        for soc, bms_status, motor_fault in ((5, 0, 0), (50, 0x0400, 0), (50, 0x0010, 0), (50, 0, 7)):
            for starting, displayed in ((3, 0), (2, 3)):
                with self.subTest(soc=soc, bms_status=bms_status, motor_fault=motor_fault, starting=starting):
                    device = Instrument(flash=self.experimental)
                    uc = device.uc
                    uc.mem_write(LOCAL_GEAR, bytes((starting,)))
                    uc.mem_write(0x2000321A, b"\x01")  # The BMS reply is valid.
                    uc.mem_write(SOC, bytes((soc,)))
                    uc.mem_write(BMS_CACHE + 9, pack("<H", bms_status))
                    uc.mem_write(MOTOR_CACHE + 0x15, bytes((motor_fault,)))
                    device.ble_command(b"\x00\x26\x01\x01")
                    self.assertEqual(device.take_request(), assist_request(0))
                    self.assertEqual(uc.mem_read(LOCAL_GEAR, 1)[0], displayed)

    def test_lcd_draws_four_in_the_existing_icon_slot(self):
        def render(image, level):
            emulator = cpu(image)
            pixels = {}

            def draw_pixel(uc, _address, _size, _data):
                x, y = unpack("<HH", uc.mem_read(uc.reg_read(UC_ARM_REG_R1), 4))
                pixels[x, y] = uc.reg_read(UC_ARM_REG_R2)
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

            emulator.hook_add(UC_HOOK_CODE, draw_pixel, begin=0x35446, end=0x35446)
            run(emulator, 0x32FB4, level, instruction_limit=200_000)
            return pixels

        for level in range(4):
            with self.subTest(level=level):
                self.assertEqual(render(self.experimental, level), render(self.recovery, level))
        self.assertFalse(render(self.experimental, 5))
        self.assertFalse(render(self.recovery, 4))

        fourth = render(self.experimental, 4)
        third = render(self.recovery, 3)
        self.assertEqual(set(fourth), set(third))
        self.assertEqual(len(fourth), 900)
        self.assertEqual(set(fourth.values()), {0, 0xFB27})
        self.assertEqual(fourth[70, 8], 0)  # The common corner marker.
        self.assertEqual(fourth[53, 16], 0)  # Left end of the crossbar.
        self.assertEqual(fourth[53, 28], 0)  # Right end of the crossbar.
        self.assertEqual(fourth[48, 19], 0xFB27)  # Empty left side below the crossbar.
        self.assertEqual(fourth[48, 25], 0)  # Stem below the crossbar.

    def test_shutdown_saves_a_stock_level_and_boot_still_rejects_four(self):
        def save_level(level):
            emulator = cpu(self.experimental)
            emulator.mem_write(LOCAL_GEAR, bytes((level,)))
            emulator.mem_write(SOURCE, b"\x00\x00")
            writes = []

            def fds_missing(uc, _address, _size, _data):
                uc.reg_write(UC_ARM_REG_R0, 10)
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

            def fds_write(uc, _address, _size, _data):
                file_id, key, data, words = (uc.reg_read(reg) for reg in (
                    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
                ))
                writes.append((file_id, key, bytes(uc.mem_read(data, 4 * words))))
                uc.reg_write(UC_ARM_REG_R0, 0)
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

            emulator.hook_add(UC_HOOK_CODE, fds_missing, begin=0x30FC4, end=0x30FC4)
            emulator.hook_add(UC_HOOK_CODE, fds_write, begin=0x38D50, end=0x38D50)
            run(emulator, 0x2BD2C, SOURCE, 0)
            self.assertEqual(emulator.mem_read(LOCAL_GEAR, 1)[0], level)
            return writes

        for selected, saved in ((0, 0), (1, 1), (2, 2), (3, 3), (4, 3)):
            with self.subTest(selected=selected):
                self.assertEqual(save_level(selected), [(0xF003, 1, pack("<I", saved))])

        for stored, restored in ((0, 0), (1, 1), (2, 2), (3, 3), (4, 0), (255, 0)):
            with self.subTest(stored=stored):
                emulator = cpu(self.experimental)

                def fds_read(uc, _address, _size, _data):
                    uc.mem_write(uc.reg_read(UC_ARM_REG_R0), bytes((stored,)))
                    uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

                def stop_after_restore(uc, _address, _size, _data):
                    uc.reg_write(UC_ARM_REG_PC, STOP | 1)

                emulator.hook_add(UC_HOOK_CODE, fds_read, begin=0x2C840, end=0x2C840)
                emulator.hook_add(UC_HOOK_CODE, stop_after_restore, begin=0x2B5BC, end=0x2B5BC)
                run(emulator, 0x2B580, skip=(0x29D18, 0x2C99C, 0x2BD64))
                self.assertEqual(emulator.mem_read(LOCAL_GEAR, 1)[0], restored)

    def test_ble_85_updates_a_local_value_without_a_uart_request(self):
        for image in (self.recovery, self.experimental):
            device = Instrument(flash=image)
            for requested, saved in ((10000, 15000), (25000, 25000)):
                with self.subTest(requested=requested):
                    payload = pack(">H", requested)
                    device.ble_command(b"\x00\x85" + payload)
                    self.assertEqual(device.notifications.pop(), b"\x01\x85" + payload)
                    self.assertEqual(device.uc.mem_read(0x200031B4, 2), pack("<H", saved))
                    self.assertFalse(device.serial_output)
