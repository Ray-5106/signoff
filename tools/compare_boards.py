"""How well do the 29 public tasks predict the 56 hidden ones?

    python tools/compare_boards.py

Compares both views of the public leaderboard, saved in docs/, for the
sponsored models that reach the 0.138 minimum on the hidden tasks. Every
number that the write-up quotes about this comes from here.
"""

from __future__ import annotations

import csv
import pathlib
import statistics

DOCS = pathlib.Path(__file__).resolve().parent.parent / "docs"


def scores(name: str) -> dict[str, dict[str, float]]:
  board: dict[str, dict[str, float]] = {}
  with (DOCS / name).open(encoding="utf-8") as file:
    for row in csv.DictReader(l for l in file if not l.startswith("#")):
      board.setdefault(row["model"], {})[row["harness"]] = float(row["score"])
  return board


def compare() -> dict[str, float]:
  public, hidden = scores("leaderboard_dev.csv"), scores("leaderboard.csv")
  models = [m for m in hidden if max(hidden[m].values()) >= 0.138]
  gaps, spread, same, loss = [], [], 0, []
  for m in models:
    difference = {h: public[m][h] - hidden[m][h] for h in hidden[m]}
    gaps += difference.values()
    spread += [d - statistics.mean(difference.values()) for d in difference.values()]
    winners = [h for h, score in public[m].items() if score == max(public[m].values())]
    top = max(hidden[m].values())
    same += any(hidden[m][h] == top for h in winners)  # a tie counts in favour
    loss.append(statistics.mean(top - hidden[m][h] for h in winners))
  free = len(spread) - len(models)
  noise = (sum(d * d for d in spread) / free) ** 0.5
  return {
      "models": len(models), "pairs": len(gaps),
      "public minus hidden, mean": statistics.mean(gaps),
      "public winner also wins hidden": same,
      "score lost by picking the public winner, mean": statistics.mean(loss),
      "scatter of one harness around its model, SD": noise,
      "scatter of a difference between two harnesses, SD": noise * 2 ** 0.5,
  }


if __name__ == "__main__":
  for name, value in compare().items():
    print(f"{name}: {value if isinstance(value, int) else round(value, 3)}")
