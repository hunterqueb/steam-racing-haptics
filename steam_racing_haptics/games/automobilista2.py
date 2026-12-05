"""Read Automobilista 2 telemetry from its UDP stream.

AMS2 sends the Project CARS 2 UDP format ("patch 5", sTelemetryData).
Set these in AMS2 (Options, System):
    UDP Frequency:        1 (the fastest)
    UDP Protocol Version: Project CARS 2

The game sends to the broadcast address on UDP port 5606. Under Proton,
the game uses the sockets of the Linux host, so we receive the packets
on the host. AMS2 also has a shared memory page, but under Proton it
is in the Wine prefix. It needs a bridge program, so we do not use it.

The telemetry gives no tyre slip values (mTyreSlipSpeed and mTyreGrip
are obsolete and always 0). Thus this module calculates them (see
Decoder):
    slip_ratio  From the wheel speed (rev/s) and the car speed. The
                rev/s for each m/s of a free-rolling wheel is learned
                while the car rolls straight with no brake.
    slip angle  From the local velocity and the yaw rate. The front
                wheel angle is learned from the steering input in
                low-g corners.
These values are estimates. They are not the values of the tyre model.

The layout of sTelemetryData comes from SMS_UDP_Definitions.hpp (patch
5). The structure is packed. Some offset comments in that file are
wrong (sJoyPad0 is at 373, not 376). The layout below uses the field
types, and the size (559 bytes) agrees.

Use this module alone to record and decode telemetry:
    python3 -m steam_racing_haptics.games.automobilista2 live [--log FILE] [--csv FILE]
    python3 -m steam_racing_haptics.games.automobilista2 replay FILE [--speed X] [--csv FILE]
"""

import argparse
import csv
import math
import socket
import struct
import sys
import time
from collections import Counter

from ..engine import Frame
from . import samples

UDP_PORT = 5606

# PacketBase: mPacketNumber, mCategoryPacketNumber, mPartialPacketIndex,
# mPartialPacketNumber, mPacketType, mPacketVersion.
PACKET_TYPE_OFFSET = 10
TYPE_CAR_PHYSICS = 0

# sTelemetryData is 559 bytes (patch 5). The version before patch 5 has
# no sTickCount and is 556 bytes. A newer game version can add fields
# at the end, so a longer packet is also accepted. We decode only the
# first 328 bytes.
TELEMETRY_MIN_SIZE = 556
TELEMETRY_MAX_SIZE = 559
# Project CARS 1 format. Tell the user to change the protocol.
PCARS1_SIZE = 1367

# Each "4x" group is one value for each wheel, FL, FR, RL, RR.
FIELDS = (
    ("packet_number", "I"), ("category_packet_number", "I"),
    ("partial_index", "B"), ("partial_number", "B"),
    ("packet_type", "B"), ("packet_version", "B"),
    ("viewed_participant", "b"),
    ("unfiltered_throttle", "B"), ("unfiltered_brake", "B"),
    ("unfiltered_steering", "b"), ("unfiltered_clutch", "B"),
    ("car_flags", "B"),
    ("oil_temp_c", "h"), ("oil_pressure_kpa", "H"),
    ("water_temp_c", "h"), ("water_pressure_kpa", "H"),
    ("fuel_pressure_kpa", "H"),
    ("fuel_capacity", "B"), ("brake", "B"), ("throttle", "B"),
    ("clutch", "B"),
    ("fuel_level", "f"), ("speed_ms", "f"),
    ("rpm", "H"), ("max_rpm", "H"),
    ("steering", "b"), ("gear_num_gears", "B"), ("boost_amount", "B"),
    ("crash_state", "B"),
    ("odometer_km", "f"),
    ("orientation", "3f"), ("local_velocity", "3f"),
    ("world_velocity", "3f"), ("angular_velocity", "3f"),
    ("local_acceleration", "3f"), ("world_acceleration", "3f"),
    ("extents_centre", "3f"),
    ("tyre_flags", "4B"), ("terrain", "4B"),
    ("tyre_y", "4f"), ("tyre_rps", "4f"),
    ("tyre_temp", "4B"), ("tyre_height_above_ground", "4f"),
    ("tyre_wear", "4B"), ("brake_damage", "4B"),
    ("suspension_damage", "4B"), ("brake_temp_c", "4h"),
    ("tyre_tread_temp", "4H"), ("tyre_layer_temp", "4H"),
    ("tyre_carcass_temp", "4H"), ("tyre_rim_temp", "4H"),
    ("tyre_internal_air_temp", "4H"), ("tyre_temp_left", "4H"),
    ("tyre_temp_center", "4H"), ("tyre_temp_right", "4H"),
    ("wheel_local_position_y", "4f"), ("ride_height", "4f"),
    ("suspension_travel", "4f"),
)
TELEMETRY = struct.Struct("<" + "".join(f for _, f in FIELDS))

