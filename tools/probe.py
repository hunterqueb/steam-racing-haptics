"""Probe the haptic outputs of the 2026 Steam Controller on Linux.

Modes:
  info      Show the kernel, driver, Steam and device state. Do not send data.
  hid       Send raw HID haptic reports (0x80 to 0x85) and record what you feel.
  ff        Send FF_RUMBLE through evdev and record what you feel.

Run it from the repository root:
  python3 -m tools.probe info
"""

import argparse
import json
import os
import platform
import signal
import subprocess
import sys
import time

from steam_racing_haptics.controller import (COMMAND, LFO, PULSE, RUMBLE,
                                             RUMBLE_RESEND_S, SCRIPT, SWEEP,
                                             TRITON_PIDS)
from steam_racing_haptics.linux_hidraw import (Hid, report_length,
                                               valve_hidraw_nodes)


# --- Device state -----------------------------------------------------------

def steam_running():
    return subprocess.run(["pgrep", "-x", "steam"], capture_output=True).returncode == 0


def info():
    try:
        import evdev
        ff = [{"path": d.path, "name": d.name,
               "vendor": "%04x" % d.info.vendor, "product": "%04x" % d.info.product}
              for d in map(evdev.InputDevice, evdev.list_devices())
              if 0x50 in d.capabilities().get(evdev.ecodes.EV_FF, [])]
    except ImportError:
        ff = "python-evdev missing"
    except PermissionError as err:
        ff = str(err)
    aliases = subprocess.run(["modinfo", "-F", "alias", "hid_steam"],
                             capture_output=True, text=True).stdout
    return {
        "kernel": platform.release(),
        "hid_steam_loaded": os.path.isdir("/sys/module/hid_steam"),
        "hid_steam_knows_2026": {"%04x" % p: ("p0000%04X" % p) in aliases
                                 for p in TRITON_PIDS},
        "steam_running": steam_running(),
        "hidraw": valve_hidraw_nodes(),
        "ff_rumble_devices": ff,
    }


# --- Recording --------------------------------------------------------------

class Recorder:
    """Ask the user what they felt and append the answers to a JSON file."""

    HELP = ("Answer: n = nothing, L/R/B = left/right/both, then strength 0-5, "
            "then notes.  Example: 'L3 buzzy, high pitch'.  s = skip, q = quit.")

    def __init__(self, path, meta):
        self.path = path
        self.data = {"meta": meta, "results": []}

    def ask(self, name, sent, error=None):
        if error:
            print("  WRITE FAILED: %s" % error)
        answer = ""
        while not answer:  # A blank answer is ambiguous. Ask again.
            answer = input("  felt? (n, or L/R/B + 0-5) > ").strip()
        if answer.lower() == "q":
            raise KeyboardInterrupt
        self.data["results"].append(
            {"test": name, "sent": sent, "error": error, "answer": answer})
        self.save()

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            json.dump(self.data, f, indent=1)


# --- Raw HID tests ----------------------------------------------------------

def rumble(hid, seconds, intensity, l_speed, l_gain, r_speed, r_gain):
    """Hold a rumble for some seconds. Then stop it."""
    sent = None
    try:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            sent = hid.send(RUMBLE, 0, intensity, l_speed, l_gain, r_speed,
                            r_gain)
            time.sleep(RUMBLE_RESEND_S)
    finally:
        hid.stop()
    return sent


def hid_tests(hid, rec):
    """Run the test list. Each test is (name, callable returning hex sent)."""
    tests = []

    # 0x80 rumble: each motor alone, a speed sweep, then intensity and gain.
    for speed in (8000, 20000, 40000, 65535):
        tests.append(("rumble left speed=%d" % speed,
                      lambda s=speed: rumble(hid, 1.0, 0, s, 0, 0, 0)))
        tests.append(("rumble right speed=%d" % speed,
                      lambda s=speed: rumble(hid, 1.0, 0, 0, 0, s, 0)))
    for intensity in (0, 16384, 65535):
        tests.append(("rumble both speed=30000 intensity=%d" % intensity,
                      lambda n=intensity: rumble(hid, 1.0, n, 30000, 0, 30000, 0)))
    # Gain is signed dB. Do not send large positive values.
    for gain in (-12, -6, 0, 2, 4):
        tests.append(("rumble both speed=30000 gain=%d" % gain,
                      lambda g=gain: rumble(hid, 1.0, 0, 30000, g, 30000, g)))

    # 0x81 pulse: find the side codes first. SDL and Linux disagree on them.
    for side in (0, 1, 2, 3):
        tests.append(("pulse side=%d on=5000us off=5000us x80" % side,
                      lambda s=side: hid.send(PULSE, s, 5000, 5000, 80)))
    for on_us, off_us in ((500, 500), (2000, 2000), (10000, 10000), (50000, 50000)):
        repeat = 800000 // (on_us + off_us)
        tests.append(("pulse side=BOTH on=%dus off=%dus x%d" % (on_us, off_us, repeat),
                      lambda a=on_us, b=off_us, r=repeat:
                      hid.send(PULSE, BOTH[0], a, b, r)))

    # 0x83 LFO tone: side codes, frequency sweep, gain sweep, modulation.
    for side in (0, 1, 2, 3):
        tests.append(("lfo side=%d 160Hz 0dB 700ms" % side,
                      lambda s=side: hid.send(LFO, s, 0, 160, 700, 0, 0)))
    for freq in (20, 40, 80, 160, 320, 640, 1000, 2000):
        tests.append(("lfo side=BOTH %dHz 0dB 700ms" % freq,
                      lambda f=freq: hid.send(LFO, BOTH[0], 0, f, 700, 0, 0)))
    for gain in (-30, -18, -12, -6, 0, 4):
        tests.append(("lfo side=BOTH 160Hz %ddB 700ms" % gain,
                      lambda g=gain: hid.send(LFO, BOTH[0], g, 160, 700, 0, 0)))
    for lfo_hz, depth in ((10, 50), (10, 100), (30, 100)):
        tests.append(("lfo side=BOTH 160Hz 0dB 1000ms lfo=%dHz depth=%d" % (lfo_hz, depth),
                      lambda l=lfo_hz, d=depth: hid.send(LFO, BOTH[0], 0, 160, 1000, l, d)))

    # 0x84 log sweep.
    tests.append(("sweep side=BOTH 0dB 1000ms 40->400Hz",
                  lambda: hid.send(SWEEP, BOTH[0], 0, 1000, 40, 400)))
    tests.append(("sweep side=BOTH 0dB 1000ms 400->40Hz",
                  lambda: hid.send(SWEEP, BOTH[0], 0, 1000, 400, 40)))

    # 0x82 command and 0x85 script: exploratory. Use low IDs only.
    for cmd in (0, 1, 2, 3):
        tests.append(("command side=BOTH command=%d 0dB" % cmd,
                      lambda c=cmd: hid.send(COMMAND, BOTH[0], c, 0)))
    for script in (0, 1, 2, 3):
        tests.append(("script side=BOTH script=%d 0dB" % script,
                      lambda s=script: hid.send(SCRIPT, BOTH[0], s, 0)))

    print(Recorder.HELP)
    for i, (name, run) in enumerate(tests, 1):
        reply = input("\n[%d/%d] %s  (Enter = run, s = skip) " % (i, len(tests), name))
        if reply.strip().lower() == "s":
            continue
        sent = error = None
        try:
            sent = run()
        except OSError as err:
            error = "%s: %s" % (type(err).__name__, err)
        rec.ask(name, sent, error)
        learn_both_side(name, rec)


