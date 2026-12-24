"""Entry point: a WebSocket server that hands each task to the harness."""

import harness  # also puts upstream/ on the path  # isort: skip

import taskbridge  # pylint: disable=wrong-import-order

if __name__ == "__main__":
  taskbridge.run(harness.solve)
