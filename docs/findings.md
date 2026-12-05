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

### Side codes: resolved (2026-12-05)

The Linux hid-steam driver (v7.3 and mainline, STEAM_QUIRK_IBEX for
28DE:1302/1303) sends report 0x81 with side 0 = right, 1 = left,
2 = both (it swaps STEAM_PAD_LEFT/RIGHT "for legacy reasons"). Our probe
agrees for 1 (left) and 2 (both). For side 0 the probe answer was
"both" (one trial). The driver uses 0 for the right actuator only, so
the probable cause is that the right pulse is felt through the shell.
The driver does not use side 3. Do not use it.

SteamHapticsSinger uses 0x83 side codes 0-4 (it adds codes 3 and 4 for
a second actuator pair). It does not confirm left/right for 0x83. Test
0x83 sides 0, 1 and 2 again and record the side.

## Open

- Confirm 0x83 side codes 0/1/2 by feel (expected: same as 0x81).
- Perceived strength per level: answers were felt/not felt only.
- FF_RUMBLE via kernel driver: needs kernel 7.3.

# Assetto Corsa telemetry findings (step 2)

Date: 2026-12-05. AC 1.16.4 (original AC, Proton), at
<Steam library>/steamapps/common/assettocorsa. Content Manager and
CSP are installed.

## Struct layouts come from acs.pdb

AC ships acs.pdb (debug symbols). `llvm-pdbutil dump --types acs.pdb`
gives the exact struct layouts.

- `SPageFilePhysics` (acpmf_physics) is 592 bytes. The last field is
  `currentMaxRpm` (int, offset 588). It has `wheelSlip[4]` (offset 56)
  and `abs` (offset 252, the ABS setting, not ABS in action).
- It does NOT have `kerbVibration`, `slipVibration`, `gVibration`,
  `absVibration`, `ABSInAction` or `TCInAction`. These fields are in
  ACC only. simapi `acdata.h` uses the ACC struct, which is larger.
- `SPageFileStatic` is 684 bytes, `SPageFileGraphic` is 304 bytes.

## UDP remote telemetry (port 9996)

AC has a built-in UDP server. A client sends `Handshaker` (3 x int32:
identifier, version, operationId). Operation ids: 0 handshake,
1 subscribe update, 3 dismiss (from community docs; to be confirmed
with the game).

- `HandshakerResponse`: 408 bytes. Names are `wchar_t[50]` (UTF-16LE).
- `RTCarInfo`: 328 bytes. Has `isAbsInAction` (offset 21),
  `isTcInAction` (22), and for each wheel `slipRatio` (132),
  `slipAngle` (100), `tyreSlip` (148), `ndSlip` (164), `load` (180),
  `suspensionHeight` (292), `wheelAngularSpeed` (84).
- No field gives kerbs. Make the kerb effect from `suspensionHeight` and
  `load` (high-pass filter) in step 3.

Why UDP and not shared memory: under Proton, shared memory needs a
bridge .exe in the game prefix (simshmbridge). UDP needs nothing, and
it has the ABS and TC in-action flags.

## Live test (Mercedes AMG GT3, Suzuka, 2 laps and burnouts)

- UDP from AC under Proton gets to native Linux on 127.0.0.1:9996. No
  setup, no bridge, no sudo. The operation ids 0, 1 and 3 are correct.
- Rate: approximately 330-360 packets/s while driving (about 220 in the
  pits). Packets come in groups: the median time between packets is
  0 ms, and the 95th and 99th percentiles are 10 ms. Thus new data comes
  at approximately 100 Hz. A 100 Hz output rate is correct.
- `isAbsInAction` works: with hard braking and front slip ratio below
  -0.15, the flag was on in 1338 of 1367 packets. `isTcInAction` was on
  in 5463 packets.
- `gear`: 0 = reverse, 1 = neutral, 2 = first gear.
- `tyreSlip` is always 0. Do not use it. Use `slipRatio`, `slipAngle`
  and `ndSlip`.
- `slipRatio` (-92 to 2302) and `ndSlip` (up to 1.2e10) have very large
  values at low speed and in burnouts. Limit them in step 3.
- `suspensionHeight`: 0.001 to 0.11 m. `load`: median 4090 N.
- Driven axle (for wheelspin): under full throttle above 20 km/h
  (Suzuka GT3 lap, 7671 samples), `slipRatio` of the rear wheels has a
  median of 0.017 (99th percentile 0.07-0.10). The front wheels have a
  median of -0.001. Thus a positive slip ratio under throttle shows the
  driven wheels. AC does not send the drivetrain.
- With `isTcInAction` on, rear `slipRatio` has a median of 0.07-0.10.
  Thus the traction limit of a GT3 tyre is near 0.1.
- At 3-15 km/h with no throttle, `slipRatio` is near 1.0 (up to 10).
  These values are not wheelspin. Use slip ratio for wheelspin only
  with throttle.
- Names in the handshake response end with "%". The reader removes it.
- Lap: 2:16.858 (first lap). The logs of this session (the second
  lap, 131.8 s, and the full session) stay on the local disk only.
  They are not in the repository.

# Conflict with AC rumble through Steam Input (tools/conflict_test.py)

Date: 2026-12-05. AC running, AC vibration at its default setting, Steam
Input active. One trial each. Answers from the driver:

| Phase | We send | AC | Result |
|---|---|---|---|
| 1 | nothing | burnout | AC rumble is felt (Steam Input sends it). |
| 2 | 0x80 left rumble, steady | car stopped | Steady for 15 s. Steam does not send rumble zeros when AC is quiet. |
| 3 | 0x80 left rumble, steady | burnout | Not steady. AC's rumble and ours use the same motors and interrupt each other. |
| 4 | 0x83 160 Hz tone, 1 per s | burnout | Tones felt clearly over AC's rumble. |

Conclusion: 0x80 rumble and AC rumble cannot be used at the same time.
The tone/pulse haptics (0x81, 0x83, 0x84) can be used with AC rumble on.
If we use 0x80, AC vibration must be set to 0.

Not tested: 0x81 pulse and 0x84 sweep during AC rumble (expected to be
the same as 0x83). The telemetry summary of this run was not saved.
