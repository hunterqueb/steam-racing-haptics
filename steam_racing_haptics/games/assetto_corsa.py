"""Read Assetto Corsa telemetry from its UDP remote telemetry server.

AC (original, not ACC) has a telemetry server on UDP port 9996. It runs
in the game process, so under Proton it listens on the Linux host. No
bridge program is necessary.

The struct layouts below come from acs.pdb of AC 1.16.4 (the debug
symbols that Kunos ships with the game). The physics shared memory page
of AC has no kerb, slip or ABS vibration fields, so we do not use it.

Usage:
    python3 -m adapters.assetto_corsa live [--log FILE] [--csv FILE]
    python3 -m adapters.assetto_corsa replay FILE [--speed X] [--csv FILE]
    python3 -m adapters.assetto_corsa selftest
"""

import argparse
import csv
import socket
import struct
import sys
import time

AC_ADDR = ("127.0.0.1", 9996)

# Handshaker: int identifier, int version, int operationId.
HANDSHAKER = struct.Struct("<3i")
OP_HANDSHAKE = 0
OP_SUBSCRIBE_UPDATE = 1
OP_DISMISS = 3

# HandshakerResponse, 408 bytes. Names are wchar_t[50] (UTF-16LE).
HANDSHAKE_RESPONSE = struct.Struct("<100s100sii100s100s")

# RTCarInfo, 328 bytes. gear: 0 = reverse, 1 = neutral, 2 = first gear.
# tyreSlip is always 0. slipRatio and ndSlip have very large values at
# low speed, so limit them before use. Each "4f" group is one value for each wheel,
# in the order FL, FR, RL, RR.
WHEEL_FIELDS = (
    "wheel_angular_speed", "slip_angle", "slip_angle_contact_patch",
    "slip_ratio", "tyre_slip", "nd_slip", "load", "dy", "mz",
    "tyre_dirty_level", "camber_rad", "tyre_radius", "tyre_loaded_radius",
    "suspension_height",
)
SCALAR_FIELDS = (
    "identifier", "size", "speed_kmh", "speed_mph", "speed_ms",
    "abs_enabled", "abs_in_action", "tc_in_action", "tc_enabled",
    "in_pit", "engine_limiter_on",
    "acc_g_vertical", "acc_g_horizontal", "acc_g_frontal",
    "lap_time", "last_lap", "best_lap", "lap_count",
    "gas", "brake", "clutch", "engine_rpm", "steer", "gear", "cg_height",
)
TAIL_FIELDS = ("car_position_normalized", "car_slope", "car_x", "car_y",
               "car_z")
CAR_INFO = struct.Struct(
    "<c3xi3f6?2x3f4i5fif" + "4f" * len(WHEEL_FIELDS) + "2f3f")

# Binary log record: float64 receive time, then the raw RTCarInfo bytes.
LOG_HEADER = struct.Struct("<d")

# Send the handshake again when no packet comes for this time (seconds).
STALE_TIMEOUT = 2.0

# Drop the sample when no packet comes for this time (seconds). This
# stops old data (for example, from a paused game) from driving effects.
SAMPLE_TIMEOUT = 0.25


def parse_car_info(data):
    """Decode one RTCarInfo packet. Return a dict.

    Wheel fields are tuples of 4 values (FL, FR, RL, RR).
    """
    values = CAR_INFO.unpack(data)
    n_scalar = len(SCALAR_FIELDS)
    sample = dict(zip(SCALAR_FIELDS, values[:n_scalar]))
    sample["identifier"] = sample["identifier"].decode("latin-1")
    pos = n_scalar
    for name in WHEEL_FIELDS:
        sample[name] = values[pos:pos + 4]
        pos += 4
    sample.update(zip(TAIL_FIELDS, values[pos:]))
    return sample


