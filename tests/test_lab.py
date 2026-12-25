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


def test_practice_copies_point_at_the_chosen_provider(tmp_path, monkeypatch, capsys):
  for model, lines in {
      "gemini/gemini-3.5-flash-lite": ["model_api: gemini/gemini-3.5-flash-lite"],
      "bedrock/zai.glm-5": ["model_api: openai-compatible/zai.glm-5", f"model_base_url: {lab.BEDROCK}"],
  }.items():
    monkeypatch.setattr(sys, "argv", ["lab.py", "localize", str(ROOT), str(tmp_path / "copy"),
                                      "--model", model, "--settings", "CHECK_ROUNDS=0"])
    lab.main()
    text = (tmp_path / "copy" / "submission.yaml").read_text()
    assert all(line in text.splitlines() for line in lines) and '  CHECK_ROUNDS: "0"' in text
    assert text.count("model_api:") == 1 and "google-cloud/gemini-4-hydrogen\nmodel" not in text
  assert lab.BEDROCK in (ROOT / ".github/workflows/dev-run.yml").read_text()
  capsys.readouterr()


def test_the_stand_in_model_never_gives_a_score(tmp_path, monkeypatch, capsys):
  save(tmp_path, "whole", 0.6)
  file = tmp_path / "whole" / "results.json"
  file.write_text(json.dumps({**json.loads(file.read_text()), "model": "openai-compatible/stand-in"}))
  assert lab.measured(tmp_path) == set()
  assert "| whole | not measured |" in lab.table(tmp_path) and "Mean" not in lab.table(tmp_path)
  monkeypatch.setattr(sys, "argv", ["lab.py", "localize", str(ROOT), str(tmp_path / "copy"), "--model", "stand-in"])
  lab.main()
  assert "model_api: openai-compatible/stand-in" in (tmp_path / "copy" / "submission.yaml").read_text().splitlines()
  capsys.readouterr()


def test_list_price_counts_cached_tokens_once():
  tokens = {"input": 1_000_000, "cache": 500_000, "output": 10_000}
  assert lab.dollars("gemini/gemini-3.5-flash-lite", tokens) == pytest.approx(0.19)
  assert lab.dollars("google-cloud/glm-5.2", tokens) == pytest.approx(0.814)
  assert lab.dollars("openai-compatible/zai.glm-5", tokens) == pytest.approx(1.032)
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
