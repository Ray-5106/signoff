"""The data room, the register's citation audit, the gate and the eyes."""

import asyncio
import io
import json
import zipfile

import openpyxl
import pytest

import fakes
from signoff import dataroom, eyes, gate, ledger

BRIEF = """You are working in `{0}`. Read task.md first. Size the footings and write
`{0}/output/submission.zip` holding `footings.xlsx` and `design_basis.md`."""


@pytest.fixture(autouse=True)
def anywhere(monkeypatch):
  monkeypatch.setattr(dataroom, "SYSTEM_DIRS", ())


@pytest.fixture
def desk(tmp_path):
  folder = fakes.project(tmp_path / "job")
  session = fakes.FakeSession(folder, BRIEF.format(folder))
  room = dataroom.DataRoom(session)
  asyncio.run(room.open(session.instruction, 60))
  return session, room, folder


def test_index_reads_every_kind_and_notes_status(desk):
  _, room, _ = desk
  by_name = {d.name: d for d in room.docs}
  assert len(room.docs) == 8 and not [d for d in room.docs if d.error]
  assert "2,400 psf" in by_name["SDC-07_Rev2.pdf"].text
  assert any("no text layer" in n for n in by_name["SDC-07_Rev2.pdf"].notes)
  assert any("SUPERSEDED BY REV 2" in n for n in by_name["SDC-07_Rev1_old.pdf"].notes)
  assert "42 in" in by_name["Addendum_1.docx"].text
  assert "hidden sheet: Notes" in by_name["loads.xlsx"].notes
  assert "=B2+C2" in by_name["loads.xlsx"].text
  assert "36 kip" in by_name["rfi12.eml"].text
  assert "PUMP HOUSE PLAN" in by_name["S-101.dxf"].text
  catalog = room.catalog()
  assert "Order of precedence" in catalog and "hidden sheet" in catalog


def test_tables_keep_their_columns(desk):
  _, room, _ = desk
  row = next(l for l in room.resolve("SDC-07_Rev2.pdf").text.splitlines() if "S1" in l)
  assert row.split() == ["S1", "4,000", "0.50"] and "   " in row.strip()


def test_search_and_read(desk):
  _, room, folder = desk
  assert "SDC-07_Rev2.pdf" in room.search("net allowable bearing")
  assert "p.1" in room.search("exposure S1 4,000")
  assert "no match" in room.search("helicopter")
  assert "Addendum No. 1" in asyncio.run(room.read("Addendum_1.docx"))
  assert "RFI-12" in asyncio.run(room.read("loads.xlsx", "Notes"))
  (folder / "output" / "mine.csv").write_text("a,b\n1,2\n")
  assert "1,2" in asyncio.run(room.read(str(folder / "output" / "mine.csv")))


@pytest.mark.parametrize("document,clause,value,expect", [
    ("SDC-07 Rev 2", "4.2.1", "2,400 psf", ""),
    ("SDC-07_Rev2.pdf", "Table 5-2", "w/cm 0.45", ""),
    ("SDC-07_Rev2.pdf", "5.1", "0.75 in", ""),
    ("SDC-07_Rev2.pdf", "4.2.9", "2,400 psf", "does not appear"),
    ("SDC-07_Rev2.pdf", "4.2.1", "3,000 psf", "does not appear anywhere"),
    ("SDC-07_Rev1_old.pdf", "4.2.1", "3,000 psf", "still in force"),
    ("ACI 999 handbook", "7.1", "1", "no document"),
])
def test_citation_audit(desk, document, clause, value, expect):
  _, room, _ = desk
  verdict = room.audit_citation(document, clause, value)
  assert (verdict == "") if expect == "" else (expect in verdict), verdict


def test_ledger_flags_wrong_rows_and_wants_evidence(desk):
  _, room, _ = desk
  book = ledger.Ledger(room)
  out = book.put([
      {"document": "SDC-07_Rev2.pdf", "clause": "4.2.1", "requirement": "bearing",
       "value": "2400 psf", "kind": "hard", "status": "met"},
      {"document": "SDC-07_Rev1_old.pdf", "clause": "4.2.1", "requirement": "bearing old",
       "value": "3000 psf"},
      {"nonsense": 1},
  ])
  assert "R1 saved\n" in out and "R2 saved: CHECK" in out and "skipped" in out
  waiting = "\n".join(book.problems())
  assert "R1 is marked met with no evidence" in waiting and "R2 is still open" in waiting
  book.put({"id": "R1", "evidence": "max 2,180 psf in footings.xlsx"})
  book.put({"id": "R2", "status": "na"})
  assert book.problems() == []
  assert json.loads(book.export("json"))[0]["id"] == "R1"
  assert b"SDC-07" in book.export("csv")


