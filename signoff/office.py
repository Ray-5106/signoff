"""The design office: who does what, in which order, and when work may leave.

  intake -> make -> gate -> independent check -> fix -> gate -> closing summary

The office owns the ending. The model can only *offer* to finish. While time and
money remain, an offer is accepted when the gate passes, and a model that dies
is replaced by a new one that starts from the register and the files on disk.
"""

from __future__ import annotations

import asyncio
import posixpath
import secrets
import shlex
import sys
import time

import engine
import taskbridge

from . import agent, dataroom, gate, ledger, prompts, settings


def _tool(name, description, required, **properties):
  return engine.tool(name, description, required, **properties)


TEXT = {"type": "string"}
SEARCH = _tool(
    "search_docs",
    "Search the text of all project documents. Returns document id, page and the"
    " lines around each match.",
    ["query"],
    query={**TEXT, "description": "Words or a phrase; a pattern if regex is true."},
    doc={**TEXT, "description": "Limit to one document: id, name or path."},
    regex={"type": "boolean"},
)
READ = _tool(
    "read_doc",
    "Read a document's text (pdf, docx, xlsx, eml, dxf, csv, md, ...), by catalog"
    " id or by path. Works on files you made as well.",
    ["doc"],
    doc=TEXT,
    pages={**TEXT, "description": 'Pages such as "3" or "2-5,9", or a sheet name.'},
)
LOOK = _tool(
    "look",
    "See a page, drawing or image as a picture (pdf, png, jpg, dxf, docx, xlsx)."
    " Zoom with box for small print.",
    ["path"],
    path={**TEXT, "description": "Catalog id or path."},
    page={"type": "integer"},
    box={
        "type": "array",
        "items": {"type": "number"},
        "description": (
            "Region to enlarge: [left, top, right, bottom] as fractions 0 to 1."
        ),
    },
)
LEDGER = _tool(
    "ledger",
    "The requirements register. add_or_update saves rows (give id to update one)"
    " and checks each citation against the document. show lists rows. export"
    " writes them to a .json or .csv file in the container.",
    ["action"],
    action={"type": "string", "enum": ["add_or_update", "show", "export"]},
    rows={
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "id": TEXT,
                "document": TEXT,
                "clause": TEXT,
                "requirement": TEXT,
                "value": {**TEXT, "description": "Value with unit."},
                "applies_to": TEXT,
                "kind": {"type": "string", "enum": list(ledger.KINDS)},
                "status": {"type": "string", "enum": list(ledger.STATUSES)},
                "evidence": {
                    **TEXT,
                    "description": "How the delivered work meets it, with the result.",
                },
            },
        },
    },
    only={"type": "string", "enum": ["open", "flagged", *ledger.KINDS]},
    path=TEXT,
)
DELIVERABLES = _tool(
    "deliverables",
    "Record the files the brief asks for (declare), or open and test them all"
    " (check).",
    ["action"],
    action={"type": "string", "enum": ["declare", "check"]},
    files={
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "path": TEXT,
                "members": {
                    "type": "array",
                    "items": TEXT,
                    "description": "Files a zip must hold, as paths inside it.",
                },
                "sheets": {
                    "type": "array",
                    "description": "Sheets a workbook must have.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": TEXT,
                            "columns": {"type": "array", "items": TEXT},
                        },
                        "required": ["name"],
                    },
                },
                "must_mention": {"type": "array", "items": TEXT},
            },
            "required": ["path"],
        },
    },
    drop={
        "type": "array",
        "items": TEXT,
        "description": "Names that turned out not to be deliverables.",
    },
)
REPORT = _tool(
    "file_report",
    "File your check report. This ends your work.",
    ["findings"],
    findings={
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "severity": {"type": "string", "enum": ["hard", "soft"]},
                "defect": TEXT,
                "source": {**TEXT, "description": "Document and clause."},
                "should_be": TEXT,
                "how_verified": TEXT,
            },
            "required": ["severity", "defect", "how_verified"],
        },
    },
)