# sCarFlags bits (SharedMemory.h, CarFlags).
CAR_ABS = 1 << 4
CAR_TCS = 1 << 6
# Gear: low 4 bits. 0 = neutral, 15 = reverse.
GEAR_REVERSE = 15

# Binary log record: float64 receive time, uint16 length, raw packet.
LOG_HEADER = struct.Struct("<dH")


def parse_telemetry(data):
    """Decode one sTelemetryData packet. Return a dict.

    Array fields are tuples. Wheel fields are FL, FR, RL, RR.
    """
    values = TELEMETRY.unpack_from(data)
    sample = {}
    pos = 0
    for name, fmt in FIELDS:
        n = int(fmt[:-1]) if len(fmt) > 1 else 1
        sample[name] = values[pos] if n == 1 else values[pos:pos + n]
        pos += n
    gear = sample["gear_num_gears"] & 0x0F
    sample["gear"] = -1 if gear == GEAR_REVERSE else gear
    sample["num_gears"] = sample["gear_num_gears"] >> 4
    sample["speed_kmh"] = sample["speed_ms"] * 3.6
    sample["gas"] = sample["throttle"] / 255
    sample["brake_01"] = sample["brake"] / 255
    sample["steer"] = sample["steering"] / 127
    sample["abs_flag"] = bool(sample["car_flags"] & CAR_ABS)
    sample["tc_flag"] = bool(sample["car_flags"] & CAR_TCS)
    return sample


def is_telemetry(data):
    """Return True if data is a car physics (sTelemetryData) packet."""
    return (len(data) >= TELEMETRY_MIN_SIZE
            and data[PACKET_TYPE_OFFSET] == TYPE_CAR_PHYSICS)


class Ema:
    """Exponential moving average. value is None before the first add."""

    def __init__(self, alpha):
        self.alpha = alpha
        self.value = None
        self.count = 0

    def add(self, x):
        self.count += 1
        if self.value is None:
            self.value = x
        else:
            self.value += self.alpha * (x - self.value)


