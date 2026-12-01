"""Exercise the original bootloader and the F2 advertising retry in Thumb."""

import unittest
from binascii import crc32
from struct import pack, pack_into

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R2

from inspect_boot_image import APP_BASE, PAGE_SIZE, SETTINGS_CRC_END, SETTINGS_PAGES, inspect_image
from simulation.machine import STOP, cpu, read_flash, run


PRIMARY, BACKUP = SETTINGS_PAGES
APP_SIZE = 0x20644
STOCK_APP_CRC = 0xD8F8F485
CANDIDATE_APP_CRC = 0xDEBCD94E
SETTINGS_RAM = 0x20007054
SETTINGS_BACKUP_POINTER = 0x20005818
SETTINGS_COPY = 0x1B8
APP_CRC_OFFSET = 0x1C

PATCH_ADDRESS = 0x288AA
STOCK_INSTRUCTIONS = bytes.fromhex("05 46 0D B1 28 46 5C E7")
CANDIDATE_INSTRUCTIONS = bytes.fromhex("08 28 10 D0 00 B1 5C E7")
ADV_CONTEXT = 0x200057F8
STARTED = 0x20003214
AIRCR = 0xE000ED0C
SYSRESETREQ = 0x05FA0004
TICK = 0x2B88C


def with_candidate_code(flash):
    if flash[PATCH_ADDRESS:PATCH_ADDRESS + len(STOCK_INSTRUCTIONS)] != STOCK_INSTRUCTIONS:
        raise ValueError("baseline does not contain the F2 advertising handler")
    result = bytearray(flash)
    result[PATCH_ADDRESS:PATCH_ADDRESS + len(CANDIDATE_INSTRUCTIONS)] = CANDIDATE_INSTRUCTIONS
    return result


def refresh_settings_crc(image, page):
    pack_into("<I", image, page, crc32(image[page + 4:page + SETTINGS_CRC_END]))


def candidate_image(flash):
    image = with_candidate_code(flash)
    application_crc = crc32(image[APP_BASE:APP_BASE + APP_SIZE])
    for page in SETTINGS_PAGES:
        pack_into("<I", image, page + APP_CRC_OFFSET, application_crc)
        refresh_settings_crc(image, page)
    return image


def result(emulator, routine, *args):
    run(emulator, routine, *args, instruction_limit=20_000_000)
    return emulator.reg_read(UC_ARM_REG_R0)


def select_settings(flash):
    emulator = cpu(bytes(flash))
    emulator.mem_write(SETTINGS_BACKUP_POINTER, pack("<I", BACKUP))
    selected = []
    copy_sources = {0xF4F34: PRIMARY, 0xF4F46: BACKUP}

    def storage_boundary(uc, address, size, data):
        if address in (0xF4B34, 0xF4F74):
            # The full settings routine runs, with storage initialization and writes stubbed.
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif address in copy_sources:
            selected.append(copy_sources[address])

    hook = emulator.hook_add(UC_HOOK_CODE, storage_boundary, begin=0xF4B34, end=0xF4F74)
    try:
        if result(emulator, 0xF4EE8, 0) != 0:
            raise AssertionError("bootloader did not finish loading its settings")
    finally:
        emulator.hook_del(hook)
    return selected, result(emulator, 0xF48DC, 1)


def advertising_trace(flash, configure_results, start_results, *, initialized=True, subscribed=False, ticks=45):
    emulator = cpu(bytes(flash))
    if initialized:
        emulator.mem_write(ADV_CONTEXT, b"\x01")
        emulator.mem_write(ADV_CONTEXT + 8, b"\x01")
        emulator.mem_write(ADV_CONTEXT + 0x54, b"\xff")
    emulator.mem_map(AIRCR & ~0xFFF, 0x1000)
    configure_results = iter(configure_results)
    start_results = iter(start_results)
    trace = []
    tick = 0
    reset = False

    def softdevice_boundary(uc, address, size, data):
        if address == 0x288A8:
            if uc.reg_read(UC_ARM_REG_R2) != ADV_CONTEXT + 0x3C:
                raise AssertionError("app called advertising configuration with unexpected parameters")
            status = next(configure_results)
            name = "configure"
            if status == 0:
                uc.mem_write(ADV_CONTEXT + 0x54, b"\x00")
        elif address == 0x288BA:
            status = next(start_results)
            name = "start"
        else:
            return
        trace.append((tick, name, status))
        uc.reg_write(UC_ARM_REG_R0, status)
        uc.reg_write(UC_ARM_REG_PC, (address + size) | 1)

    def observe_error(uc, address, size, data):
        trace.append((tick, "app_error", uc.reg_read(UC_ARM_REG_R0)))

    def observe_reset(uc, access, address, size, value, data):
        nonlocal reset
        trace.append((tick, "reset", value))
        reset = True
        # The core would reset here. Leaving at the harness sentinel ends this boot.
        uc.reg_write(UC_ARM_REG_PC, STOP | 1)
        uc.emu_stop()

    emulator.hook_add(UC_HOOK_CODE, softdevice_boundary, begin=0x288A8, end=0x288BA)
    emulator.hook_add(UC_HOOK_CODE, observe_error, begin=0x27B40, end=0x27B40)
    emulator.hook_add(UC_HOOK_MEM_WRITE, observe_reset, begin=AIRCR, end=AIRCR + 3)
    hardware_calls = (0x2C718, 0x2BBD4, 0x3303C, 0x29934, 0x3217C, 0x2CFC8, 0x32890)
    for tick in range(1, ticks + 1):
        if subscribed and tick == 16:
            run(emulator, 0x2AD38)
            if emulator.mem_read(STARTED, 1) != b"\x01":
                raise AssertionError("subscription callback did not initialize the app")
        run(emulator, TICK, 0, 0, skip=hardware_calls)
        if reset:
            break
    return trace


class BootloaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stock = read_flash()
        cls.candidate = candidate_image(cls.stock)

    def test_original_and_candidate_application_crc(self):
        for image, expected_crc in ((self.stock, STOCK_APP_CRC), (self.candidate, CANDIDATE_APP_CRC)):
            with self.subTest(crc=hex(expected_crc)):
                emulator = cpu(bytes(image))
                self.assertEqual(result(emulator, 0xF4910), APP_BASE)
                self.assertEqual(result(emulator, 0xF381C, APP_BASE, APP_SIZE, 0), expected_crc)
                for address in SETTINGS_PAGES:
                    self.assertEqual(result(emulator, 0xF3858, address), 1)
                    emulator.mem_write(SETTINGS_RAM, bytes(image[address:address + SETTINGS_COPY]))
                    self.assertEqual(result(emulator, 0xF48DC, 1), 1)

    def test_application_crc_covers_payload_but_not_the_following_byte(self):
        for address, expected in ((APP_BASE + APP_SIZE - 1, 0), (APP_BASE + APP_SIZE, 1)):
            with self.subTest(address=hex(address)):
                image = bytearray(self.stock)
                image[address] ^= 1
                self.assertEqual(select_settings(image), ([PRIMARY], expected))

    def test_candidate_requires_both_setting_pages_and_allows_valid_backup(self):
        code_only = with_candidate_code(self.stock)
        primary_only = bytearray(self.candidate)
        primary_only[BACKUP:PRIMARY] = self.stock[BACKUP:PRIMARY]
        invalid_primary = bytearray(self.candidate)
        invalid_primary[PRIMARY] ^= 1
        for image, address, valid in (
            (code_only, PRIMARY, False),
            (primary_only, BACKUP, False),
            (invalid_primary, BACKUP, True),
            (self.candidate, PRIMARY, True),
        ):
            with self.subTest(selected=hex(address), app_valid=valid):
                self.assertEqual(select_settings(image), ([address], int(valid)))
                report = inspect_image(image)
                self.assertEqual(report["selected_settings_address"], address)
                self.assertEqual(report["application"]["valid_bank_0_crc"], valid)

    def test_corrupted_backup_falls_back_to_primary_and_two_bad_pages_reject_app(self):
        image = bytearray(self.stock)
        image[BACKUP] ^= 1
        self.assertEqual(select_settings(image), ([PRIMARY], 1))
        self.assertEqual(inspect_image(image)["selected_settings_address"], PRIMARY)
        image[PRIMARY] ^= 1
        self.assertEqual(select_settings(image), ([], 0))
        self.assertIsNone(inspect_image(image)["application"])

    def test_settings_crc_and_page_comparison_have_distinct_ranges(self):
        for offset, expected_address in ((0x57, BACKUP), (0x58, PRIMARY), (0x5C, BACKUP), (0x15B, BACKUP), (0x15C, PRIMARY)):
            with self.subTest(offset=hex(offset)):
                image = bytearray(self.stock)
                image[PRIMARY + offset] ^= 1
                emulator = cpu(bytes(image))
                self.assertEqual(result(emulator, 0xF3858, PRIMARY), int(offset >= SETTINGS_CRC_END))
                refresh_settings_crc(image, PRIMARY)
                self.assertEqual(select_settings(image), ([expected_address], 1))
                self.assertEqual(inspect_image(image)["selected_settings_address"], expected_address)

    def test_candidate_changes_exactly_three_pages_and_original_pages_restore_it(self):
        changed = [
            address for address in range(0, len(self.stock), PAGE_SIZE)
            if self.stock[address:address + PAGE_SIZE] != self.candidate[address:address + PAGE_SIZE]
        ]
        self.assertEqual(changed, [0x28000, BACKUP, PRIMARY])
        rollback = bytearray(self.candidate)
        for address in changed:
            rollback[address:address + PAGE_SIZE] = self.stock[address:address + PAGE_SIZE]
        self.assertEqual(rollback, self.stock)


class AdvertisingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stock = read_flash()
        cls.candidate = candidate_image(cls.stock)

    def test_stock_duplicate_configuration_causes_reset_before_subscription(self):
        self.assertEqual(advertising_trace(self.stock, [0, 8], [0]), [
            (15, "configure", 0), (15, "start", 0), (30, "configure", 8),
            (30, "app_error", 8), (30, "reset", SYSRESETREQ),
        ])

    def test_stock_subscription_prevents_duplicate_configuration(self):
        self.assertEqual(advertising_trace(self.stock, [0], [0], subscribed=True, ticks=30), [
            (15, "configure", 0), (15, "start", 0),
        ])

    def test_candidate_stays_running_and_retries_configuration(self):
        self.assertEqual(advertising_trace(self.candidate, [0, 8, 0], [0, 0]), [
            (15, "configure", 0), (15, "start", 0),
            (30, "configure", 8), (45, "configure", 0), (45, "start", 0),
        ])

    def test_candidate_preserves_other_configuration_error_paths(self):
        for error in (4, 7, 12):
            with self.subTest(error=error):
                self.assertEqual(advertising_trace(self.candidate, [error], []), [
                    (15, "configure", error), (15, "app_error", error), (15, "reset", SYSRESETREQ),
                ])

    def test_candidate_preserves_invalid_state_from_start_and_uninitialized_context(self):
        self.assertEqual(advertising_trace(self.candidate, [0], [8]), [
            (15, "configure", 0), (15, "start", 8), (15, "app_error", 8), (15, "reset", SYSRESETREQ),
        ])
        self.assertEqual(advertising_trace(self.candidate, [], [], initialized=False), [
            (15, "app_error", 8), (15, "reset", SYSRESETREQ),
        ])
