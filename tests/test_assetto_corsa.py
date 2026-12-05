"""Check the Assetto Corsa packet decoder."""

import struct
import unittest

from steam_racing_haptics.games.assetto_corsa import (
    CAR_INFO, HANDSHAKE_RESPONSE, HANDSHAKER, SCALAR_FIELDS, TAIL_FIELDS,
    WHEEL_FIELDS, parse_car_info, parse_handshake_response, to_frame)


def car_info_packet():
    n_values = len(SCALAR_FIELDS) + 4 * len(WHEEL_FIELDS) + len(TAIL_FIELDS)
    values = [b"a", 328, 100.0, 62.0, 27.0,
              True, True, False, True, False, False,
              1.0, -0.5, 0.25, 1000, 2000, 3000, 4,
              0.5, 0.75, 0.0, 6500.0, -0.1, 3, 0.3]
    values += [float(i) for i in range(n_values - len(values))]
    return CAR_INFO.pack(*values)


class AssettoCorsaTest(unittest.TestCase):

    def test_struct_sizes(self):
        self.assertEqual(HANDSHAKER.size, 12)
        self.assertEqual(HANDSHAKE_RESPONSE.size, 408)
        self.assertEqual(CAR_INFO.size, 328)

    def test_car_info_offsets(self):
        # Offsets from acs.pdb: isAbsInAction at 21, gear at 76,
        # slipRatio at 132, carCoordinates at 316.
        packet = car_info_packet()
        self.assertEqual(packet[21], 1)
        self.assertEqual(struct.unpack_from("<i", packet, 76)[0], 3)
        sample = parse_car_info(packet)
        self.assertIs(sample["abs_in_action"], True)
        self.assertEqual(sample["gear"], 3)
        self.assertEqual(struct.unpack_from("<4f", packet, 132),
                         sample["slip_ratio"])
        self.assertEqual(struct.unpack_from("<f", packet, 316)[0],
                         sample["car_x"])

    def test_to_frame(self):
        f = to_frame(car_info_packet())
        self.assertEqual((f.speed_kmh, f.abs, f.gear, f.gas),
                         (100.0, True, 3, 0.5))
        self.assertEqual(f.slip_ratio, parse_car_info(car_info_packet())
                         ["slip_ratio"])

    def test_handshake_names(self):
        resp = HANDSHAKE_RESPONSE.pack(
            "ks_mazda_mx5%x".encode("utf-16-le"), b"", 1, 1,
            "magione".encode("utf-16-le"), b"")
        info = parse_handshake_response(resp)
        self.assertEqual((info["car"], info["track"]),
                         ("ks_mazda_mx5", "magione"))


if __name__ == "__main__":
    unittest.main()
