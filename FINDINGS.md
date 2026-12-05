# Hardware probe findings (step 1)

Date: 2026-12-04. Host: CachyOS, kernel 7.2.8. Controller: 2026 Steam
Controller, wired USB (28DE:1302).

## System state

- Kernel 7.2.8 hid-steam does not know 28DE:1302-1305. Support starts in 7.3
  (7.3.6 is in the CachyOS repos). The controller binds to hid-generic.
- Result: no evdev node for the controller and no FF_RUMBLE from the kernel.
  The only FF_RUMBLE device is Steam's virtual "X-Box 360 pad" (28DE:11FF).
- Steam's udev rules (60-steam-input.rules) give the user hidraw access
  (uaccess). Raw HID needs no sudo.
- One hidraw node: interface 0. Output reports from the descriptor
  (length without ID byte): 0x80=9, 0x81=7, 0x82=3, 0x83=9, 0x84=8, 0x85=3,
  0x86=3, 0x87-0x89=63. The 0x80-0x85 lengths match SDL's structs exactly.

## Raw HID results, Steam running (results/hid-steam-open-*.json)

Steam was running and did not block or overwrite any output report.

| Report | Felt | Not felt |
|---|---|---|
| 0x80 rumble | all: left/right motors separate, speed 8000-65535, intensity 0-65535, gain -12..+4 dB | - |
| 0x81 pulse | side 0-3, on/off 0.5-50 ms | - |
| 0x83 LFO tone | 80, 160, 320, 640, 1000 Hz; gain -30..+4 dB; LFO 10/30 Hz | 20, 40, 2000 Hz |
| 0x84 log sweep | 40->400 Hz and 400->40 Hz | - |
| 0x82 command | 1, 2 | 0, 3 |
| 0x85 script | 1, 2, 3 | 0 |

Usable tone band: approximately 80-1000 Hz (bound between 40-80 Hz and
1000-2000 Hz). Rumble must be sent again every 40 ms.

## Raw HID results, Steam closed (results/hid-steam-closed-*.json)

Same 55 tests. Same results as Steam open, with these differences:

- LFO 20 Hz and 40 Hz were felt with Steam closed, not felt with Steam open.
  One trial each, so this can be perception noise. Test again before relying
  on it. 2000 Hz was not felt in either pass.
- Side codes for 0x81 pulse: 0 = both, 1 = left, 2 = both, 3 = left. The
  right side alone was never felt. One trial each. SDL (1=L, 2=R, 3=both) and
  Linux (BOTH=2, L/R swapped) both disagree with this.
- LFO side codes 0-3 were all felt, but the side was not recorded.

Conclusion: Steam does not block or overwrite raw HID haptics, open or closed.

## Open

- How to drive the right side alone with 0x81 and 0x83.
- Perceived strength per level: answers were felt/not felt only.
- FF_RUMBLE via kernel driver: needs kernel 7.3.