def parse_handshake_response(data):
    """Decode the handshake response. Return a dict of names."""
    car, driver, ident, version, track, config = (
        HANDSHAKE_RESPONSE.unpack(data))

    def text(raw):
        # AC ends each name with "%", and the rest of the buffer is junk.
        name = raw.decode("utf-16-le", "replace").split("\0", 1)[0]
        return name.split("%", 1)[0]

    return {"car": text(car), "driver": text(driver), "identifier": ident,
            "version": version, "track": text(track),
            "track_config": text(config)}


class LiveSource:
    """Receive RTCarInfo packets from a running AC.

    Call poll() often. It reads all waiting packets and keeps the latest.
    It also does the handshake again when the stream stops (for example,
    when you go back to the menu).
    """

    def __init__(self, addr=AC_ADDR, log_path=None):
        self.addr = addr
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.log = open(log_path, "ab") if log_path else None
        self.info = None
        self.packets = 0
        self.last_rx = 0.0
        self.last_hello = 0.0

    def _send(self, op):
        self.sock.sendto(HANDSHAKER.pack(1, 1, op), self.addr)

    def poll(self):
        """Read waiting packets. Return the latest raw RTCarInfo or None."""
        now = time.monotonic()
        if now - self.last_rx > STALE_TIMEOUT and now - self.last_hello > 1:
            # No data. AC answers only when you are in a car.
            self.info = None
            self.last_hello = now
            self._send(OP_HANDSHAKE)
        latest = None
        while True:
            try:
                data = self.sock.recv(1024)
            except (BlockingIOError, ConnectionRefusedError):
                # Linux reports ICMP "port unreachable" as a refused
                # connection when AC is not running. Ignore it.
                break
            self.last_rx = time.monotonic()
            if len(data) == HANDSHAKE_RESPONSE.size:
                self.info = parse_handshake_response(data)
                self._send(OP_SUBSCRIBE_UPDATE)
            elif len(data) == CAR_INFO.size:
                self.packets += 1
                latest = data
                if self.log:
                    self.log.write(LOG_HEADER.pack(time.time()) + data)
        return latest

    def close(self):
        """Tell AC to stop sending. Close the socket and the log."""
        if self.info:
            self._send(OP_DISMISS)
        self.sock.close()
        if self.log:
            self.log.close()


class ReplaySource:
    """Play back a binary log with the original timing.

    Set speed to 2.0 to play two times faster.
    """

    def __init__(self, path, speed=1.0):
        rec = LOG_HEADER.size + CAR_INFO.size
        with open(path, "rb") as f:
            blob = f.read()
        self.records = [
            (LOG_HEADER.unpack_from(blob, i)[0],
             blob[i + LOG_HEADER.size:i + rec])
            for i in range(0, len(blob) - rec + 1, rec)]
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


def samples(source, rate_hz):
    """Yield (time, sample) at a fixed rate.

    The sample is the latest packet, decoded. It is None until the first
    packet comes, and None again when packets stop for SAMPLE_TIMEOUT.
    The rate does not change with the rate that AC sends.
    """
    period = 1.0 / rate_hz
    sample = None
    last_packet = 0.0
    next_tick = time.monotonic()
    while not getattr(source, "done", False):
        raw = source.poll()
        if raw is not None:
            sample = parse_car_info(raw)
            last_packet = time.monotonic()
        elif time.monotonic() - last_packet > SAMPLE_TIMEOUT:
            sample = None
        yield next_tick, sample
        next_tick += period
        delay = next_tick - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            # We are late (for example, after a pause). Do not try to
            # catch up with a burst of ticks.
            next_tick = time.monotonic()


def to_frame(sample):
    """Make a game-independent effects.Frame from a sample."""
    from effects import Frame
    nd = sample["nd_slip"]
    return Frame(speed_kmh=sample["speed_kmh"], abs=sample["abs_in_action"],
                 slip_front=(nd[0] + nd[1]) / 2, slip_rear=(nd[2] + nd[3]) / 2,
                 susp=sample["suspension_height"], gear=sample["gear"])