class Decoder:
    """Make Frames from packets. It keeps learned values between packets.

    The telemetry has no slip values and no wheel geometry, so the
    decoder learns these values while you drive:

    rps_per_ms  For each wheel, the rev/s of a free-rolling wheel for
                each m/s of car speed (1 / tyre circumference). Learned
                while the car goes straight with no brake. Until then,
                slip_ratio is 0 for that wheel.
    yaw_sign    The sign between the lateral velocity and the yaw rate
                (the axis directions are not documented). Learned in
                slow corners. Until then, there is no slip angle.
    steer_gain  Front wheel angle (rad) for each unit of steering input.
                Learned in low-g corners. Until then, the front slip
                angle is 0.
    abs_flag    AMS2 sets CAR_ABS in sCarFlags. If the flag is also on
                with no brake, it shows "ABS on", not "ABS in action".
                Then the decoder uses wheel lock under brake instead.
    """

    # Assumed distance (m) from the centre of gravity to each axle.
    AXLE_DISTANCE_M = 1.3
    # Slip that is approximately the peak of grip. 1.0 in the Frame.
    PEAK_SLIP_ANGLE_RAD = 0.10
    PEAK_SLIP_RATIO = 0.10
    # Learn only above this speed.
    LEARN_MIN_SPEED_MS = 30 / 3.6
    # Straight: yaw rate below this value (rad/s).
    STRAIGHT_YAW = 0.05
    # Number of samples before a learned value is used.
    MIN_SAMPLES = 20
    # Low-g corner for the steering gain: lateral acceleration (m/s2).
    LINEAR_MAX_LAT_ACC = 3.0
    MIN_STEER = 0.05
    # Slow corner for the yaw sign: below this speed (m/s).
    YAW_SIGN_MAX_SPEED_MS = 60 / 3.6
    MIN_YAW = 0.15
    YAW_SIGN_VOTES = 30
    # ABS flag on with no brake for this number of packets: the flag
    # means "ABS on". Use wheel lock under brake.
    ABS_FLAG_IDLE_PACKETS = 60
    LOCK_SLIP_RATIO = -0.15
    LOCK_MIN_BRAKE = 0.1

    def __init__(self):
        self.rps_per_ms = [Ema(0.02) for _ in range(4)]
        self.yaw_votes = 0
        self.steer_gain = Ema(0.01)
        self.abs_idle = 0

    @property
    def yaw_sign(self):
        """Return +1 or -1, or 0 if not known yet."""
        if abs(self.yaw_votes) < self.YAW_SIGN_VOTES:
            return 0
        return 1 if self.yaw_votes > 0 else -1

    @property
    def abs_flag_is_state(self):
        """True if CAR_ABS was seen on with no brake ("ABS on")."""
        return self.abs_idle >= self.ABS_FLAG_IDLE_PACKETS

    def _learn(self, s, v, yaw, lat_vel, front_angle):
        if 3.0 < v < self.YAW_SIGN_MAX_SPEED_MS and abs(yaw) > self.MIN_YAW:
            # Slow corner: the rear axle has almost no lateral velocity,
            # so lat_vel is approximately sign * AXLE_DISTANCE_M * yaw.
            vote = 1 if lat_vel * yaw > 0 else -1
            self.yaw_votes = max(-100, min(100, self.yaw_votes + vote))
        if v < self.LEARN_MIN_SPEED_MS:
            return
        if s["brake_01"] < 0.02 and abs(yaw) < self.STRAIGHT_YAW:
            # Coasting or steady speed: the wheels roll almost free.
            coasting = s["gas"] < 0.05
            steady = abs(s["local_acceleration"][2]) < 0.5
            if coasting or steady:
                for k, rps in zip(self.rps_per_ms, s["tyre_rps"]):
                    k.add(abs(rps) / v)
        lat_acc = abs(s["local_acceleration"][0])
        if (front_angle is not None and lat_acc < self.LINEAR_MAX_LAT_ACC
                and abs(s["steer"]) > self.MIN_STEER
                and abs(yaw) > self.MIN_YAW / 2):
            self.steer_gain.add(front_angle / s["steer"])

    def slip_ratio(self, s):
        """Return the estimated slip ratio for FL, FR, RL, RR."""
        v = s["speed_ms"]
        out = []
        for rps, k in zip(s["tyre_rps"], self.rps_per_ms):
            if v < 1.0 or k.count < self.MIN_SAMPLES or not k.value:
                out.append(0.0)
            else:
                out.append(abs(rps) / (k.value * v) - 1.0)
        return tuple(out)

    def __call__(self, raw):
        """Decode one raw packet into a Frame."""
        s = parse_telemetry(raw)
        v = s["speed_ms"]
        yaw = s["angular_velocity"][1]
        lat_vel = s["local_velocity"][0]
        long_vel = max(abs(s["local_velocity"][2]), 1.0)
        sign = self.yaw_sign
        rear_angle = front_angle = None
        if sign:
            d = self.AXLE_DISTANCE_M
            rear_angle = math.atan((lat_vel - sign * d * yaw) / long_vel)
            front_angle = math.atan((lat_vel + sign * d * yaw) / long_vel)
        self._learn(s, v, yaw, lat_vel, front_angle)

        sr = self.slip_ratio(s)
        alpha_rear = abs(rear_angle) if rear_angle is not None else 0.0
        alpha_front = 0.0
        if front_angle is not None and self.steer_gain.count >= (
                self.MIN_SAMPLES):
            alpha_front = abs(self.steer_gain.value * s["steer"]
                              - front_angle)
        slip_front = math.hypot(alpha_front / self.PEAK_SLIP_ANGLE_RAD,
                                (sr[0] + sr[1]) / 2 / self.PEAK_SLIP_RATIO)
        slip_rear = math.hypot(alpha_rear / self.PEAK_SLIP_ANGLE_RAD,
                               (sr[2] + sr[3]) / 2 / self.PEAK_SLIP_RATIO)

        if s["abs_flag"] and s["brake_01"] < 0.02 and v > 5.0:
            self.abs_idle += 1
        if self.abs_flag_is_state:
            abs_active = (s["brake_01"] > self.LOCK_MIN_BRAKE
                          and min(sr) < self.LOCK_SLIP_RATIO)
        else:
            abs_active = s["abs_flag"] and s["brake_01"] > 0.02

        return Frame(speed_kmh=s["speed_kmh"], abs=abs_active,
                     slip_front=slip_front, slip_rear=slip_rear,
                     susp=s["suspension_travel"], gear=s["gear"],
                     slip_ratio=sr, gas=s["gas"])


