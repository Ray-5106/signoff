"""The delivery gate: is the work on disk, and does it open?

Two of the four zero scores in the organisers' published baseline run came from
agents that stopped with nothing on disk. This gate makes that ending
impossible while time remains: the model may only finish when every promised
file exists, opens in the format it claims, holds what was declared, and has no
leftover placeholders.

It also keeps the last version that passed. If a late edit breaks a file, the
good one goes back.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import io
import json
import posixpath
import re
import shlex
import zipfile

import taskbridge

from . import dataroom

MENTION_RE = re.compile(
    r"(?<![\w*<>{}])((?:[\w.\-]+/)*[\w][\w.\-]*\.(?:docx|xlsx|pptx|pdf|zip|json|md"
    r"|csv|dxf|ifc|py|txt|html|xml|ya?ml|eml))(?![\w*])",
    re.I,
)
PLACEHOLDER_RE = re.compile(
    r"\b(?:TBD|TODO|FIXME|lorem ipsum|to be completed|to be filled)\b"
    r"|\[(?:insert|your|enter|name|date|tbd|xx+)\b[^\]\n]{0,60}\]"
    r"|<<[^<>\n]{1,60}>>|\{\{[^{}\n]{1,60}\}\}",
    re.I,
)
XL_ERRORS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!")
KEEP_BYTES = 150_000_000
UNTOUCHED = (
    "no file in the project folders has changed since the start, and work that is"
    " not on disk counts for nothing: write the files the brief asks for (a file it"
    " gave you may be a blank to complete) and declare them with deliverables. Only"
    ' if the brief asks for no file at all, declare with drop ["none"]'
)


@dataclasses.dataclass
class Item:
  """One promised file."""

  path: str
  members: list[str] = dataclasses.field(default_factory=list)
  sheets: dict[str, list[str]] = dataclasses.field(default_factory=dict)
  must_mention: list[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class Report:
  """The result of one gate check."""

  problems: list[str]  # the work cannot be delivered like this
  facts: list[str]
  advice: list[str] = dataclasses.field(default_factory=list)  # shown once

  @property
  def passed(self) -> bool:
    return not self.problems


class Gate:
  """Deliverables of one task: what was promised and what is on disk."""

  def __init__(self, session: taskbridge.Session, room: dataroom.DataRoom):
    self.session, self.room = session, room
    self.items: dict[str, Item] = {}
    self.mentioned: list[str] = []  # names in the brief that did not exist
    self.dismissed: set[str] = set()
    self.start: dict[str, str] | None = None  # every file at the start: digest
    self.before: dict[str, str] = {}  # promised files as they were at the start
    self.good: dict[str, bytes] = {}  # the last version that passed

  # ---- what is promised

  def read_brief(self, instruction: str) -> None:
    """Notes every file name in the brief that is not one of the inputs."""
    existing = {posixpath.basename(p).lower() for p in self.room.listing}
    for name in dict.fromkeys(MENTION_RE.findall(instruction)):
      base = posixpath.basename(name.rstrip("."))
      if base.lower() not in existing and base not in self.mentioned:
        self.mentioned.append(base)

  async def fingerprint(self) -> dict[str, str] | None:
    """Digest of every project file, or None when they cannot be listed."""
    roots = [r for r in self.room.roots or [self.session.workdir] if r.strip("/")]
    if not roots:
      return None
    where = " ".join(shlex.quote(r) for r in roots)
    try:
      result = await self.session.exec(
          f"find {where} -xdev \\( -name '.?*' -o -name node_modules -o -name"
          " __pycache__ -o -path /app/tools \\) -prune -o -type f -size -200M"
          " -print0 2>/dev/null | head -z -n 3000 | xargs -0 -r sha256sum 2>/dev/null",
          120,
      )
    except taskbridge.TaskError:
      return None
    if result.get("timed_out") or result.get("truncated"):
      return None
    found = {}
    for line in result["output"].splitlines():
      digest, _, path = line.partition("  ")
      if len(digest) == 64 and path:
        found[path] = digest
    return found or None

  async def remember_start(self) -> None:
    """Notes what the project folders hold before any work is done."""
    self.start = await self.fingerprint()

  async def untouched(self) -> bool:
    """Whether nothing was written in the project folders since the start."""
    if self.start is None or self.dismissed:
      return False
    now = await self.fingerprint()
    return now is not None and now == self.start

  async def adopt(self) -> None:
    """Treats what was written as promised when the engineer declared nothing."""
    now = await self.fingerprint() if self.start is not None else None
    changed = [
        p for p, digest in (now or {}).items()
        if self.start.get(p) != digest and MENTION_RE.fullmatch(posixpath.basename(p))
    ]
    if 0 < len(changed) <= 20:
      await self.declare(changed)

  def absolute(self, path: str) -> str:
    path = str(path or "").strip()
    return path if path.startswith("/") else posixpath.join(self.session.workdir, path)

  async def declare(self, files, drop=()) -> str:
    """Records the promised files; the model may correct them later."""
    if isinstance(files, dict):
      files = [files]
    for spec in files or []:
      spec = {"path": spec} if isinstance(spec, str) else spec
      if not isinstance(spec, dict) or not str(spec.get("path") or "").strip():
        return "error: each file needs a path"
      path = self.absolute(spec["path"])
      sheets = spec.get("sheets") or {}
      if isinstance(sheets, list):  # [{"name": ..., "columns": [...]}] or names
        sheets = {
            str(s.get("name") if isinstance(s, dict) else s): (
                s.get("columns") if isinstance(s, dict) else None
            )
            for s in sheets
        }
      self.items[path] = Item(
          path,
          [str(m) for m in spec.get("members") or []],
          {str(k): [str(c) for c in v or []] for k, v in sheets.items()},
          [str(m) for m in spec.get("must_mention") or []],
      )
      # as it was at the start, not now: the work may be done before it is declared
      self.before[path] = (self.start or {}).get(path, "")
    for name in [drop] if isinstance(drop, str) else drop or []:
      self.items.pop(self.absolute(name), None)
      self.dismissed.add(posixpath.basename(str(name)).lower())
    return self.promised()

  def promised(self) -> str:
    lines = [
        f"- {i.path}"
        + (f" with {', '.join(i.members)}" if i.members else "")
        + (f" sheets {', '.join(i.sheets)}" if i.sheets else "")
        for i in self.items.values()
    ]
    rest = [
        m for m in self.mentioned
        if m.lower() not in self.dismissed
        and not any(
            posixpath.basename(i.path).lower() == m.lower()
            or m.lower() in (posixpath.basename(x).lower() for x in i.members)
            for i in self.items.values()
        )
    ]
    if rest:
      lines.append("Also named in the brief and not on disk at the start: " + ", ".join(rest))
    return "Promised files:\n" + ("\n".join(lines) or "(none declared yet)")

  # ---- what is there

  async def missing(self) -> list[str]:
    """Promised files that are not on disk yet. One cheap command."""
    paths = list(self.items)
    if not paths:
      return []
    tests = "; ".join(
        f"[ -s {shlex.quote(p)} ] || echo {shlex.quote(p)}" for p in paths
    )
    result = await self.session.exec(tests, 60)
    return [p for p in paths if p in result["output"].splitlines()]

  async def check(self) -> Report:
    """Opens every promised file and lists what is wrong."""
    problems, facts, advice, seen, snapshot = [], [], [], set(), {}
    if not self.items and await self.untouched():
      return Report([UNTOUCHED], ["nothing was written"])
    if not self.items and not self.mentioned:
      return Report([], ["no files were promised"])
    for item in self.items.values():
      name = posixpath.basename(item.path)
      try:
        data = await self.room.bytes(item.path, True)
      except taskbridge.TaskError:
        problems.append(f"{item.path} does not exist")
        continue
      seen.add(name.lower())
      if not data:
        problems.append(f"{item.path} is empty")
        continue
      digest = hashlib.sha256(data).hexdigest()
      if self.before.get(item.path) == digest:
        problems.append(f"{item.path} is still the original file from the start")
        continue
      snapshot[item.path] = data
      found, hints, fact, names = await asyncio.to_thread(inspect_file, item, data)
      seen |= {n.lower() for n in names}
      problems += found
      advice += hints
      facts.append(fact)
    waiting = [
        m for m in self.mentioned
        if m.lower() not in seen and m.lower() not in self.dismissed
    ]
    if waiting:
      where = " ".join(self.room.roots) or self.session.workdir
      result = await self.session.exec(
          f"find {where} -type f 2>/dev/null | head -n 5000", 60
      )
      on_disk = {
          posixpath.basename(l).lower() for l in result["output"].splitlines()
      }
      # A name in the brief may be an example or an inner file, so this is a
      # question to the engineer rather than a verdict, unless nothing at all
      # has been declared or delivered.
      lost = [m for m in waiting if m.lower() not in on_disk]
      (advice if snapshot else problems).extend(
          f"the brief names {m}, and it is not on disk or in a delivered archive:"
          " make it, or drop it if it is not a deliverable"
          for m in lost
      )
    if snapshot and not problems and sum(map(len, snapshot.values())) <= KEEP_BYTES:
      self.good = snapshot
    return Report(problems, facts, advice)

  async def restore(self, reason: str) -> list[str]:
    """Puts back the files of the last version that passed."""
    back = []
    for path, data in self.good.items():
      try:
        now = await self.room.bytes(path, True)
      except taskbridge.TaskError:
        now = b""
      if now != data:
        await self.session.write_file(path, data)
        back.append(path)
    if back:
      await self.session.log(f"gate: restored {len(back)} file(s): {reason}")
    return back


def inspect_file(
    item: Item, data: bytes
) -> tuple[list[str], list[str], str, set[str]]:
  """Opens one file. Returns problems, advice, a one-line fact, names inside."""
  problems: list[str] = []
  advice: list[str] = []
  names: set[str] = set()
  label = posixpath.basename(item.path)
  kind = posixpath.splitext(item.path)[1].lower()
  fact = f"{label}: {len(data)} bytes"
  if kind == ".zip":
    try:
      with zipfile.ZipFile(io.BytesIO(data)) as z:
        bad = z.testzip()
        if bad:
          problems.append(f"{label}: member {bad} is corrupt")
        members = [n for n in z.namelist() if not n.endswith("/")]
        names |= {posixpath.basename(n) for n in members}
        for wanted in item.members:
          if wanted in members:
            continue
          deep = [n for n in members if posixpath.basename(n) == posixpath.basename(wanted)]
          problems.append(
              f"{label}: {wanted} is inside a subfolder ({deep[0]})"
              if deep
              else f"{label}: {wanted} is missing"
          )
        for name in members:
          if z.getinfo(name).file_size > 80_000_000:
            continue
          inner = Item(name, sheets=item.sheets if name.lower().endswith(".xlsx") else {})
          found, hints, _, _ = inspect_file(inner, z.read(name))
          problems += [f"{label} > {p}" for p in found]
          advice += [f"{label} > {p}" for p in hints]
        fact += f", {len(members)} files: {', '.join(members[:12])}"
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
      problems.append(f"{label} does not open as a zip archive ({exc})")
    return problems, advice, fact, names
  if not data.strip():
    return [f"{label} is empty"], advice, fact, names
  if kind == ".json":
    try:
      json.loads(data)
    except ValueError as exc:
      problems.append(f"{label} is not valid JSON ({exc})")
  elif kind == ".py":
    try:
      compile(data, label, "exec")
    except (SyntaxError, ValueError) as exc:
      problems.append(f"{label} does not compile ({exc})")
  elif kind == ".ifc":
    text = data.decode("utf-8", "replace")
    count = len(re.findall(r"(?m)^\s*#\d+\s*=", text))
    if not text.lstrip().startswith("ISO-10303-21") or "END-ISO-10303-21" not in text:
      problems.append(f"{label} is not a complete IFC file")
    elif count < 10:
      problems.append(f"{label} holds only {count} IFC entities")
    fact += f", {count} IFC entities"
  doc = dataroom.extract(item.path, data)
  if doc.error:
    problems.append(f"{label} does not open ({doc.error})")
    return problems, advice, fact, names
  if kind == ".xlsx":
    fact += ", sheets " + ", ".join(
        f"{l[6:]} ({len(p.splitlines())} rows)" for l, p in zip(doc.labels, doc.pages)
    )
    found, hints = _workbook(item, doc, label)
    problems += found
    advice += hints
  elif kind == ".pdf":
    fact += f", {len(doc.pages)} pages"
  elif kind == ".docx":
    fact += f", {len(doc.text.split())} words"
  if kind in (".docx", ".pdf", ".md", ".txt", ".html") and len(doc.text.split()) < 5:
    problems.append(f"{label} has almost no text")
  if kind in (".docx", ".pdf", ".md", ".xlsx", ".txt", ".html", ".csv"):
    left = sorted({m.group(0)[:50] for m in PLACEHOLDER_RE.finditer(doc.text)})
    if left:
      advice.append(f"{label} still has placeholders: {', '.join(left[:5])}")
  for phrase in item.must_mention:
    if phrase.lower() not in doc.text.lower():
      advice.append(f"{label} does not mention {phrase!r}")
  return problems, advice, fact, names


def _workbook(
    item: Item, doc: dataroom.Doc, label: str
) -> tuple[list[str], list[str]]:
  problems, advice = [], []
  have = {l[6:]: p for l, p in zip(doc.labels, doc.pages)}
  for sheet, columns in item.sheets.items():
    if sheet not in have:
      problems.append(f"{label} has no sheet named {sheet!r}")
      continue
    head = " ".join(have[sheet].splitlines()[:12]).lower()
    lost = [c for c in columns if c.lower() not in head]
    if lost:
      problems.append(f"{label} sheet {sheet!r} lacks columns: {', '.join(lost[:8])}")
    if len(have[sheet].splitlines()) < 2:
      problems.append(f"{label} sheet {sheet!r} has no data rows")
  errors = sorted({e for e in XL_ERRORS if e in doc.text})
  if errors:
    problems.append(f"{label} has formula errors: {', '.join(errors)}")
  for note in doc.notes:
    if "formulas without a stored value" in note:
      advice.append(
          f"{label} has {note}. A reader that does not recalculate sees blanks:"
          " recalculate it (soffice --headless --convert-to xlsx --outdir"
          " /tmp/recalc FILE, if LibreOffice is here) or, where formulas are"
          " not required, write values"
      )
  return problems, advice
