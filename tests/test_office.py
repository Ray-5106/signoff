"""The whole workflow against a scripted model, including the bad endings.

The first test replays how two runs of the published baseline scored zero: the
agent's session ended in the middle of the work with nothing on disk.
"""

import asyncio
import json

import openai
import pytest

import engine
import fake_model
import fakes
from signoff import agent, dataroom, office, settings

BRIEF = """You are working in `{0}`. Size the footings and write the memo
`{0}/output/memo.md`. Log the result in the case tracking."""
MEMO = "# Footing memo\nThe footing at C1 is 42 in wide, by Addendum 1, and the bearing pressure is 2,180 psf.\n"
DECLARE = ("deliverables", {"action": "declare", "files": [{"path": "output/memo.md"}]})
WRITE = ("write_file", {"path": "output/memo.md", "content": MEMO})
SUMMARY = {"text": "The footings are adequate. " + "The memo gives the width, the governing addendum and the pressure. " * 4}
FILED = {"calls": [("file_report", {"findings": []})]}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
  monkeypatch.setattr(dataroom, "SYSTEM_DIRS", ())
  slept = []
  real = asyncio.sleep

  async def sleep(seconds, *a):
    if seconds > 0.2:
      slept.append(seconds)
      seconds = 0
    await real(seconds, *a)

  monkeypatch.setattr(asyncio, "sleep", sleep)
  return slept


def play(tmp_path, script, seconds=7200.0, brief=BRIEF):
  folder = fakes.project(tmp_path / "job")
  session = fakes.FakeSession(folder, brief.format(folder), seconds)
  server = fake_model.Server(script)
  engine.client = openai.AsyncOpenAI(base_url=server.url, api_key="x", max_retries=0, timeout=20)
  engine.MODEL = "gemini-helium"
  try:
    answer = asyncio.run(office.solve(session))
  finally:
    server.close()
  return answer, session, folder, server


def last_user(messages):
  return [m for m in messages if m["role"] == "user"][-1]["content"]


def test_stopping_early_is_sent_back(tmp_path):
  script = fake_model.Script([
      {"calls": [("bash", {"command": "ls"})]},
      {"text": "Now the case tracking. Let me check API access."},  # the baseline's last words
      {"calls": [DECLARE, WRITE]},
      SUMMARY,
  ], [FILED])
  answer, session, folder, _ = play(tmp_path, script)
  assert (folder / "output/memo.md").read_text() == MEMO
  assert answer == SUMMARY["text"].strip()
  assert "no promised files are recorded" in last_user(script.seen["maker"][2])
  assert len(script.seen["checker"]) == 1
  assert any("done" in l for l in session.logs)


STARTER = """You are working in `{0}`. Complete the starter file
`{0}/task.md` with the memo."""


def test_an_untouched_starter_file_is_never_accepted_as_the_work(tmp_path):
  # the brief names only a file that is already there, so no name is "missing"
  script = fake_model.Script([{"text": "All done."}] * 3 + [
      {"calls": [("write_file", {"path": "task.md", "content": MEMO})]},  # never declared
      SUMMARY,
      SUMMARY,
  ], [FILED])
  answer, session, folder, _ = play(tmp_path, script, brief=STARTER)
  assert (folder / "task.md").read_text() == MEMO and answer == SUMMARY["text"].strip()
  for turn in (1, 2, 3):
    assert "has changed since the start" in last_user(script.seen["maker"][turn])
  assert len(script.seen["maker"]) == 5  # accepted as soon as the work was there
  assert len(script.seen["checker"]) == 1  # and checked, although never declared


def test_work_declared_after_it_was_written_is_not_called_the_original(tmp_path):
  script = fake_model.Script([
      {"calls": [("write_file", {"path": "task.md", "content": MEMO})]},
      {"calls": [("deliverables", {"action": "declare", "files": [{"path": "task.md"}]})]},
      SUMMARY,
  ], [FILED])
  _, session, _, _ = play(tmp_path, script, brief=STARTER)
  assert not any("sent back" in l for l in session.logs), session.logs


def test_a_declared_starter_that_was_not_edited_is_sent_back(tmp_path):
  script = fake_model.Script([
      {"calls": [("deliverables", {"action": "declare", "files": [{"path": "task.md"}]})]},
      {"text": "All done."},
      {"calls": [("write_file", {"path": "task.md", "content": MEMO})]},
      SUMMARY,
  ], [FILED])
  play(tmp_path, script, brief=STARTER)
  assert "still the original file" in last_user(script.seen["maker"][2])


