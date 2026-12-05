"""Linux backend: write haptic reports to a raw hidraw node.

This backend needs no kernel driver for the controller. It needs write
access to /dev/hidrawN. The udev rules of Steam give this access to the
user at the seat (see README.md).
"""

import glob
import os

from .controller import LFO, RUMBLE, TRITON_PIDS, VALVE_VID, pack


def parse_report_lengths(desc):
    """Return {(kind, report_id): bytes} from a HID report descriptor.

    kind is "input", "output" or "feature". The length excludes the ID byte.
    """
    bits = {}
    size = count = rid = 0
    i = 0
    while i < len(desc):
        prefix = desc[i]
        if prefix == 0xFE:  # Long item. Skip it.
            i += 3 + desc[i + 1]
            continue
        n = (0, 1, 2, 4)[prefix & 0x03]
        value = int.from_bytes(desc[i + 1:i + 1 + n], "little")
        tag = prefix & 0xFC
        if tag == 0x74:
            size = value
        elif tag == 0x94:
            count = value
        elif tag == 0x84:
            rid = value
        elif tag in (0x80, 0x90, 0xB0):
            kind = {0x80: "input", 0x90: "output", 0xB0: "feature"}[tag]
            bits[(kind, rid)] = bits.get((kind, rid), 0) + size * count
        i += 1 + n
    return {k: (v + 7) // 8 for k, v in bits.items()}


def valve_hidraw_nodes():
    """Return one dict for each Valve hidraw node."""
    nodes = []
    for path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        with open(os.path.join(path, "device/uevent")) as f:
            fields = dict(l.split("=", 1) for l in f.read().split() if "=" in l)
        _bus, vid, pid = (int(x, 16) for x in fields["HID_ID"].split(":"))
        if vid != VALVE_VID:
            continue
        real = os.path.realpath(os.path.join(path, "device"))
        # The USB interface is the ":<config>.<iface>" part of the parent path.
        iface = os.path.basename(os.path.dirname(real)).rsplit(".", 1)[-1]
        with open(os.path.join(path, "device/report_descriptor"), "rb") as f:
            desc = f.read()
        driver = os.path.basename(
            os.path.realpath(os.path.join(path, "device/driver")))
        nodes.append({
            "dev": "/dev/" + os.path.basename(path),
            "pid": "%04x" % pid,
            "model": TRITON_PIDS.get(pid, "other"),
            "name": fields.get("HID_NAME", ""),
            "interface": iface,
            "driver": driver,
            "reports": {"%s 0x%02x" % k: v
                        for k, v in sorted(parse_report_lengths(desc).items())},
        })
    return nodes


def report_length(node, rid):
    """Return the output length from the descriptor, or None if absent."""
    return node["reports"].get("output 0x%02x" % rid)


class Hid:
    """Write haptic output reports to one hidraw node."""

    def __init__(self, node):
        self.node = node
        self.fd = os.open(node["dev"], os.O_RDWR)

    def send(self, rid, *fields):
        """Write one report. Return the bytes as hex text."""
        # The descriptor is the authority for the length.
        data = pack(rid, fields, report_length(self.node, rid))
        os.write(self.fd, data)
        return data.hex()

    def stop(self):
        """Stop the 0x80 rumble motors. Ignore write errors."""
        try:
            self.send(RUMBLE, 0, 0, 0, 0, 0, 0)
        except OSError:
            pass


def open_first(rid=LFO):
    """Open the first Valve hidraw node that has output report rid."""
    nodes = [n for n in valve_hidraw_nodes()
             if report_length(n, rid) is not None]
    if not nodes:
        raise SystemExit("No Steam Controller hidraw node found. Connect "
                         "the controller. If it is connected, see "
                         "'Permissions' in README.md.")
    try:
        return Hid(nodes[0])
    except PermissionError:
        raise SystemExit(f"No write access to {nodes[0]['dev']}. See "
                         "'Permissions' in README.md.") from None
