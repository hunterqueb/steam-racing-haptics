"""Make haptic effects on the 2026 Steam Controller from racing telemetry.

The engine is game-independent. It reads Frame values (see below) and
returns raw HID output reports. A game adapter (games/) makes the
frames. A backend (controller.py) sends the reports. The engine does no
I/O.

Hard rule (conflict test, docs/findings.md): Assetto Corsa sends its own
rumble through Steam Input on the 0x80 rumble motors. Thus ABS, slip and
kerbs use only the 0x81 pulse and 0x83 tone haptics. The 0x80 motors are
used only when the config sets output.rumble_motors = true. Set the game
vibration to 0 first.
"""

import copy
import tomllib
from collections import Counter, namedtuple

from .controller import (BOTH, LEFT, LFO, PULSE, RIGHT, RUMBLE,
                         RUMBLE_RESEND_S)

# One telemetry frame, game-independent.
# slip_front and slip_rear: normalized slip of the axle. 1.0 is
# approximately the peak of grip. Values above 1 mean the tyres slide.
# susp: suspension height in m for FL, FR, RL, RR.
# gear: any integer. A change of value is a gear shift.
# slip_ratio: longitudinal slip ratio for FL, FR, RL, RR. It is more
# than 0 when a wheel turns faster than the road (drive torque).
# gas: throttle position, 0..1.
# slip_ratio and gas are optional. A game that does not give them gets
# no wheelspin effect.
Frame = namedtuple(
    "Frame", "speed_kmh abs slip_front slip_rear susp gear slip_ratio gas",
    defaults=((0.0, 0.0, 0.0, 0.0), 0.0))

RATE_HZ = 100.0

# Defaults. A TOML file can change any value (see load_config).
# Priority: the first effect in this order that is active wins. All
# effects use the same actuators, so only one effect can play at a
# time. Understeer (front) uses the left side and oversteer (rear) uses
# the right side, so you can feel which axle slides. Wheelspin uses the
# side of the driven axle: the oversteer side for rear drive, the
# understeer side for front drive, and both sides for all-wheel drive.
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
    "wheelspin": {
        "on": True,
        # Driven axle: "auto", "rear", "front" or "all". "auto" finds
        # the axle from the slip ratio under throttle (see
        # DriveDetector). Until it knows, it uses "rear".
        "drive": "auto",
        # Level: the highest slip ratio of the driven wheels. 0.1 is
        # approximately the peak of traction (traction control starts
        # near this value on a GT3 car). Full strength at "full".
        "onset": 0.10, "full": 0.40,
        # Slip ratio is not reliable at very low speed with no
        # throttle. Wheelspin needs throttle, so use these limits.
        "min_gas": 0.2, "min_speed_kmh": 5.0,
        # 640 Hz buzz with a fast 30 Hz wobble. Oversteer is 320 Hz with
        # a slow 10 Hz wobble, so you can feel the difference.
        "hz": 640, "lfo_hz": 30, "lfo_depth": 100,
        "gain_min_db": -18, "gain_max_db": 0,
    },
    "oversteer": {
        "on": True, "side": RIGHT,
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
# Wheelspin is before oversteer: wheelspin also makes the rear slip,
# and the oversteer effect would hide it.
PRIORITY = ("abs", "wheelspin", "oversteer", "understeer", "kerb", "shift")
DRIVES = ("auto", "rear", "front", "all")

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


class DriveDetector:
    """Find the driven axle from the slip ratio under throttle.

    AC telemetry does not give the drivetrain. Under throttle, only the
    driven wheels have a positive slip ratio. (GT3 lap at Suzuka, full
    throttle: rear median 0.017, front median -0.001.)
    """

    MIN_GAS = 0.5
    MIN_SPEED_KMH = 30.0
    # Mean slip ratio of an axle that has drive torque.
    MIN_SLIP = 0.01
    # An axle is driven if its slip is at least this part of the peak.
    SHARE = 0.3
    # Number of throttle frames before a decision (0.5 s at RATE_HZ).
    MIN_VOTES = 50

    def __init__(self):
        self.votes = Counter()

    def update(self, frame):
        """Add one frame. Use only frames with throttle and speed."""
        if frame.gas < self.MIN_GAS or frame.speed_kmh < self.MIN_SPEED_KMH:
            return
        sr = [min(s, SLIP_MAX) for s in frame.slip_ratio]
        front, rear = (sr[0] + sr[1]) / 2, (sr[2] + sr[3]) / 2
        peak = max(front, rear)
        if peak < self.MIN_SLIP:
            return
        f, r = front >= self.SHARE * peak, rear >= self.SHARE * peak
        self.votes["all" if f and r else "front" if f else "rear"] += 1

    @property
    def axle(self):
        """Return "rear", "front" or "all", or None if not known yet."""
        if sum(self.votes.values()) < self.MIN_VOTES:
            return None
        return self.votes.most_common(1)[0][0]


class Engine:
    """Change frames into HID reports.

    Call update() at RATE_HZ with the newest frame (or None). It returns a
    list of (report_id, fields) to send. It does no I/O.
    """

    def __init__(self, cfg):
        if cfg["wheelspin"]["drive"] not in DRIVES:
            raise ValueError(f"wheelspin.drive must be one of {DRIVES}")
        self.cfg = cfg
        self.drive = DriveDetector()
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

    def driven_axle(self):
        """Return the driven axle: "rear", "front" or "all"."""
        drive = self.cfg["wheelspin"]["drive"]
        if drive == "auto":
            return self.drive.axle or "rear"
        return drive

    def side(self, effect):
        """Return the side code for an effect."""
        if effect == "wheelspin":
            return {"rear": self.cfg["oversteer"]["side"],
                    "front": self.cfg["understeer"]["side"],
                    "all": BOTH}[self.driven_axle()]
        return self.cfg[effect]["side"]

    def _wheelspin_level(self, frame):
        w = self.cfg["wheelspin"]
        self.drive.update(frame)
        if frame.gas < w["min_gas"] or frame.speed_kmh < w["min_speed_kmh"]:
            return 0.0
        sr = frame.slip_ratio
        wheels = {"rear": sr[2:], "front": sr[:2],
                  "all": sr}[self.driven_axle()]
        return ramp(max(wheels), w["onset"], w["full"])

    def levels_for(self, frame):
        """Return {effect: level 0..1} for one frame."""
        c = self.cfg
        if frame is None:
            self.lowpass = None
            self.gear = None
            self.held = {}
            # The car can change while there is no data.
            self.drive = DriveDetector()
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
            "wheelspin": self._wheelspin_level(frame),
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
        side = self.side(effect)
        if effect == "abs":
            period_ms = (c["on_us"] + c["off_us"]) / 1000
            repeat = max(1, round(self.cfg["output"]["tone_ms"] / period_ms))
            return PULSE, (side, c["on_us"], c["off_us"], repeat)
        if effect == "shift":
            return PULSE, (side, c["on_us"], 0, 1)
        gain = round(c["gain_min_db"]
                     + (c["gain_max_db"] - c["gain_min_db"]) * level)
        return LFO, (side, gain, c["hz"], self.cfg["output"]["tone_ms"],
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
