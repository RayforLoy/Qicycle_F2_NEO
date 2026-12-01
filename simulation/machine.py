"""Run original Thumb routines and expose their simulated peripheral boundaries."""

import os
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from struct import iter_unpack

from unicorn import Uc, UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_MCLASS, UC_MODE_THUMB
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP, UC_CPU_ARM_CORTEX_M4,
)


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FLASH = ROOT / "backups" / "f2-original-20261201-152225" / "flash.read1.bin"
FLASH_SIZE = 0x100000
RAM = 0x20000000
SOURCE = RAM + 0xF000
STACK = RAM + 0x3E000
STOP = 0xF0000
STOCK_REGIONS = (
    (0x00000, 0x26000, "37946c3f4d9f5d3122097fefc09e964f69b83cf6904246d6191c2c0817cd5baf"),
    (0x26000, 0x47000, "61b0aaeac5b9980b7667a4726ea821387db31e34323f1ae6262a92bfe38d97ca"),
    (0xF1000, 0xFE000, "0af144c43c742e2f9a294160ceef679c584e2b26e085695f8b7d20c8e9ff42e7"),
)


@lru_cache(maxsize=2)
def load_stock(path):
    flash = path.read_bytes()
    if len(flash) != FLASH_SIZE:
        raise ValueError(f"{path}: expected a full 1 MiB Flash dump")
    for start, end, digest in STOCK_REGIONS:
        if sha256(flash[start:end]).hexdigest() != digest:
            raise ValueError(f"{path}: Flash region 0x{start:05X}–0x{end - 1:05X} does not match the verified stock firmware")
    return flash


def read_flash():
    path = Path(os.environ.get("F2_SIM_IMAGE", DEFAULT_FLASH)).resolve()
    return load_stock(path)


def cpu(flash=None):
    image = read_flash() if flash is None else bytes(flash)
    if len(image) != FLASH_SIZE:
        raise ValueError("expected a full 1 MiB instruction image")
    emulator = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    emulator.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M4)
    emulator.mem_map(0, FLASH_SIZE)
    emulator.mem_write(0, image)
    emulator.mem_map(RAM, 0x40000)
    return emulator


def run(emulator, routine, *args, skip=(), instruction_limit=30_000):
    calls = []

    def intercept(uc, address, _size, _data):
        if address in skipped:
            calls.append((address, uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    registers = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
    if len(args) > len(registers):
        raise ValueError("pass up to four register arguments")
    skipped = frozenset(skip)
    hook = emulator.hook_add(UC_HOOK_CODE, intercept) if skipped else None
    try:
        emulator.reg_write(UC_ARM_REG_SP, STACK)
        emulator.reg_write(UC_ARM_REG_LR, STOP | 1)
        for register, value in zip(registers, args):
            emulator.reg_write(register, value)
        emulator.emu_start(routine | 1, STOP, count=instruction_limit)
        pc = emulator.reg_read(UC_ARM_REG_PC)
        if pc != STOP:
            raise AssertionError(f"Thumb routine 0x{routine:05X} stopped at 0x{pc:08X} before returning")
        return calls
    finally:
        if hook is not None:
            emulator.hook_del(hook)


def initialize_ram(emulator):
    """Execute the two original scatter-load records without booting peripherals."""
    table = bytes(emulator.mem_read(0x4647C, 0x20))
    for source, destination, size, routine in iter_unpack("<4I", table):
        run(emulator, routine, source, destination, size, instruction_limit=150_000)
