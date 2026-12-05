# steam-racing-haptics

Sim-racing haptic feedback on the 2026 Steam Controller. The program
reads telemetry from the game and sends haptic effects to the
controller. You feel ABS, tire slip, kerbs and gear shifts, as with a
force-feedback wheel or a bass shaker.

Status: early. It works on Linux with Assetto Corsa (AC). Support for
Automobilista 2 (AMS2) is new and not tested in the game yet. Support
for Windows and for more games is planned (see [PLAN.md](PLAN.md)).

## Effects

| Effect | Feel |
|---|---|
| ABS | Fast pulse train (50 Hz) |
| Wheelspin (driven wheels spin) | 640 Hz buzz with a fast wobble, on the side of the driven axle: right for rear drive, left for front drive, both for all-wheel drive |
| Oversteer (rear slides) | High tone with a wobble, right side |
| Understeer (front slides) | Steady buzz, left side |
| Kerbs | Low, rough tone |
| Gear shift | One short tap |

Only one effect plays at a time. The priority order is the order in the
table. Each effect feels different, so you can know which one plays.

AC telemetry does not give the drivetrain. The program finds the driven
axle from the slip ratio of the wheels under throttle, after
approximately 0.5 s of throttle above 30 km/h. Until then, it uses rear
drive. The live display shows the result (`drive rear`). To set the
axle, use `drive = "front"`, `"rear"` or `"all"` in `[wheelspin]`.

## Requirements

- Linux.
- Python 3.11 or later. No other Python packages are necessary.
- A 2026 Steam Controller: wired USB, Bluetooth or the wireless puck.
  The tests were done with wired USB only.
- Assetto Corsa (the original game, not ACC) or Automobilista 2. Both
  can run under Proton.

You do not need a special kernel. The program writes to the raw HID
node of the controller (`/dev/hidrawN`). Steam can run at the same
time.

## Install

```bash
git clone https://github.com/hunterqueb/steam-racing-haptics
cd steam-racing-haptics
pip install --user .
```

You can also run it from the source folder with no install:

```bash
python3 -m steam_racing_haptics live
```

## Permissions

The program must have write access to the hidraw node of the
controller. If Steam is installed from your distribution packages, its
udev rules (package `steam-devices` or similar) give this access. You
do not need sudo.

If you get "No write access" or "No Steam Controller hidraw node
found" while the controller is connected, add this udev rule:

```bash
sudo tee /etc/udev/rules.d/60-steam-racing-haptics.rules <<'EOF'
KERNEL=="hidraw*", ATTRS{idVendor}=="28de", MODE="0660", TAG+="uaccess"
SUBSYSTEM=="hidraw", KERNELS=="000[356]:28DE:*", MODE="0660", TAG+="uaccess"
EOF
sudo udevadm control --reload && sudo udevadm trigger
```

Then disconnect the controller and connect it again.

## Game setup: Assetto Corsa

AC has a UDP telemetry server on port 9996. The program connects to it
on 127.0.0.1. Under Proton this works with no setup. You do not need a
bridge program or a shared-memory tool in the Proton prefix.

AC also sends its own rumble through Steam Input to the rumble motors
of the controller. Our effects use the other haptic outputs (pulse and
tone), so both can operate at the same time. Do not change the AC
vibration setting.

Optional: to put kerbs on the rumble motors, set the AC vibration to 0
first. Then set `rumble_motors = true` in your config file. If you do
not set the AC vibration to 0, the two rumble signals interrupt each
other.

## Game setup: Automobilista 2

AMS2 sends telemetry in the Project CARS 2 UDP format. Set these values
in AMS2 (Options, System):

| Setting | Value |
|---|---|
| UDP Frequency | 1 (the fastest) |
| UDP Protocol Version | Project CARS 2 |

AMS2 sends to the broadcast address on UDP port 5606. Under Proton the
game uses the network of the Linux host, so the program receives the
packets with no bridge. Do not use the AMS2 shared memory: under Proton
it is in the Wine prefix, and it needs a bridge program. If a firewall
blocks incoming UDP, open port 5606.

If the adapter shows "waiting for AMS2" while you drive, the broadcast
possibly goes out on a network interface that does not loop it back to
the computer. A VPN (for example, ProtonVPN, interface `proton0`) does
this. To see the interface, use
`sudo tcpdump -ni any udp port 5606 -c 5`. To send the broadcast to
127.0.0.1, add this rule:

```bash
sudo iptables -t nat -A OUTPUT -p udp -d 255.255.255.255 --dport 5606 \
    -j DNAT --to-destination 127.0.0.1:5606
```

The rule stays until the next reboot. To remove it, use the same
command with `-D` in place of `-A`.

