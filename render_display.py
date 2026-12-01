"""Render the known F2 boot bitmap or a raw LCD framebuffer as PNG."""

import argparse
import hashlib
import struct
from pathlib import Path

from PIL import Image


SIZE = (128, 160)
BOOT_BITMAP = 0x3DA44
FLASH_SIZE = 0x100000
APP_START, APP_END = 0x26000, 0x47000
APP_SHA256 = "61b0aaeac5b9980b7667a4726ea821387db31e34323f1ae6262a92bfe38d97ca"


def boot_bitmap(flash):
    if len(flash) != FLASH_SIZE:
        raise ValueError("expected exactly 1048576 flash bytes")
    if hashlib.sha256(flash[APP_START:APP_END]).hexdigest() != APP_SHA256:
        raise ValueError("boot bitmap offset applies to the verified F2 engineering firmware")
    width, height = struct.unpack_from("<HH", flash, BOOT_BITMAP + 2)
    if (width, height) != SIZE:
        raise ValueError(f"unexpected boot bitmap dimensions {width} x {height}")
    start = BOOT_BITMAP + 6
    length = ((width + 7) // 8) * height
    # The firmware draws set bits in black and clear bits in white at boot.
    packed_pixels = bytes(value ^ 0xFF for value in flash[start : start + length])
    bitmap = Image.frombytes("1", SIZE, packed_pixels)
    # Draw x to 128 - x, clipping x=128 and leaving column zero untouched.
    screen = Image.new("1", SIZE)
    screen.paste(bitmap.transpose(Image.Transpose.FLIP_LEFT_RIGHT), (1, 0))
    return screen


def framebuffer(raw):
    if len(raw) != SIZE[0] * SIZE[1] * 2:
        raise ValueError("expected exactly 40960 framebuffer bytes")
    rgb = bytearray()
    for (pixel,) in struct.iter_unpack(">H", raw):
        # The MCU stores the panel bytes in big-endian BGR565 order.
        red = pixel & 31
        green = (pixel >> 5) & 63
        blue = pixel >> 11
        rgb.extend(((red << 3) | (red >> 2), (green << 2) | (green >> 4), (blue << 3) | (blue >> 2)))
    return Image.frombytes("RGB", SIZE, bytes(rgb))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, choices=("flash", "framebuffer"))
    parser.add_argument("--rotate", type=int, default=0, choices=(0, 90, 180, 270), help="Counterclockwise degrees")
    parser.add_argument("input", type=Path)
    parser.add_argument("png", type=Path)
    args = parser.parse_args()
    try:
        data = args.input.read_bytes()
        image = boot_bitmap(data) if args.source == "flash" else framebuffer(data)
        if args.rotate:
            image = image.rotate(args.rotate, expand=True)
        with args.png.open("xb") as output:
            image.save(output, format="PNG")
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
