# steam-racing-haptics: Project Plan

Status: proof of concept, structured for release. Last update: 2026-12-05.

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
| 2 | Wheelspin | Slip of the driven wheels under throttle. Put it on the actuator of the driven axle. |
| 3 | Kerbs / rumble strips | Keep the gain low. |
| 4 | Gear shift | Optional. Short pulse. |
| - | Engine / RPM | Off by default. It hides the other effects. |

Each effect must feel different (frequency or pattern), not only
stronger or weaker. If ABS and slip feel the same, the user cannot
tell them apart.

## Steps

### Step 1: Hardware probe — DONE (see docs/findings.md)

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
- [x] Deliverable: `tools/probe.py` and `docs/findings.md`.

Result: raw hidraw haptics work with Steam open or closed. No sudo and no
kernel 7.3 are necessary. Side codes (from Linux hid-steam): 0 = right,
1 = left, 2 = both. Details are in docs/findings.md.

### Step 2: AC telemetry reader — DONE

Change of method: AC shared memory does not have the vibration fields
(see docs/findings.md). We use the UDP remote telemetry server of AC (port
9996) instead. It needs no bridge program in the Proton prefix.

- [x] Make sure that the fields exist. Source: acs.pdb of AC 1.16.4.
      Physics shared memory has `wheelSlip[4]` and `abs` (the ABS
      setting), but no `kerbVibration`, `slipVibration` or
      `absVibration`. Those are ACC only.
- [x] Write a reader for the UDP stream (`RTCarInfo`, 328 bytes). It
      gives `isAbsInAction`, `isTcInAction`, and slip ratio, slip angle,
      load and suspension height for each wheel.
- [x] Give samples at a fixed rate (default 100 Hz). The sample is
      None when the game sends no data.
- [x] Add a raw log mode (`--log`), a replay mode and a CSV output.
- [x] Test with the game: UDP from Proton gets to Linux with no setup.
- [x] Measure the update rate: approximately 330-360 packets/s while
      driving, sent in groups at approximately 100 Hz.
- [x] Deliverable: `steam_racing_haptics/games/assetto_corsa.py`. The
      test lap log (`results/ac-suzuka-gt3-lap.bin`, 131.8 s) is on the
      local disk only, not in git.

### Step 3: Effects engine — DONE

Constraint (conflict test, see docs/findings.md): AC's own rumble comes
through Steam Input on the same 0x80 rumble motors. When both send, our
rumble is not steady. Tones (0x83) are clear over AC's rumble.

- Put ABS, slip and kerbs on 0x81 pulse and 0x83 tone.
- Use 0x80 rumble only if the user sets AC vibration to 0. Tell the
  user this in the setup notes.

- [x] Define a game-independent telemetry frame (`engine.Frame`,
      made by `games.assetto_corsa.to_frame`).
- [x] Implement ABS, front slip, rear slip, kerbs and gear shift.
- [x] Add wheelspin, with automatic detection of the driven axle
      (2026-12-05). Feel test on track: "feels good".
- [x] Add a mixer with priority and per-effect gain.
- [x] Add a TOML config file for gains and on/off switches
      (`haptics.example.toml`).
- [x] Test against the replay lap (`steam-racing-haptics stats
      results/ac-suzuka-gt3-lap.bin`, and `python3 -m unittest`).
- [ ] Feel test at the desk: `steam-racing-haptics replay
      results/ac-suzuka-gt3-lap.bin` (AC closed).
- [x] Test on track with AC rumble on (2026-12-05). Result from the
      driver: "feels great" with the default values. No tuning yet.

Effect design (`steam_racing_haptics/engine.py`):

| Effect | Signal | Report | Feel |
|---|---|---|---|
| ABS | `isAbsInAction` | 0x81 pulse, 8 ms on, 12 ms off | 50 Hz pulse train |
| Wheelspin | highest `slipRatio` of the driven wheels, 0.10 to 0.40, throttle above 0.2, speed above 5 km/h | 0x83, 640 Hz, 30 Hz LFO, side of the driven axle | fast high buzz |
| Oversteer | rear minus front `ndSlip`, rear above 1.0 | 0x83, 320 Hz, 10 Hz LFO, right side | high wobble |
| Understeer | front minus rear `ndSlip`, front above 1.2 | 0x83, 160 Hz, steady, left side | steady buzz |
| Kerbs | high-pass (5 Hz) of the left/right suspension difference | 0x83, 80 Hz, 30 Hz LFO, -24 to -12 dB | low and rough |
| Gear shift | change of `gear` | 0x81, one 15 ms pulse | one tap |