def test_a_brief_without_files_can_be_closed(tmp_path):
  script = fake_model.Script([
      {"calls": [("deliverables", {"action": "declare", "drop": ["none"]})]},
      SUMMARY,
      SUMMARY,
  ], [FILED])
  _, session, _, _ = play(tmp_path, script, brief="Answer from the files in `{0}`: which footing width governs?")
  assert sum("sent back" in l for l in session.logs) <= 1


def test_a_dead_model_is_replaced_and_work_goes_on(tmp_path):
  script = fake_model.Script([
      {"calls": [DECLARE, ("ledger", {"action": "add_or_update", "rows": [
          {"document": "Addendum_1.docx", "clause": "4.2.2", "requirement": "min width",
           "value": "42 in", "status": "met", "evidence": "memo"}]})]},
      {"status": 400, "error": "the conversation cannot be processed"},
      {"calls": [WRITE]},
      SUMMARY,
  ], [FILED])
  answer, session, folder, _ = play(tmp_path, script)
  taken_over = last_user(script.seen["maker"][2])
  assert "taking over" in taken_over and "min width = 42 in" in taken_over
  assert "output/memo.md" in taken_over
  assert (folder / "output/memo.md").exists() and answer.startswith("The footings")


def test_dropped_streams_errors_and_rate_limits_are_waited_out(tmp_path, quick):
  script = fake_model.Script([
      {"drop": True, "text": "half an answer"},
      {"status": 503, "error": "overloaded"},
      {"status": 429, "error": "Quota exceeded. Please retry in 41.5s."},
      {"calls": [DECLARE, WRITE]},
      SUMMARY,
  ], [FILED])
  answer, _, folder, _ = play(tmp_path, script)
  assert (folder / "output/memo.md").exists() and answer.startswith("The footings")
  assert any(42 <= s <= 44 for s in quick), quick  # the server's own hint
  assert not any("half an answer" in json.dumps(m) for m in script.seen["maker"][-1])


def test_daily_quota_ends_the_run_honestly(tmp_path):
  script = fake_model.Script([
      {"calls": [DECLARE]},
      {"status": 429, "error": "GenerateRequestsPerDayPerProjectPerModel-FreeTier, limit 20"},
  ], [FILED])
  answer, session, _, server = play(tmp_path, script)
  assert len(server.requests) == 2 and "before a deliverable was completed" in answer
  assert sum("stopped by a daily limit" in l for l in session.logs) == 1


def test_checker_findings_are_fixed(tmp_path):
  fixed = MEMO.replace("2,180", "2,310")
  finding = {"severity": "hard", "defect": "pressure ignores RFI-12", "source": "rfi12.eml",
             "should_be": "2,310 psf", "how_verified": "recomputed with 36 kip"}
  script = fake_model.Script([
      {"calls": [DECLARE, WRITE]},
      SUMMARY,
      {"calls": [("write_file", {"path": "output/memo.md", "content": fixed})]},
      {"text": SUMMARY["text"] + " The pressure uses RFI-12."},
  ], [
      {"calls": [("bash", {"command": "echo hacked > output/memo.md"})]},  # a checker must not edit
      {"calls": [("file_report", {"findings": [finding]})]},
  ])
  answer, session, folder, _ = play(tmp_path, script)
  sent = last_user(script.seen["maker"][2])
  assert "pressure ignores RFI-12" in sent and "Should be: 2,310 psf" in sent
  assert (folder / "output/memo.md").read_text() == fixed
  assert any("restored" in l for l in session.logs) and answer.endswith("RFI-12.")


def test_checker_has_no_writing_tools(tmp_path):
  script = fake_model.Script([{"calls": [DECLARE, WRITE]}, SUMMARY], [FILED])
  _, _, _, server = play(tmp_path, script)
  asked = [r for r in server.requests if fake_model.role(r) == "checker"][0]
  names = {t["function"]["name"] for t in asked["tools"]}
  assert names == {"bash", "read_file", "search_docs", "read_doc", "look", "file_report"}


def test_a_late_break_is_undone(tmp_path):
  script = fake_model.Script([
      {"calls": [DECLARE, WRITE]}, SUMMARY,
      {"calls": [("bash", {"command": ": > output/memo.md"})]},
      SUMMARY,
  ], [{"calls": [("file_report", {"findings": [{"severity": "hard", "defect": "x", "how_verified": "y"}]})]}])
  _, session, folder, _ = play(tmp_path, script)
  assert (folder / "output/memo.md").read_text() == MEMO
  assert any("restored" in l for l in session.logs)


