"""Racing haptics for the 2026 Steam Controller.

Usage:
    steam-racing-haptics live [--game ac|ams2] [--config FILE] [--dry]
    steam-racing-haptics replay FILE [--speed X] [--config FILE] [--dry]
    steam-racing-haptics stats FILE [--config FILE]

You can also use "python3 -m steam_racing_haptics" for the command.
"""

import argparse
import sys
from collections import Counter

from . import games
from .controller import open_controller
from .engine import PRIORITY, RATE_HZ, Engine, load_config, ticks


def stats(game, path, cfg):
    """Run the engine on a log as fast as possible. Print a summary."""
    src = game.ReplaySource(path)
    records = [(t, game.to_frame(raw)) for t, raw in src.records]
    engine = Engine(cfg)
    n = 0
    won = Counter()
    raw = Counter()
    reports = Counter()
    abs_frames = 0
    for t, frame in ticks(records):
        n += 1
        out = engine.update(frame, t)
        abs_frames += bool(frame and frame.abs)
        for e, v in engine.levels.items():
            raw[e] += v > 0
        if engine.sent:
            won[engine.sent[0]] += 1
        for rid, _ in out:
            reports[hex(rid)] += 1
    secs = n / RATE_HZ
    print(f"{path}: {secs:.1f} s, {n} ticks, ABS flag on {abs_frames} ticks")
    print(f"{'effect':12}{'raw %':>8}{'plays %':>9}")
    for e in PRIORITY:
        print(f"{e:12}{100 * raw[e] / n:8.1f}{100 * won[e] / n:9.1f}")
    total = sum(reports.values())
    print(f"reports: {dict(reports)}, {total / secs:.1f}/s")
    print(f"driven axle: {engine.driven_axle()} "
          f"(votes {dict(engine.drive.votes)})")


def run(game, source, cfg, dry=False):
    """Read frames at RATE_HZ and send the reports to the controller."""
    hid = None if dry else open_controller()
    engine = Engine(cfg)
    last_print = 0.0
    try:
        for t, frame in games.samples(source, RATE_HZ, game.to_frame):
            for rid, fields in engine.update(frame, t):
                if hid:
                    hid.send(rid, *fields)
            if t - last_print >= 0.5:
                last_print = t
                if frame is None:
                    print("waiting for game data ...", flush=True)
                    continue
                lv =" ".join(f"{e[:4]} {v:.2f}"
                              for e, v in engine.levels.items())
                playing = engine.sent[0] if engine.sent else "-"
                print(f"{playing:10} {lv}  drive {engine.driven_axle()}",
                      flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        source.close()
        # Tones and pulses stop by themselves in tone_ms. Do not write to
        # the 0x80 motors unless they are in use (game rumble uses them).
        if hid and cfg["output"]["rumble_motors"]:
            hid.stop()


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="steam-racing-haptics", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    live = sub.add_parser("live", help="drive with the game running")
    replay = sub.add_parser("replay", help="play a log file in real time")
    replay.add_argument("path")
    replay.add_argument("--speed", type=float, default=1.0)
    st = sub.add_parser("stats", help="run a log file fast, print a summary")
    st.add_argument("path")
    for p in (live, replay, st):
        p.add_argument("--game", choices=sorted(games.GAMES), default="ac",
                       help="game adapter: ac (Assetto Corsa, default) or "
                       "ams2 (Automobilista 2)")
        p.add_argument("--config", help="TOML file with gains and switches")
    for p in (live, replay):
        p.add_argument("--dry", action="store_true",
                       help="do not send to the controller")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    game = games.load(args.game)
    if args.mode == "stats":
        stats(game, args.path, cfg)
    elif args.mode == "live":
        run(game, game.LiveSource(), cfg, args.dry)
    else:
        run(game, game.ReplaySource(args.path, args.speed), cfg, args.dry)
    return 0


if __name__ == "__main__":
    sys.exit(main())