# The side code that means "both". The pulse and LFO side tests can change it.
BOTH = [2]


def learn_both_side(name, rec):
    """If a side test felt like both sides, use that side code from now on."""
    answer = rec.data["results"][-1]["answer"].upper()
    if " side=" in name and "BOTH" not in name and answer.startswith("B"):
        BOTH[0] = int(name.split(" side=")[1].split()[0])
        print("  Using side=%d as BOTH from now on." % BOTH[0])


# --- evdev FF_RUMBLE test ---------------------------------------------------

def ff_tests(path, rec):
    import evdev
    from evdev import ecodes, ff
    dev = evdev.InputDevice(path)
    print("Device: %s (%s)  %04x:%04x" % (dev.name, path, dev.info.vendor, dev.info.product))
    print(Recorder.HELP)
    for strong, weak in ((0xFFFF, 0), (0, 0xFFFF), (0x8000, 0x8000), (0x2000, 0x2000)):
        name = "ff_rumble strong=%#06x weak=%#06x 1000ms" % (strong, weak)
        input("\n%s  (Enter = run) " % name)
        effect = ff.Effect(ecodes.FF_RUMBLE, -1, 0, ff.Trigger(0, 0),
                           ff.Replay(1000, 0), ff.EffectType(ff_rumble_effect=ff.Rumble(strong, weak)))
        error = None
        try:
            eid = dev.upload_effect(effect)
            dev.write(ecodes.EV_FF, eid, 1)
            time.sleep(1.1)
            dev.erase_effect(eid)
        except OSError as err:
            error = "%s: %s" % (type(err).__name__, err)
        rec.ask(name, {"strong": strong, "weak": weak, "device": dev.name}, error)


# --- Main -------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=("info", "hid", "ff"))
    ap.add_argument("--dev", help="hidraw node or evdev node to use")
    ap.add_argument("--label", default="", help="tag for the results file, e.g. steam-open")
    args = ap.parse_args()

    state = info()
    if args.mode == "info":
        return print(json.dumps(state, indent=1))

    label = args.label or ("steam-open" if state["steam_running"] else "steam-closed")
    out = "results/%s-%s-%s.json" % (args.mode, label, time.strftime("%Y%m%d-%H%M%S"))
    rec = Recorder(out, dict(state, mode=args.mode, label=label))
    # Stop the motors on Ctrl+C or kill.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))

    if args.mode == "ff":
        if not args.dev:
            sys.exit("Use --dev /dev/input/eventN. Candidates: %s" % state["ff_rumble_devices"])
        try:
            ff_tests(args.dev, rec)
        except KeyboardInterrupt:
            pass
        return print("\nSaved %s" % out)

    nodes = [n for n in state["hidraw"] if args.dev in (None, n["dev"])]
    nodes = [n for n in nodes if args.dev or report_length(n, RUMBLE) is not None] or nodes
    if not nodes:
        sys.exit("No Valve hidraw node found. Connect the controller.")
    node = nodes[0]
    print("Using %s (%s, interface %s, driver %s)" % (
        node["dev"], node["model"], node["interface"], node["driver"]))
    rec.data["meta"]["node"] = node
    hid = Hid(node)
    try:
        hid_tests(hid, rec)
    except KeyboardInterrupt:
        pass
    finally:
        hid.stop()
    print("\nSaved %s" % out)


if __name__ == "__main__":
    main()
