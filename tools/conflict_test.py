"""Test if our raw HID haptics and AC's rumble (through Steam Input) conflict.

Run with AC running and the car on track. The script runs timed phases.
A pulse train marks the start of each phase (1 to 4 pulses = phase 1 to 4).
The script also records AC telemetry, so we can see what the car did.

    /usr/bin/python3 conflict_test.py
"""

import time

from adapters.assetto_corsa import LiveSource, parse_car_info
from probe import (Hid, LFO, PULSE, RUMBLE, RUMBLE_RESEND_S, report_length,
                   valve_hidraw_nodes)

PHASE_S = 15.0
GAP_S = 6.0

PHASES = (
    ("1 control", "Do a burnout or spin the wheels. We send nothing.",
     None),
    ("2 idle", "Stop the car. Do not touch the controls. We send a steady "
     "rumble on the LEFT motor only.", "rumble"),
    ("3 burnout + rumble", "Do a burnout. We send the same steady LEFT "
     "rumble.", "rumble"),
    ("4 burnout + tone", "Do a burnout. We send short 160 Hz tones, one "
     "each second.", "tone"),
)


def marker(hid, count):
    """Send a short pulse train: one pulse for each phase number."""
    # on_us and off_us are uint16, so each must be 65535 or less.
    hid.send(PULSE, 0, 40000, 60000, count)
    time.sleep(0.1 * count + 1.0)


def run_phase(hid, ac, effect):
    """Run one phase. Return the AC telemetry summary for the phase."""
    end = time.monotonic() + PHASE_S
    next_rumble = next_tone = 0.0
    packets = 0
    max_rpm = max_rear_slip = 0.0
    while time.monotonic() < end:
        now = time.monotonic()
        if effect == "rumble" and now >= next_rumble:
            hid.send(RUMBLE, 0, 0, 30000, 0, 0, 0)
            next_rumble = now + RUMBLE_RESEND_S
        if effect == "tone" and now >= next_tone:
            hid.send(LFO, 2, 0, 160, 300, 0, 0)
            next_tone = now + 1.0
        raw = ac.poll()
        if raw is not None:
            s = parse_car_info(raw)
            packets += 1
            max_rpm = max(max_rpm, s["engine_rpm"])
            # Limit the slip ratio: it is very large near 0 km/h.
            max_rear_slip = max(max_rear_slip,
                                min(5.0, max(map(abs, s["slip_ratio"][2:]))))
        time.sleep(0.005)
    hid.stop()
    return {"ac_samples": packets, "max_rpm": round(max_rpm),
            "max_rear_slip_ratio": round(max_rear_slip, 2)}


def main():
    nodes = [n for n in valve_hidraw_nodes()
             if report_length(n, RUMBLE) is not None]
    if not nodes:
        raise SystemExit("No Valve hidraw node found. Connect the controller.")
    hid = Hid(nodes[0])
    ac = LiveSource()
    for name, todo, _ in PHASES:
        print(f"Phase {name}: {todo}")
    input("\nGet in the car on track. Press Enter, then go to the game "
          "(10 s) ...")
    time.sleep(10)
    try:
        for i, (name, todo, effect) in enumerate(PHASES, 1):
            marker(hid, i)
            print(f"Phase {name}: {run_phase(hid, ac, effect)}", flush=True)
            time.sleep(GAP_S)
    finally:
        hid.stop()
        ac.close()
    print("Done. Answer the questions in the thread.")


if __name__ == "__main__":
    main()
