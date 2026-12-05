"""Game adapters. Each adapter reads telemetry from one game.

To add a game, write a module in this package and add it to GAMES.
The module must have:

    LiveSource()
        Reads from the running game.
    ReplaySource(path, speed=1.0)
        Plays a log file that LiveSource wrote. It must also have
        .records, a list of (time, raw packet), for the stats mode.
    to_frame(raw) -> engine.Frame
        Decodes one raw packet into a game-independent frame.

A source must have these members:

    poll()     Return the newest raw packet, or None. Do not block.
    close()    Stop the stream and release the resources.
    packets    Number of packets received.
    done       True when there is no more data (replay only).

The engine knows nothing about the game. It uses only Frame values.
"""

import importlib
import time

# Name on the command line: module in this package.
GAMES = {
    "ac": "assetto_corsa",
    "ams2": "automobilista2",
}

# Drop the sample when no packet comes for this time (seconds). This
# stops old data (for example, from a paused game) from driving effects.
SAMPLE_TIMEOUT = 0.25


def load(name):
    """Return the adapter module for a game name in GAMES."""
    return importlib.import_module(f"{__name__}.{GAMES[name]}")


def samples(source, rate_hz, decode):
    """Yield (time, decode(packet)) at a fixed rate.

    The value is None until the first packet comes, and None again when
    packets stop for SAMPLE_TIMEOUT. The rate does not change with the
    rate that the game sends.
    """
    period = 1.0 / rate_hz
    sample = None
    last_packet = 0.0
    next_tick = time.monotonic()
    while not getattr(source, "done", False):
        raw = source.poll()
        if raw is not None:
            sample = decode(raw)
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
