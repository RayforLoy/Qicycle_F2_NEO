"""Export the app-only F2 recovery image and verified SWD rollback pages."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from intelhex import IntelHex

from inspect_boot_image import APP_BASE, PAGE_SIZE, inspect_image
from simulation.machine import load_stock
from simulation.recovery_image import STAGING_BASE, build_candidate


def write_hex(path, regions):
    records = IntelHex()
    for address, data in regions:
        records.frombytes(data, offset=address)
    records.write_hex_file(str(path))
    readback = IntelHex(str(path))
    assert readback.addresses() == [start + offset for start, data in regions for offset in range(len(data))]
    for start, data in regions:
        assert readback.tobinarray(start=start, size=len(data)).tobytes() == data
    return readback


def valid_application(flash):
    report = inspect_image(flash)
    app = report["application"]
    if (not report["settings_pages_identical"] or not app or not app["valid_bank_0_crc"]
            or app["next_bank_base"] != STAGING_BASE or report["primary"]["bank_1"]["code"] != 0):
        raise ValueError("expected a valid F2 application and an idle staging bank")
    return app


def export(flash, output):
    stock = load_stock(flash.resolve())
    candidate = build_candidate(stock)
    app = valid_application(candidate)
    payload = candidate[APP_BASE:APP_BASE + app["size"]]
    pages = [address for address in range(0, len(stock), PAGE_SIZE)
             if candidate[address:address + PAGE_SIZE] != stock[address:address + PAGE_SIZE]]
    report = {"baseline_sha256": sha256(stock).hexdigest(), "candidate_sha256": sha256(candidate).hexdigest(),
              "application_base": f"0x{APP_BASE:X}", "application_size": app["size"],
              "application_crc32": f"{app['computed_crc32']:08X}", "application_sha256": sha256(payload).hexdigest(),
              "staging_base": f"0x{STAGING_BASE:X}", "pages": {}}

    output.mkdir(parents=True, exist_ok=False)
    (output / "application.bin").write_bytes(payload)
    write_hex(output / "application.hex", [(APP_BASE, payload)])
    image = bytearray(stock)
    for name, flash_data in (("candidate", candidate), ("rollback", stock)):
        regions = [(address, flash_data[address:address + PAGE_SIZE]) for address in pages]
        records = write_hex(output / f"{name}-pages.hex", regions)
        report["pages"][name] = {f"0x{address:X}": sha256(data).hexdigest() for address, data in regions}
        for start in pages:
            image[start:start + PAGE_SIZE] = records.tobinarray(start=start, size=PAGE_SIZE)
        assert image == flash_data
        valid_application(image)
    (output / "manifest.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return output / "manifest.json"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flash", type=Path, required=True, help="Full stock Flash backup")
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    args = parser.parse_args()
    try:
        print(export(args.flash, args.output.resolve()))
    except (OSError, ValueError) as error:
        parser.exit(1, f"Release export stopped: {error}\n")


if __name__ == "__main__":
    main()
