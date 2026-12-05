"""Check the effects engine with made-up frames."""

import unittest

from steam_racing_haptics.controller import BOTH, LEFT, LFO, PULSE, RUMBLE
from steam_racing_haptics.engine import (RATE_HZ, Engine, Frame, load_config,
                                         ticks)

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

    def test_ticks_gap_gives_none(self):
        got = list(ticks([(0.0, "a"), (1.0, "b")], rate_hz=10))
        self.assertEqual((got[1][1], got[5][1], got[-1][1]), ("a", None, "b"))


if __name__ == "__main__":
    unittest.main()
