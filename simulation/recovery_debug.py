"""Typed BLE service operations on the existing F2 business characteristic."""


DEBUG_PATCHES = ((0x39DEC, "00 1F 80 B2", "0C F0 60 BE"),)  # B.W 0x46AB0 after CRC validation.

DEBUG_TAIL = (
    (0x46AB0,
     # Preserve the original unsupported-opcode response for other commands.
     "12 98 8D 28 04 D0 17 98 04 38 80 B2 F3 F7 98 B9 17 98 70 B5 84 B0 06 46 "
     "00 23 05 2E 6D D3 3D 4C 25 78 8D F8 00 50 01 23 00 2D 05 D0 01 2D "
     "29 D0 02 2D 43 D0 02 20 64 E0 "
     # 00 reads link status, readiness, local gear/lamp and OTA state.
     "05 2E 5E D1 FF F7 A8 FF 8D F8 04 00 01 20 8D F8 01 00 33 4C 00 21 A0 79 00 B1 01 21 E0 78 00 B1 02 31 "
     "8D F8 02 10 94 F8 6D 00 10 F0 03 00 8D F8 03 00 94 F8 78 00 8D F8 07 00 2A 4C 20 78 8D F8 05 00 "
     "60 78 8D F8 06 00 08 23 35 E0 "
     # 01 sets the two lamp requests and updates the same local state as a button.
     "06 2E 38 D1 65 78 01 2D 35 D8 22 48 90 F8 78 00 70 BB EB F7 B1 FA 58 B3 28 46 EA F7 6D FD 1F 49 "
     "0D 70 4D 70 28 46 F4 F7 C5 F8 28 46 F4 F7 3A F9 8D F8 01 50 02 23 19 E0 "
     # 02 reads the RTC, replies in the same field order as the stock 82 write.
     "05 2E 1C D1 02 A8 EB F7 47 FA A8 B1 9D F8 0D 00 90 B1 9D F8 0B 10 79 B1 9D F8 0E 10 8D F8 01 10 "
     "8D F8 02 00 9D F8 0C 00 8D F8 03 00 02 98 00 BA 01 90 08 23 "
     # Use the stock business notification, then finish the receive transaction.
     "01 20 06 E0 05 20 01 23 03 E0 04 20 31 1F 18 BF 01 23 8D 21 6A 46 F2 F7 35 FB 04 B0 BD E8 70 40 "
     "F3 F7 1E B9 D6 5B 00 20 14 32 00 20 35 34 00 20 E1 31 00 20"),
)