The AMS2 telemetry has no tyre slip values. The adapter calculates
them from the wheel speeds, the car speed, the yaw rate and the
steering input. It learns some values from the car while you drive:

- Slip ratio (wheelspin): it learns the tyre size while the car rolls
  straight with no brake. Drive one straight with no throttle or at a
  constant speed. Until then, there is no wheelspin or lock effect.
- Slip angle (understeer, oversteer): it learns the axis directions in
  slow corners (below 60 km/h), for example the pit exit. Until then,
  there is no understeer or oversteer effect.

To see the learned values and the decoded telemetry, run the adapter
alone:

```bash
python3 -m steam_racing_haptics.games.automobilista2 live
```

Start the program with `--game ams2`:

```bash
steam-racing-haptics live --game ams2
```

## Use

1. Connect the controller.
2. Start the program:

   ```bash
   steam-racing-haptics live
   ```

3. Start AC and drive. The program waits until the car is on track.
4. Push Ctrl+C to stop.

Other modes:

| Command | Function |
|---|---|
| `steam-racing-haptics live --dry` | Read the game, but send nothing to the controller. |
| `steam-racing-haptics replay FILE` | Play a telemetry log in real time. Use this to feel the effects with the game closed. |
| `steam-racing-haptics stats FILE` | Run a log fast and show how often each effect plays. |

To record a log for replay and stats, use the adapter of the game
alone. Drive one lap, then push Ctrl+C:

```bash
python3 -m steam_racing_haptics.games.assetto_corsa live --log my-lap.bin
python3 -m steam_racing_haptics.games.automobilista2 live --log my-lap.bin
```

Use the same `--game` for replay and stats as for the recording.

A log is approximately 120 kB for each second. Do not add logs to git.

## Configuration

Copy [haptics.example.toml](haptics.example.toml) to `haptics.toml`.
Change the values. Then start the program with the file:

```bash
steam-racing-haptics live --config haptics.toml
```

All keys are optional. The defaults and an explanation of each key are
in `DEFAULTS` in
[steam_racing_haptics/engine.py](steam_racing_haptics/engine.py). The
program stops with an error if a key is not known.

## Project layout

| Path | Contents |
|---|---|
| `steam_racing_haptics/engine.py` | Effects engine. Game-independent. It changes telemetry frames into haptic reports. It does no I/O. |
| `steam_racing_haptics/games/` | Game adapters. One module for each game. |
| `steam_racing_haptics/controller.py` | Report layouts of the controller, and the selection of the backend for the operating system. |
| `steam_racing_haptics/linux_hidraw.py` | Linux backend (raw hidraw). |
| `tools/` | Hardware test tools (probe, rumble conflict test). |
| `docs/findings.md` | Hardware and telemetry test results. |
| `tests/` | Unit tests. |

## Add a game

1. Write a module in `steam_racing_haptics/games/`. It must have a
   `LiveSource`, a `ReplaySource` and a `to_frame()` function. The
   contract is in
   [games/\_\_init\_\_.py](steam_racing_haptics/games/__init__.py).
   Use [assetto_corsa.py](steam_racing_haptics/games/assetto_corsa.py)
   as an example.
2. Add the module to `GAMES` in the same file.
3. Run it with `steam-racing-haptics live --game <name>`.

`to_frame()` must give an `engine.Frame`: speed, ABS active, front and
rear slip, suspension height of each wheel, and gear. Make the slip
values so that 1.0 is approximately the peak of grip. For wheelspin,
also give the slip ratio of each wheel (`slip_ratio`, FL, FR, RL, RR)
and the throttle (`gas`, 0 to 1). They are optional. Without them,
there is no wheelspin effect.

## Add an operating system

The report bytes are the same on all systems. A backend only writes
them. A backend object must have `send(report_id, *fields)` and
`stop()`. Use `controller.pack()` to make the bytes. Add the backend to
`open_controller()` in
[controller.py](steam_racing_haptics/controller.py).

## Tests

```bash
python3 -m unittest
```

The hardware tools need the controller and are not unit tests:

```bash
python3 -m tools.probe info
```

## Known limits

- AMS2: the slip values are estimates, not the values of the tyre
  model. The adapter assumes 1.3 m from the centre of gravity to each
  axle. The AMS2 ABS flag is not documented. If the flag is on with no
  brake, the adapter uses wheel lock under brake for ABS.
- Wheelspin finds the driven axle from the telemetry. It needs
  approximately 0.5 s of throttle above 30 km/h after each start or car
  change. Until then, it uses rear drive.
- Latency over Bluetooth and over the puck is not measured.
- The default values are first guesses that felt good on one car and
  one track. Tune them for your car.

## License

BSD 3-Clause. See [LICENSE](LICENSE).
