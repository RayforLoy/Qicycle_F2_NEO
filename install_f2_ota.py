"""Install a signed application-only Nordic DFU package on a matching QiCycle F2."""

import argparse
import asyncio
import json
import re
from binascii import crc32
from hashlib import sha256
from pathlib import Path
from struct import pack, unpack
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError

from ble_debug import SERVICE, TELEMETRY, diagnose, find_instrument, instrument_identity
from inspect_boot_image import APP_BASE
from simulation.recovery_debug import DEBUG_PATCHES


DFU_SERVICE = "0000fe59-0000-1000-8000-00805f9b34fb"
BUTTONLESS = "8ec90003-f315-4f60-9fb8-838830daea50"
CONTROL = "8ec90001-f315-4f60-9fb8-838830daea50"
DATA = "8ec90002-f315-4f60-9fb8-838830daea50"
STAGING_BASE = 0x47000


def load_package(path):
    with ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or "manifest.json" not in names:
            raise ValueError("invalid Nordic DFU package directory")
        if archive.getinfo("manifest.json").file_size > 4096:
            raise ValueError("invalid Nordic DFU manifest size")
        manifest = json.loads(archive.read("manifest.json"))["manifest"]
        if set(manifest) != {"application"}:
            raise ValueError("the F2 installer requires an application-only Nordic DFU package")
        record = manifest["application"]
        app, command = (archive.getinfo(record[key]) for key in ("bin_file", "dat_file"))
        if not 8 < app.file_size <= STAGING_BASE - APP_BASE or not 0 < command.file_size <= 256:
            raise ValueError("the package sizes do not fit the F2 bootloader")
        firmware, initializer = archive.read(app), archive.read(command)
    stack, reset = unpack("<II", firmware[:8])
    if not 0x20000000 < stack <= 0x20040000 or not reset & 1 or not APP_BASE <= reset < APP_BASE + len(firmware):
        raise ValueError("the application vector table does not match the F2 layout")
    return initializer, firmware


def boot_addresses(address):
    address = address.upper()
    if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address):
        return {address}
    next_address = (int(address.replace(":", ""), 16) + 1) % (1 << 48)
    return {address, next_address.to_bytes(6, "big").hex(":").upper()}


def factory_boot_addresses(ficr):
    if len(ficr) != 4096 or unpack("<I", ficr[0x100:0x104])[0] != 0x52840:
        raise ValueError("expected the target instrument's nRF52840 FICR backup")
    address_type, low, high = unpack("<III", ficr[0xA0:0xAC])
    address = (high & 0xFFFF) << 32 | low
    if address_type & 1:
        address |= 0xC00000000000  # Set the static random address type in the two high bits.
    return boot_addresses(address.to_bytes(6, "big").hex(":"))


async def request_dfu(device):
    reply = asyncio.Queue()
    async with BleakClient(device, services=[SERVICE, DFU_SERVICE], timeout=18,
                           winrt={"use_cached_services": False}) as client:
        await client.start_notify(TELEMETRY, lambda *_: None)
        await client.start_notify(BUTTONLESS, lambda _, data: reply.put_nowait(bytes(data)))
        await client.write_gatt_char(BUTTONLESS, b"\x01", response=True)
        result = await asyncio.wait_for(reply.get(), 6)
        if result != b"\x20\x01\x01":
            raise RuntimeError(f"the instrument rejected DFU entry with {result.hex(' ')}")
async def find_bootloader(addresses, *, timeout=20):
    def matches(device, advertisement):
        return (device.address.upper() in addresses and
                (advertisement.local_name == "DfuTarg" or DFU_SERVICE in advertisement.service_uuids))

    device = await BleakScanner.find_device_by_filter(matches, timeout=timeout)
    if device is None:
        raise RuntimeError("no DFU advertisement matched the selected F2")
    return device


