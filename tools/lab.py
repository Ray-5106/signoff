"""Helpers for practice runs on the public dev set. Not used by the harness.

    python tools/lab.py plan DEV_SET.yaml "all" --done results/base
    python tools/lab.py localize ENTRY TARGET --model gemini/gemini-helium --pace 7
    python tools/lab.py summary RUN_DIR
    python tools/lab.py table RESULTS_DIR

Scores are only ever read from the evaluator's own results.json.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
# Amazon Bedrock speaks the OpenAI protocol, so its models run as
# openai-compatible/<id> with this address and MODEL_API_KEY.
BEDROCK = "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
sys.path.insert(0, str(ROOT))

from signoff import settings  # pylint: disable=wrong-import-position


def dev_set(path: pathlib.Path) -> dict[str, dict[str, str]]:
  """Task ids of dev_set.yaml with their discipline and kind of grading."""
  tasks: dict[str, dict[str, str]] = {}
  current = None
  for line in path.read_text(encoding="utf-8").splitlines():
    start = re.match(r"- id: (\S+)", line)
    if start:
      current = tasks.setdefault(start.group(1), {})
    field = re.match(r"  (domain|grading): (.+)", line)
    if field and current is not None:
      current[field.group(1)] = field.group(2).strip()
  return tasks


def stand_in(model: str) -> bool:
  """Whether a run used the scripted model, whose results are never scores."""
  return model.endswith("/stand-in")


def cut_short(results: pathlib.Path) -> bool:
  """Whether a daily limit ended the run: its score says nothing about the harness."""
  return (results.parent / "cut_short.txt").exists()


def measured(folder: pathlib.Path) -> set[str]:
  """Tasks that already have a real score under a label."""
  done = set()
  for file in folder.glob("*/results.json"):
    if cut_short(file):
      continue
    data = json.loads(file.read_text(encoding="utf-8"))
    if stand_in(data.get("model") or ""):
      continue
    for task in data["tasks"]:
      if task["measured"]:
        done.add(task["id"])
  return done


def plan(a) -> None:
  known = list(dev_set(a.dev_set))
  names = [t.strip() for t in re.split(r"[,\s]+", a.tasks) if t.strip()]
  chosen = known if names in ([], ["all"]) else names
  unknown = [t for t in chosen if t not in known]
  if unknown:
    sys.exit(f"not a dev task: {', '.join(unknown)}")
  done = measured(a.done) if a.done and a.done.is_dir() else set()
  left = [t for t in chosen if t not in done]
  print(f"{len(left)} to run, {len(chosen) - len(left)} already measured", file=sys.stderr)
  if a.limit:
    left = left[: a.limit]
  print("tasks=" + json.dumps(left))


def localize(a) -> None:
  """Copies the entry with a model of your own, for runs on your own key."""
  if a.target.exists():
    shutil.rmtree(a.target)
  shutil.copytree(
      a.entry, a.target,
      ignore=shutil.ignore_patterns(".git", "artifacts", "__pycache__", ".pytest_cache"),
  )
  path = a.target / "submission.yaml"
  chosen = f"model_api: {a.model}"
  if a.model.startswith("bedrock/"):
    chosen = f"model_api: openai-compatible/{a.model.removeprefix('bedrock/')}\nmodel_base_url: {BEDROCK}"
  elif a.model == "stand-in":  # tools/plumbing_model.py; the real address is given to eval/run.py
    chosen = "model_api: openai-compatible/stand-in\nmodel_base_url: https://stand-in.example.org/v1"
  text = re.sub(r"(?m)^model_api:.*$", chosen, path.read_text(encoding="utf-8"))
  changes = dict(p.split("=", 1) for p in a.settings.split() if "=" in p)
  if a.pace:
    changes.setdefault("SECONDS_BETWEEN_CALLS", a.pace)
  for name, value in changes.items():
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", name) or not re.fullmatch(r"[\w.\-]*", value):
      sys.exit(f"bad setting: {name}={value}")
    line = f'  {name}: "{value}"'
    pattern = rf"(?m)^  {name}:.*$"
    text = (
        re.sub(pattern, line, text) if re.search(pattern, text)
        else text.rstrip("\n") + "\n" + line + "\n"
    )
  path.write_text(text, encoding="utf-8")
  git = ["git", "-C", str(a.target), "-c", "user.name=lab", "-c", "user.email=lab@localhost"]
  subprocess.run([*git, "init", "-q"], check=True)
  subprocess.run([*git, "add", "-A"], check=True)
  subprocess.run([*git, "commit", "-q", "-m", "local run"], check=True)
  print(text)


def dollars(model: str, tokens: dict | None) -> float | None:
  """List-price cost of a run's tokens, or None when either is unknown."""
  price = settings.price(model)
  if not price or not tokens:
    return None
  fresh, cached, out = price
  total, cache, output = (tokens.get(k) or 0 for k in ("input", "cache", "output"))
  return ((total - cache) * fresh + cache * cached + output * out) / 1e6


