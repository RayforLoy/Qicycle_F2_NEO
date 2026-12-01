"""Exercise actual Thumb changes against the original UART and bootloader."""

from collections import Counter
from struct import pack, unpack
from unittest import TestCase

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_C1_C0_2

from inspect_boot_image import APP_BASE, PAGE_SIZE, SETTINGS_PAGES, inspect_image
from simulation.machine import SOURCE, cpu, read_flash, run
from simulation.recovery_image import STAGING_BASE, build_candidate
from simulation.test_boot import SETTINGS_RAM, advertising_trace, result, select_settings
from simulation.test_vehicle import (
    BLE_LINK_STATE, BMS, BMS_CACHE, BOOT_PROBES, BRAKE_TEST_FLAGS, MOTOR, MOTOR_CACHE, POLL, STARTUP_FLAG,
    UART_TIMEOUT_MS, UART_WAITING, Instrument, assist_request, light_request, uart_reply,
)


DASHBOARD_TICKS = 0x2000323C
PREVIOUS_FAULT = 0x20003246
POLL_SLOT = 0x2000324C
LOCAL_GEAR = 0x20003435
MOTOR_MARKER = 0x2000496E
DIAGNOSTIC_MODE = 0x20003208
DIAGNOSTIC_IO = (0x333D8, 0x2CF3C, 0x2AAB4, 0x3ACE8, 0x3ADD8)
TIMEOUT_FLAGS = 0x20003281
TIMEOUT_COUNTS = 0x20003288
BUZZER_REPEATS = 0x20003340
BUZZER_ACTIVE = 0x20003348
PWM_START = 0x36AAC
PWM_STOP = 0x36B30
ZERO = assist_request(0)


def dashboard_fixture(flash, *, ticks=300):
    device = Instrument(flash=flash)
    uc = device.uc
    uc.reg_write(UC_ARM_REG_C1_C0_2, 0x00F00000)
    uc.mem_write(STARTUP_FLAG, b"\x01")
    uc.mem_write(0x20003270, b"\x01")  # LCD already initialized.
    uc.mem_write(0x20003268, pack("<I", 20))  # Initial reply grace period elapsed.
    uc.mem_write(0x20003260, pack("<I", 1))  # No FDS housekeeping in this fixture.
    uc.mem_write(DASHBOARD_TICKS, pack("<I", ticks))
    uc.mem_write(UART_TIMEOUT_MS, pack("<I", 180))
    uc.mem_write(LOCAL_GEAR, b"\x00")
    uc.hook_add(UC_HOOK_CODE, device.peripheral_boundary, begin=0x3B934, end=0x3B934)
    return device


def consume_startup_probes(test, device):
    for target, command, _ in BOOT_PROBES:
        for _ in range(3):
            run(device.uc, POLL)
            test.assertEqual(device.take_request(), bytes((target, command)))
            run(device.uc, 0x2CEFC, 0)


def dashboard(device):
    calls = run(
        device.uc, 0x2B88C, 0, 0,
        skip=(0x3851E, 0x3852A, 0x3853A, 0x3B1A8, 0x2B52C, 0x32E0C, 0x330A8, 0x29ABC),
        instruction_limit=5_000_000,
    )
    return [code for address, code, _ in calls if address == 0x32E0C]


def speed_warning_tick(device):
    calls = run(device.uc, 0x2B73C, skip=(0x3852A, PWM_START, PWM_STOP))
    return [address for address, _, _ in calls if address in (PWM_START, PWM_STOP)]


class RecoveryImageTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stock = read_flash()
        cls.candidate = build_candidate(cls.stock)
        cls.gear4 = build_candidate(cls.stock, experimental_gear4=True)

    def test_extended_candidate_has_valid_bootloader_crc_and_same_staging_address(self):
        report = inspect_image(self.candidate)
        self.assertTrue(report["settings_pages_identical"])
        self.assertTrue(report["application"]["valid_bank_0_crc"])
        self.assertEqual(report["application"]["next_bank_base"], STAGING_BASE)
        self.assertEqual(select_settings(self.candidate), ([SETTINGS_PAGES[0]], 1))
        emulator = cpu(self.candidate)
        primary = SETTINGS_PAGES[0]
        emulator.mem_write(SETTINGS_RAM, self.candidate[primary:primary + 0x1B8])
        self.assertEqual(result(emulator, 0xF4938), STAGING_BASE)
        pages = [offset for offset in range(0, len(self.stock), PAGE_SIZE)
                 if self.stock[offset:offset + PAGE_SIZE] != self.candidate[offset:offset + PAGE_SIZE]]
        self.assertEqual(pages, [0x28000, 0x29000, 0x2A000, 0x2B000, 0x2C000, 0x37000, 0x39000, 0x46000,
                                 0xFE000, 0xFF000])

    def test_combined_image_retains_advertising_retry(self):
        self.assertEqual(
            advertising_trace(self.candidate, (0, 8, 0), (0, 0)),
            [(15, "configure", 0), (15, "start", 0), (30, "configure", 8),
             (45, "configure", 0), (45, "start", 0)],
        )

    def test_gear4_experiment_keeps_the_staging_bank_untouched(self):
        report = inspect_image(self.gear4)
        application = report["application"]
        self.assertTrue(report["settings_pages_identical"])
        self.assertTrue(application["valid_bank_0_crc"])
        self.assertLess(APP_BASE + application["size"], STAGING_BASE)
        self.assertEqual(application["next_bank_base"], STAGING_BASE)
        self.assertEqual(self.candidate[0x2B7BC:0x2B7C0], self.stock[0x2B7BC:0x2B7C0])
        settings_start = min(SETTINGS_PAGES)
        self.assertEqual(self.gear4[STAGING_BASE:settings_start], self.stock[STAGING_BASE:settings_start])

    def apply_speed_reply(self, device, speed):
        encoded_speed = pack("<H", speed)
        payload = bytearray(31)
        payload[6:8] = encoded_speed
        device.query(MOTOR)
        self.assertEqual(device.take_request(), b"\x02\x24")
        device.receive(uart_reply(MOTOR, payload=payload))
        self.assertEqual(device.uc.mem_read(MOTOR_CACHE + 6, 2), encoded_speed)

    def test_speed_warning_changes_only_in_experimental_gear4(self):
        for image, flash in (("regular", self.candidate), ("gear4", self.gear4)):
            for gear in range(5):
                with self.subTest(image=image, gear=gear):
                    device = dashboard_fixture(flash, ticks=1)
                    device.uc.mem_write(LOCAL_GEAR, bytes((gear,)))
                    muted = image == "gear4" and gear == 4
                    for speed, pwm, active in ((14999, [], 0), (15000, [PWM_START], 1), (15001, [], 1),
                                               (14999, [PWM_STOP], 0), (15001, [PWM_START], 1)):
                        self.apply_speed_reply(device, speed)
                        self.assertEqual(speed_warning_tick(device), [] if muted else pwm)
                        self.assertEqual(device.uc.mem_read(BUZZER_ACTIVE, 1), bytes((0 if muted else active,)))
                        self.assertEqual(device.uc.mem_read(LOCAL_GEAR, 1), bytes((gear,)))
                        self.assertFalse(device.serial_output)

    def test_gear4_entry_stops_the_ongoing_speed_warning_and_exit_restarts_it(self):
        device = dashboard_fixture(self.gear4, ticks=1)
        self.apply_speed_reply(device, 15000)
        for gear, pwm, repeats in ((3, [PWM_START], 32767), (4, [PWM_STOP], 0), (4, [], 0),
                                    (3, [PWM_START], 32767)):
            device.uc.mem_write(LOCAL_GEAR, bytes((gear,)))
            self.assertEqual(speed_warning_tick(device), pwm)
            self.assertEqual(device.read32(BUZZER_REPEATS), repeats)
            self.assertFalse(device.serial_output)

    def test_gear4_preserves_factory_buzzer_and_battery_assist_protection(self):
        device = dashboard_fixture(self.gear4, ticks=1)
        uc = device.uc
        uc.mem_write(LOCAL_GEAR, b"\x04")
        self.apply_speed_reply(device, 15000)
        pwm_boundaries = (PWM_START, PWM_STOP)
        start, = run(uc, 0x31698, 1, skip=pwm_boundaries)
        self.assertEqual(start[0], PWM_START)
        self.assertEqual(device.read32(BUZZER_REPEATS), 10)
        for expected in ([PWM_STOP, PWM_START] * 9 + [PWM_STOP]):
            self.assertEqual(speed_warning_tick(device), [])
            pulse, = run(uc, 0x29B9C, 0, skip=pwm_boundaries)
            self.assertEqual(pulse[0], expected)
        self.assertEqual(device.read32(BUZZER_REPEATS), 0)
        self.assertEqual(speed_warning_tick(device), [])

        start, = run(uc, 0x31698, 1, skip=pwm_boundaries)
        stop, = run(uc, 0x31698, 0, skip=pwm_boundaries)
        self.assertEqual((start[0], stop[0]), (PWM_START, PWM_STOP))
        run(uc, 0x31698, 1, skip=pwm_boundaries)
        self.apply_speed_reply(device, 14999)
        self.assertEqual(speed_warning_tick(device), [PWM_STOP])
        self.assertFalse(device.serial_output)

        self.apply_speed_reply(device, 15000)
        uc.mem_write(0x2000321A, b"\x01")  # A valid BMS reply precedes protection.
        uc.mem_write(BMS_CACHE + 5, b"\x05")
        self.assertEqual(speed_warning_tick(device), [PWM_START])
        self.assertEqual(device.take_request(), ZERO)
        self.assertEqual(uc.mem_read(LOCAL_GEAR, 1), b"\x00")

    def test_repeated_imperial_rendering_keeps_the_original_speed_for_ble(self):
        speed = 2534
        tag = 0xA7
        speed_address = MOTOR_CACHE + 6
        for label, flash, imperial_values in (
            ("stock", self.stock, ((15, 1573), (9, 976), (6, 606))),
            ("candidate", self.candidate, ((15, speed),) * 3),
        ):
            with self.subTest(image=label):
                device = Instrument(flash=flash)
                payload = bytearray(31)
                payload[6:8] = pack("<H", speed)
                payload[0x1A] = tag
                device.query(MOTOR)
                self.assertEqual(device.take_request(), b"\x02\x24")
                device.receive(uart_reply(MOTOR, payload=payload))

                def render_and_read():
                    call, = run(device.uc, 0x2B478, skip=(0x334FC,))
                    self.assertEqual(call[0], 0x334FC)
                    cached, = unpack("<H", device.uc.mem_read(speed_address, 2))
                    return call[1], cached

                self.assertEqual([render_and_read() for _ in range(3)], [(25, speed)] * 3)
                device.uc.mem_write(0x20003434, b"\x01")
                self.assertEqual(tuple(render_and_read() for _ in range(3)), imperial_values)

                expected_ble_speed = pack(">H", imperial_values[-1][1])
                device.ble_command(bytes.fromhex("00 24 00 A0"))
                reply = device.notifications.pop()
                self.assertEqual((reply[10:12], reply[30]), (expected_ble_speed, tag))
                device.uc.mem_write(BLE_LINK_STATE, b"\x05")
                run(device.uc, 0x29EAC)
                self.assertEqual(device.notifications.pop(), b"\x00\x86\x00" + expected_ble_speed + bytes((tag,)))

    def test_first_missing_device_fault_enqueues_zero_and_polling_continues_without_replies(self):
        device = dashboard_fixture(self.candidate)
        consume_startup_probes(self, device)

        self.assertEqual(dashboard(device), [])
        self.assertEqual(device.take_request(), b"\x02\x24")
        run(device.uc, 0x2CEFC, 0)

        self.assertEqual(dashboard(device), [0x3000])
        self.assertEqual(device.take_request(), b"\x02\x24")
        run(device.uc, 0x2CEFC, 0)
        self.assertEqual(device.take_request(), ZERO)

        subsequent = Counter()
        for _ in range(40):
            self.assertEqual(dashboard(device), [0x3000])
            if device.uc.mem_read(UART_WAITING, 1) == b"\x01":
                run(device.uc, 0x2CEFC, 0)
            while device.serial_output:
                subsequent[device.take_request()] += 1
        self.assertGreater(subsequent[b"\x02\x24"], 5)
        self.assertGreater(subsequent[b"\x04\x24"], 2)
        self.assertEqual(subsequent[b"\x02\x23"], 1)
        self.assertGreater(subsequent[ZERO], 10)
        self.assertEqual(set(subsequent), {b"\x02\x24", b"\x04\x24", b"\x02\x23", ZERO})
        self.assertEqual(device.uc.mem_read(LOCAL_GEAR, 1), b"\x00")

    def test_nonzero_local_or_queued_gear_forces_zero_on_an_odd_tick(self):
        for queued in (False, True):
            with self.subTest(queued=queued):
                device = dashboard_fixture(self.candidate, ticks=301)
                consume_startup_probes(self, device)
                device.uc.mem_write(PREVIOUS_FAULT, pack("<H", 0x3000))
                device.query(MOTOR)
                self.assertEqual(device.take_request(), b"\x02\x24")
                if queued:
                    payload = assist_request(2)
                    device.uc.mem_write(SOURCE, payload)
                    run(device.uc, 0x2CA0C, SOURCE, len(payload))
                else:
                    device.uc.mem_write(LOCAL_GEAR, b"\x02")
                self.assertEqual(dashboard(device), [0x3000])
                run(device.uc, 0x2CEFC, 0)
                self.assertEqual(device.take_request(), ZERO)
                self.assertEqual(device.uc.mem_read(LOCAL_GEAR, 1), b"\x00")

    def test_gear4_replaces_the_queued_fourth_level_when_devices_are_missing(self):
        device = dashboard_fixture(self.gear4, ticks=301)
        consume_startup_probes(self, device)
        device.uc.mem_write(PREVIOUS_FAULT, pack("<H", 0x3000))
        device.query(MOTOR)
        self.assertEqual(device.take_request(), b"\x02\x24")
        payload = assist_request(4)
        device.uc.mem_write(SOURCE, payload)
        run(device.uc, 0x2CA0C, SOURCE, len(payload))

        self.assertEqual(dashboard(device), [0x3000])
        run(device.uc, 0x2CEFC, 0)
        self.assertEqual(device.take_request(), ZERO)
        self.assertEqual(device.uc.mem_read(LOCAL_GEAR, 1), b"\x00")

    def test_late_controller_identity_and_bms_reply_clear_missing_device_fault(self):
        device = dashboard_fixture(self.candidate, ticks=301)
        consume_startup_probes(self, device)
        for _ in range(3):
            run(device.uc, POLL)
            self.assertEqual(device.take_request(), b"\x02\x24")
            run(device.uc, 0x2CEFC, 0)
        device.uc.mem_write(PREVIOUS_FAULT, pack("<H", 0x3000))
        device.uc.mem_write(POLL_SLOT, pack("<I", 15))
        self.assertEqual(dashboard(device), [0x3000])
        self.assertEqual(device.take_request(), b"\x02\x23")
        device.receive(uart_reply(MOTOR, 0x23, b"A" * 15))
        self.assertEqual(device.uc.mem_read(MOTOR_MARKER, 1), b"A")
        self.assertEqual(dashboard(device), [0x2000])
        self.assertEqual(device.take_request(), b"\x04\x24")
        battery = bytearray(18)
        battery[:2] = pack("<H", 370)
        battery[5] = 63
        device.receive(uart_reply(BMS, payload=bytes(battery)))
        self.assertEqual(device.take_request(), ZERO)
        device.receive(uart_reply(MOTOR, 0x21))
        self.assertEqual(dashboard(device), [])
        self.assertEqual(device.take_request(), b"\x02\x24")
        self.assertEqual(device.uc.mem_read(LOCAL_GEAR, 1), b"\x00")

    def apply_brake_reply(self, device, value, *, bad_crc=False):
        payload = bytearray(31)
        payload[0x0F], payload[0x16], payload[0x1A], payload[0x1B] = (1, 0x11, 0xA7, value)
        device.query(MOTOR)
        self.assertEqual(device.take_request(), b"\x02\x24")
        device.receive(uart_reply(MOTOR, payload=payload), bad_crc=bad_crc)
        return bytes(device.uc.mem_read(MOTOR_CACHE, 31))

    def test_brake_diagnostic_uses_valid_raw_samples_and_exits_on_combined_image(self):
        device = Instrument(flash=self.candidate)
        device.uc.mem_write(STARTUP_FLAG, b"\x01")
        run(device.uc, 0x2AAF4, skip=(0x333D8,))
        for value, bad_crc, flags in ((1, False, b"\x01\x00"), (0, True, b"\x01\x00"),
                                       (2, False, b"\x01\x00"), (0, False, b"\x01\x00"),
                                       (1, False, b"\x01\x01")):
            cache = self.apply_brake_reply(device, value, bad_crc=bad_crc)
            self.assertEqual(tuple(cache[index] for index in (0x0F, 0x16, 0x1A, 0x1B)), (0, 1, 0xA7, 0))
            run(device.uc, 0x2AB98, skip=DIAGNOSTIC_IO)
            self.assertEqual(device.uc.mem_read(BRAKE_TEST_FLAGS, 2), flags)
            device.ble_command(bytes.fromhex("00 24 00 A0"))
            self.assertEqual(device.notifications.pop()[4 + 0x1B], 0)
        for _ in range(22):
            run(device.uc, 0x2AB98, skip=DIAGNOSTIC_IO)
        self.assertEqual(device.uc.mem_read(DIAGNOSTIC_MODE, 1), b"\x00")
        self.assertEqual(device.uc.mem_read(BRAKE_TEST_FLAGS, 2), b"\x00\x00")

    def test_combined_image_preserves_all_motor_cache_bytes_outside_diagnostic(self):
        for started in (0, 1):
            stock = Instrument()
            patched = Instrument(flash=self.candidate)
            for device in (stock, patched):
                device.uc.mem_write(STARTUP_FLAG, bytes((started,)))
            for value in (0, 1, 2, 0xFF):
                with self.subTest(started=started, value=value):
                    self.assertEqual(self.apply_brake_reply(patched, value), self.apply_brake_reply(stock, value))
                    self.assertEqual(patched.uc.mem_read(DIAGNOSTIC_MODE, 1), b"\x00")

    def test_combined_image_preserves_light_control_and_battery_assist_limits(self):
        for label, flash in (("stock", self.stock), ("candidate", self.candidate)):
            for flags, soc, expected_gear in ((0, 63, 2), (0x0400, 63, 0), (0, 5, 0)):
                with self.subTest(image=label, flags=flags, soc=soc):
                    device = Instrument(flash=flash)
                    device.uc.mem_write(0x2000321A, b"\x01")  # A valid BMS reply precedes the operation.
                    device.uc.mem_write(BMS_CACHE + 5, bytes((soc,)))
                    device.uc.mem_write(BMS_CACHE + 9, pack("<H", flags))
                    device.ble_command(bytes.fromhex("00 26 01 01"))
                    self.assertEqual(device.take_request(), assist_request(expected_gear))
                    device.receive(uart_reply(MOTOR, 0x21))
                    device.ble_command(bytes.fromhex("00 26 04 01"))
                    for target in (MOTOR, BMS):
                        expected = light_request(target, 1)
                        if target == MOTOR and expected_gear == 0:
                            expected = expected[:3] + b"\x00" + expected[4:]
                        self.assertEqual(device.take_request(), expected)
                        device.receive(uart_reply(target, 0x21))

    def test_stock_uses_cached_telemetry_after_valid_links_go_silent(self):
        motor = bytearray(31)
        motor[0x1A] = 0xA7
        battery = bytearray(18)
        battery[:2] = pack("<H", 370)
        battery[5] = 79
        device = dashboard_fixture(self.stock, ticks=310)
        for target, opcode, payload in ((MOTOR, 0x23, b"A" * 15),
                                        (MOTOR, 0x24, motor), (BMS, 0x24, battery)):
            device.query(target, opcode)
            self.assertEqual(device.take_request(), bytes((target, opcode)))
            device.receive(uart_reply(target, opcode, payload))

        initial_caches = (bytes(device.uc.mem_read(MOTOR_CACHE, 31)), bytes(device.uc.mem_read(BMS_CACHE, 18)))
        for target, timeout_bit in ((MOTOR, 2), (BMS, 1)):
            for failed in range(1, 12):
                device.query(target)
                self.assertEqual(device.take_request(), bytes((target, 0x24)))
                run(device.uc, 0x2CEFC, 0)
                self.assertEqual(device.uc.mem_read(TIMEOUT_FLAGS, 1)[0] & timeout_bit,
                                 timeout_bit if failed == 11 else 0)
        self.assertEqual(bytes(device.uc.mem_read(TIMEOUT_COUNTS, 2)), b"\x0A\x0A")
        self.assertEqual((bytes(device.uc.mem_read(MOTOR_CACHE, 31)), bytes(device.uc.mem_read(BMS_CACHE, 18))),
                         initial_caches)
        self.assertEqual(device.uc.mem_read(MOTOR_MARKER, 1), b"A")

        device.ble_command(bytes.fromhex("00 24 00 A0"))
        self.assertEqual(device.notifications.pop()[4 + 0x1A], 0xA7)
        device.ble_command(bytes.fromhex("00 24 00 B0"))
        self.assertEqual(device.notifications.pop()[4 + 5], 79)
        self.assertNotIn(0x3000, dashboard(device))

        run(device.uc, 0x2CEFC, 0)
        device.query(BMS)
        device.receive(uart_reply(BMS, payload=b"\x00"))
        self.assertEqual(device.uc.mem_read(TIMEOUT_FLAGS, 1), b"\x02")
        self.assertEqual(bytes(device.uc.mem_read(BMS_CACHE, 18)), initial_caches[1])

    def seed_live_telemetry(self, flash):
        device = dashboard_fixture(flash, ticks=50)
        motor = bytearray(31)
        motor[6:12] = pack("<HI", 15000, 4567)
        motor[0x1A] = 0xA7
        battery = bytearray(18)
        battery[:2] = pack("<H", 370)
        battery[5] = 79
        for target, command, payload in ((MOTOR, 0x22, bytes(5)), (BMS, 0x22, bytes(5)),
                                         (MOTOR, 0x23, b"A" * 15), (BMS, 0x23, b"B" * 15),
                                         (BMS, 0x24, battery), (MOTOR, 0x24, motor)):
            device.query(target, command)
            self.assertEqual(device.take_request(), bytes((target, command)))
            device.receive(uart_reply(target, command, payload))
        return device, motor, battery

    def miss_telemetry(self, device, target, count):
        for _ in range(count):
            device.query(target)
            self.assertEqual(device.take_request(), bytes((target, 0x24)))
            run(device.uc, 0x2CEFC, 0)

    def test_recovery_requires_complete_telemetry_to_clear_each_timeout(self):
        device, motor, battery = self.seed_live_telemetry(self.candidate)
        uc = device.uc
        for target, flags in ((MOTOR, 2), (BMS, 3)):
            self.miss_telemetry(device, target, 10)
            device.query(target, 0x22)
            self.assertEqual(device.take_request(), bytes((target, 0x22)))
            device.receive(uart_reply(target, 0x22, bytes(5)))
            device.query(target)
            self.assertEqual(device.take_request(), bytes((target, 0x24)))
            device.receive(uart_reply(target, payload=b"\x00"))
            self.assertEqual(uc.mem_read(TIMEOUT_FLAGS, 1)[0], flags)

            device.query(target, 0x21)
            self.assertEqual(device.take_request(), bytes((target, 0x21)))
            device.receive(uart_reply(target, 0x21))
            self.assertEqual(uc.mem_read(TIMEOUT_FLAGS, 1)[0], flags)

        self.assertEqual(uc.mem_read(MOTOR_CACHE + 6, 2), b"\x00\x00")
        self.assertEqual(uc.mem_read(MOTOR_CACHE + 8, 4), motor[8:12])
        self.assertEqual(uc.mem_read(MOTOR_MARKER, 1), b"A")
        self.assertEqual(uc.mem_read(BMS_CACHE, 18), battery)
        self.assertEqual(dashboard(device), [0x3000])

        while device.serial_output:
            run(uc, 0x2CEFC, 0)
            device.take_request()
        self.assertEqual(uc.mem_read(UART_WAITING, 1), b"\x00")
        for target, payload, remaining in ((BMS, battery, 2), (MOTOR, motor, 0)):
            device.query(target)
            self.assertEqual(device.take_request(), bytes((target, 0x24)))
            device.receive(uart_reply(target, payload=payload), bad_crc=True)
            device.query(target)
            self.assertEqual(device.take_request(), bytes((target, 0x24)))
            device.receive(uart_reply(target, payload=payload, status=0))
            self.assertEqual(uc.mem_read(TIMEOUT_FLAGS, 1)[0], remaining | (1 if target == BMS else 2))
            device.query(target)
            self.assertEqual(device.take_request(), bytes((target, 0x24)))
            device.receive(uart_reply(target, payload=payload))
            self.assertEqual(uc.mem_read(TIMEOUT_FLAGS, 1)[0], remaining)
        self.assertEqual(uc.mem_read(MOTOR_CACHE + 6, 2), motor[6:8])
        self.assertEqual(dashboard(device), [])

    def test_recovery_zeros_queued_assist_during_a_telemetry_outage(self):
        for flash, gear in ((self.candidate, 3), (self.gear4, 4)):
            with self.subTest(gear=gear):
                device, _, _ = self.seed_live_telemetry(flash)
                uc = device.uc
                uc.mem_write(LOCAL_GEAR, bytes((gear - 1,)))
                self.miss_telemetry(device, MOTOR, 10)
                device.query(MOTOR)
                self.assertEqual(device.take_request(), b"\x02\x24")
                device.ble_command(bytes.fromhex("00 26 01 01"))
                self.assertFalse(device.serial_output)
                self.assertEqual(uc.mem_read(LOCAL_GEAR, 1)[0], gear)
                run(uc, 0x2CEFC, 0)
                self.assertEqual(device.take_request(), ZERO)
                device.receive(uart_reply(MOTOR, 0x21))
                self.assertEqual(uc.mem_read(TIMEOUT_FLAGS, 1), b"\x02")

                device.ble_command(bytes.fromhex("00 26 01 01"))
                self.assertEqual(device.take_request(), ZERO)
                self.assertEqual(uc.mem_read(LOCAL_GEAR, 1), b"\x00")
                device.receive(uart_reply(MOTOR, 0x21))
                self.assertEqual(dashboard(device), [0x1000])

    def test_dashboard_polls_both_stale_links_and_keeps_assist_zero_after_recovery(self):
        device, motor, battery = self.seed_live_telemetry(self.candidate)
        uc = device.uc
        uc.mem_write(LOCAL_GEAR, b"\x03")
        request_counts = Counter()
        for _ in range(60):
            dashboard(device)
            while device.serial_output:
                request_counts[device.take_request()] += 1
                run(uc, 0x2CEFC, 0)

        self.assertEqual(uc.mem_read(TIMEOUT_FLAGS, 1), b"\x03")
        self.assertGreater(request_counts[ZERO], 0)
        self.assertEqual(uc.mem_read(LOCAL_GEAR, 1), b"\x00")

        recovered = set()
        telemetry = {MOTOR: motor, BMS: battery}
        for _ in range(12):
            dashboard(device)
            while device.serial_output:
                target, command, *_ = device.take_request()
                if command == 0x24:
                    recovered.add(target)
                    device.receive(uart_reply(target, payload=telemetry[target]))
                else:
                    device.receive(uart_reply(target, command))

        self.assertEqual(recovered, {MOTOR, BMS})
        self.assertEqual(uc.mem_read(TIMEOUT_FLAGS, 1), b"\x00")
        self.assertEqual(dashboard(device), [])
        self.assertEqual(uc.mem_read(LOCAL_GEAR, 1), b"\x00")

    def test_recovery_ble_reports_stale_targets_until_a_fresh_sample_arrives(self):
        device, motor, _ = self.seed_live_telemetry(self.candidate)
        uc = device.uc
        uc.mem_write(BLE_LINK_STATE, b"\x05")
        run(uc, 0x29EAC)
        original = device.notifications.pop()
        self.assertEqual(original, b"\x00\x86\x4F\x3A\x98\xA7")

        self.miss_telemetry(device, MOTOR, 11)
        run(uc, 0x29EAC)
        self.assertFalse(device.notifications)
        device.ble_command(bytes.fromhex("00 24 00 A0"))
        self.assertEqual(device.notifications.pop(), b"\x04\x24\x00\xA0")
        device.ble_command(bytes.fromhex("00 24 00 B0"))
        self.assertEqual(device.notifications.pop()[9], 79)

        device.query(MOTOR)
        self.assertEqual(device.take_request(), b"\x02\x24")
        device.receive(uart_reply(MOTOR, payload=motor))
        run(uc, 0x29EAC)
        self.assertEqual(device.notifications.pop(), original)
