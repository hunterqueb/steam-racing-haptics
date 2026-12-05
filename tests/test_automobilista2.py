"""Check the Automobilista 2 packet decoder and the slip estimates."""

import os
import struct
import tempfile
import unittest

from steam_racing_haptics.games.automobilista2 import (
    CAR_ABS, LOG_HEADER, TELEMETRY, TELEMETRY_MAX_SIZE, Decoder,
    ReplaySource, is_telemetry, parse_telemetry)

# rev/s for each m/s of a free-rolling wheel (tyre radius 0.32 m).
K = 1 / (2 * 3.14159 * 0.32)


def packet(speed_ms=30.0, throttle=0.0, brake=0.0, steer=0.0, flags=0,
           gear=3, rps=None, lat_vel=0.0, yaw=0.0, long_acc=0.0,
           lat_acc=0.0, susp=(0.01, 0.02, 0.03, 0.04)):
    """Make a 559-byte sTelemetryData packet at known offsets."""
    b = bytearray(TELEMETRY_MAX_SIZE)
    b[10] = 0  # packet type: car physics
    b[17] = flags
    b[29] = round(brake * 255)
    b[30] = round(throttle * 255)
    struct.pack_into("<f", b, 36, speed_ms)
    struct.pack_into("<b", b, 44, round(steer * 127))
    b[45] = (6 << 4) | gear
    # pCARS gives negative rev/s when the car goes forward.
    if rps is None:
        rps = (-K * speed_ms,) * 4
    struct.pack_into("<3f", b, 64, lat_vel, 0.0, -speed_ms)
    struct.pack_into("<3f", b, 88, 0.0, yaw, 0.0)
    struct.pack_into("<3f", b, 100, lat_acc, 0.0, long_acc)
    b[140:144] = bytes((10, 0, 0, 0))
    struct.pack_into("<4f", b, 160, *rps)
    struct.pack_into("<4f", b, 312, *susp)
    return bytes(b)


def learned_decoder():
    """Return a decoder after a coast, slow corners and low-g corners."""
    d = Decoder()
    for _ in range(50):
        d(packet(speed_ms=30.0))
    for _ in range(50):
        # Slow corner: lat_vel = +1.3 m * yaw.
        d(packet(speed_ms=10.0, yaw=0.5, lat_vel=0.65, steer=0.3))
    for _ in range(50):
        # Low-g corner at 20 m/s with grip.
        d(packet(speed_ms=20.0, yaw=0.1, lat_vel=0.13, steer=0.5,
                 lat_acc=2.0))
    return d


class Automobilista2Test(unittest.TestCase):

    def test_struct_prefix(self):
        # The decoded part ends after sSuspensionTravel (312 + 16).
        self.assertEqual(TELEMETRY.size, 328)

    def test_offsets(self):
        s = parse_telemetry(packet(speed_ms=50.0, throttle=1.0, brake=0.5,
                                   flags=CAR_ABS, gear=4))
        self.assertAlmostEqual(s["speed_kmh"], 180.0, places=3)
        self.assertEqual((s["gear"], s["num_gears"]), (4, 6))
        self.assertEqual(s["gas"], 1.0)
        self.assertAlmostEqual(s["brake_01"], 0.5, places=2)
        self.assertTrue(s["abs_flag"])
        self.assertEqual(s["terrain"], (10, 0, 0, 0))
        self.assertEqual(s["local_velocity"][2], -50.0)
        self.assertAlmostEqual(s["suspension_travel"][3], 0.04, places=6)

    def test_reverse_gear(self):
        self.assertEqual(parse_telemetry(packet(gear=15))["gear"], -1)

    def test_packet_filter(self):
        self.assertTrue(is_telemetry(packet()))
        self.assertTrue(is_telemetry(packet()[:556]))
        other = bytearray(packet())
        other[10] = 3
        self.assertFalse(is_telemetry(bytes(other)))
        self.assertFalse(is_telemetry(b"\1" * 1367))
        # A longer packet from a newer game version is accepted.
        self.assertTrue(is_telemetry(packet() + bytes(8)))

    def test_no_slip_before_learning(self):
        f = Decoder()(packet(rps=(-K * 40,) * 4))
        self.assertEqual(f.slip_ratio, (0.0, 0.0, 0.0, 0.0))
        self.assertEqual((f.slip_front, f.slip_rear), (0.0, 0.0))

    def test_wheelspin_slip_ratio(self):
        d = learned_decoder()
        f = d(packet(speed_ms=30.0, throttle=1.0, long_acc=4.0,
                     rps=(-K * 30, -K * 30, -K * 39, -K * 39)))
        self.assertAlmostEqual(f.slip_ratio[0], 0.0, places=2)
        self.assertAlmostEqual(f.slip_ratio[2], 0.3, places=2)
        self.assertEqual(f.gas, 1.0)
        self.assertGreater(f.slip_rear, f.slip_front)

    def test_yaw_sign_and_rear_slide(self):
        d = learned_decoder()
        self.assertEqual(d.yaw_sign, 1)
        # Grip: rear axle has no lateral velocity.
        grip = d(packet(speed_ms=30.0, yaw=0.3, lat_vel=0.39))
        self.assertLess(grip.slip_rear, 0.1)
        # Slide: the rear moves out at 4 m/s (approximately 0.13 rad).
        slide = d(packet(speed_ms=30.0, yaw=0.3, lat_vel=0.39 + 4.0))
        self.assertGreater(slide.slip_rear, 1.0)

    def test_abs_flag(self):
        d = Decoder()
        self.assertTrue(d(packet(brake=0.8, flags=CAR_ABS)).abs)
        self.assertFalse(d(packet(brake=0.8)).abs)
        # No brake: the flag is not ABS in action.
        self.assertFalse(d(packet(brake=0.0, flags=CAR_ABS)).abs)

    def test_abs_flag_that_means_abs_on(self):
        d = learned_decoder()
        for _ in range(Decoder.ABS_FLAG_IDLE_PACKETS):
            d(packet(flags=CAR_ABS))
        self.assertTrue(d.abs_flag_is_state)
        # Flag and brake, wheels roll: no ABS.
        self.assertFalse(d(packet(brake=0.8, flags=CAR_ABS)).abs)
        # Front wheels nearly lock under brake: ABS.
        locked = (-K * 30 * 0.7, -K * 30 * 0.7, -K * 30, -K * 30)
        self.assertTrue(d(packet(brake=0.8, flags=CAR_ABS, rps=locked)).abs)

    def test_replay_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "lap.bin")
            with open(path, "wb") as f:
                for i, n in enumerate((559, 556)):
                    raw = packet()[:n]
                    f.write(LOG_HEADER.pack(100.0 + i, n) + raw)
            src = ReplaySource(path)
            self.assertEqual([len(r) for _, r in src.records], [559, 556])


if __name__ == "__main__":
    unittest.main()
