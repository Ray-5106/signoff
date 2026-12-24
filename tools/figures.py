"""Draws the write-up's figures from recorded data. Needs matplotlib.

    python tools/figures.py [--results DIR] [--out figures]

Nothing is typed in by hand: reference points come from docs/leaderboard.csv
and docs/baseline.json, our own from the evaluator's results.json files under
--results (one folder for each experiment). Without results, the figures show
the public reference data only and say so.
"""

from __future__ import annotations

import argparse
import csv
import json
import pathlib
import statistics
import subprocess
import sys

import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt  # pylint: disable=wrong-import-position

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
import lab  # pylint: disable=wrong-import-position

INK, SOFT, GRID, QUIET = "#191919", "#666666", "#e6e6e6", "#b9b9b9"
BLUE, ORANGE = "#257de0", "#f47230"
plt.rcParams.update({
    "font.family": ["Inter", "DejaVu Sans"], "font.size": 12, "text.color": INK,
    "axes.labelcolor": SOFT, "xtick.color": SOFT, "ytick.color": SOFT,
    "axes.edgecolor": GRID, "axes.linewidth": 1, "figure.facecolor": "white",
})


def heading(fig, title: str, subtitle: str) -> None:
  tall = fig.get_figheight()  # place by inches, so every figure looks the same
  fig.text(0.04, 1 - 0.34 / tall, title, fontsize=19, fontweight="bold", va="top")
  fig.text(0.04, 1 - 0.78 / tall, subtitle, fontsize=12.5, color=SOFT, va="top", linespacing=1.3)


def bare(ax) -> None:
  ax.spines[["top", "right"]].set_visible(False)
  ax.grid(True, color=GRID, linewidth=1)
  ax.set_axisbelow(True)
  ax.tick_params(length=0)


def leaderboard() -> list[dict]:
  lines = [l for l in (ROOT / "docs/leaderboard.csv").open() if not l.startswith("#")]
  rows = [r for r in csv.DictReader(lines) if r["cost_usd"]]
  return [{**r, "x": float(r["cost_usd"]), "y": float(r["score"])} for r in rows]


def frontier(points: list[dict]) -> list[dict]:
  """Points that no other point beats on both score and cost."""
  best, out = -1.0, []
  for p in sorted(points, key=lambda p: (p["x"], -p["y"])):
    if p["y"] > best:
      best = p["y"]
      out.append(p)
  return out


