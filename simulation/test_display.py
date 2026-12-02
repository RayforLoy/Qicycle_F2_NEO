"""Stock Thumb display and GATT regressions with modeled external devices."""

import unittest
from binascii import crc_hqx
from struct import pack

from unicorn import UC_HOOK_CODE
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
from simulation.machine import RAM, SOURCE, cpu, initialize_ram, read_flash, run
from simulation.recovery_image import build_candidate


_SERVICE = RAM + 0x20000
_EVENT = _SERVICE + 0x100
_STAGED_RECORD = _SERVICE + 0x200
_BUSINESS_VALUE = 0x41
_BUSINESS_CCCD = 0x42
_DISPATCH_GATT_WRITE = 0x37F44
_LCD_INITIALIZE = 0x3303C
_KEY_INITIALIZE = 0x29934
_FRAMEBUFFER = 0x20006108
_FRAME_SIZE = 128 * 160 * 2
_RTC_TICKS = 0x40024504
_DISPLAY_ACTIVE = 0x20003270
_DISPLAY_AWAKE = 0x20003438
_IDLE_TICKS = 0x20003222
_MOTOR_SPEED = 0x20004985
_MOTOR_POWER_STATE = 0x20004995
_STARTUP_FLAG = 0x20003214
_DIAGNOSTIC_FLAG = 0x20003208
_FACTORY_MODE = 0x20003361
_PURE_COLOR_ACTIVE = 0x20003209
_BACKLIGHT_REQUEST = 0x200031E3
_DISPLAY_UNITS = 0x20003434
_CONFIG = 0x200031B8
_UNIT_SETTING = 0x200031B6
_FDS_SETTINGS = 0xF008
_P1_OUTSET = 0x50000808
_P1_OUTCLR = 0x5000080C


class _DisplayFixture:
    def __init__(self, flash=None):
        self.uc = cpu(flash)
        initialize_ram(self.uc)
        self.uc.mem_map(0x40024000, 0x1000)
        self.uc.mem_map(0x50000000, 0x1000)
        run(self.uc, 0x390F0)
        self.uc.mem_write(0x200032D2, pack('<H', 20))

        service = bytearray(0x28)
        service[0x14:0x1A] = pack('<HHH', _BUSINESS_VALUE, 0, _BUSINESS_CCCD)
        service[0x24:0x28] = pack('<I', 0x39625)
        self.uc.mem_write(_SERVICE, bytes(service))

        self.notifications = []
        self.lcd_commands = []
        self.deferred_settings = []
        self.writes = []
        self.rtc_operations = []
        self.rtc_data = b''
        boundaries = {
            0x3A424: self.notify,
            0x3C7F2: self.lcd_command,
            0x34E4C: self.no_operation,
            0x31698: self.no_operation,
            0x27DF4: self.no_operation,
            0x27BC0: self.defer,
            0x30FC4: self.fds_record_missing,
            0x38D50: self.fds_write,
            0x3B934: self.rtc_read,
            0x3B9B4: self.rtc_write,
        }
        for address, callback in boundaries.items():
            self.uc.hook_add(UC_HOOK_CODE, callback, begin=address, end=address)

    def gatt_write(self, handle, payload):
        event = bytes(6) + pack('<H', handle) + bytes(8) + pack('<H', len(payload)) + payload
        self.uc.mem_write(_EVENT, event)
        run(self.uc, _DISPATCH_GATT_WRITE, _SERVICE, _EVENT, instruction_limit=4_000_000)

    def subscribe(self, enabled=True):
        self.gatt_write(_BUSINESS_CCCD, pack('<H', enabled))

    def request(self, request, *, corrupt=False):
        self.notifications.clear()
        crc = crc_hqx(request, 0xFFFF) ^ int(corrupt)
        raw = request + pack('>H', crc)
        escaped = raw.replace(b'\xdb', b'\xdb\xdd').replace(b'\xc0', b'\xdb\xdc') + b'\xc0'
        self.gatt_write(_BUSINESS_VALUE, escaped)
        for _ in range(10):
            if not self.byte(0x200032E1):
                break
            run(self.uc, 0x34580, 0)
        if self.byte(0x200032E1):
            raise RuntimeError('BLE transmit queue did not drain')
        wire = b''.join(data for _, data in self.notifications)
        return list(decode_frames(wire, 'ble'))

    def byte(self, address):
        return self.uc.mem_read(address, 1)[0]

    def notify(self, uc, address, size, data):
        channel, pointer, count = (uc.reg_read(reg) for reg in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
        self.notifications.append((channel, bytes(uc.mem_read(pointer, count))))
        self.complete(uc)

    def lcd_command(self, uc, address, size, data):
        self.lcd_commands.append(uc.reg_read(UC_ARM_REG_R0))
        self.complete(uc)

    def defer(self, uc, address, size, data):
        pointer, count, callback = (uc.reg_read(reg) for reg in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
        self.deferred_settings.append((callback & ~1, bytes(uc.mem_read(pointer, count))))
        self.complete(uc)

    def fds_record_missing(self, uc, address, size, data):
        self.complete(uc, 10)

    def fds_write(self, uc, address, size, data):
        file_id, key, pointer, count = (uc.reg_read(reg) for reg in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3))
        self.writes.append((file_id, key, bytes(uc.mem_read(pointer, count))))
        self.complete(uc)

    def rtc_write(self, uc, address, size, data):
        device, register, pointer, count = (uc.reg_read(reg) for reg in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3))
        self.rtc_data = bytes(uc.mem_read(pointer, count))
        self.rtc_operations.append(('write', device, register, self.rtc_data))
        self.complete(uc, 1)

    def rtc_read(self, uc, address, size, data):
        device, register, pointer, count = (uc.reg_read(reg) for reg in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3))
        self.rtc_operations.append(('read', device, register, count))
        uc.mem_write(pointer, self.rtc_data[:count])
        self.complete(uc, 1)

    def no_operation(self, uc, address, size, data):
        self.complete(uc)

    @staticmethod
    def complete(uc, result=0):
        uc.reg_write(UC_ARM_REG_R0, result)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))


