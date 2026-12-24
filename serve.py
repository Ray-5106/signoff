"""Entry point: a WebSocket server that hands each task to the office."""

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "upstream")]

import taskbridge  # pylint: disable=g-import-not-at-top,wrong-import-position

from signoff.office import solve  # pylint: disable=g-import-not-at-top,wrong-import-position

if __name__ == "__main__":
  taskbridge.run(solve)
