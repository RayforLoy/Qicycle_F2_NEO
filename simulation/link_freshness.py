"""Keep link status and assist based on complete F2 telemetry replies."""


LINK_PATCHES = (
    (0x29EBE, "00 F0 63 FA", "1C F0 73 FD"),  # BL 0x469A8, suppress stale combined notifications.
    (0x2A46E, "20 46 10 F0 40 FC", "1C F0 63 FA 00 BF"),  # BL 0x46938, honor link and gear 4 guards.
    (0x2AF5A, "D1 48 00 68", "1B F0 AD BC"),  # B.W 0x468B8, add outage to the original fault word.
    (0x2C8E4, "29 49 91 F8 90 10", "19 F0 B8 BF 00 BF"),  # B.W 0x46858, qualify telemetry timeouts.
    (0x2CA2C, "57 48 90 F8 98 00", "19 F0 60 BF 00 BF"),  # B.W 0x468F0, guard queued and immediate gear.
    (0x39924, "0F 98 A0 28", "0D F0 28 B8"),  # B.W 0x46978, check freshness for the selected target.
)


LINK_TAIL = (
    # Intersect the two stock timeout bits with the targets whose telemetry has
    # been accepted. A never-connected target keeps the original startup grace.
    (0x46838, "06 49 CA 78 91 F8 6D 00 10 F0 03 00 0A B9 20 F0 02 00 "
              "8A 79 0A B9 20 F0 01 00 70 47 14 32 00 20"),
    # Keep the stock 11-failure threshold. A 24 reply can reset it only when its
    # payload length is correct. A stale motor sample no longer reports speed.
    (0x46858, "11 4A 92 F8 91 10 24 29 1B D1 92 F8 90 10 40 B9 93 68 02 29 02 D1 25 2B 03 D0 "
              "01 E0 18 2B 00 D0 01 20 10 B5 0C 46 E6 F7 34 F8 02 2C 08 D1 FF F7 D7 FF 10 F0 02 0F "
              "03 D0 04 49 00 20 08 70 48 70 10 BD E6 F7 72 B8 00 BF F0 4A 00 20 85 49 00 20"),
    # Reuse the original missing-controller and missing-BMS fault codes and
    # zero-assist path, including losses before the boot grace period expires.
    (0x468B8, "FF F7 BE FF 90 FA A0 F1 89 0C 09 9A 0A 43 09 92 05 49 09 68 B1 F5 96 7F 01 D9 "
              "E4 F7 47 BB 08 B1 E4 F7 58 BB E4 F7 70 BB 3C 32 00 20"),
    # Zero only nonzero gears on controller 21, including requests that were
    # already queued. The lamp and shutdown bytes continue through unchanged.
    (0x468F0, "0A 2D 11 D1 20 78 02 28 0E D1 60 78 21 28 0B D1 E0 78 01 38 03 28 07 D8 08 B5 FF F7 95 FF "
              "08 B1 00 20 E0 70 BD E8 08 40 02 48 90 F8 98 00 E6 F7 88 B8 00 BF F0 4A 00 20"),
    # Keep the displayed selection at zero during an outage and retain the
    # gear 4 guard for low battery, charging, or a component fault.
    (0x46938, "20 B5 FF F7 7D FF 20 B9 04 2C 03 D1 04 49 08 78 00 B9 00 24 20 46 BD E8 20 40 F4 F7 CF B9 "
              "00 BF 35 34 00 20"),
    # Reply with the stock 04/24 error for an unavailable target only.
    (0x46978, "FF F7 5E FF 0F 99 A0 29 04 D0 10 F0 01 0F 06 D1 F2 F7 DA BF 10 F0 02 0F 01 D1 "
              "F2 F7 CA BF F2 F7 B9 BF"),
    # The combined 86 notification has no per-target validity field.
    (0x469A8, "10 B5 FF F7 45 FF 18 B9 BD E8 10 40 E3 F7 E8 BC 00 20 10 BD"),
)