def save_journal(journal, state):
    temp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=journal.parent, delete=False) as stream:
            temp = Path(stream.name)
            json.dump(state, stream, indent=2)
            stream.write("\n")
        temp.replace(journal)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class DfuTransfer:
    def __init__(self, client):
        self.client = client
        self.replies = asyncio.Queue()
        self.data = client.services.get_characteristic(DATA)
        if self.data is None or "write-without-response" not in self.data.properties:
            raise RuntimeError("the bootloader has no DFU packet characteristic")
        self.packet_size = min(120, self.data.max_write_without_response_size)

    async def initialize(self):
        await self.client.start_notify(CONTROL, lambda _, data: self.replies.put_nowait(bytes(data)))
        await self.operation(0x02, b"\x00\x00")  # Query receipt state explicitly between groups.

    async def operation(self, command, data=b"", *, response_len=0):
        await self.client.write_gatt_char(CONTROL, bytes((command,)) + data, response=True)
        response = await asyncio.wait_for(self.replies.get(), 12)
        if response[:3] != bytes((0x60, command, 1)) or len(response) != response_len + 3:
            raise RuntimeError(f"DFU command {command:02x} returned {response.hex(' ')}")
        return response[3:]

    async def select(self, kind):
        response = await self.operation(0x06, bytes((kind,)), response_len=12)
        return unpack("<III", response)

    async def create(self, kind, length):
        await self.operation(0x01, bytes((kind,)) + pack("<I", length))

    async def stream(self, source, start, end):
        for group in range(start, end, 8 * self.packet_size):
            boundary = min(end, group + 8 * self.packet_size)
            for offset in range(group, boundary, self.packet_size):
                packet = source[offset:min(boundary, offset + self.packet_size)]
                await self.client.write_gatt_char(self.data, packet, response=False)
            reported_offset, reported_crc = unpack("<II", await self.operation(0x03, response_len=8))
            if (reported_offset, reported_crc) != (boundary, crc32(source[:boundary])):
                raise RuntimeError(f"DFU CRC/offset mismatch at {boundary} bytes (reported {reported_offset})")

    async def send_application(self, command, app):
        capacity, offset, checksum = await self.select(1)
        if len(command) > capacity:
            raise RuntimeError("DFU command does not fit on the instrument")
        if not 0 < offset <= len(command) or checksum != crc32(command[:offset]):
            await self.create(1, len(command))
            offset = 0
        await self.stream(command, offset, len(command))
        await self.operation(0x04)
        print("Signed initialization object accepted.", flush=True)

        capacity, offset, checksum = await self.select(2)
        if capacity != 4096 or offset > len(app) or (offset and checksum != crc32(app[:offset])):
            raise RuntimeError("the existing application staging offset or CRC does not match the selected package")
        if offset:
            end = min(len(app), ((offset + capacity - 1) // capacity) * capacity)
            await self.stream(app, offset, end)
            await self.operation(0x04)
            offset = end
        for start in range(offset, len(app), capacity):
            end = min(start + capacity, len(app))
            await self.create(2, end - start)
            await self.stream(app, start, end)
            await self.operation(0x04)
            print(f"Verified application bytes {end}/{len(app)}", flush=True)


async def install(identity, package, journal, *, ficr=None):
    command, app = load_package(package)
    digest = sha256(package.read_bytes()).hexdigest()
    addresses = factory_boot_addresses(ficr) if ficr is not None else set()
    state = {"package_sha256": digest, "instrument": identity.hex()}
    if journal.exists():
        previous = json.loads(journal.read_text(encoding="utf-8"))
        if previous["package_sha256"] != digest or previous["instrument"] != identity.hex():
            raise ValueError("this DFU journal is for another package or instrument")
        if previous.get("completed"):
            raise ValueError("this journal already records a verified update")
        addresses.update(previous["boot_addresses"])
        state.update(previous)

    if not state.get("transferred"):
        target = None
        if journal.exists():
            try:
                target = await find_bootloader(addresses, timeout=5)
            except RuntimeError:
                pass  # The instrument may still be advertising its application.
        if target is None:
            device = await find_instrument(identity)
            addresses.update(boot_addresses(device.address))
            state["boot_addresses"] = sorted(addresses)
            save_journal(journal, state)
            await request_dfu(device)
            target = await find_bootloader(addresses)
        async with BleakClient(target, services=[DFU_SERVICE], timeout=18,
                               winrt={"use_cached_services": False}) as client:
            transfer = DfuTransfer(client)
            await transfer.initialize()
            await transfer.send_application(command, app)
            state["transferred"] = True
            save_journal(journal, state)
    # Installation is verified separately after the bootloader has copied and restarted the application.
    result = await diagnose(identity, "inspect", None)
    address, _, replacement = DEBUG_PATCHES[0]
    marker = bytes.fromhex(replacement)
    offset = address - APP_BASE
    expects_debug = app[offset:offset + len(marker)] == marker
    if ("debug" in result["status"]) != expects_debug:
        raise RuntimeError("the reconnected application does not match the package's debug service")
    state["completed"] = True
    save_journal(journal, state)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flash", type=Path, required=True, help="Original backup of the target instrument")
    parser.add_argument("--ficr", type=Path, help="FICR backup if the app uses a custom BLE address")
    parser.add_argument("--package", type=Path, required=True, help="Signed application-only Nordic DFU ZIP")
    parser.add_argument("--journal", type=Path, required=True, help="Local file for resuming this BLE transfer")
    args = parser.parse_args()
    try:
        ficr = args.ficr.read_bytes() if args.ficr else None
        result = asyncio.run(install(instrument_identity(args.flash.read_bytes()), args.package, args.journal, ficr=ficr))
    except (BadZipFile, BleakError, OSError, TimeoutError, RuntimeError, ValueError, KeyError) as error:
        parser.exit(1, f"F2 OTA stopped: {error or type(error).__name__}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
