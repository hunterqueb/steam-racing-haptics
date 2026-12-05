# steam-racing-haptics: Project Plan

Status: proof of concept. Last update: 2026-12-05.

## Goal

Use the haptic actuators of the 2026 Steam Controller to give the
feedback that a force-feedback wheel or bass shaker gives in sim racing.

- First target: Assetto Corsa (AC), on Linux, through Proton.
- Later targets: more games, and Windows.
- End state: a public release.
- Language: Python (PEP 8).

## Effect priorities

These priorities come from sim-racing tactile-feedback guides and
community discussion (see "Sources").

| Priority | Effect | Notes |
|---|---|---|
| 1 | ABS | Most useful single effect. Use a pulsed pattern. |
| 2 | Tire slip | Split front slip (understeer) and rear slip (oversteer) to different actuators. Four-corner slip is not useful on a controller. |
| 3 | Kerbs / rumble strips | Keep the gain low. |
| 4 | Gear shift | Optional. Short pulse. |
| - | Engine / RPM | Off by default. It hides the other effects. |

Each effect must feel different (frequency or pattern), not only
stronger or weaker. If ABS and slip feel the same, the user cannot
tell them apart.

## Steps

### Step 1: Hardware probe — DONE (see FINDINGS.md)

Find out what we can control and how.

- [ ] Record the kernel version. Kernel 7.3 or later has `hid-steam`
      support for the 2026 controller. For older kernels, use the DKMS
      backport.
- [ ] Find the device nodes (evdev and hidraw) for USB (0x1302),
      BLE (0x1303) and puck (0x1304).
- [ ] Test the `FF_RUMBLE` effect through evdev.
- [ ] Test the raw output reports through hidraw: 0x80 (rumble),
      0x81 (pulse), 0x82 (command), 0x83 (LFO tone).
- [ ] Record the number of actuators, and the usable frequency and
      amplitude range of each.
- [ ] Test with Steam running and with Steam closed. Record if Steam
      Input blocks or overwrites our output.
- [ ] Deliverable: `tools/probe.py` and `docs/hardware.md`.

Result: raw hidraw haptics work with Steam open or closed. No sudo and no
kernel 7.3 are necessary. Open item: the pulse code for the right side
only is not known yet. Details are in FINDINGS.md.

### Step 2: AC telemetry reader — NOT STARTED

- [ ] Set up a bridge executable in the Proton prefix that copies AC
      shared memory to `/dev/shm` (for example simd / simshmbridge).
- [ ] Write a reader for `acpmf_physics` (and `acpmf_graphics` if
      necessary).
- [ ] Make sure these fields exist and are correct: `wheelSlip[4]`,
      `abs`, `tc`, `kerbVibration`, `slipVibrations`, `absVibrations`,
      `gear`, `rpms`.
- [ ] Measure the update rate.
- [ ] Deliverable: `adapters/assetto_corsa.py` and a CSV log of one lap.

### Step 3: Effects engine — NOT STARTED

- [ ] Define a game-independent telemetry frame.
- [ ] Implement ABS, front slip, rear slip, kerbs and gear shift.
- [ ] Add a mixer with priority and per-effect gain.
- [ ] Add a TOML config file for gains and on/off switches.
- [ ] Test on track and tune.

### Step 4: Structure for release — NOT STARTED

- [ ] Keep game adapters separate from haptic backends.
- [ ] Add a backend interface for Windows later (SDL3 or HIDAPI).
- [ ] Write the README: install, udev rules, Proton bridge setup.
- [ ] Select a license.

## Open questions

- What is the pulse code for the right actuator only?
- What does the 0x80 rumble report contain (byte layout)?
- Is the latency acceptable over BLE and over the puck?

## Decisions

| Date | Decision |
|---|---|
| 2026-12-05 | Python for the proof of concept. |
| 2026-12-05 | Linux first, Assetto Corsa first. |

## Sources

- hid-steam patch for the 2026 controller:
  https://ratatoskr.run/linux-input/2026/08/17379255/t
- DKMS backport of hid-steam:
  https://github.com/JSmithRobotics/dkms-hid-steam
- SteamHapticsSinger (BSD-3, drives 2026 controller haptics):
  https://github.com/CrazyCritic89/SteamHapticsSinger
- simd / simapi (AC shared memory under Proton):
  https://spacefreak18.github.io/simapi/simd_usage
- SimHub ShakeIt guide for beginners:
  https://simxpro.com/en-us/blogs/guides/simhub-shakeit-for-beginners-tactile-feedback-that-makes-sense
- Four-corner tire slip discussion:
  https://www.overtake.gg/threads/simhub-shakeit-bass-shakers-custom-4-corner-tire-slip.198455/