def test_pictures_are_shown_and_a_blind_model_recovers(tmp_path):
  def refuse_if_picture(request):
    has = any(isinstance(m["content"], list) for m in request["messages"] if m["role"] == "user")
    return {"status": 400, "error": "image input is not supported"} if has else {"calls": [DECLARE, WRITE]}

  script = fake_model.Script([
      {"calls": [("look", {"path": "A-101.png", "box": [0, 0, 0.5, 0.5]})]},
      refuse_if_picture, {"calls": [DECLARE, WRITE]}, SUMMARY,
  ], [FILED])
  _, _, _, server = play(tmp_path, script)
  shown = server.requests[1]["messages"][-1]
  assert shown["role"] == "user" and shown["content"][1]["image_url"]["url"].startswith("data:image/")
  after = server.requests[2]
  assert "look" not in {t["function"]["name"] for t in after["tools"]}
  assert not any(isinstance(m["content"], list) for m in after["messages"])


def test_long_jobs_keep_the_register_when_turns_are_dropped(tmp_path, monkeypatch):
  monkeypatch.setattr(engine, "COMPACT_AT_TOKENS", 9000)
  row = {"document": "SDC-07_Rev2.pdf", "clause": "5.1", "requirement": "settlement limit", "value": "0.75 in"}
  steps = [{"calls": [DECLARE, ("ledger", {"action": "add_or_update", "rows": [row]})]}]
  steps += [{"calls": [("bash", {"command": f"seq {n} {n + 900}"})]} for n in range(16)]

  def next_step(request):
    if "will be removed" in str(request["messages"][-1]["content"]):
      return {"text": "NOTES: read the criteria; sizing in progress."}
    return steps.pop(0) if steps else (
        {"calls": [WRITE, ("ledger", {"action": "add_or_update", "rows": [
            {"id": "R1", "status": "met", "evidence": "0.4 in"}]})]}
        if not (tmp_path / "job/output/memo.md").exists() else SUMMARY)

  script = fake_model.Script([next_step], [FILED])
  answer, session, _, _ = play(tmp_path, script)
  final = json.dumps(script.seen["maker"][-1])
  assert "NOTES: read the criteria" in final and "settlement limit = 0.75 in" in final
  assert answer.startswith("The footings")


def test_running_out_of_time_still_delivers_a_summary(tmp_path):
  script = fake_model.Script([{"calls": [DECLARE, WRITE]}, {"calls": [("bash", {"command": "sleep 1"})]}], [FILED])
  answer, _, folder, _ = play(tmp_path, script, seconds=9)
  assert (folder / "output/memo.md").exists() and "memo.md" in answer


def test_spending_guard(tmp_path, monkeypatch):
  monkeypatch.setattr(settings, "MAX_USD", 0.02)
  script = fake_model.Script([
      {"calls": [DECLARE, WRITE]}, {"calls": [("bash", {"command": "ls"})]}], [FILED])
  _, session, _, server = play(tmp_path, script)
  assert len(server.requests) < 40
  assert any("budget" in l for l in session.logs)


def test_the_contests_token_cap_ends_a_task_like_a_budget(tmp_path, monkeypatch):
  monkeypatch.setattr(settings, "MAX_TOKENS", 5000)  # far below what the script would use
  script = fake_model.Script([
      {"calls": [DECLARE, WRITE]}, {"calls": [("bash", {"command": "ls"})]}], [FILED])
  _, session, _, server = play(tmp_path, script)
  assert len(server.requests) < 40
  assert any("budget" in l for l in session.logs)


def test_tiny_job_without_documents(tmp_path):
  folder = tmp_path / "app"
  folder.mkdir()
  session = fakes.FakeSession(folder, "Create `hello.txt` with HELLO, then reply done.", 600)
  script = fake_model.Script([
      {"calls": [("write_file", {"path": "hello.txt", "content": "HELLO\n"})]}, {"text": "done"}])
  server = fake_model.Server(script)
  engine.client = openai.AsyncOpenAI(base_url=server.url, api_key="x", max_retries=0, timeout=20)
  answer = asyncio.run(office.solve(session))
  server.close()
  assert answer == "done" and (folder / "hello.txt").read_text() == "HELLO\n"
  assert [p.name for p in folder.iterdir()] == ["hello.txt"]  # nothing of ours is left behind


def test_meter_prices():
  m = agent.Meter()
  engine.MODEL = "gemini-helium"

  class Usage:
    prompt_tokens, completion_tokens, total_tokens = 1_000_000, 10_000, 1_100_000

    class prompt_tokens_details:
      cached_tokens = 900_000

  m.add(Usage)
  assert round(m.usd, 4) == round(0.1 * 1.5 + 0.9 * 0.075 + 0.1 * 7.5, 4)