def _zip(**files):
  out = io.BytesIO()
  with zipfile.ZipFile(out, "w") as z:
    for name, data in files.items():
      z.writestr(name.replace("__", "/").replace("_dot_", "."), data)
  return out.getvalue()


def _book(formula=False):
  book = openpyxl.Workbook()
  book.active.title = "Footings"
  book.active.append(["id", "width_in"])
  book.active.append(["F1", "=6*7" if formula else 42])
  out = io.BytesIO()
  book.save(out)
  return out.getvalue()


def test_gate(desk):
  session, room, folder = desk
  g = gate.Gate(session, room)
  g.read_brief(session.instruction)
  assert g.mentioned == ["submission.zip", "footings.xlsx", "design_basis.md"]
  target = folder / "output" / "submission.zip"

  async def flow():
    first = await g.check()
    assert not first.passed  # nothing delivered at all
    await g.declare([{"path": str(target), "members": ["footings.xlsx", "design_basis.md"],
                      "sheets": [{"name": "Footings", "columns": ["id", "width_in"]}]}])
    assert await g.missing() == [str(target)]
    assert "does not exist" in (await g.check()).problems[0]
    target.write_bytes(b"not a zip")
    assert "does not open" in (await g.check()).problems[0]
    target.write_bytes(_zip(sub__footings_dot_xlsx=_book()))
    problems = " ".join((await g.check()).problems)
    assert "inside a subfolder" in problems and "design_basis.md is missing" in problems
    target.write_bytes(_zip(footings_dot_xlsx=_book(True), design_basis_dot_md="Width TBD for all of the footings here"))
    report = await g.check()
    advice = " ".join(report.advice)
    assert report.passed and "placeholders" in advice and "without a stored value" in advice
    good = _zip(footings_dot_xlsx=_book(), design_basis_dot_md="The governing width is 42 in, by Addendum 1.")
    target.write_bytes(good)
    report = await g.check()
    assert report.passed and not report.advice, report
    target.write_bytes(b"broken by a late edit")
    assert not (await g.check()).passed
    assert await g.restore("test") == [str(target)]
    assert target.read_bytes() == good

  asyncio.run(flow())


def test_gate_notices_an_untouched_stub(desk):
  session, room, folder = desk
  stub = folder / "output" / "solution.py"
  stub.write_text("raise SystemExit('stub')\n")
  g = gate.Gate(session, room)

  async def flow():
    await g.remember_start()
    await g.declare([{"path": "output/solution.py"}])
    assert "still the original" in (await g.check()).problems[0]
    stub.write_text("print('x'\n")
    assert "does not compile" in (await g.check()).problems[0]
    stub.write_text("print('x')\n")
    assert (await g.check()).passed

  asyncio.run(flow())


def test_eyes(desk):
  _, _, folder = desk
  from PIL import Image
  for name, page, box in [
      ("criteria/SDC-07_Rev2.pdf", 2, None),
      ("criteria/SDC-07_Rev2.pdf", 1, [0, 0, 0.5, 0.25]),
      ("drawings/A-101.png", 1, None),
      ("drawings/A-101.png", 1, [0.05, 0.05, 0.35, 0.4]),
      ("drawings/S-101.dxf", 1, None),
  ]:
    data, mime, note = eyes.picture(name, (folder / name).read_bytes(), page, box)
    image = Image.open(io.BytesIO(data))
    assert max(image.size) <= 1901 and mime.startswith("image/") and note
    assert image.convert("L").getextrema()[0] < 128, name  # something is drawn
  with pytest.raises(ValueError):
    eyes.picture("a.pdf", (folder / "criteria/SDC-07_Rev2.pdf").read_bytes(), 9)


def test_large_files_arrive_whole(tmp_path):
  folder = tmp_path / "big"
  folder.mkdir()
  data = bytes(range(256)) * 90_000  # 23 MB
  (folder / "big.bin").write_bytes(data)
  session = fakes.FakeSession(folder, "x")
  assert asyncio.run(dataroom.fetch(session, str(folder / "big.bin"))) == data