class Office:
  """One task from the brief to the closing summary."""

  def __init__(self, session: taskbridge.Session):
    self.session = session
    self.room = dataroom.DataRoom(session)
    self.ledger = ledger.Ledger(self.room)
    self.gate = gate.Gate(session, self.room)
    self.meter = agent.Meter()
    self.total = session.time_left()
    self.quota_gone = False
    self.restarts = 0
    self.catalog = ""
    self._last_call = 0.0
    self._missing: list[str] = []
    self._shown: set[str] = set()  # advice already given once
    self._close = min(
        settings.CLOSE_SEC, (self.total or 1e9) / 6
    )  # seconds kept for the closing summary

  # ---- services the agents share

  async def pace(self) -> None:
    """Spaces model calls for endpoints with a low rate limit."""
    gap = settings.SECONDS_BETWEEN_CALLS
    if gap:
      wait = self._last_call + gap - time.monotonic()
      if wait > 0:
        await asyncio.sleep(wait)
      self._last_call = time.monotonic()

  async def status(self, worker: agent.Agent) -> str:
    """The state of the job, shown after every tool result."""
    parts = []
    left = self.session.time_left()
    if left is not None and self.total:
      parts.append(f"{int((self.total - left) / 60)} min used, {int(left / 60)} left")
    if worker.role != "maker":
      if worker.turns >= settings.CHECKER_TURNS - 5:
        parts.append("file your report now with what you have confirmed")
      return " | ".join(parts)
    if settings.USE_GATE and self.gate.items:
      late = worker.turns >= settings.FIRST_DRAFT_TURN
      if worker.turns % 6 == 0 or (late and self._missing):
        self._missing = await self.gate.missing()
      if self._missing and late:
        names = ", ".join(posixpath.basename(p) for p in self._missing[:4])
        parts.append(prompts.FIRST_DRAFT.format(missing=names))
    elif settings.USE_GATE and worker.turns in (6, 12, 18):
      parts.append("no promised files recorded yet: use deliverables")
    if settings.USE_LEDGER and self.ledger.rows:
      parts.append(self.ledger.summary())
    return " | ".join(parts)

  def memory(self) -> str:
    """What must survive when old turns are removed."""
    parts = [self.gate.promised()]
    if self.ledger.rows:
      parts.append("Requirements register:\n" + self.ledger.show())
    return "\n\n".join(parts)

  async def as_pdf(self, path: str) -> bytes:
    """Renders an office file with LibreOffice in the task container."""
    out = f"/tmp/.signoff-{secrets.token_hex(4)}"
    try:
      result = await self.session.exec(
          f"mkdir -p {out} && HOME={out} timeout 150 soffice --headless"
          f" --convert-to pdf --outdir {out} {shlex.quote(path)} >/dev/null 2>&1;"
          f" ls {out}/*.pdf",
          180,
      )
      pdf = result["output"].strip().splitlines()[-1:] or [""]
      if not pdf[0].endswith(".pdf") or result["exit_code"]:
        raise ValueError(
            "LibreOffice is not in this container, so the page cannot be shown;"
            " use read_doc"
        )
      return await self.room.bytes(pdf[0], True)
    finally:
      if not self.session.cancelled.is_set():
        await self.session.exec(f"rm -rf {out}", 60)

  # ---- the tools of the office

  async def search_docs(self, query="", doc="", regex=False) -> str:
    return await asyncio.to_thread(self.room.search, query, doc, bool(regex))

  async def read_doc(self, doc="", pages="") -> str:
    return await self.room.read(doc, str(pages or ""))

  async def use_ledger(self, action="show", rows=None, only="", path="") -> str:
    if action == "add_or_update":
      return await asyncio.to_thread(self.ledger.put, rows)
    if action == "export":
      target = self.gate.absolute(path or "/tmp/register.json")
      kind = "csv" if target.endswith(".csv") else "json"
      size = await self.session.write_file(target, self.ledger.export(kind))
      return f"wrote {len(self.ledger.rows)} rows to {target} ({size} bytes)"
    return self.ledger.show(only)

  async def use_deliverables(self, action="check", files=None, drop=()) -> str:
    if action == "declare":
      return await self.gate.declare(files, drop)
    if drop:
      await self.gate.declare([], drop)
    report = await self.gate.check()
    lines = [f"PROBLEM {p}" for p in report.problems]
    lines += [f"check: {a}" for a in report.advice]
    self._shown |= set(report.advice)
    return "\n".join(lines + report.facts) or "nothing on disk"

  # ---- people

  async def hire(self, notes: str = "") -> agent.Agent:
    """A maker with a fresh conversation."""
    worker = agent.Agent(
        self,
        role="maker",
        effort=settings.MAKER_EFFORT,
        spend_until=settings.MAX_USD * 0.8,
    )
    if settings.USE_INDEX and self.room.docs:
      worker.give(SEARCH, self.search_docs)
      worker.give(READ, self.read_doc)
    if worker.vision:
      worker.give(LOOK, worker.look)
    if settings.USE_LEDGER:
      worker.give(LEDGER, self.use_ledger)
    if settings.USE_GATE:
      worker.give(DELIVERABLES, self.use_deliverables)
    mcp = await worker.connect_mcp()
    expected = ""
    if settings.USE_GATE and self.gate.mentioned:
      expected = (
          "\nFile names in the brief that are not on disk yet (probably"
          " deliverables or parts of one): " + ", ".join(self.gate.mentioned)
      )
    worker.messages = [
        {
            "role": "system",
            "content": prompts.MAKER.format(workdir=self.session.workdir, mcp=mcp),
        },
        {
            "role": "user",
            "content": prompts.BRIEF.format(
                instruction=self.session.instruction,
                catalog=self.catalog,
                expected=expected,
            ),
        },
    ]
    if notes:
      worker.say(prompts.TAKE_OVER.format(notes=notes, memory=self.memory()))
    return worker

  async def replace(self, old: agent.Agent, why: str) -> agent.Agent | None:
    """Starts a new maker after the old one's model stopped working."""
    self.restarts += 1
    left = self.session.time_left()
    if (
        self.restarts > settings.MAX_RESTARTS
        or self.quota_gone
        or (left is not None and left < self._close + 180)
    ):
      return None
    await self.session.log(f"office: the maker stopped ({why}); starting a new one")
    await asyncio.sleep(min(30 * self.restarts, max(0, (left or 1e9) - self._close - 170)))
    said = [
        engine.visible(m["content"])
        for m in old.messages
        if m["role"] == "assistant" and isinstance(m.get("content"), str)
    ]
    notes = "\n".join(s for s in said if s)[-6000:] or "(no notes)"
    new = await self.hire(notes)
    new.effort = dict(old.effort)
    return new

  # ---- the work

  async def run(self) -> str:
    """Runs the whole job and returns the closing summary."""
    await self.intake()
    maker = await self.hire()
    maker, answer = await self.produce(maker, settings.MAKE_UNTIL)
    for round_number in range(settings.CHECK_ROUNDS):
      if maker is None or not self.worth_checking():
        break
      findings = await self.independent_check(answer)
      hard = [f for f in findings if f.get("severity") != "soft"]
      await self.session.log(
          f"office: check {round_number + 1}: {len(hard)} hard, {len(findings)} in all"
      )
      if not findings:
        break
      text = "\n".join(
          f"{n}. [{f.get('severity', 'hard')}] {f.get('defect')}"
          + (f" Source: {f['source']}." if f.get("source") else "")
          + (f" Should be: {f['should_be']}." if f.get("should_be") else "")
          + f" Verified: {f.get('how_verified', '')}"
          for n, f in enumerate(findings, 1)
      )
      maker.say(prompts.FINDINGS.format(findings=text))
      maker.spend_until = settings.MAX_USD
      maker, fixed = await self.produce(maker, None)
      answer = fixed or answer
      if not hard:
        break
    answer = await self.close(maker, answer)
    await self.session.log(f"office: done, {self.meter.line()}")
    print(f"done: {self.meter.line()}", file=sys.stderr, flush=True)
    return answer

  async def intake(self) -> None:
    """Reads the data room. No model call."""
    if settings.USE_INDEX:
      budget = min(180.0, (self.total or 1e9) * 0.08)
      try:
        await self.room.open(self.session.instruction, budget)
      except taskbridge.TaskError as exc:
        await self.session.log(f"office: the documents were not indexed: {exc}")
    self.catalog = (
        self.room.catalog() if self.room.docs else "(look with bash for project files)"
    )
    self.gate.read_brief(self.session.instruction)
    if settings.USE_GATE:
      await self.gate.remember_start()
    await self.session.log(
        f"office: {len(self.room.docs)} documents indexed,"
        f" {len(self.gate.mentioned)} file names expected"
    )

  def phase_end(self, share: float | None) -> float:
    """Seconds left on the clock at which a phase must stop."""
    if self.total is None:
      return 0.0
    return self._close if share is None else max(self._close, self.total * share)

  async def produce(
      self, maker: agent.Agent, share: float | None
  ) -> tuple[agent.Agent | None, str]:
    """Lets the maker work until an offer to finish passes the gate."""
    answer, sent_back = "", 0
    while True:
      try:
        offer = await maker.work(self.phase_end(share))
      except agent.PhaseOver as over:
        await self.session.log(f"office: {over} for this phase is used up")
        return maker, await self.wrap_up(maker, str(over)) or answer
      except agent.ModelDown as down:
        replacement = await self.replace(maker, str(down))
        if replacement is None:
          return None, answer
        maker = replacement
        continue
      answer = offer
      self.session.final_message = offer
      issues = await self.open_issues()
      if not issues or sent_back >= settings.GATE_ROUNDS:
        return maker, answer
      sent_back += 1
      await self.session.log(f"office: sent back with {len(issues)} points")
      maker.say(
          prompts.SENT_BACK.format(issues="\n".join(f"- {i}" for i in issues[:20]))
      )

  async def open_issues(self) -> list[str]:
    """What stops the sign-off. Advice counts once, broken files every time."""
    if not settings.USE_GATE:
      return []
    issues: list[str] = []
    if not self.gate.items and (self.room.docs or self.gate.mentioned):
      once = "no promised files are recorded: declare them with deliverables"
      if once not in self._shown:
        self._shown.add(once)
        issues.append(once)
      elif not self.gate.dismissed:
        await self.gate.adopt()
    report = await self.gate.check()
    issues += report.problems
    for point in report.advice + (
        self.ledger.problems() if settings.USE_LEDGER else []
    ):
      if point not in self._shown:
        self._shown.add(point)
        issues.append(point)
    return issues

  async def wrap_up(self, maker: agent.Agent, what: str) -> str:
    """A few last turns when a phase ran out, if files are still missing."""
    if not settings.USE_GATE or self.quota_gone:
      return ""
    report = await self.gate.check()
    left = self.session.time_left()
    if report.passed or (left is not None and left < self._close + 60):
      return ""
    maker.say(prompts.WRAP_UP.format(what=what))
    maker.spend_until = self.meter.spent + settings.MAX_USD * 0.15
    try:
      return await maker.work(self.phase_end(None))
    except (agent.PhaseOver, agent.ModelDown):
      return ""

  def worth_checking(self) -> bool:
    """Skips the check for tiny jobs, and when time or money is short."""
    left = self.session.time_left()
    return (
        bool(self.gate.items)
        and bool(self.room.docs)
        and not self.quota_gone
        and self.meter.spent < settings.MAX_USD * 0.85
        and (left is None or left > self.phase_end(settings.CHECK_UNTIL) + 300)
    )

  async def independent_check(self, summary: str) -> list[dict]:
    """A second engineer, with no memory of how the work was made, reviews it."""
    report = await self.gate.check()
    before = dict(self.gate.good)
    checker = agent.Agent(
        self,
        role="checker",
        effort=settings.CHECKER_EFFORT,
        spend_until=min(self.meter.spent + settings.MAX_USD * 0.25, settings.MAX_USD),
    )
    findings: list[dict] = []

    async def file_report(findings_=None, **given) -> str:
      items = given.get("findings", findings_) or []
      findings.extend(f for f in items if isinstance(f, dict) and f.get("defect"))
      checker.answer = "filed"
      return "report filed"

    checker.tools = [
        t for t in checker.tools if t["function"]["name"] in ("bash", "read_file")
    ]
    if settings.USE_INDEX:
      checker.give(SEARCH, self.search_docs)
      checker.give(READ, self.read_doc)
    if checker.vision:
      checker.give(LOOK, checker.look)
    checker.give(REPORT, file_report)
    mcp = await checker.connect_mcp()
    checker.only_reading_apps()
    checker.messages = [
        {
            "role": "system",
            "content": prompts.CHECKER.format(workdir=self.session.workdir, mcp=mcp),
        },
        {
            "role": "user",
            "content": prompts.CHECK_REQUEST.format(
                instruction=self.session.instruction,
                catalog=self.catalog,
                facts="\n".join(report.facts + report.problems) or "(nothing)",
                register=self.ledger.show() if self.ledger.rows else "(none kept)",
                summary=summary or "(none)",
            ),
        },
    ]
    try:
      text = await checker.work(self.phase_end(settings.CHECK_UNTIL))
      if not findings and checker.answer is None and text:
        # it answered in words instead of filing: ask once for the report
        checker.say("File your findings with file_report now.")
        await checker.work(self.phase_end(settings.CHECK_UNTIL))
    except (agent.PhaseOver, agent.ModelDown) as exc:
      await self.session.log(f"office: the check ended early ({exc})")
    if before:  # the checker must not have changed the work
      self.gate.good = before
      await self.gate.restore("the checker changed a delivered file")
    order = {"hard": 0, "soft": 1}
    return sorted(findings, key=lambda f: order.get(f.get("severity"), 0))[:8]

  async def close(self, maker: agent.Agent | None, answer: str) -> str:
    """Restores the last good files if needed and settles the summary."""
    facts: list[str] = []
    if settings.USE_GATE and self.gate.items:
      report = await self.gate.check()
      if report.problems and self.gate.good:
        await self.gate.restore("the final version did not pass the gate")
        report = await self.gate.check()
      facts = report.facts
    if len(answer.split()) >= 25 or (answer and not self.room.docs):
      return answer
    if maker is not None and not self.quota_gone:
      maker.say(prompts.CLOSING)
      left = self.session.time_left()
      try:
        reply = await maker.complete(
            tool_choice="none", reserve=0 if left is None else min(20, left / 4)
        )
        text = engine.visible(reply.text)
        if text:
          return text
      except (engine.OutOfTime, engine.CutOff, engine.StreamCut, engine.openai.OpenAIError):
        pass
    if answer:
      return answer
    lines = ["Delivered files:"] + [f"- {f}" for f in facts] if facts else []
    if self.ledger.rows:
      lines += ["Requirements applied:"] + [
          f"- {r.line()}" for r in list(self.ledger.rows.values())[:40]
      ]
    return "\n".join(lines) or "The work ended before a deliverable was completed."


async def solve(session: taskbridge.Session) -> str:
  """Runs the office on one task (called by taskbridge)."""
  return await Office(session).run()