def flat_row(sample):
    """Make one CSV row from a sample. Wheel fields become 4 columns."""
    row = {}
    for key, value in sample.items():
        if isinstance(value, tuple):
            for wheel, v in zip(("fl", "fr", "rl", "rr"), value):
                row[f"{key}_{wheel}"] = v
        else:
            row[key] = value
    return row


def run(source, rate_hz, csv_path=None):
    """Print a status line each second. Write CSV rows if necessary."""
    writer = None
    csv_file = open(csv_path, "w", newline="") if csv_path else None
    last_print = time.monotonic()
    last_count = 0
    try:
        for t, sample in samples(source, rate_hz):
            if sample is not None and csv_file:
                row = {"t": round(t, 4), **flat_row(sample)}
                if writer is None:
                    writer = csv.DictWriter(csv_file, fieldnames=row)
                    writer.writeheader()
                writer.writerow(row)
            if t - last_print >= 1.0:
                pps = (source.packets - last_count) / (t - last_print)
                last_print, last_count = t, source.packets
                print(status_line(source, sample, pps), flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        source.close()
        if csv_file:
            csv_file.close()


def status_line(source, sample, pps):
    """Make a short status text for the terminal."""
    if sample is None:
        return f"waiting for AC on {AC_ADDR[0]}:{AC_ADDR[1]} ..."
    slip = " ".join(f"{s:5.2f}" for s in sample["slip_ratio"])
    return (f"{pps:6.1f} pkt/s  {sample['speed_kmh']:6.1f} km/h  "
            f"gear {sample['gear']}  brake {sample['brake']:.2f}  "
            f"abs {int(sample['abs_in_action'])}  "
            f"tc {int(sample['tc_in_action'])}  slip_ratio [{slip}]  "
            f"{source.info}")


def selftest():
    """Check the struct sizes and a packet round trip."""
    assert HANDSHAKER.size == 12
    assert HANDSHAKE_RESPONSE.size == 408
    assert CAR_INFO.size == 328
    n_values = len(SCALAR_FIELDS) + 4 * len(WHEEL_FIELDS) + len(TAIL_FIELDS)
    values = [b"a", 328, 100.0, 62.0, 27.0,
              True, True, False, True, False, False,
              1.0, -0.5, 0.25, 1000, 2000, 3000, 4,
              0.5, 0.75, 0.0, 6500.0, -0.1, 3, 0.3]
    values += [float(i) for i in range(n_values - len(values))]
    packet = CAR_INFO.pack(*values)
    # Check offsets from acs.pdb: isAbsInAction at 21, gear at 76,
    # slipRatio at 132, carCoordinates at 316.
    assert packet[21] == 1
    assert struct.unpack_from("<i", packet, 76)[0] == 3
    sample = parse_car_info(packet)
    assert sample["abs_in_action"] is True and sample["gear"] == 3
    assert struct.unpack_from("<4f", packet, 132) == sample["slip_ratio"]
    assert struct.unpack_from("<f", packet, 316)[0] == sample["car_x"]
    resp = HANDSHAKE_RESPONSE.pack(
        "ks_mazda_mx5%x".encode("utf-16-le"), b"", 1, 1,
        "magione".encode("utf-16-le"), b"")
    info = parse_handshake_response(resp)
    assert info["car"] == "ks_mazda_mx5" and info["track"] == "magione"
    print("selftest OK")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    live = sub.add_parser("live", help="read from a running AC")
    live.add_argument("--log", help="append raw packets to this file")
    replay = sub.add_parser("replay", help="play back a --log file")
    replay.add_argument("path")
    replay.add_argument("--speed", type=float, default=1.0)
    for p in (live, replay):
        p.add_argument("--rate", type=float, default=100.0,
                       help="output rate in Hz (default 100)")
        p.add_argument("--csv", help="write decoded samples to this file")
    sub.add_parser("selftest", help="check the decoder")
    args = parser.parse_args(argv)

    if args.mode == "selftest":
        selftest()
        return 0
    if args.mode == "live":
        source = LiveSource(log_path=args.log)
    else:
        source = ReplaySource(args.path, args.speed)
    run(source, args.rate, args.csv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