class DisplayTests(unittest.TestCase):
    def assert_response(self, fixture, request, expected, *, corrupt=False):
        records = fixture.request(request, corrupt=corrupt)
        self.assertEqual(len(records), 1, records)
        self.assertTrue(records[0]['crc_ok'], records)
        self.assertEqual(bytes.fromhex(records[0]['body']), expected)

    def test_factory_color_fills_every_pixel_and_exits(self):
        fixture = _DisplayFixture()
        fixture.subscribe()
        uc = fixture.uc

        def draw_frame():
            run(uc, 0x2AD94, skip=(0x3B1A8,), instruction_limit=2_000_000)
            return bytes(uc.mem_read(_FRAMEBUFFER, _FRAME_SIZE))

        fixture.request(bytes.fromhex('00 60 19 01'))
        self.assertEqual(draw_frame(), bytes(_FRAME_SIZE))
        self.assert_response(fixture, bytes.fromhex('00 60 01 01'), bytes.fromhex('01 60 01'))
        self.assertEqual(fixture.byte(_FACTORY_MODE), 1)
        for index, word in enumerate((0x0000, 0xFFFF, 0xF800, 0x001F, 0x068B)):
            with self.subTest(index=index):
                self.assert_response(fixture, bytes((0, 0x60, 0x19, index)), bytes.fromhex('01 60 19'))
                self.assertEqual(fixture.byte(_PURE_COLOR_ACTIVE), 1)
                self.assertEqual(draw_frame(), pack('<H', word) * (_FRAME_SIZE // 2))
        self.assert_response(fixture, bytes.fromhex('00 60 19 ff'), bytes.fromhex('01 60 19'))
        self.assertEqual(fixture.byte(_PURE_COLOR_ACTIVE), 0)
        self.assert_response(fixture, bytes.fromhex('00 60 02'), bytes.fromhex('01 60 02'))
        self.assertEqual(fixture.byte(_FACTORY_MODE), 0)

    def test_backlight_toggles_lcd_and_persists_only_changed_values_in_range(self):
        fixture = _DisplayFixture()
        fixture.subscribe()
        uc = fixture.uc
        uc.mem_write(_DISPLAY_AWAKE, b'\x01')
        uc.mem_write(_BACKLIGHT_REQUEST, b'\x01')
        uc.mem_write(_UNIT_SETTING + 1, b'\x03')
        uc.mem_write(_CONFIG, bytes.fromhex('01 03 00 00'))

        self.assert_response(fixture, bytes.fromhex('00 80 00'), bytes.fromhex('01 80 00'))
        self.assertEqual((fixture.byte(_BACKLIGHT_REQUEST), fixture.byte(_DISPLAY_AWAKE)), (0, 0))
        self.assertEqual(uc.mem_read(_P1_OUTCLR, 4), pack('<I', 1 << 6))
        self.assertEqual(fixture.lcd_commands, [0x28, 0x10])
        self.assert_response(fixture, bytes.fromhex('00 80 00'), bytes.fromhex('01 80 00'))
        self.assertEqual((fixture.byte(_BACKLIGHT_REQUEST), fixture.byte(_DISPLAY_AWAKE)), (1, 1))
        self.assertEqual(uc.mem_read(_P1_OUTSET, 4), pack('<I', 1 << 6))
        self.assertEqual(fixture.lcd_commands[-2:], [0x11, 0x29])
        self.assertEqual(fixture.deferred_settings, [])
        self.assertEqual(uc.mem_read(_CONFIG, 4), bytes.fromhex('01 03 00 00'))

        for response_state in (0, 1):
            self.assert_response(fixture, bytes.fromhex('00 80 02'), bytes.fromhex('01 80 02'))
            self.assertEqual(fixture.byte(_BACKLIGHT_REQUEST), response_state)
        self.assertEqual(fixture.deferred_settings, [(0x2C64C, bytes.fromhex('01 02 00 00'))])
        callback, data = fixture.deferred_settings[0]
        uc.mem_write(_STAGED_RECORD, data)
        run(uc, callback, _STAGED_RECORD, len(data))
        self.assertEqual(fixture.writes, [(_FDS_SETTINGS, 1, data)])

    def test_parked_screen_can_wake_after_the_old_shutdown_threshold(self):
        stock = read_flash()
        for flash, parks_without_shutdown in ((stock, False), (build_candidate(stock), True)):
            with self.subTest(parks_without_shutdown=parks_without_shutdown):
                fixture = _DisplayFixture(flash)
                uc = fixture.uc
                uc.mem_write(_DISPLAY_AWAKE, b'\x01')
                uc.mem_write(_IDLE_TICKS, pack('<H', 149))
                skip = (0x29ABC, 0x2BAEC)
                calls = run(uc, 0x2B73C, skip=skip)
                self.assertFalse(any(address == 0x2BAEC for address, _, _ in calls))
                self.assertEqual(fixture.byte(_DISPLAY_AWAKE), 0)
                self.assertEqual(fixture.lcd_commands, [0x28, 0x10])

                uc.mem_write(_IDLE_TICKS, pack('<H', 2999))
                calls = run(uc, 0x2B73C, skip=skip)
                self.assertEqual(any(address == 0x2BAEC for address, _, _ in calls), not parks_without_shutdown)
                self.assertEqual(fixture.byte(_DISPLAY_AWAKE), 0)
                self.assertEqual(fixture.lcd_commands, [0x28, 0x10])

                if parks_without_shutdown:
                    run(uc, 0x297E4, 25, 1)  # First press of the physical + key wakes the display.
                    self.assertEqual(bytes(uc.mem_read(_IDLE_TICKS, 2)), b'\x00\x00')
                    self.assertEqual(fixture.byte(_DISPLAY_AWAKE), 1)
                    self.assertEqual(fixture.lcd_commands[-2:], [0x11, 0x29])

                    uc.mem_write(_IDLE_TICKS, pack('<H', 2999))
                    run(uc, 0x2B73C, skip=skip)
                    self.assertEqual(fixture.byte(_DISPLAY_AWAKE), 0)
                    uc.mem_write(_MOTOR_SPEED, pack('<H', 5))
                    run(uc, 0x2B73C, skip=skip)
                    self.assertEqual(bytes(uc.mem_read(_IDLE_TICKS, 2)), b'\x00\x00')
                    self.assertEqual(fixture.byte(_DISPLAY_AWAKE), 1)

                uc.reg_write(UC_ARM_REG_C1_C0_2, 0x00F00000)
                uc.mem_write(_MOTOR_POWER_STATE, b'\x02')
                calls = run(uc, 0x2AE8C, skip=(0x2BAEC,))
                self.assertEqual([address for address, _, _ in calls], [0x2BAEC])

    def test_ble_units_bad_crc_valid_writes_and_read_only_query(self):
        fixture = _DisplayFixture()
        fixture.subscribe()
        uc = fixture.uc
        uc.mem_write(_UNIT_SETTING, b'\x01')
        uc.mem_write(_CONFIG, bytes.fromhex('01 03 00 00'))
        cases = (
            (0x00, True, '08 81 00', 0),
            (0x02, False, '01 81 01', 0),
            (0x00, False, '01 81 00', 1),
            (0x02, False, '01 81 00', 1),
            (0x01, False, '01 81 01', 0),
        )
        for setting, corrupt, response, display_units in cases:
            with self.subTest(setting=setting, corrupt=corrupt, response=response):
                self.assert_response(fixture, bytes((0, 0x81, setting)), bytes.fromhex(response), corrupt=corrupt)
                self.assertEqual(fixture.byte(_DISPLAY_UNITS), display_units)
        self.assertEqual(fixture.deferred_settings, [
            (0x2C64C, bytes.fromhex('00 03 00 00')),
            (0x2C64C, bytes.fromhex('01 03 00 00')),
        ])

    def test_ble_calendar_writes_bcd_reads_back_and_ignores_corruption(self):
        fixture = _DisplayFixture()
        fixture.subscribe()
        request = bytes((0, 0x82, 26, 12, 2, 1, 23, 47, 59))
        self.assert_response(fixture, request, b'\x01\x82' + request[2:])
        self.assertEqual(fixture.rtc_operations, [
            ('write', 0x51, 2, bytes.fromhex('59 47 23 01 02 12 26')),
            ('read', 0x51, 2, 7),
        ])
        fixture.rtc_operations.clear()
        self.assert_response(fixture, request[:-1], b'\x04\x82' + request[2:-1])
        self.assert_response(fixture, request, b'\x08\x82' + request[2:], corrupt=True)
        self.assertEqual(fixture.rtc_operations, [])

    def test_local_clock_masks_flags_retries_disagreement_and_zeroes_invalid_fields(self):
        valid = bytes.fromhex('D9 C7 E3 C1 82 92 26')
        mismatch = bytes.fromhex('00 48 23 01 02 12 26')
        retry = bytes.fromhex('01 48 23 01 02 12 26')
        invalid = bytes.fromhex('59 47 29 01 02 12 26')
        cases = (
            ((valid, valid), 1, bytes((59, 47, 23, 1, 2, 12, 26))),
            ((valid, mismatch, retry, mismatch), 1, bytes((1, 48, 23, 1, 2, 12, 26))),
            ((invalid, invalid), 1, bytes(7)),
            ((None,), 0, b'\xAA' * 7),
        )
        for replies, result, clock in cases:
            with self.subTest(replies=replies):
                emulator = cpu()
                emulator.mem_write(SOURCE, b'\xAA' * 7)
                pending = iter(replies)
                calls = []

                def read(uc, _address, _size, _data):
                    device, register, dest, count = (
                        uc.reg_read(reg) for reg in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
                    )
                    calls.append((device, register, count))
                    reply = next(pending)
                    if reply is not None:
                        uc.mem_write(dest, reply)
                    _DisplayFixture.complete(uc, int(reply is not None))

                emulator.hook_add(UC_HOOK_CODE, read, begin=0x3B934, end=0x3B934)
                run(emulator, 0x32004, SOURCE)
                self.assertEqual(calls, [(0x51, 2, 7)] * len(replies))
                self.assertEqual(emulator.reg_read(UC_ARM_REG_R0), result)
                self.assertEqual(bytes(emulator.mem_read(SOURCE, 7)), clock)

    def test_device_notification_is_suppressed_without_subscription_and_fragmented(self):
        fixture = _DisplayFixture()
        request = bytes.fromhex('00 22')
        self.assertEqual(fixture.request(request), [])
        fixture.subscribe()
        records = fixture.request(request)
        self.assertEqual(len(records), 1, records)
        self.assertTrue(records[0]['crc_ok'])
        self.assertEqual(len(bytes.fromhex(records[0]['body'])), 65)
        self.assertEqual([(item['selector'], item['type_raw']) for item in records[0]['device_records']], [
            (0, 3), (0xA0, 2), (0xB0, 1),
        ])
        self.assertEqual(len(fixture.notifications), 4)
        self.assertTrue(all(channel == 4 and 0 < len(data) <= 20 for channel, data in fixture.notifications))
        fixture.subscribe(False)
        self.assertEqual(fixture.request(request), [])

    def test_waiting_startup_then_business_subscription_initializes_lcd_and_keys(self):
        fixture = _DisplayFixture()
        uc = fixture.uc

        def tick():
            calls = (_LCD_INITIALIZE, _KEY_INITIALIZE, 0x279B0, 0x32890)
            return [address for address, _, _ in run(
                uc, 0x2B88C, 0, 0, skip=(0x2C718, 0x2BBD4, 0x2CFC8, *calls),
            ) if address in calls]

        for _ in range(14):
            self.assertEqual(tick(), [])
        self.assertEqual(tick(), [0x279B0])
        self.assertEqual((fixture.byte(_STARTUP_FLAG), fixture.byte(_DISPLAY_ACTIVE)), (0, 0))
        fixture.subscribe(False)
        self.assertEqual(tick(), [])
        fixture.subscribe()
        self.assertEqual((fixture.byte(_STARTUP_FLAG), fixture.byte(_DISPLAY_ACTIVE)), (1, 0))
        self.assertEqual(tick(), [_LCD_INITIALIZE, _KEY_INITIALIZE, 0x32890])
        self.assertEqual(fixture.byte(_DISPLAY_ACTIVE), 1)
        fixture.subscribe(False)
        self.assertEqual(tick(), [])
        self.assertEqual(fixture.byte(_DISPLAY_ACTIVE), 1)

    def test_dashboard_selects_speed_charging_and_fault_presentations(self):
        speed_draw, charge_draw, fault_draw = 0x334FC, 0x32A7C, 0x32E0C
        cases = (
            (0x0000, 63, 0, (speed_draw, 25), 63),
            (0x0400, 63, 0, (charge_draw, 63), 63),
            (0x0400, 100, 0, (charge_draw, 99), 99),
            (0x0C00, 63, 0, (charge_draw, 100), 100),
            (0x0010, 63, 7, (fault_draw, 2055), 63),
        )
        for bms_flags, soc, motor_fault, expected_draw, expected_cache_soc in cases:
            with self.subTest(bms_flags=bms_flags, soc=soc, motor_fault=motor_fault):
                fixture = _DisplayFixture()
                fixture.rtc_data = bytes.fromhex('59 47 23 01 02 12 26')
                uc = fixture.uc
                uc.reg_write(UC_ARM_REG_C1_C0_2, 0x00F00000)
                motor = bytearray(31)
                motor[6:12] = pack('<HI', 2534, 8090)
                motor[0x15] = motor_fault
                battery = bytearray(18)
                battery[0:2] = pack('<H', 370)
                battery[5] = soc
                battery[9:11] = pack('<H', bms_flags)
                uc.mem_write(0x2000497F, bytes(motor))
                uc.mem_write(0x200049B1, bytes(battery))
                uc.mem_write(0x20003217, b'\x01')
                uc.mem_write(0x2000321A, b'\x01')
                draw = (speed_draw, charge_draw, fault_draw)
                calls = run(
                    uc, 0x2AE8C, skip=(0x3B1A8, 0x2B52C, 0x2CF3C, *draw),
                    instruction_limit=10_000_000,
                )
                self.assertEqual([(pc, argument) for pc, argument, _ in calls if pc in draw], [expected_draw])
                self.assertEqual(fixture.byte(0x200049B6), expected_cache_soc)

    def test_hidden_brake_sequence_uses_ticks_since_first_press(self):
        keys = (25, 24, 24, 25, 25, 25, 24, 24, 24, 24)
        for elapsed in (7999, 8000):
            with self.subTest(elapsed=elapsed):
                fixture = _DisplayFixture()
                uc = fixture.uc
                run(uc, _KEY_INITIALIZE, skip=(0x27D5C, 0x27B40, 0x27A24, 0x279F8))
                for index, key in enumerate(keys):
                    ticks = 60_000 + index * elapsed // (len(keys) - 1)
                    uc.mem_write(_RTC_TICKS, pack('<I', ticks))
                    calls = run(uc, 0x2982C, key, 1, skip=(0x333D8,))
                    expected = index == len(keys) - 1 and elapsed == 7999
                    self.assertEqual(any(address == 0x333D8 for address, _, _ in calls), expected)
                    self.assertEqual(fixture.byte(_DIAGNOSTIC_FLAG), expected)


if __name__ == '__main__':
    unittest.main()
