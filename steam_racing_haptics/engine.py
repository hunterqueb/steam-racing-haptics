"""Make haptic effects on the 2026 Steam Controller from racing telemetry.

The engine is game-independent. It reads Frame values (see below) and
returns raw HID output reports. A game adapter makes the frames.

Hard rule (conflict test, FINDINGS.md): AC sends its own rumble through
Steam Input on the 0x80 rumble motors. Thus ABS, slip and kerbs use only
the 0x81 pulse and 0x83 tone haptics. The 0x80 motors are used only when
the config sets output.rumble_motors = true. Set AC vibration to 0 first.

Usage:
    python3 effects.py live [--config FILE] [--dry]
    python3 effects.py replay FILE [--speed X] [--config FILE] [--dry]
    python3 effects.py stats FILE [--config FILE]
    python3 effects.py selftest
"""

import argparse
import copy
import sys
import time
import tomllib
from collections import Counter, namedtuple

from probe import LFO, PULSE, RUMBLE, RUMBLE_RESEND_S

# One telemetry frame, game-independent.
# slip_front and slip_rear: normalized slip of the axle. 1.0 is
# approximately the peak of grip. Values above 1 mean the tyres slide.
# susp: suspension height in m for FL, FR, RL, RR.
# gear: any integer. A change of value is a gear shift.
Frame = namedtuple("Frame", "speed_kmh abs slip_front slip_rear susp gear")

RATE_HZ = 100.0

# Side codes for 0x81 and 0x83 (FINDINGS.md): 0 = both, 1 = left.
# The code for the right side only is not known yet.
BOTH, LEFT = 0, 1

# Defaults. A TOML file can change any value (see load_config).
# Priority: the first effect in this order that is active wins. All
# effects use the left actuator (no right-only code yet), so only one
# effect can play at a time.
DEFAULTS = {
    "output": {
        # Send a running effect again after this time (s).
        "resend_s": 0.040,
        # Length of each tone (ms). Longer than resend_s, so no gap.
        # It is short, so a tone stops soon if the program stops.
        "tone_ms": 60,
        # Keep an effect on for at least this time (s). This stops fast
        # on/off changes when a value is near its onset.
        "hold_s": 0.10,
        # Use the 0x80 rumble motors for kerbs. Set AC vibration to 0
        # first, because AC's rumble uses the same motors.
        "rumble_motors": False,
    },
    "abs": {
        "on": True, "side": BOTH,
        # Pulse train. The period (on + off) must divide resend_s.
        "on_us": 8000, "off_us": 12000,
    },
    "oversteer": {
        "on": True, "side": BOTH,
        # Active when rear slip is more than front slip by "onset".
        # Full strength at "full". Rear slip must be more than
        # "min_slip" (the tyres slide).
        "onset": 0.15, "full": 1.0, "min_slip": 1.0,
        # 320 Hz tone with a 10 Hz wobble.
        "hz": 320, "lfo_hz": 10, "lfo_depth": 100,
        "gain_min_db": -18, "gain_max_db": 0,
    },
    "understeer": {
        "on": True, "side": LEFT,
        "onset": 0.5, "full": 1.5, "min_slip": 1.2,
        # Steady 160 Hz tone.
        "hz": 160, "lfo_hz": 0, "lfo_depth": 0,
        "gain_min_db": -18, "gain_max_db": -3,
    },
    "kerb": {
        "on": True, "side": BOTH,
        # Kerb level: high-passed left/right suspension difference (m).
        "onset": 0.005, "full": 0.015, "cutoff_hz": 5.0,
        # Low gain, rough 80 Hz tone with a 30 Hz wobble.
        "hz": 80, "lfo_hz": 30, "lfo_depth": 100,
        "gain_min_db": -24, "gain_max_db": -12,
        # Only for output.rumble_motors = true.
        "rumble_speed": 20000,
    },
    "shift": {
        "on": True, "side": BOTH,
        # One short pulse.
        "on_us": 15000,
    },
}
PRIORITY = ("abs", "oversteer", "understeer", "kerb", "shift")

# Slip has very large values at low speed. Use no slip below this speed,
# and limit it to SLIP_MAX.
MIN_SLIP_SPEED_KMH = 15.0
SLIP_MAX = 3.0


