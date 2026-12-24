"""The harness: one office for each task. The parts are in signoff/.

`solve(session)` is all the server needs: it takes a task session from
upstream/taskbridge.py, does the work and returns the closing summary.
"""

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
for folder in (HERE / "upstream", HERE):
  if str(folder) not in sys.path:
    sys.path.insert(0, str(folder))

from signoff.office import Office, solve  # pylint: disable=wrong-import-position

__all__ = ["Office", "solve"]
