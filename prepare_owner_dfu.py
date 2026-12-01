"""Export the F2 DFU public-key page and its factory rollback, without programming it."""

import argparse
import json
from base64 import b64decode
from hashlib import sha256
from pathlib import Path

from inspect_boot_image import PAGE_SIZE
from prepare_f2_release import write_hex
from simulation.machine import load_stock


KEY_ADDRESS = 0xF7A88
KEY_PAGE = KEY_ADDRESS // PAGE_SIZE * PAGE_SIZE
PUBLIC_PEM_HEADER = b"-----BEGIN PUBLIC KEY-----"
PUBLIC_PEM_FOOTER = b"-----END PUBLIC KEY-----"
PUBLIC_DER_PREFIX = bytes.fromhex("3059301306072A8648CE3D020106082A8648CE3D03010703420004")
P256_PRIME = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
P256_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B


def public_point_from_pem(pem):
    lines = pem.strip().splitlines()
    if len(lines) < 3 or lines[0] != PUBLIC_PEM_HEADER or lines[-1] != PUBLIC_PEM_FOOTER:
        raise ValueError("expected a PEM-encoded P-256 public key")
    public_key = b64decode(b"".join(lines[1:-1]), validate=True)
    if len(public_key) != len(PUBLIC_DER_PREFIX) + 64 or not public_key.startswith(PUBLIC_DER_PREFIX):
        raise ValueError("expected an uncompressed P-256 SubjectPublicKeyInfo")
    point = public_key[len(PUBLIC_DER_PREFIX):]
    x = int.from_bytes(point[:32], "big")
    y = int.from_bytes(point[32:], "big")
    if max(x, y) >= P256_PRIME or (y * y - (x * x * x - 3 * x + P256_B)) % P256_PRIME:
        raise ValueError("the public point is not on P-256")
    return point[:32][::-1] + point[32:][::-1]


def export_owner_key(flash, key_file, output):
    stock = load_stock(flash.resolve())
    public_key = public_point_from_pem(key_file.read_bytes())
    factory_page = stock[KEY_PAGE:KEY_PAGE + PAGE_SIZE]
    key_offset = KEY_ADDRESS - KEY_PAGE
    if factory_page[key_offset:key_offset + 64] == public_key:
        raise ValueError("the supplied key is already the factory trust anchor")
    owner_page = factory_page[:key_offset] + public_key + factory_page[key_offset + 64:]
    output.mkdir(parents=True, exist_ok=False)
    write_hex(output / "owner-key-page.hex", [(KEY_PAGE, owner_page)])
    write_hex(output / "factory-key-page.hex", [(KEY_PAGE, factory_page)])
    report = {"address": f"0x{KEY_ADDRESS:X}", "page": f"0x{KEY_PAGE:X}",
              "owner_page_sha256": sha256(owner_page).hexdigest(),
              "factory_page_sha256": sha256(factory_page).hexdigest(),
              "owner_public_key_sha256": sha256(public_key).hexdigest()}
    manifest = output / "manifest.json"
    manifest.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flash", type=Path, required=True, help="Full stock Flash backup")
    parser.add_argument("--public-key", type=Path, required=True, help="P-256 public PEM")
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    args = parser.parse_args()
    try:
        print(export_owner_key(args.flash, args.public_key, args.output.resolve()))
    except (OSError, ValueError) as error:
        parser.exit(1, f"Key page export stopped: {error}\n")


if __name__ == "__main__":
    main()
