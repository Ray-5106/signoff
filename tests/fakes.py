"""A stand-in evaluator session that works on a local folder, and sample documents.

Nothing here comes from the benchmark: the project is invented for the tests.
"""

import asyncio
import base64
import io
import os
import pathlib
import subprocess
import time

import taskbridge


class FakeSession:
  """The parts of taskbridge.Session that the harness uses, run on a folder."""

  def __init__(self, folder, instruction, seconds=3600.0):
    self.workdir = str(folder)
    self.instruction = instruction
    self.limits = {"agent_timeout_sec": seconds, "exec_timeout_sec": 600}
    self.mcp_servers = []
    self.deadline = time.monotonic() + seconds
    self.final_message = ""
    self.cancelled = asyncio.Event()
    self.logs, self.usages = [], []

  def time_left(self):
    return self.deadline - time.monotonic()

  async def exec(self, command, timeout_sec=120):
    try:
      done = await asyncio.to_thread(
          subprocess.run, ["bash", "-c", command], cwd=self.workdir,
          capture_output=True, timeout=timeout_sec, check=False,
      )
    except subprocess.TimeoutExpired as exc:  # as docs/protocol.md describes
      text = (exc.stdout or b"").decode("utf-8", "replace")
      return {"exit_code": 124, "output": text, "truncated": False, "timed_out": True}
    return {
        "exit_code": done.returncode,
        "output": (done.stdout + done.stderr).decode("utf-8", "replace"),
        "truncated": False, "timed_out": False,
    }

  def _path(self, path):
    return path if path.startswith("/") else os.path.join(self.workdir, path)

  async def read_result(self, path):
    try:
      data = pathlib.Path(self._path(path)).read_bytes()
    except OSError as exc:
      return {"ok": False, "error": str(exc)}
    cap = 10_000_000
    return {
        "ok": True, "content_b64": base64.b64encode(data[:cap]).decode(),
        "size": len(data), "truncated": len(data) > cap,
    }

  async def read_file(self, path):
    result = await self.read_result(path)
    if not result["ok"]:
      raise taskbridge.TaskError(result["error"])
    return base64.b64decode(result["content_b64"])

  async def write_file(self, path, data, append=False):
    target = pathlib.Path(self._path(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    data = data.encode() if isinstance(data, str) else data
    with open(target, "ab" if append else "wb") as f:
      f.write(data)
    return target.stat().st_size

  async def log(self, text):
    self.logs.append(text)

  async def usage(self, model, i=0, o=0, c=0):
    self.usages.append((i, o, c))


def pdf(pages):
  import pymupdf
  doc = pymupdf.open()
  for text in pages:
    page = doc.new_page()
    if text is None:  # a scanned page: a picture of text, with no text layer
      from PIL import Image, ImageDraw
      image = Image.new("RGB", (600, 200), "white")
      ImageDraw.Draw(image).text((20, 80), "STAMPED: APPROVED WITH COMMENTS", "black")
      out = io.BytesIO()
      image.save(out, "PNG")
      page.insert_image(pymupdf.Rect(50, 50, 550, 220), stream=out.getvalue())
      continue
    for n, line in enumerate(text.splitlines()):
      page.insert_text((50, 60 + 14 * n), line, fontsize=10, fontname="cour")
  return doc.tobytes()


CRITERIA = """STRUCTURAL DESIGN CRITERIA - PUMP HOUSE
Document SDC-07 Rev 2        Issued 2026-05-04
Supersedes SDC-07 Rev 1
1 General
1.1 Order of precedence: addenda, then this document, then the guide specification.
4.2 Bearing
4.2.1 The net allowable bearing pressure shall not exceed 2,400 psf.
4.2.2 Minimum footing width shall be 36 in.
5 Settlement
5.1 Total settlement shall not exceed 0.75 in.
Table 5-2  Exposure    f'c (psi)    w/cm
           S0          2,500        0.60
           S1          4,000        0.50
           S2          4,500        0.45"""

OLD = """STRUCTURAL DESIGN CRITERIA - PUMP HOUSE
Document SDC-07 Rev 1        Issued 2025-01-15
SUPERSEDED BY REV 2 - DO NOT USE
4.2.1 The net allowable bearing pressure shall not exceed 3,000 psf."""


def project(folder):
  """Writes a small invented project into a folder."""
  import docx
  import ezdxf
  import openpyxl
  from PIL import Image, ImageDraw

  folder = pathlib.Path(folder)
  (folder / "criteria").mkdir(parents=True)
  (folder / "drawings").mkdir()
  (folder / "mail").mkdir()
  (folder / "output").mkdir()
  (folder / "criteria" / "SDC-07_Rev2.pdf").write_bytes(pdf([CRITERIA, None]))
  (folder / "criteria" / "SDC-07_Rev1_old.pdf").write_bytes(pdf([OLD]))
  book = openpyxl.Workbook()
  sheet = book.active
  sheet.title = "Loads"
  sheet.append(["column", "dead_kip", "live_kip"])
  sheet.append(["C1", 40, 22])
  sheet.append(["C2", 55, 31])
  sheet["D1"] = "total_kip"
  sheet["D2"] = "=B2+C2"
  notes = book.create_sheet("Notes")
  notes.sheet_state = "hidden"
  notes.append(["C2 live load was revised to 36 kip by RFI-12"])
  book.save(folder / "loads.xlsx")
  word = docx.Document()
  word.add_heading("Addendum No. 1", 1)
  word.add_paragraph("Clause 4.2.2: minimum footing width is changed to 42 in.")
  table = word.add_table(rows=2, cols=2)
  for cell, text in zip([c for r in table.rows for c in r.cells], ["Item", "Value", "Width", "42 in"]):
    cell.text = text
  word.save(folder / "criteria" / "Addendum_1.docx")
  (folder / "mail" / "rfi12.eml").write_text(
      "From: a@example.com\nTo: b@example.com\nSubject: RFI-12 live load at C2\n"
      "Date: Mon, 1 Jun 2026 10:00:00 +0000\nContent-Type: text/plain\n\n"
      "Use 36 kip live load at C2.\n"
  )
  drawing = ezdxf.new(units=2)
  space = drawing.modelspace()
  space.add_lwpolyline([(0, 0), (30, 0), (30, 20), (0, 20)], close=True)
  space.add_text("PUMP HOUSE PLAN", height=1).set_placement((2, 2))
  drawing.saveas(folder / "drawings" / "S-101.dxf")
  image = Image.new("RGB", (3000, 2000), "white")
  ImageDraw.Draw(image).rectangle((200, 200, 900, 700), outline="black", width=8)
  image.save(folder / "drawings" / "A-101.png")
  (folder / "task.md").write_text("See the brief.")
  return folder