- `ndSlip` is 0 below 15 km/h and is limited to 3.
- Side codes: 0 = right, 1 = left, 2 = both. Understeer is left,
  oversteer is right, the other effects are both. Wheelspin uses the
  side of the driven axle: right for rear drive, left for front drive,
  both for all-wheel drive. The mixer plays one effect at a time, in
  the priority order ABS, wheelspin, oversteer, understeer, kerb,
  shift. Wheelspin is before oversteer because wheelspin also makes
  the rear `ndSlip` high, and the oversteer effect would hide it.
- AC does not give the drivetrain. `engine.DriveDetector` finds the
  driven axle: under throttle (above 0.5, above 30 km/h), only the
  driven wheels have a positive slip ratio. It decides after 50
  frames (0.5 s) and uses rear drive until then. It starts again when
  the data stops (the car can change). The config key
  `wheelspin.drive` can set the axle.
- Each effect stays on for at least 0.1 s (no fast on/off changes).
- Tones are 60 ms long and are sent again each 40 ms while active. Thus
  an effect stops in 60 ms when the program stops.
- The kerb signal uses the left/right difference, because braking and
  turn-in move both sides of the car.

Replay result (Suzuka lap, 131.8 s): ABS 5.3 % of the time,
wheelspin 3.3 %, oversteer 2.0 %, understeer 6.1 %, kerbs 7.1 %, gear
shift 0.3 % (time that each effect plays). 8 reports/s on average.
Before wheelspin, oversteer played 4.9 %: 88 of the 112 frames with
wheelspin also have oversteer. Detected drive: rear (all votes). All values are
first guesses. Tune them by feel.

### Step 4: Structure for release — DONE

- [x] Keep game adapters separate from haptic backends. Package
      `steam_racing_haptics`: `engine.py` (game-independent),
      `games/` (one module for each game, listed in `games.GAMES`,
      selected with `--game`), `controller.py` (report layouts and
      backend selection), `linux_hidraw.py` (Linux backend).
- [x] Add a backend interface for Windows later. A backend is an object
      with `send(report_id, *fields)` and `stop()`. `controller.pack()`
      makes the bytes for all systems. `open_controller()` selects the
      backend for the system. Windows stops with a clear message.
- [x] Write the README: install, udev rules, game setup, use, config,
      how to add a game or a backend. No Proton bridge is necessary
      (UDP), so the README says that.
- [x] One command: `steam-racing-haptics` (`pyproject.toml`, no
      dependencies, Python 3.11 or later). Also
      `python3 -m steam_racing_haptics`.
- [x] Move the selftests to `tests/` (`python3 -m unittest`).
      Hardware tools are in `tools/` (`python3 -m tools.probe`).
- [x] Check: the `stats` output and the report stream on the Suzuka lap
      are the same as before the change (1059 reports, byte for byte).
- [x] License: BSD 3-Clause (`LICENSE`).
- [x] Remove the test lap logs (23 MB) from the git history. Logs stay
      local (`.gitignore`).

### Step 5: Windows — NOT STARTED

- [ ] Write a backend with HIDAPI or SDL3.
- [ ] Test AC under Windows (UDP telemetry is the same).

## Open questions

- What does the 0x80 rumble report contain (byte layout)?
- Is the latency acceptable over BLE and over the puck?

## Decisions

| Date | Decision |
|---|---|
| 2026-12-05 | Python for the proof of concept. |
| 2026-12-05 | Linux first, Assetto Corsa first. |
| 2026-12-05 | License: BSD 3-Clause. |
| 2026-12-05 | Test logs stay out of git. |
| 2026-12-05 | Wheelspin on the side of the driven axle (right = rear, left = front, both = AWD), detected from the telemetry. Priority before oversteer. |
| 2026-12-05 | No runtime dependencies (stdlib only). Backends and game adapters are plain modules with a documented contract, no base classes. |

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