# The adapter contract has a plain to_frame(). It uses one decoder, so
# the learned values stay for the full session.
_decoder = Decoder()


def to_frame(raw):
    """Make a game-independent Frame from one raw sTelemetryData packet."""
    return _decoder(raw)


def open_socket(port=UDP_PORT):
    """Open a non-blocking UDP socket for the AMS2 broadcast."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        # Lets a dash program or a second reader use the same port.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("", port))
    sock.setblocking(False)
    return sock


class LiveSource:
    """Receive sTelemetryData packets from a running AMS2.

    Call poll() often. It reads all waiting packets and keeps the latest
    telemetry packet. Other packet types are counted and ignored.
    """

    def __init__(self, port=UDP_PORT, log_path=None):
        self.port = port
        self.sock = open_socket(port)
        self.log = open(log_path, "ab") if log_path else None
        self.packets = 0
        self.other = 0
        self.pcars1 = 0
        self.sender = None
        # (size, packet type) of the packets that are not telemetry.
        self.ignored = Counter()
        self.info = {"port": port}

    def poll(self):
        """Read waiting packets. Return the latest raw telemetry or None."""
        latest = None
        while True:
            try:
                data, addr = self.sock.recvfrom(2048)
            except BlockingIOError:
                break
            self.sender = addr[0]
            if is_telemetry(data):
                self.packets += 1
                latest = data
                if self.log:
                    self.log.write(LOG_HEADER.pack(time.time(), len(data))
                                   + data)
            else:
                if len(data) == PCARS1_SIZE:
                    self.pcars1 += 1
                else:
                    self.other += 1
                kind = (data[PACKET_TYPE_OFFSET]
                        if len(data) > PACKET_TYPE_OFFSET else None)
                self.ignored[(len(data), kind)] += 1
        return latest

    def close(self):
        """Close the socket and the log."""
        self.sock.close()
        if self.log:
            self.log.close()


class ReplaySource:
    """Play back a binary log with the original timing.

    Set speed to 2.0 to play two times faster.
    """

    def __init__(self, path, speed=1.0):
        with open(path, "rb") as f:
            blob = f.read()
        self.records = []
        pos = 0
        while pos + LOG_HEADER.size <= len(blob):
            t, n = LOG_HEADER.unpack_from(blob, pos)
            pos += LOG_HEADER.size
            if pos + n > len(blob):
                break
            self.records.append((t, blob[pos:pos + n]))
            pos += n
        if not self.records:
            raise ValueError(f"{path}: log has no records")
        self.speed = speed
        self.start = None
        self.index = 0
        self.packets = 0
        self.info = {"replay": path}

    @property
    def done(self):
        return self.index >= len(self.records)

    def poll(self):
        """Return the latest record that is due now, or None."""
        now = time.monotonic()
        if self.start is None:
            self.start = now
        t0 = self.records[0][0]
        game_t = t0 + (now - self.start) * self.speed
        latest = None
        while not self.done and self.records[self.index][0] <= game_t:
            latest = self.records[self.index][1]
            self.index += 1
            self.packets += 1
        return latest

    def close(self):
        pass


def flat_row(sample):
    """Make one CSV row from a sample. Tuples become one column each."""
    row = {}
    for key, value in sample.items():
        if isinstance(value, tuple):
            names = (("fl", "fr", "rl", "rr") if len(value) == 4
                     else ("x", "y", "z"))
            for suffix, v in zip(names, value):
                row[f"{key}_{suffix}"] = v
        else:
            row[key] = value
    return row


def decode_for_log(raw):
    """Return the parsed packet and the Frame, for CSV and status."""
    return parse_telemetry(raw), to_frame(raw)


def status_line(source, item, pps):
    """Make a short status text for the terminal."""
    if item is None:
        hint = ""
        if getattr(source, "pcars1", 0):
            hint = (" Project CARS 1 packets seen: set UDP Protocol"
                    " Version to Project CARS 2.")
        ignored = getattr(source, "ignored", None)
        if ignored:
            # (size, type): count. Shows packets that come but are not
            # car physics packets.
            hint += (f" From {source.sender}, ignored (size, type): "
                     f"{dict(ignored.most_common(6))}")
        if not ignored:
            hint += (" No packets. If AMS2 sends (see tcpdump), the"
                     " broadcast does not loop back: see README.")
        return f"waiting for AMS2 on UDP port {UDP_PORT} ...{hint}"
    s, f = item
    sr = " ".join(f"{x:5.2f}" for x in f.slip_ratio)
    return (f"{pps:6.1f} pkt/s  {s['speed_kmh']:6.1f} km/h  "
            f"gear {s['gear']}  gas {s['gas']:.2f}  "
            f"brake {s['brake_01']:.2f}  abs {int(f.abs)} "
            f"(flag {int(s['abs_flag'])})  "
            f"slip f {f.slip_front:.2f} r {f.slip_rear:.2f}  "
            f"slip_ratio [{sr}]  yaw_sign {_decoder.yaw_sign}  "
            f"terrain {s['terrain']}")


def run(source, rate_hz, csv_path=None):
    """Print a status line each second. Write CSV rows if necessary."""
    writer = None
    csv_file = open(csv_path, "w", newline="") if csv_path else None
    last_print = time.monotonic()
    last_count = 0
    try:
        for t, item in samples(source, rate_hz, decode_for_log):
            if item is not None and csv_file:
                s, f = item
                row = {"t": round(t, 4), **flat_row(s),
                       **flat_row({"frame_" + k: v
                                   for k, v in f._asdict().items()})}
                if writer is None:
                    writer = csv.DictWriter(csv_file, fieldnames=row)
                    writer.writeheader()
                writer.writerow(row)
            if t - last_print >= 1.0:
                pps = (source.packets - last_count) / (t - last_print)
                last_print, last_count = t, source.packets
                print(status_line(source, item, pps), flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        source.close()
        if csv_file:
            csv_file.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    live = sub.add_parser("live", help="read from a running AMS2")
    live.add_argument("--log", help="append raw packets to this file")
    replay = sub.add_parser("replay", help="play back a --log file")
    replay.add_argument("path")
    replay.add_argument("--speed", type=float, default=1.0)
    for p in (live, replay):
        p.add_argument("--rate", type=float, default=100.0,
                       help="output rate in Hz (default 100)")
        p.add_argument("--csv", help="write decoded samples to this file")
    args = parser.parse_args(argv)

    if args.mode == "live":
        source = LiveSource(log_path=args.log)
    else:
        source = ReplaySource(args.path, args.speed)
    run(source, args.rate, args.csv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
