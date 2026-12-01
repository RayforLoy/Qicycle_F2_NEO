"""Check the normal assist selection and buzzer sequence in the recovery image."""

from struct import pack
from unittest import TestCase

from simulation.machine import read_flash, run
from simulation.recovery_image import build_candidate
from simulation.test_recovery_image import LOCAL_GEAR, TIMEOUT_FLAGS, dashboard_fixture
from simulation.test_vehicle import BMS, BMS_CACHE, MOTOR, MOTOR_CACHE, Instrument, assist_request, uart_reply


BUZZER_REPEATS = 0x20003340
PWM_START = 0x36AAC
PWM_STOP = 0x36B30
PWM = (PWM_START, PWM_STOP)


def pulse_trace(device, routine, *args, skip=()):
    calls = run(device.uc, routine, *args, skip=(*PWM, *skip))
    return [address for address, _, _ in calls if address in PWM]


class OperatingCueTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stock = read_flash()
        cls.image = build_candidate(cls.stock)

    def test_assist_stops_at_three_and_stock_speed_parameter_is_local(self):
        for image in (self.stock, self.image):
            device = Instrument(flash=image)
            device.uc.mem_write(LOCAL_GEAR, b"\x03")
            device.ble_command(b"\x00\x26\x01\x01")
            self.assertEqual(device.take_request(), assist_request(3))
            self.assertEqual(device.uc.mem_read(LOCAL_GEAR, 1), b"\x03")
            device.receive(uart_reply(MOTOR, 0x21))
            for requested, saved in ((10000, 15000), (25000, 25000)):
                payload = pack(">H", requested)
                device.ble_command(b"\x00\x85" + payload)
                self.assertEqual(device.notifications.pop(), b"\x01\x85" + payload)
                self.assertEqual(device.uc.mem_read(0x200031B4, 2), pack("<H", saved))
                self.assertFalse(device.serial_output)

    def test_speed_thresholds_do_not_start_or_stop_a_buzzer_in_any_gear(self):
        for gear in range(4):
            with self.subTest(gear=gear):
                device = dashboard_fixture(self.image, ticks=1)
                device.uc.mem_write(LOCAL_GEAR, bytes((gear,)))
                self.assertEqual(pulse_trace(device, 0x31698, 1), [PWM_START])
                for speed in (14999, 15000, 15001, 14999, 0xFFFF):
                    motor = bytearray(31)
                    motor[6:8] = pack("<H", speed)
                    device.query(MOTOR)
                    self.assertEqual(device.take_request(), b"\x02\x24")
                    device.receive(uart_reply(MOTOR, payload=motor))
                    self.assertEqual(pulse_trace(device, 0x2B73C, skip=(0x3852A,)), [])
                    self.assertEqual(device.read32(BUZZER_REPEATS), 10)
                    self.assertEqual(device.uc.mem_read(LOCAL_GEAR, 1), bytes((gear,)))
                    self.assertFalse(device.serial_output)
                self.assertEqual(pulse_trace(device, 0x31698, 0), [PWM_STOP])

    def test_boot_one_pulse_then_two_once_when_both_links_permit_assist(self):
        device = dashboard_fixture(self.image, ticks=1)
        uc = device.uc
        self.assertEqual(pulse_trace(device, 0x466E0, skip=(0x38610, 0x27D5C, 0x27B40)), [PWM_STOP, PWM_START])
        self.assertEqual(device.read32(BUZZER_REPEATS), 1)
        self.assertEqual(pulse_trace(device, 0x2B73C, skip=(0x3852A,)), [])
        self.assertEqual(pulse_trace(device, 0x29B9C, 0), [PWM_STOP])
        self.assertEqual(pulse_trace(device, 0x2B73C, skip=(0x3852A,)), [])

        device.query(MOTOR)
        self.assertEqual(device.take_request(), b"\x02\x24")
        device.receive(uart_reply(MOTOR, payload=bytes(31)))
        self.assertEqual(pulse_trace(device, 0x2B73C, skip=(0x3852A,)), [])
        battery = bytearray(18)
        battery[5] = 60
        device.query(BMS)
        self.assertEqual(device.take_request(), b"\x04\x24")
        device.receive(uart_reply(BMS, payload=battery))

        for address, failed, healthy in (
            (BMS_CACHE + 5, b"\x05", b"\x3C"),
            (BMS_CACHE + 9, b"\x00\x04", b"\x00\x00"),
            (BMS_CACHE + 9, b"\x10\x00", b"\x00\x00"),
            (MOTOR_CACHE + 0x15, b"\x01", b"\x00"),
            (TIMEOUT_FLAGS, b"\x01", b"\x00"),
            (TIMEOUT_FLAGS, b"\x02", b"\x00"),
            (0x2000328C, b"\x01", b"\x00"),
        ):
            with self.subTest(address=hex(address), failed=failed):
                uc.mem_write(address, failed)
                self.assertEqual(pulse_trace(device, 0x2B73C, skip=(0x3852A,)), [])
                uc.mem_write(address, healthy)

        self.assertEqual(pulse_trace(device, 0x2B73C, skip=(0x3852A,)), [PWM_START])
        self.assertEqual(device.read32(BUZZER_REPEATS), 2)
        self.assertEqual([pulse_trace(device, 0x29B9C, 0) for _ in range(3)], [[PWM_STOP], [PWM_START], [PWM_STOP]])
        uc.mem_write(TIMEOUT_FLAGS, b"\x03")
        self.assertEqual(pulse_trace(device, 0x2B73C, skip=(0x3852A,)), [])
        uc.mem_write(TIMEOUT_FLAGS, b"\x00")
        self.assertEqual(pulse_trace(device, 0x2B73C, skip=(0x3852A,)), [])