def load_config(path=None):
    """Return DEFAULTS, with the values from a TOML file if given."""
    cfg = copy.deepcopy(DEFAULTS)
    if path:
        with open(path, "rb") as f:
            for section, values in tomllib.load(f).items():
                if section not in cfg:
                    raise ValueError(f"{path}: unknown section [{section}]")
                for key in values:
                    if key not in cfg[section]:
                        raise ValueError(f"{path}: unknown key {section}.{key}")
                cfg[section].update(values)
    return cfg


def ramp(x, onset, full):
    """Return 0 below onset, 1 above full, linear between."""
    return min(1.0, max(0.0, (x - onset) / (full - onset)))


def limit_slip(slip, speed_kmh):
    """Remove the low-speed slip values and the very large values."""
    return 0.0 if speed_kmh < MIN_SLIP_SPEED_KMH else min(slip, SLIP_MAX)


class Engine:
    """Change frames into HID reports.

    Call update() at RATE_HZ with the newest frame (or None). It returns a
    list of (report_id, fields) to send. It does no I/O.
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self.alpha = None
        self.lowpass = None
        self.gear = None
        self.shift_due = False
        self.sent = None        # (effect, level step) of the last send
        self.sent_at = -1.0
        self.rumbling = False
        self.rumble_at = 0.0
        self.levels = {}
        self.held = {}          # effect: (hold until, level)

    def _kerb_level(self, susp):
        # Kerbs hit one side of the car. Braking and bumps move both
        # sides, so use the left/right difference of each axle.
        diff = (susp[0] - susp[1], susp[2] - susp[3])
        if self.lowpass is None:
            rc = 1.0 / (6.2832 * self.cfg["kerb"]["cutoff_hz"])
            dt = 1.0 / RATE_HZ
            self.alpha = dt / (rc + dt)
            self.lowpass = list(diff)
        high = 0.0
        for i, d in enumerate(diff):
            self.lowpass[i] += self.alpha * (d - self.lowpass[i])
            high = max(high, abs(d - self.lowpass[i]))
        return high

    def levels_for(self, frame):
        """Return {effect: level 0..1} for one frame."""
        c = self.cfg
        if frame is None:
            self.lowpass = None
            self.gear = None
            self.held = {}
            return {}
        front = limit_slip(frame.slip_front, frame.speed_kmh)
        rear = limit_slip(frame.slip_rear, frame.speed_kmh)
        kerb = self._kerb_level(frame.susp)
        if self.gear is not None and frame.gear != self.gear:
            self.shift_due = True
        self.gear = frame.gear
        o, u, k = c["oversteer"], c["understeer"], c["kerb"]
        return {
            "abs": 1.0 if frame.abs else 0.0,
            "oversteer": (ramp(rear - front, o["onset"], o["full"])
                          if rear > o["min_slip"] else 0.0),
            "understeer": (ramp(front - rear, u["onset"], u["full"])
                           if front > u["min_slip"] else 0.0),
            "kerb": ramp(kerb, k["onset"], k["full"]),
            "shift": 1.0 if self.shift_due else 0.0,
        }

    def update(self, frame, now):
        """Return the reports to send now."""
        c = self.cfg
        out = []
        levels = self.levels_for(frame)
        for e, v in levels.items():
            if e == "shift":
                continue
            if v > 0:
                self.held[e] = (now + c["output"]["hold_s"], v)
            elif e in self.held and now < self.held[e][0]:
                levels[e] = self.held[e][1]
        self.levels = levels
        rumble = c["output"]["rumble_motors"]
        active = [e for e in PRIORITY if c[e]["on"] and levels.get(e, 0) > 0
                  and not (e == "kerb" and rumble)]
        if active:
            effect = active[0]
            level = levels[effect]
            # Send again when the effect or its level step changes, or
            # when the last report is about to end.
            key = (effect, round(level * 4))
            if key != self.sent or now - self.sent_at >= c["output"]["resend_s"] - 1e-6:
                out.append(self._report(effect, level))
                self.sent, self.sent_at = key, now
                if effect == "shift":
                    self.shift_due = False
        else:
            self.sent = None
        if self.shift_due and active and active[0] != "shift":
            # Do not keep an old shift for later.
            self.shift_due = False

        if rumble and c["kerb"]["on"]:
            level = levels.get("kerb", 0.0)
            if level > 0 and (not self.rumbling or now - self.rumble_at
                              >= RUMBLE_RESEND_S - 1e-6):
                speed = c["kerb"]["rumble_speed"]
                out.append((RUMBLE, (0, round(65535 * level), speed, 0,
                                     speed, 0)))
                self.rumbling, self.rumble_at = True, now
            elif level == 0 and self.rumbling:
                out.append((RUMBLE, (0, 0, 0, 0, 0, 0)))
                self.rumbling = False
        return out

    def _report(self, effect, level):
        c = self.cfg[effect]
        if effect == "abs":
            period_ms = (c["on_us"] + c["off_us"]) / 1000
            repeat = max(1, round(self.cfg["output"]["tone_ms"] / period_ms))
            return PULSE, (c["side"], c["on_us"], c["off_us"], repeat)
        if effect == "shift":
            return PULSE, (c["side"], c["on_us"], 0, 1)
        gain = round(c["gain_min_db"]
                     + (c["gain_max_db"] - c["gain_min_db"]) * level)
        return LFO, (c["side"], gain, c["hz"], self.cfg["output"]["tone_ms"],
                     c["lfo_hz"], c["lfo_depth"])


def ticks(records, rate_hz=RATE_HZ, timeout=0.25):
    """Resample (time, item) records to a fixed rate, with no sleep.

    Yield (time, item). The item is None when no record came for timeout.
    """
    if not records:
        return
    start, end = records[0][0], records[-1][0]
    i, latest, latest_t = 0, None, start
    for n in range(round((end - start) * rate_hz) + 1):
        t = start + n / rate_hz
        while i < len(records) and records[i][0] <= t + 1e-9:
            latest_t, latest = records[i]
            i += 1
        yield t, latest if t - latest_t <= timeout else None


def stats(path, cfg):
    """Run the engine on a log as fast as possible. Print a summary."""
    from adapters.assetto_corsa import ReplaySource, parse_car_info, to_frame
    src = ReplaySource(path)
    records = [(t, to_frame(parse_car_info(raw))) for t, raw in src.records]
    engine = Engine(cfg)
    n = 0
    won = Counter()
    raw = Counter()
    reports = Counter()
    abs_frames = 0
    for t, frame in ticks(records):
        n += 1
        out = engine.update(frame, t)
        abs_frames += bool(frame and frame.abs)
        for e, v in engine.levels.items():
            raw[e] += v > 0
        if engine.sent:
            won[engine.sent[0]] += 1
        for rid, _ in out:
            reports[hex(rid)] += 1
    secs = n / RATE_HZ
    print(f"{path}: {secs:.1f} s, {n} ticks, ABS flag on {abs_frames} ticks")
    print(f"{'effect':12}{'raw %':>8}{'plays %':>9}")
    for e in PRIORITY:
        print(f"{e:12}{100 * raw[e] / n:8.1f}{100 * won[e] / n:9.1f}")
    total = sum(reports.values())
    print(f"reports: {dict(reports)}, {total / secs:.1f}/s")
    return {"ticks": n, "abs_frames": abs_frames, "raw": raw, "won": won,
            "reports_per_s": total / secs}


def run(source, cfg, dry=False):
    """Read frames at RATE_HZ and send the reports to the controller."""
    from adapters.assetto_corsa import samples, to_frame
    hid = None
    if not dry:
        from probe import Hid, report_length, valve_hidraw_nodes
        nodes = [n for n in valve_hidraw_nodes()
                 if report_length(n, LFO) is not None]
        if not nodes:
            raise SystemExit("No Valve hidraw node found. "
                             "Connect the controller.")
        hid = Hid(nodes[0])
    engine = Engine(cfg)
    last_print = 0.0
    try:
        for t, sample in samples(source, RATE_HZ):
            frame = to_frame(sample) if sample else None
            for rid, fields in engine.update(frame, t):
                if hid:
                    hid.send(rid, *fields)
            if t - last_print >= 0.5:
                last_print = t
                lv = " ".join(f"{e[:4]} {v:.2f}"
                              for e, v in engine.levels.items())
                playing = engine.sent[0] if engine.sent else "-"
                print(f"{playing:10} {lv}", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        source.close()
        # Tones and pulses stop by themselves in tone_ms. Do not write
        # to the 0x80 motors unless they are in use (AC rumble uses them).
        if hid and cfg["output"]["rumble_motors"]:
            hid.stop()


def selftest():
    """Check the engine with made-up frames."""
    cfg = load_config()
    flat = (0.05, 0.05, 0.05, 0.05)

    def frame(**kw):
        base = dict(speed_kmh=100.0, abs=False, slip_front=0.3,
                    slip_rear=0.3, susp=flat, gear=3)
        base.update(kw)
        return Frame(**base)

    # Quiet car: no reports.
    e = Engine(cfg)
    assert all(not e.update(frame(), i / RATE_HZ) for i in range(50))
    # No data: no reports, no error.
    assert e.update(None, 1.0) == []
    # ABS wins over slip, and uses 0x81 pulse, not 0x80 rumble.
    e = Engine(cfg)
    out = e.update(frame(abs=True, slip_front=3.0), 0.0)
    assert out == [(PULSE, (BOTH, 8000, 12000, 3))], out
    # Sent again only after resend_s: 100 ticks of ABS give 25 reports.
    n = sum(len(e.update(frame(abs=True), i / RATE_HZ)) for i in range(1, 101))
    assert n == 25, n
    # Understeer and oversteer are different tones.
    e = Engine(cfg)
    (rid, under), = e.update(frame(slip_front=2.5, slip_rear=0.5), 0.0)
    assert rid == LFO and under[2] == 160 and under[0] == LEFT
    (rid, over), = e.update(frame(slip_front=0.5, slip_rear=2.5), 0.01)
    assert rid == LFO and over[2] == 320 and over[4] == 10
    # Low speed: very large slip values are ignored.
    e = Engine(cfg)
    assert e.update(frame(speed_kmh=5.0, slip_rear=1e10), 0.0) == []
    # Large slip at speed is limited, so the gain stays in range.
    (_, f), = Engine(cfg).update(frame(slip_rear=1e10, slip_front=0), 0.0)
    assert f[1] == cfg["oversteer"]["gain_max_db"]
    # A kerb on the left wheels plays a low tone. Pitch (both sides) does not.
    e = Engine(cfg)
    e.update(frame(), 0.0)
    assert e.update(frame(susp=(0.03, 0.03, 0.03, 0.03)), 0.01) == []
    (rid, k), = e.update(frame(susp=(0.06, 0.03, 0.03, 0.03)), 0.02)
    assert rid == LFO and k[2] == 80
    # Gear shift: one pulse.
    e = Engine(cfg)
    e.update(frame(gear=3), 0.0)
    assert e.update(frame(gear=4), 0.01) == [(PULSE, (BOTH, 15000, 0, 1))]
    assert e.update(frame(gear=4), 0.02) == []
    # No 0x80 rumble by default. With rumble_motors, kerbs use 0x80 only.
    cfg2 = load_config()
    cfg2["output"]["rumble_motors"] = True
    e = Engine(cfg2)
    e.update(frame(), 0.0)
    out = e.update(frame(susp=(0.06, 0.03, 0.03, 0.03)), 0.01)
    assert [r for r, _ in out] == [RUMBLE], out
    out = [r for i in range(50) for r in e.update(frame(), 0.02 + i / 100)]
    assert out[-1] == (RUMBLE, (0, 0, 0, 0, 0, 0)), out
    # Resample: the gap gives None.
    got = list(ticks([(0.0, "a"), (1.0, "b")], rate_hz=10))
    assert got[1][1] == "a" and got[5][1] is None and got[-1][1] == "b"
    print("selftest OK")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    live = sub.add_parser("live", help="drive with a running AC")
    replay = sub.add_parser("replay", help="play a --log file in real time")
    replay.add_argument("path")
    replay.add_argument("--speed", type=float, default=1.0)
    st = sub.add_parser("stats", help="run a --log file fast, print a summary")
    st.add_argument("path")
    for p in (live, replay, st):
        p.add_argument("--config", help="TOML file with gains and switches")
    for p in (live, replay):
        p.add_argument("--dry", action="store_true",
                       help="do not send to the controller")
    sub.add_parser("selftest", help="check the engine")
    args = parser.parse_args(argv)

    if args.mode == "selftest":
        selftest()
        return 0
    cfg = load_config(args.config)
    if args.mode == "stats":
        stats(args.path, cfg)
        return 0
    from adapters.assetto_corsa import LiveSource, ReplaySource
    if args.mode == "live":
        source = LiveSource()
    else:
        source = ReplaySource(args.path, args.speed)
    run(source, cfg, args.dry)
    return 0


if __name__ == "__main__":
    sys.exit(main())
