"""The practice-run tools: what counts as a score, and what does not."""

import csv
import importlib.util
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import compare_boards  # pylint: disable=wrong-import-position
import lab  # pylint: disable=wrong-import-position


def save(folder: pathlib.Path, task: str, score: float, cut: bool = False) -> None:
  (folder / task).mkdir(parents=True)
  row = {"id": task, "score": score, "measured": True, "status": "ok", "seconds": 60,
         "tokens": {"input": 1_000_000, "cache": 500_000, "output": 10_000}}
  data = {"tasks": [row], "model": "gemini/gemini-3.5-flash-lite", "judge_model": "judge"}
  (folder / task / "results.json").write_text(json.dumps(data))
  if cut:
    (folder / task / "cut_short.txt").write_text("cut short")


def test_a_run_ended_by_a_daily_limit_is_not_a_score(tmp_path):
  save(tmp_path, "whole", 0.6)
  save(tmp_path, "interrupted", 0.0, cut=True)
  assert lab.measured(tmp_path) == {"whole"}
  text = lab.table(tmp_path)
  assert "Mean **0.600** over the 1 measured task(s)" in text
  assert "| interrupted | not measured |" in text and "run again" in text


def test_plan_skips_finished_tasks_and_keeps_to_the_limit(tmp_path, monkeypatch, capsys):
  dev = tmp_path / "dev_set.yaml"
  dev.write_text("".join(f"- id: task-{n}\n  domain: Civil\n  grading: checks\n" for n in range(6)))
  save(tmp_path / "base", "task-0", 0.5)
  save(tmp_path / "base", "task-1", 0.0, cut=True)
  monkeypatch.setattr(sys, "argv", ["lab.py", "plan", str(dev), "all", "--done",
                                    str(tmp_path / "base"), "--limit", "3"])
  lab.main()
  assert capsys.readouterr().out.strip() == 'tasks=["task-1", "task-2", "task-3"]'


def test_list_price_counts_cached_tokens_once():
  tokens = {"input": 1_000_000, "cache": 500_000, "output": 10_000}
  assert lab.dollars("gemini/gemini-3.5-flash-lite", tokens) == pytest.approx(0.19)
  assert lab.dollars("someone/unknown-model", tokens) is None


def test_both_leaderboard_copies_cover_the_same_pairs():
  boards = []
  for name in ("leaderboard.csv", "leaderboard_dev.csv"):
    with (ROOT / "docs" / name).open(encoding="utf-8") as file:
      rows = list(csv.DictReader(l for l in file if not l.startswith("#")))
    boards.append({(r["model"], r["harness"]) for r in rows})
    assert all(0 <= float(r["score"]) <= 1 for r in rows)
  assert boards[0] == boards[1]
  assert compare_boards.compare()["pairs"] == 63


@pytest.mark.skipif(not importlib.util.find_spec("matplotlib"), reason="needs matplotlib")
def test_our_runs_are_drawn_beside_the_board(tmp_path):
  import figures  # pylint: disable=import-outside-toplevel

  save(tmp_path / "results" / "base", "whole", 0.6)
  assert [p["tasks"] for p in figures.experiments(tmp_path / "results")] == [1]
  figures.score_vs_cost(tmp_path, tmp_path / "results")
  assert (tmp_path / "figure2_score_vs_cost.png").stat().st_size > 50_000
