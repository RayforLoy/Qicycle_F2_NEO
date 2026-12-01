"""Replace the periodic speed warning with one-shot startup cues."""


CUE_PATCHES = (
    (0x33890, "F6 F7 E6 F8", "12 F0 26 FF"),  # BL 0x466E0, after buzzer initialization.
    (0x2B7A4, "35 48 00 89", "1B F0 2C B9"),  # B.W 0x46A00, skip both speed buzzer paths.
)


CUE_TAIL = (
    # Run the original initialization and play one 100 ms pulse. The byte at
    # 0x2000333D is padding between the buzzer's phase byte and repeat count.
    (0x466E0, "10 B5 E3 F7 BD F9 05 4C 01 20 20 70 64 20 78 21 01 22 BD E8 10 40 "
              "E3 F7 E1 B9 00 BF 3D 33 00 20"),
    # A normal dashboard tick can play the second cue after the first ends.
    # Mark it played before scheduling two 100 ms pulses with a 120 ms gap.
    (0x46A00, "10 B5 0A 4C 60 78 01 28 0B D1 20 7B 48 B9 00 F0 17 F8 30 B1 02 20 "
              "60 70 64 20 78 21 02 22 E3 F7 4D F8 BD E8 10 40 E4 F7 D1 BE 00 BF 3C 33 00 20"),
    # Require startup, fresh reports from both components, and the normal
    # gear command checks for OTA, motor status, battery level and BMS faults.
    (0x46A40, "13 49 08 78 01 28 21 D1 C8 78 F8 B1 88 79 E8 B1 91 F8 6D 00 10 F0 03 0F 18 D1 "
              "91 F8 78 00 A8 B9 0C 49 48 7C 01 28 11 D0 C8 7D 08 B1 FF 28 0D D1 91 F8 39 00 05 28 "
              "09 D9 B1 F8 3D 00 10 F4 80 6F 04 D1 10 F0 3D 0F 01 D1 01 20 70 47 00 20 70 47 "
              "14 32 00 20 7D 49 00 20"),
)