def score_vs_cost(out: pathlib.Path) -> None:
  """Public leaderboard: what does another dollar buy?"""
  points = [p for p in leaderboard() if p["y"] >= 0.138]
  line = frontier(points)
  fig, ax = plt.subplots(figsize=(11, 7.6), dpi=170)
  fig.subplots_adjust(left=0.08, right=0.965, top=0.815, bottom=0.135)
  bare(ax)
  ax.axvspan(3.24, 10.13, color=BLUE, alpha=0.07, linewidth=0)
  ax.step([p["x"] for p in line] + [44], [p["y"] for p in line] + [line[-1]["y"]],
          where="post", color=SOFT, linewidth=1.6, zorder=2)
  groups = [("Gemini Helium", BLUE), ("Gemini 4 Neon", ORANGE)]
  rest = [p for p in points if p["model"] not in dict(groups)]
  ax.scatter([p["x"] for p in rest], [p["y"] for p in rest], s=62, color=QUIET,
             edgecolor="white", linewidth=1.4, zorder=3, label="Other sponsored models")
  for name, color in groups:
    mine = [p for p in points if p["model"] == name]
    ax.scatter([p["x"] for p in mine], [p["y"] for p in mine], s=92, color=color,
               edgecolor="white", linewidth=1.6, zorder=4, label=name)
  ax.set_xscale("log")
  ax.set_xlim(1.9, 48)
  ax.set_ylim(0.1, 0.56)
  ax.set_xticks([2, 3, 5, 10, 20, 40], ["$2", "$3", "$5", "$10", "$20", "$40"])
  ax.xaxis.set_minor_locator(matplotlib.ticker.NullLocator())
  ax.set_xlabel("Cost per task at list prices (log scale)")
  ax.set_ylabel("Mean score, hidden test set")
  best = max((p for p in points if p["model"] == "Gemini Helium"), key=lambda p: p["y"])
  top = max(points, key=lambda p: p["y"])
  ax.annotate(f"{best['y']:.3f} for ${best['x']:.2f}", (best["x"], best["y"]),
              xytext=(-14, 16), textcoords="offset points", ha="right", fontweight="bold")
  ax.annotate(f"{top['y']:.3f} for ${top['x']:.2f}", (top["x"], top["y"]),
              xytext=(0, 14), textcoords="offset points", ha="center", fontweight="bold")
  ax.text(5.73, 0.545, "Nothing in this range\nbeats 0.484", ha="center", va="top",
          color=INK, fontsize=12, linespacing=1.3)
  ax.text(26, 0.532, "Best-value line", color=SOFT, fontsize=11.5, ha="left")
  ax.legend(loc="lower right", frameon=False, fontsize=12, handletextpad=0.3)
  models = {p["model"] for p in points}
  dearest_wins = sum(
      max((p for p in points if p["model"] == m), key=lambda p: p["x"])["y"]
      == max(p["y"] for p in points if p["model"] == m)
      for m in models
  )
  heading(fig, f"Paying {top['x'] / best['x']:.1f} times as much buys {100 * (top['y'] - best['y']):.0f} points",
          f"{len(points)} harness and model pairs from the public PLE-Bench leaderboard, sponsored models only."
          f" For {len(models) - dearest_wins} of {len(models)}\nmodels, the most expensive harness was not the best one.")
  fig.text(0.04, 0.018, "Source: ple-bench.com/leaderboard, copy of 24 December 2026. Models that never reach the"
           " 0.138 minimum are left out.", fontsize=10, color=SOFT)
  fig.savefig(out / "figure2_reference_score_vs_cost.png")
  plt.close(fig)


def own_cost_curve(results: pathlib.Path, out: pathlib.Path) -> None:
  """Our experiments on the dev set: one point for each folder of results."""
  found = []
  for folder in sorted(p for p in results.iterdir() if p.is_dir()):
    rows = [r for r in lab.rows(folder) if r["measured"] and r["usd"] is not None]
    if rows:
      found.append((folder.name, statistics.mean(r["usd"] for r in rows),
                    statistics.mean(r["score"] for r in rows), len(rows)))
  if not found:
    return
  fig, ax = plt.subplots(figsize=(11, 7), dpi=170)
  fig.subplots_adjust(left=0.08, right=0.965, top=0.83, bottom=0.11)
  bare(ax)
  ax.scatter([f[1] for f in found], [f[2] for f in found], s=100, color=BLUE, edgecolor="white", linewidth=1.6)
  for name, x, y, n in found:
    ax.annotate(f"{name} ({n} tasks)", (x, y), xytext=(9, 7), textcoords="offset points")
  ax.set_xlabel("Cost per task at list prices")
  ax.set_ylabel("Mean score, public dev set")
  heading(fig, "What each part of the harness costs and earns",
          "Each point is one experiment on the public dev set, graded by the official evaluator.")
  fig.savefig(out / "figure2_score_vs_cost.png")
  plt.close(fig)


BANDS = [
    ("Session ended in mid-work, nothing on disk", lambda t, s, no: t in no),
    ("File delivered, failed a pass/fail gate", lambda t, s, no: s == 0),
    ("Below 0.4", lambda t, s, no: s <= 0.4),
    ("0.4 to 0.7", lambda t, s, no: s <= 0.7),
    ("Above 0.7", lambda t, s, no: True),
]


