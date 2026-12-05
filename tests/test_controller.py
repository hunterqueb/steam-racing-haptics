"""Check the report layouts and the HID descriptor parser."""

import struct
import unittest

from steam_racing_haptics.controller import (BOTH, COMMAND, FORMATS, LEFT,
                                             LFO, PULSE, RIGHT, RUMBLE,
                                             SCRIPT, SWEEP, pack)
from steam_racing_haptics.linux_hidraw import parse_report_lengths


class ControllerTest(unittest.TestCase):

    def test_descriptor_lengths(self):
        # Report ID 0x80, size 8, count 9, Output. Then ID 0x01,
        # 8 x 64 Feature.
        desc = bytes([0x85, 0x80, 0x75, 0x08, 0x95, 0x09, 0x91, 0x02,
                      0x85, 0x01, 0x95, 0x40, 0xB1, 0x02])
        self.assertEqual(parse_report_lengths(desc),
                         {("output", 0x80): 9, ("feature", 0x01): 64})

    def test_report_sizes(self):
        # Sizes include the ID byte. They match the descriptor lengths
        # in docs/findings.md.
        sizes = {RUMBLE: 10, PULSE: 8, LFO: 10, SWEEP: 9, COMMAND: 4,
                 SCRIPT: 4}
        for rid, size in sizes.items():
            self.assertEqual(struct.calcsize(FORMATS[rid]), size, hex(rid))

    def test_side_codes(self):
        # Same as Linux hid-steam for the 2026 controller.
        self.assertEqual((RIGHT, LEFT, BOTH), (0, 1, 2))

    def test_pack(self):
        self.assertEqual(pack(RUMBLE, (0, 0, 0x1234, -1, 0, 0)).hex(),
                         "800000003412ff000000")
        # Pad to the descriptor length (0x81 is 7 bytes, data is 7).
        self.assertEqual(len(pack(PULSE, (0, 1, 2, 3), length=9)), 10)


if __name__ == "__main__":
    unittest.main()