def rows(folder: pathlib.Path) -> list[dict]:
  """One row per task from every results.json under a folder."""
  out = {}
  for file in sorted(folder.rglob("results.json")):
    data = json.loads(file.read_text(encoding="utf-8"))
    cut = cut_short(file)
    fake = stand_in(data.get("model") or "")
    for task in data["tasks"]:
      row = {
          "task": task["id"], "score": task["score"], "measured": task["measured"] and not cut and not fake,
          "status": "daily limit, run again" if cut else task["status"], "minutes": round((task["seconds"] or 0) / 60, 1),
          "tokens": task["tokens"], "model": data["model"], "judge": data["judge_model"],
          "usd": dollars(data["model"], task["tokens"]),
      }
      if task["id"] not in out or row["measured"]:
        out[task["id"]] = row
  return sorted(out.values(), key=lambda r: r["task"])


def table(folder: pathlib.Path) -> str:
  """A Markdown table with the mean over measured tasks, clearly labelled."""
  found = rows(folder)
  if not found:
    return "No results.json yet."
  lines = ["| Task | Score | Minutes | Tokens in (cached) / out | List price | Status |",
           "|---|--:|--:|--:|--:|---|"]
  for r in found:
    t = r["tokens"] or {}
    size = f"{(t.get('input') or 0) / 1e6:.2f}M ({(t.get('cache') or 0) / 1e6:.2f}M) / {(t.get('output') or 0) / 1e3:.0f}k"
    cost = "" if r["usd"] is None else f"${r['usd']:.2f}"
    score = f"{r['score']:.3f}" if r["measured"] else "not measured"
    lines.append(f"| {r['task']} | {score} | {r['minutes']} | {size} | {cost} | {r['status']} |")
  good = [r for r in found if r["measured"]]
  if good:
    mean = sum(r["score"] for r in good) / len(good)
    lines.append(f"\nMean **{mean:.3f}** over the {len(good)} measured task(s)"
                 f" (the full dev set has 29). Model {good[0]['model']}, judge {good[0]['judge']}.")
  return "\n".join(lines)


def main() -> None:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  sub = ap.add_subparsers(dest="command", required=True)
  p = sub.add_parser("plan")
  p.add_argument("dev_set", type=pathlib.Path)
  p.add_argument("tasks")
  p.add_argument("--done", type=pathlib.Path)
  p.add_argument("--limit", type=int, default=0, help="at most this many tasks")
  p = sub.add_parser("localize")
  p.add_argument("entry", type=pathlib.Path)
  p.add_argument("target", type=pathlib.Path)
  p.add_argument("--model", required=True)
  p.add_argument("--pace", default="")
  p.add_argument("--settings", default="")
  for name in ("summary", "table"):
    sub.add_parser(name).add_argument("folder", type=pathlib.Path)
  a = ap.parse_args()
  if a.command == "plan":
    plan(a)
  elif a.command == "localize":
    localize(a)
  else:
    print(table(a.folder))


if __name__ == "__main__":
  main()