def failures(results: pathlib.Path | None, out: pathlib.Path) -> None:
  """All 29 dev tasks: the published baseline and, once measured, ours."""
  base = json.loads((ROOT / "docs/baseline.json").read_text())
  scores = {t: v["score"] for t, v in base["tasks"].items()}
  ours = {}
  if results:
    ours = {r["task"]: r["score"] for r in lab.rows(results) if r["measured"]}
  groups, left = [], dict(scores)
  for title, test in BANDS:
    members = sorted((t for t in left if test(t, left[t], base["no_file"])), key=lambda t: left[t])
    groups.append((title, members))
    for t in members:
      del left[t]
  fig, ax = plt.subplots(figsize=(11, 12.6), dpi=170)
  fig.subplots_adjust(left=0.36, right=0.95, top=0.882, bottom=0.075)
  y, ticks, names = 0.0, [], []
  for title, members in groups:
    ax.text(-0.555, y - 0.05, title, fontweight="bold", fontsize=12.5, va="center",
            transform=ax.get_yaxis_transform())
    ax.text(1.0, y - 0.05, f"{len(members)} of 29", color=SOFT, fontsize=11.5, va="center",
            ha="right", transform=ax.get_yaxis_transform())
    y += 0.95
    for t in members:
      ax.plot([0, 1], [y, y], color=GRID, linewidth=1, zorder=1)
      if t in ours:
        ax.plot([scores[t], ours[t]], [y, y], color=QUIET, linewidth=2, zorder=2)
        ax.scatter([ours[t]], [y], s=84, color=BLUE, edgecolor="white", linewidth=1.5, zorder=4)
      else:
        ax.plot([0, scores[t]], [y, y], color=QUIET, linewidth=2, zorder=2)
      ax.scatter([scores[t]], [y], s=84, color="#8a8a8a", edgecolor="white", linewidth=1.5, zorder=3)
      ticks.append(y)
      names.append(t.replace("-", " "))
      y += 0.78
    y += 0.5
  ax.set_ylim(y - 0.4, -0.7)
  ax.set_xlim(-0.02, 1.02)
  ax.set_yticks(ticks, names, fontsize=11.5)
  ax.set_xticks([0, 0.2, 0.4, 0.6, 0.8, 1.0])
  ax.tick_params(length=0)
  ax.spines[:].set_visible(False)
  ax.set_xlabel("Score")
  mean = statistics.mean(scores.values())
  lost = sum(1 - s for s in scores.values())
  low = sum(1 - scores[t] for _, g in groups[:3] for t in g)
  sub = (f"Every public dev task, by how the organisers' own template run ended (Pi on Claude Opus 5.5, mean {mean:.3f}).\n"
         f"The 13 tasks at 0.4 or less hold {low / lost:.0%} of all the points that run lost.")
  if ours:
    sub += " Blue: Signoff."
  heading(fig, "Where a strong agent loses its points", sub)
  fig.text(0.04, 0.012, "Source: artifacts/manifest.json of the official submission template, 20 October 2026.",
           fontsize=10, color=SOFT)
  fig.savefig(out / ("figure3_failures.png" if ours else "figure3_reference_failures.png"))
  plt.close(fig)


def architecture(out: pathlib.Path) -> None:
  """Figure 1 is an SVG in docs/, converted here."""
  for name in ("figure1_architecture", "cover"):
    source = ROOT / "docs" / f"{name}.svg"
    if source.exists():
      subprocess.run(["rsvg-convert", "-z", "2", "-o", str(out / f"{name}.png"), str(source)], check=True)


def main() -> None:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--results", type=pathlib.Path)
  ap.add_argument("--label", default="base", help="the experiment shown in the failure figure")
  ap.add_argument("--out", type=pathlib.Path, default=ROOT / "figures")
  a = ap.parse_args()
  a.out.mkdir(parents=True, exist_ok=True)
  architecture(a.out)
  score_vs_cost(a.out)
  failures(a.results / a.label if a.results else None, a.out)
  if a.results:
    own_cost_curve(a.results, a.out)
  print("\n".join(str(p) for p in sorted(a.out.glob("*.png"))))


if __name__ == "__main__":
  main()
