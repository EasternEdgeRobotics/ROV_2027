#!/usr/bin/env python3
"""Sets BlueStar's lights from brightness levels on stdin, one per line, 0 to 255.

StarStruck starts this and writes to it. To test it alone, run it and type
numbers.
"""

import argparse
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "libs" / "bluestar" / "python"))
import bluestar

# Sent again at this rate. The first messages after advertising can be dropped
# while rosbridge sets up the topic, and a restarted backend picks the level
# up without StarStruck sending anything.
RESEND_SECONDS = 0.2


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    bluestar.add_arguments(parser)
    rov = bluestar.open_from_args(parser.parse_args())

    level = 0
    done = False
    changed = threading.Event()

    def read_levels():
        nonlocal level, done

        for line in sys.stdin:
            try:
                level = max(0, min(255, int(line)))
                changed.set()
            except ValueError:
                print(f"lights.py: ignoring {line.strip()!r}", file=sys.stderr)

        done = True
        changed.set()

    threading.Thread(target=read_levels, daemon=True).start()

    # A new level goes out straight away, otherwise the countdown blinks would
    # wait on the next resend.
    while not done:
        rov.led = [level, level]
        rov.send()
        changed.wait(RESEND_SECONDS)
        changed.clear()

    # stdin closed: StarStruck has quit. Leave the lights off.
    rov.led = [0, 0]
    rov.close()


if __name__ == "__main__":
    main()
