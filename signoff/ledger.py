"""The requirements register: what the work must satisfy, and the proof.

A design office does not trust memory. Every requirement gets a row with its
document, clause and value, and a row closes only with evidence. The register
lives outside the conversation, so it survives context compaction and a
restarted model, and the sign-off step can read it.

Each row is audited as it is written: the harness looks the clause up in the
document and checks that the value is there (`DataRoom.audit_citation`).
"""

from __future__ import annotations

import csv
import dataclasses
import io
import json
from typing import Any

KINDS = ("hard", "soft", "action")
STATUSES = ("open", "met", "na", "conflict")


@dataclasses.dataclass
class Row:
  """One requirement."""

  id: str
  document: str = ""
  clause: str = ""
  requirement: str = ""
  value: str = ""
  kind: str = "hard"
  applies_to: str = ""
  status: str = "open"
  evidence: str = ""
  audit: str = ""

  def line(self) -> str:
    source = " ".join(x for x in (self.document, self.clause) if x)
    text = f"{self.id} [{self.kind}, {self.status}] {self.requirement}"
    if self.value:
      text += f" = {self.value}"
    if source:
      text += f" ({source})"
    if self.applies_to:
      text += f" for {self.applies_to}"
    if self.evidence:
      text += f" -> {self.evidence[:160]}"
    if self.audit:
      text += f"  !! {self.audit}"
    return text


class Ledger:
  """The register of one task."""

  def __init__(self, room):
    self.room = room
    self.rows: dict[str, Row] = {}

  def put(self, items: Any) -> str:
    """Adds rows, or updates the rows whose id is given."""
    if isinstance(items, dict):
      items = [items]
    if not isinstance(items, list) or not items:
      return "error: rows is a list of objects"
    touched, problems = [], []
    for item in items[:80]:
      if not isinstance(item, dict):
        problems.append("a row that is not an object was skipped")
        continue
      known = self.rows.get(str(item.get("id") or "").strip().upper())
      if known is None:
        if not str(item.get("requirement") or "").strip():
          problems.append("a row without a requirement was skipped")
          continue
        known = Row(id=f"R{len(self.rows) + 1}")
        self.rows[known.id] = known
      before = (known.document, known.clause, known.value)
      for field in (
          "document", "clause", "requirement", "value", "applies_to", "evidence",
      ):
        if item.get(field) is not None:
          setattr(known, field, _text(item[field]))
      kind = str(item.get("kind") or known.kind).lower()
      known.kind = kind if kind in KINDS else "hard"
      status = str(item.get("status") or known.status).lower()
      known.status = status if status in STATUSES else "open"
      if (known.document, known.clause, known.value) != before and known.document:
        known.audit = self.room.audit_citation(
            known.document, known.clause, known.value
        )
      touched.append(known)
    out = [f"{r.id} saved" + (f": CHECK {r.audit}" if r.audit else "") for r in touched]
    return "\n".join(out + problems + [self.summary()])

  def summary(self) -> str:
    count = {s: sum(r.status == s for r in self.rows.values()) for s in STATUSES}
    flagged = sum(bool(r.audit) for r in self.rows.values())
    text = f"register: {len(self.rows)} rows, {count['met']} met, {count['open']} open"
    if count["conflict"]:
      text += f", {count['conflict']} in conflict"
    if flagged:
      text += f", {flagged} citations to check"
    return text

  def show(self, only: str = "") -> str:
    """Lists the rows, or only the open or flagged ones."""
    rows = list(self.rows.values())
    if only == "open":
      rows = [r for r in rows if r.status in ("open", "conflict")]
    elif only == "flagged":
      rows = [r for r in rows if r.audit]
    elif only in KINDS:
      rows = [r for r in rows if r.kind == only]
    if not rows:
      return f"no {only or 'rows'} ({self.summary()})"
    return "\n".join(r.line() for r in rows) + "\n" + self.summary()

  def problems(self) -> list[str]:
    """What still stops a sign-off."""
    out = []
    for r in self.rows.values():
      if r.kind in ("hard", "action") and r.status in ("open", "conflict"):
        out.append(f"register row {r.id} is still {r.status}: {r.requirement[:140]}")
      elif r.kind == "hard" and r.status == "met" and not r.evidence.strip():
        out.append(f"register row {r.id} is marked met with no evidence")
    flagged = [r for r in self.rows.values() if r.audit and r.status != "na"]
    out += [f"citation in {r.id}: {r.audit}" for r in flagged]
    return out

  def export(self, kind: str) -> bytes:
    """The register as JSON or CSV, for a script that fills a template."""
    rows = [dataclasses.asdict(r) for r in self.rows.values()]
    if kind == "csv":
      out = io.StringIO()
      writer = csv.DictWriter(out, [f.name for f in dataclasses.fields(Row)])
      writer.writeheader()
      writer.writerows(rows)
      return out.getvalue().encode()
    return json.dumps(rows, indent=1, ensure_ascii=False).encode()


def _text(value: Any) -> str:
  if isinstance(value, str):
    return value.strip()
  if isinstance(value, (list, tuple)):
    return "; ".join(_text(v) for v in value)
  if isinstance(value, dict):
    return json.dumps(value, ensure_ascii=False)
  return "" if value is None else str(value)
