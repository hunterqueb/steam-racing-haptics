"""Check the effects engine with made-up frames."""

import unittest

from steam_racing_haptics.controller import (BOTH, LEFT, LFO, PULSE, RIGHT,
                                             RUMBLE)
from steam_racing_haptics.engine import (RATE_HZ, DriveDetector, Engine,
                                         Frame, load_config, ticks)

FLAT = (0.05, 0.05, 0.05, 0.05)


def frame(**kw):
    base = dict(speed_kmh=100.0, abs=False, slip_front=0.3, slip_rear=0.3,
                susp=FLAT, gear=3)
    base.update(kw)
    return Frame(**base)


class EngineTest(unittest.TestCase):

    def setUp(self):
        self.cfg = load_config()

    def test_quiet_car_and_no_data_send_nothing(self):
        e = Engine(self.cfg)
        self.assertTrue(all(not e.update(frame(), i / RATE_HZ)
                            for i in range(50)))
        self.assertEqual(e.update(None, 1.0), [])

    def test_abs_wins_and_uses_pulse(self):
        e = Engine(self.cfg)
        out = e.update(frame(abs=True, slip_front=3.0), 0.0)
        self.assertEqual(out, [(PULSE, (BOTH, 8000, 12000, 3))])
        # Sent again only after resend_s: 100 ticks give 25 reports.
        n = sum(len(e.update(frame(abs=True), i / RATE_HZ))
                for i in range(1, 101))
        self.assertEqual(n, 25)

    def test_understeer_and_oversteer_are_different_tones(self):
        e = Engine(self.cfg)
        (rid, under), = e.update(frame(slip_front=2.5, slip_rear=0.5), 0.0)
        self.assertEqual((rid, under[2], under[0]), (LFO, 160, LEFT))
        (rid, over), = e.update(frame(slip_front=0.5, slip_rear=2.5), 0.01)
        self.assertEqual((rid, over[2], over[4]), (LFO, 320, 10))

    def test_slip_limits(self):
        # Low speed: very large slip values are ignored.
        e = Engine(self.cfg)
        self.assertEqual(e.update(frame(speed_kmh=5.0, slip_rear=1e10), 0.0),
                         [])
        # Large slip at speed is limited, so the gain stays in range.
        (_, f), = Engine(self.cfg).update(
            frame(slip_rear=1e10, slip_front=0), 0.0)
        self.assertEqual(f[1], self.cfg["oversteer"]["gain_max_db"])

    def test_kerb_on_one_side_only(self):
        e = Engine(self.cfg)
        e.update(frame(), 0.0)
        # Pitch (both sides move) gives no kerb.
        self.assertEqual(e.update(frame(susp=(0.03,) * 4), 0.01), [])
        (rid, k), = e.update(frame(susp=(0.06, 0.03, 0.03, 0.03)), 0.02)
        self.assertEqual((rid, k[2]), (LFO, 80))

    def test_gear_shift_is_one_pulse(self):
        e = Engine(self.cfg)
        e.update(frame(gear=3), 0.0)
        self.assertEqual(e.update(frame(gear=4), 0.01),
                         [(PULSE, (BOTH, 15000, 0, 1))])
        self.assertEqual(e.update(frame(gear=4), 0.02), [])

    def test_rumble_motors_only_when_set(self):
        self.cfg["output"]["rumble_motors"] = True
        e = Engine(self.cfg)
        e.update(frame(), 0.0)
        out = e.update(frame(susp=(0.06, 0.03, 0.03, 0.03)), 0.01)
        self.assertEqual([r for r, _ in out], [RUMBLE])
        out = [r for i in range(50) for r in e.update(frame(), 0.02 + i / 100)]
        self.assertEqual(out[-1], (RUMBLE, (0, 0, 0, 0, 0, 0)))

    def test_wheelspin_rear_drive_is_right_buzz(self):
        e = Engine(self.cfg)
        (rid, f), = e.update(frame(gas=1.0, slip_ratio=(0, 0, 0.5, 0.2)), 0.0)
        self.assertEqual((rid, f[0], f[1], f[2], f[4]),
                         (LFO, RIGHT, 0, 640, 30))
        self.assertGreater(f[2], self.cfg["oversteer"]["hz"])

    def test_wheelspin_needs_throttle(self):
        e = Engine(self.cfg)
        self.assertEqual(e.update(frame(gas=0.0, slip_ratio=(1, 1, 1, 1)),
                                  0.0), [])

    def test_wheelspin_wins_over_oversteer(self):
        e = Engine(self.cfg)
        (_, f), = e.update(frame(gas=1.0, slip_front=0.5, slip_rear=2.5,
                                 slip_ratio=(0, 0, 0.5, 0.5)), 0.0)
        self.assertEqual(f[2], 640)

    def test_front_drive_is_found_and_uses_left(self):
        e = Engine(self.cfg)
        # Front-drive car under throttle: front wheels have drive slip.
        fwd = frame(gas=1.0, slip_ratio=(0.02, 0.02, -0.001, -0.001))
        for i in range(DriveDetector.MIN_VOTES):
            e.update(fwd, i / RATE_HZ)
        self.assertEqual(e.driven_axle(), "front")
        (_, f), = e.update(frame(gas=1.0, slip_ratio=(0.5, 0.4, 0, 0)), 1.0)
        self.assertEqual((f[0], f[2]), (LEFT, 640))
        # Rear slip on a front-drive car is not wheelspin.
        e = Engine(self.cfg)
        e.drive.votes["front"] = DriveDetector.MIN_VOTES
        self.assertEqual(e.update(frame(gas=1.0, slip_ratio=(0, 0, 0.5, 0.5)),
                                  0.0), [])

    def test_all_wheel_drive_uses_both_sides(self):
        e = Engine(self.cfg)
        for i in range(DriveDetector.MIN_VOTES):
            e.update(frame(gas=1.0, slip_ratio=(0.02,) * 4), i / RATE_HZ)
        self.assertEqual(e.driven_axle(), "all")
        self.assertEqual(e.side("wheelspin"), BOTH)

    def test_drive_detection_resets_with_no_data(self):
        e = Engine(self.cfg)
        e.drive.votes["front"] = DriveDetector.MIN_VOTES
        e.update(None, 0.0)
        self.assertEqual(e.driven_axle(), "rear")

    def test_drive_from_config(self):
        self.cfg["wheelspin"]["drive"] = "front"
        self.assertEqual(Engine(self.cfg).side("wheelspin"), LEFT)
        self.cfg["wheelspin"]["drive"] = "fwd"
        with self.assertRaises(ValueError):
            Engine(self.cfg)

    def test_ticks_gap_gives_none(self):
        got = list(ticks([(0.0, "a"), (1.0, "b")], rate_hz=10))
        self.assertEqual((got[1][1], got[5][1], got[-1][1]), ("a", None, "b"))


if __name__ == "__main__":
    unittest.main()
