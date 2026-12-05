"""Haptic output reports of the 2026 Steam Controller.

The report layouts are the same on all operating systems. Only the
method that writes the bytes to the controller is different. A backend
module does that write. Each backend gives an object with:

    send(report_id, *fields)   Write one output report.
    stop()                     Stop the 0x80 rumble motors.

Backends:
    Linux     linux_hidraw (raw hidraw node, no driver necessary)
    Windows   not available yet (planned: HIDAPI or SDL3)

Report layouts come from SDL (controller_structs.h) and the Linux
"HID: steam: Add 2026 Steam Controller support" patch series. See
docs/findings.md for the test results.
"""

import struct
import sys

VALVE_VID = 0x28DE
TRITON_PIDS = {0x1302: "wired", 0x1303: "ble", 0x1304: "puck",
               0x1305: "receiver"}

RUMBLE, PULSE, COMMAND, LFO, SWEEP, SCRIPT = 0x80, 0x81, 0x82, 0x83, 0x84, 0x85
# Pack formats include the report ID byte. All fields are little-endian.
FORMATS = {
    RUMBLE: "<BBHHbHb",   # id, type, intensity, l.speed, l.gain, r.speed, r.gain
    PULSE: "<BBHHH",      # id, side, on_us, off_us, repeat_count
    COMMAND: "<BBBb",     # id, side, command, gain_db
    LFO: "<BBbHHHB",      # id, side, gain_db, freq, duration_ms, lfo_freq, lfo_depth
    SWEEP: "<BBbHHH",     # id, side, gain_db, duration_ms, start_hz, end_hz
    SCRIPT: "<BBBb",      # id, side, script_id, gain_db
}
# The firmware stops the motors after approximately 50 ms. Send again at 40 ms.
RUMBLE_RESEND_S = 0.040

# Side codes for 0x81 and 0x83. These are the values that the Linux
# hid-steam driver (v7.3, STEAM_QUIRK_IBEX) writes in report 0x81 for
# the 2026 controller: it swaps LEFT (0) and RIGHT (1) before it sends.
# Thus 0 = right, 1 = left, 2 = both. Do not use 0 for "both": the
# probe felt side 0 as "both", but it is the right actuator only.
RIGHT, LEFT, BOTH = 0, 1, 2


def pack(rid, fields, length=None):
    """Return the bytes of one output report.

    length is the report length from the HID descriptor, without the ID
    byte. If you give it, the data is padded or cut to that length.
    """
    data = struct.pack(FORMATS[rid], rid, *fields)
    if length is not None:
        data = data[:1 + length].ljust(1 + length, b"\0")
    return data


def open_controller():
    """Find the controller and return a backend object for it."""
    if sys.platform.startswith("linux"):
        from . import linux_hidraw
        return linux_hidraw.open_first()
    raise SystemExit(f"{sys.platform} is not supported yet. Only Linux "
                     "works now. Windows support is planned.")
