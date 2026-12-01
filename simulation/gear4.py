"""Instrument-only changes for the experimental fourth assist level."""


GEAR4_PATCHES = (
    (0x2A42A, "03 2C 00 DD 03 24", "04 2C 00 DD 04 24"),  # Saturate short + at level 4.
    (0x2A46E, "20 46 10 F0 40 FC", "1C F0 4F F9 00 BF"),  # BL 0x46710, honor a protected zero.
    (0x2BD4C, "FF F7 68 FE", "1A F0 5E FD"),  # BL 0x4680C, save a stock-compatible level.
    (0x32FC2, "03 2C 28 D1 1D E0", "13 F0 D7 BB 00 BF"),  # B.W 0x46774, render levels 3 and 4.
)


_DIGIT = (
    "........###..",
    ".......####..",
    "......#####..",
    ".....######..",
    ".....######..",
    "....#######..",
    "...####.###..",
    "...###..###..",
    "..###...###..",
    ".####...###..",
    ".###....###..",
    "####....###..",
    "#############",
    "#############",
    "#############",
    "#############",
    "........###..",
    "........###..",
    "........###..",
    "........###..",
)


def _gear_icon():
    # Stock icons are 30 × 30 one-bit masks stored transposed relative to the LCD.
    # Use the same four corners and foreground color as the original powered levels.
    icon = bytearray.fromhex("00 01 1E 00 1E 00")
    for y in range(30):
        distance_from_edge = min(y, 29 - y)
        corner = (4, 2, 1, 1)[distance_from_edge] if distance_from_edge < 4 else 0
        row = 0
        for x in range(30):
            in_digit = 5 <= x < 25 and 8 <= y < 21 and _DIGIT[x - 5][y - 8] == "#"
            if x < corner or x >= 30 - corner or in_digit:
                row |= 1 << (31 - x)
        icon.extend(row.to_bytes(4, "big"))
    return icon.hex(" ")


GEAR4_TAIL = (
    # The UART guard sets the local level to zero before transmitting zero.
    # Keep that decision when the attempted selection was level 4.
    (0x46710, "04 2C 03 D1 03 49 08 78 00 B9 00 24 20 46 F4 F7 E9 BA 00 BF 35 34 00 20"),
    # Render level 4 through the existing level 3 drawing sequence with a new mask.
    # Values outside the five defined levels still skip drawing.
    (0x46774, "03 2C 01 D1 EC F7 44 BC 04 2C 02 D1 02 A0 EC F7 40 BC EC F7 48 BC 00 BF"),
    (0x4678C, _gear_icon()),
    # Fourth level is selected for the current session. Save level 3 on shutdown.
    (0x4680C, "04 28 08 BF 03 20 E5 F7 05 B9"),
)
