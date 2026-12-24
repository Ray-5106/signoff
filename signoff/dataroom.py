"""The data room: every project document, read once and indexed without a model.

Engineering tasks arrive as folders of 5 to 100 files, some of them traps: a
superseded criteria volume, a draft, a study of the building next door. Before
the model spends a token, this module lists the files, extracts their text in
the harness container (so it does not depend on what the task container has
installed), and notes what each document says about its own status.

The same index then answers three questions cheaply: where is this phrase
(`search`), what does this page say (`read`), and does the clause you cite say
what you claim (`audit_citation`).
"""

from __future__ import annotations

import asyncio
import base64
import collections
import dataclasses
import email
import email.policy
import html
import io
import posixpath
import re
import secrets
import shlex
import time
import zipfile

import taskbridge

TEXT_TYPES = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".yaml", ".yml", ".py", ".xml",
    ".html", ".htm", ".log", ".ini", ".toml", ".ifc", ".ics", ".geojson",
    ".kml", ".svg", ".rst", ".tex", ".js", ".ts", ".sql", ".inp", ".fds",
}
IMAGE_TYPES = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp",
}
OFFICE_TYPES = {".docx", ".xlsx", ".xlsm", ".pptx", ".pdf", ".eml", ".dxf"}
MAX_FILE = 60_000_000  # a larger file is listed, not opened
MAX_TEXT = 3_000_000  # characters kept per document
MAX_FILES = 3000
PAGE_CHARS = 24_000  # one read_doc answer
SYSTEM_DIRS = (
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/opt", "/proc", "/run",
    "/sbin", "/sys", "/tmp", "/usr", "/var", "/root", "/home",
)

# What a document says about its own standing. The words are shown to the model
# as they appear; the harness does not decide which document governs.
STATUS_RE = re.compile(
    r"[^\n]{0,50}\b(superseded|supersedes|cancell?ed|withdrawn|void(?:ed)?"
    r"|rescinded|obsolete|draft|not for construction|for reference only"
    r"|for information only|not approved|preliminary)\b[^\n]{0,60}",
    re.I,
)
PRECEDENCE_RE = re.compile(
    r"\b(?:order of precedence|takes? precedence|shall govern|governs over"
    r"|will govern|governing document|supersedes all|in case of conflict"
    r"|in the event of (?:a )?conflict|postdates)\b",
    re.I,
)
REVISION_RE = re.compile(
    r"\b(?:Rev(?:ision)?\.?\s*[A-Z0-9]{1,3}\b|Change\s+\d+|Addendum\s+(?:No\.?"
    r"\s*)?\d+|Edition\s+\d{4}|\d{4}\s+Edition)",
    re.I,
)
PATH_RE = re.compile(r"(?<![\w/.:])(/(?:[\w.\-+@%~]+/)*[\w.\-+@%~]*[\w\-+@%~]/?)")
NUMBER_RE = re.compile(r"(?<![\w.])[-+]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)")


@dataclasses.dataclass
class Doc:
  """One file of the data room."""

  id: str
  path: str
  size: int
  kind: str
  title: str = ""
  pages: list[str] = dataclasses.field(default_factory=list)
  labels: list[str] = dataclasses.field(default_factory=list)
  notes: list[str] = dataclasses.field(default_factory=list)
  error: str = ""

  @property
  def name(self) -> str:
    return posixpath.basename(self.path)

  @property
  def text(self) -> str:
    return "\n".join(self.pages)


async def fetch(
    session: taskbridge.Session, path: str, limit: int = MAX_FILE
) -> bytes:
  """Reads a whole file from the task container, in parts when it is large."""
  first = await session.read_result(path)
  if not first.get("ok"):
    raise taskbridge.TaskError(first.get("error") or f"cannot read {path}")
  data = base64.b64decode(first.get("content_b64") or "")
  if not first.get("truncated"):
    return data
  size = int(first.get("size") or 0)
  if size > limit:
    raise taskbridge.TaskError(f"{path} is {size} bytes, too large to open here")
  parts = f"/tmp/.signoff-{secrets.token_hex(4)}"
  try:
    result = await session.exec(
        f"mkdir -p {parts} && split -b 9000000 -d -a 3 {shlex.quote(path)}"
        f" {parts}/p && ls {parts}",
        300,
    )
    if result["exit_code"]:
      raise taskbridge.TaskError(f"cannot split {path}: {result['output'][:200]}")
    chunks = [
        await session.read_file(f"{parts}/{name}")
        for name in result["output"].split()
    ]
    return b"".join(chunks)
  finally:
    if not session.cancelled.is_set():
      await session.exec(f"rm -rf {parts}", 60)


# ---------------------------------------------------------------- extraction


def _layout(page) -> str:
  """Text of a PDF page with columns kept in place, so tables stay readable."""
  words = page.get_text("words")
  if not words:
    return ""
  widths = sorted((w[2] - w[0]) / max(len(w[4]), 1) for w in words)
  char = max(widths[len(widths) // 2], 1.0)
  left = min(w[0] for w in words)
  lines: list[list] = []
  for w in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
    middle, height = (w[1] + w[3]) / 2, w[3] - w[1]
    if lines and abs(lines[-1][0] - middle) <= 0.45 * max(height, 1):
      lines[-1][1].append(w)
    else:
      lines.append([middle, [w]])
  out = []
  for _, line in lines:
    text = ""
    for w in sorted(line, key=lambda w: w[0]):
      gap = int((w[0] - left) / char) - len(text)
      text += " " * (min(max(gap, 1), 40) if text else min(max(gap, 0), 40))
      text += w[4]
    out.append(text.rstrip())
  return "\n".join(out)


def _pdf(data: bytes, doc: Doc) -> None:
  import pymupdf  # pylint: disable=g-import-not-at-top

  with pymupdf.open(stream=data, filetype="pdf") as pdf:
    doc.title = (pdf.metadata or {}).get("title") or ""
    blank = 0
    for n, page in enumerate(pdf, 1):
      text = _layout(page)
      blank += len(text.strip()) < 20
      doc.pages.append(text)
      doc.labels.append(f"p.{n}")
    if blank:
      doc.notes.append(
          f"{blank} of {len(pdf)} pages have no text layer: use look"
      )


def _docx(data: bytes, doc: Doc) -> None:
  import docx  # pylint: disable=g-import-not-at-top
  from docx.table import Table  # pylint: disable=g-import-not-at-top
  from docx.text.paragraph import Paragraph  # pylint: disable=g-import-not-at-top

  word = docx.Document(io.BytesIO(data))
  doc.title = word.core_properties.title or ""
  lines = []
  for section in word.sections[:1]:
    lines += [p.text for p in section.header.paragraphs if p.text.strip()]
  for block in word.element.body.iterchildren():
    tag = block.tag.rsplit("}", 1)[-1]
    if tag == "p":
      paragraph = Paragraph(block, word)
      style = (paragraph.style.name if paragraph.style is not None else "") or ""
      mark = "# " if style.lower().startswith(("heading", "title")) else ""
      if paragraph.text.strip():
        lines.append(mark + paragraph.text)
    elif tag == "tbl":
      for row in Table(block, word).rows:
        cells = []
        for cell in row.cells:  # a merged cell is repeated: keep it once
          if not cells or cells[-1] != cell.text.strip():
            cells.append(cell.text.strip())
        lines.append(" | ".join(c.replace("\n", " / ") for c in cells))
  doc.pages, doc.labels = ["\n".join(lines)], ["body"]
  names = zipfile.ZipFile(io.BytesIO(data)).namelist()
  xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml")
  if "word/comments.xml" in names:
    doc.notes.append("has reviewer comments")
  if b"<w:ins " in xml or b"<w:del " in xml:
    doc.notes.append("has tracked changes")


def _xlsx(data: bytes, doc: Doc) -> None:
  import openpyxl  # pylint: disable=g-import-not-at-top

  book = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
  raw = (
      openpyxl.load_workbook(io.BytesIO(data)) if len(data) < 3_000_000 else None
  )
  comments = uncached = 0
  for sheet in book.worksheets:
    rows, size = [], 0
    formulas = raw[sheet.title] if raw else None
    for r, row in enumerate(sheet.iter_rows(), 1):
      cells = []
      for cell in row:
        value = cell.value
        comments += getattr(cell, "comment", None) is not None
        if value is None and formulas is not None:
          formula = formulas.cell(cell.row, cell.column).value
          if isinstance(formula, str) and formula.startswith("="):
            value, uncached = formula, uncached + 1
        cells.append("" if value is None else str(value).replace("\n", " / "))
      while cells and not cells[-1]:
        cells.pop()
      if cells:
        rows.append(f"{r}| " + " | ".join(cells))
        size += len(rows[-1])
      if size > MAX_TEXT:
        rows.append("[... sheet cut here; read the rest with openpyxl]")
        break
    doc.pages.append("\n".join(rows))
    doc.labels.append(f"sheet {sheet.title}")
    if sheet.sheet_state != "visible":
      doc.notes.append(f"hidden sheet: {sheet.title}")
  if comments:
    doc.notes.append(f"{comments} cell comments")
  if uncached:
    doc.notes.append(f"{uncached} formulas without a stored value")


def _pptx(data: bytes, doc: Doc) -> None:
  with zipfile.ZipFile(io.BytesIO(data)) as z:
    slides = [n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml", n)]
    for name in sorted(slides, key=lambda n: int(re.findall(r"\d+", n)[0])):
      xml = z.read(name).decode("utf-8", "replace")
      doc.pages.append(
          "\n".join(html.unescape(t) for t in re.findall(r"<a:t>([^<]*)", xml))
      )
      doc.labels.append(f"slide {len(doc.pages)}")


def _eml(data: bytes, doc: Doc) -> None:
  message = email.message_from_bytes(data, policy=email.policy.default)
  head = [
      f"{k}: {message[k]}"
      for k in ("From", "To", "Cc", "Date", "Subject")
      if message[k]
  ]
  body = message.get_body(preferencelist=("plain", "html"))
  text = body.get_content() if body else ""
  if body is not None and body.get_content_type() == "text/html":
    text = strip_tags(text)
  files = [a.get_filename() or "?" for a in message.iter_attachments()]
  if files:
    head.append("Attachments: " + ", ".join(files))
  doc.title = str(message["Subject"] or "")
  doc.pages, doc.labels = ["\n".join(head) + "\n\n" + text], ["message"]


def _dxf(data: bytes, doc: Doc) -> None:
  import ezdxf  # pylint: disable=g-import-not-at-top
  from ezdxf import recover  # pylint: disable=g-import-not-at-top

  drawing, _ = recover.read(io.BytesIO(data))
  space = drawing.modelspace()
  kinds = collections.Counter(f"{e.dxftype()} on {e.dxf.layer}" for e in space)
  lines = ["Entities: " + "; ".join(f"{n} {k}" for k, n in kinds.most_common(60))]
  for entity in space:
    kind = entity.dxftype()
    if kind in ("TEXT", "MTEXT", "ATTDEF"):
      text = entity.plain_text() if kind == "MTEXT" else entity.dxf.text
      at = entity.dxf.insert
      lines.append(f"({at.x:.2f}, {at.y:.2f}) [{entity.dxf.layer}] {text}")
    elif kind == "INSERT":
      at = entity.dxf.insert
      tags = ", ".join(f"{a.dxf.tag}={a.dxf.text}" for a in entity.attribs)
      lines.append(
          f"({at.x:.2f}, {at.y:.2f}) [{entity.dxf.layer}] block"
          f" {entity.dxf.name} {tags}"
      )
  doc.notes.append(f"DXF units code {drawing.header.get('$INSUNITS', 0)}")
  doc.pages, doc.labels = ["\n".join(lines)], ["model space"]


def strip_tags(text: str) -> str:
  """Plain text of HTML or XML, with a line for each block."""
  text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
  text = re.sub(r"(?i)<(/?(p|div|tr|li|h\d|head|section|br)\b[^>]*)>", "\n", text)
  text = html.unescape(re.sub(r"<[^>]{1,2000}>", " ", text))
  return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t]+", " ", text)).strip()


def extract(path: str, data: bytes, doc_id: str = "") -> Doc:
  """Extracts text from one file. A file that will not open keeps the reason."""
  kind = posixpath.splitext(path)[1].lower()
  doc = Doc(doc_id, path, len(data), kind.lstrip(".") or "file")
  try:
    if kind == ".pdf":
      _pdf(data, doc)
    elif kind == ".docx":
      _docx(data, doc)
    elif kind in (".xlsx", ".xlsm"):
      _xlsx(data, doc)
    elif kind == ".pptx":
      _pptx(data, doc)
    elif kind == ".eml":
      _eml(data, doc)
    elif kind == ".dxf":
      _dxf(data, doc)
    elif kind in IMAGE_TYPES:
      from PIL import Image  # pylint: disable=g-import-not-at-top

      Image.MAX_IMAGE_PIXELS = None
      with Image.open(io.BytesIO(data)) as image:
        doc.notes.append(f"image {image.width} x {image.height}: use look")
    elif kind == ".zip":
      with zipfile.ZipFile(io.BytesIO(data)) as z:
        doc.pages, doc.labels = ["\n".join(z.namelist())], ["contents"]
    elif kind in TEXT_TYPES or b"\0" not in data[:4096]:
      text = data.decode("utf-8", "replace")
      if kind in (".xml", ".html", ".htm"):
        text = strip_tags(text)
      doc.pages, doc.labels = [text], ["text"]
    else:
      doc.notes.append("binary file: inspect it with bash")
  except Exception as exc:  # pylint: disable=broad-exception-caught
    doc.error = f"{type(exc).__name__}: {str(exc)[:160]}"
  total = 0
  for n, page in enumerate(doc.pages):
    doc.pages[n] = page[: max(0, MAX_TEXT - total)]
    total += len(page)
  head = doc.text[:2500]
  if not doc.title.strip() or len(doc.title) < 4:
    lines = [re.sub(r"\s+", " ", l).strip(" #|") for l in head.splitlines()]
    doc.title = " / ".join([l for l in lines if len(l) > 3][:2])
  seen = set()
  for found in STATUS_RE.finditer(posixpath.basename(path).replace("_", " ") + "\n" + head):
    phrase = re.sub(r"\s+", " ", found.group(0)).strip()
    if found.group(1).lower() not in seen and len(seen) < 2:
      seen.add(found.group(1).lower())
      doc.notes.append(f'says "{phrase[:110]}"')
  revision = REVISION_RE.search(posixpath.basename(path).replace("_", " ") + " " + head)
  if revision:
    doc.notes.insert(0, revision.group(0))
  return doc


# ---------------------------------------------------------------- the index


class DataRoom:
  """The documents of one task, with search, reading and citation checks."""

  def __init__(self, session: taskbridge.Session):
    self.session = session
    self.docs: list[Doc] = []
    self.roots: list[str] = []
    self.listing: dict[str, int] = {}  # every file seen at the start: size
    self.skipped = 0
    self._bytes: collections.OrderedDict[str, bytes] = collections.OrderedDict()

  async def open(self, instruction: str, budget_sec: float) -> None:
    """Lists the files the brief points to and indexes what time allows."""
    started = time.monotonic()
    self.roots = await self._find_roots(instruction)
    if not self.roots:
      return
    where = " ".join(shlex.quote(r) for r in self.roots)
    result = await self.session.exec(
        f"find {where} -xdev \\( -name '.?*' -o -name node_modules -o -name"
        " __pycache__ -o -path /app/tools \\) -prune -o -type f -printf"
        f" '%s\\t%p\\n' 2>/dev/null | head -n {MAX_FILES}",
        120,
    )
    for line in result["output"].splitlines():
      size, _, path = line.partition("\t")
      if size.isdigit() and path:
        self.listing[path] = int(size)

    def order(path):
      kind = posixpath.splitext(path)[1].lower()
      rank = (
          0 if kind in OFFICE_TYPES or kind in (".md", ".txt")
          else 2 if kind in IMAGE_TYPES else 1
      )
      return rank, self.listing[path]

    paths = sorted(self.listing, key=order)
    gate = asyncio.Semaphore(4)

    async def one(path):
      async with gate:
        if time.monotonic() - started > budget_sec:
          return None
        size = self.listing[path]
        if size > MAX_FILE:
          return Doc("", path, size, "large", notes=["too large to index"])
        try:
          data = await fetch(self.session, path)
        except taskbridge.TaskError as exc:
          return Doc("", path, size, "file", error=str(exc)[:160])
        return await asyncio.to_thread(extract, path, data)

    docs = await asyncio.gather(*(one(p) for p in paths))
    self.docs = sorted((d for d in docs if d), key=lambda d: d.path)
    self.skipped = len(paths) - len(self.docs)
    for n, doc in enumerate(self.docs, 1):
      doc.id = f"D{n}"

  async def _find_roots(self, instruction: str) -> list[str]:
    """Folders the brief names, plus the working folder, without nesting."""
    named = dict.fromkeys(
        [self.session.workdir.rstrip("/") or "/"]
        + [p.rstrip("/.,") for p in PATH_RE.findall(instruction)]
        + ["/filesystem"]
    )
    tests = "; ".join(
        f"p={shlex.quote(p)}; if [ -d \"$p\" ]; then echo \"$p\"; elif [ -f"
        " \"$p\" ]; then dirname \"$p\"; fi"
        for p in list(named)[:80]
        if p and p != "/"
    )
    if not tests:
      return []
    result = await self.session.exec(tests, 60)
    found = sorted(
        {
            line.rstrip("/")
            for line in result["output"].splitlines()
            if line.startswith("/")
            and line.rstrip("/")
            and not any(
                line == d or line.startswith(d + "/") for d in SYSTEM_DIRS
            )
        }
    )
    roots: list[str] = []
    for path in found:
      if not any(path == r or path.startswith(r + "/") for r in roots):
        roots.append(path)
    return roots

  # ---- what the model sees first

  def catalog(self, limit: int = 26_000) -> str:
    """One line for each document, then what the set says about precedence."""
    if not self.docs:
      return "(no project files were found at the start)"
    base = posixpath.commonpath(self.roots) if len(self.roots) > 1 else self.roots[0]
    lines = [f"Paths below are under {base}/" if base != "/" else "Absolute paths:"]
    for d in self.docs:
      path = d.path[len(base) :].lstrip("/") if base != "/" else d.path
      pages = (
          f" {len(d.pages)} {'sheets' if d.kind.startswith('xls') else 'pages'}"
          if len(d.pages) > 1
          else ""
      )
      parts = [f"[{d.id}] {path}", f"{d.kind}{pages}, {max(1, d.size // 1024)} KB"]
      title = re.sub(r"\s+", " ", d.title).strip()[:90]
      if title and d.kind not in ("json", "csv", "py", "ifc"):
        parts.append(f'"{title}"')
      parts += d.notes[:4]
      if d.error:
        parts.append(f"could not be read: {d.error}")
      lines.append(" | ".join(parts))
    if self.skipped:
      lines.append(f"({self.skipped} more files were not indexed; list them with bash)")
    precedence = []
    for d in self.docs:
      for label, page in zip(d.labels, d.pages):
        hit = PRECEDENCE_RE.search(page)
        if hit:
          start = max(page.rfind("\n", 0, hit.start()) + 1, hit.start() - 110)
          phrase = re.sub(r"\s+", " ", page[start : hit.end() + 140]).strip()
          precedence.append(f'[{d.id} {label}] "{phrase[:230]}"')
          break
    text = "\n".join(lines)
    if len(text) > limit:
      text = text[:limit] + "\n[... catalog cut; search_docs covers every document]"
    if precedence:
      text += "\n\nPassages about which document wins:\n" + "\n".join(precedence[:14])
    return text

  # ---- lookups

  def resolve(self, ref: str) -> Doc | None:
    """Finds the document a reference means: an id, a path, a name or a title."""
    ref = str(ref or "").strip()
    if not ref:
      return None
    for d in self.docs:
      if ref.upper() == d.id or ref == d.path or ref.lower() == d.name.lower():
        return d
    lowered = ref.lower().strip("./")
    for d in self.docs:
      if len(lowered) > 5 and d.path.lower().endswith("/" + lowered):
        return d
    words = _words(ref)
    if not words:
      return None
    best, score = None, 0.0
    base = max((r for r in self.roots), key=len, default="")
    for d in self.docs:
      # names shared by every path (the project folder) identify nothing
      name = _words(d.path[len(base) :] if d.path.startswith(base) else d.path)
      head = _words(d.title + " " + d.text[:1500])
      hit = sum(w in name for w in words) * 1.0 + sum(
          w in head and w not in name for w in words
      ) * 0.8
      share = hit / len(words)
      if share > score:
        best, score = d, share
    return best if score >= 0.6 else None

  def search(
      self, query: str, doc: str = "", regex: bool = False, limit: int = 14
  ) -> str:
    """Finds passages that hold the query; ranks exact phrases first."""
    query = str(query or "").strip()
    if not query:
      return "error: the query is empty"
    where = self.docs
    if doc:
      one = self.resolve(doc)
      if one is None:
        return f"error: no document matches {doc!r}; use an id from the catalog"
      where = [one]
    try:
      pattern = re.compile(query if regex else re.escape(query), re.I)
    except re.error as exc:
      return f"error: bad regular expression: {exc}"
    hits, loose = [], []
    words = [
        w for w in (w.strip(".,-/") for w in re.findall(r"[\w.,\-/]+", query.lower()))
        if len(w) > 1
    ]
    for d in where:
      for label, page in zip(d.labels, d.pages):
        lines = page.splitlines()
        for n, line in enumerate(lines):
          if pattern.search(line):
            hits.append((d, label, n, lines))
          elif not regex and len(words) > 1:
            window = " ".join(lines[max(0, n - 1) : n + 2]).lower()
            count = sum(w in window for w in words)
            if count >= max(2, len(words) * 0.7) and any(
                w in line.lower() for w in words
            ):
              loose.append((count, d, label, n, lines))
    if not hits:
      loose.sort(key=lambda x: -x[0])
      hits, last = [], None
      for _, d, label, n, lines in loose:
        if last != (d.id, label, n // 3):
          hits.append((d, label, n, lines))
        last = (d.id, label, n // 3)
    if not hits and not regex and len(words) > 1:
      # the words are spread over a page, such as a table's header and its row
      pages = []
      for d in where:
        for label, page in zip(d.labels, d.pages):
          lowered = page.lower()
          count = sum(w in lowered for w in words)
          if count >= max(2, len(words) * 0.7):
            lines = page.splitlines()
            best = max(
                range(len(lines)),
                key=lambda n: sum(w in lines[n].lower() for w in words),
                default=0,
            )
            pages.append((count, d, label, best, lines))
      pages.sort(key=lambda x: -x[0])
      hits = [p[1:] for p in pages]
    if not hits:
      return "no match. Try fewer or different words, or regex=true."
    out = []
    for d, label, n, lines in hits[:limit]:
      part = [l.strip()[:300] for l in lines[max(0, n - 1) : n + 2] if l.strip()]
      out.append(f"[{d.id} {label}] {d.name}\n   " + "\n   ".join(part))
    more = len(hits) - limit
    return "\n".join(out) + (f"\n({more} more matches)" if more > 0 else "")

  async def read(self, ref: str, pages: str = "") -> str:
    """Returns the text of a document's pages or sheets."""
    d = self.resolve(ref)
    path = str(ref or "").strip()
    if path.startswith("/") and (d is None or d.path != path):
      # not in the index, such as a file made during the task: read it now
      d = await asyncio.to_thread(extract, path, await self.bytes(path, True))
      d.id = "file"
    if d is None:
      return f"error: no document matches {ref!r}; use an id from the catalog"
    if d.error:
      return f"error: {d.name} could not be read here ({d.error}); try bash"
    if not d.pages:
      return f"{d.name}: {'; '.join(d.notes) or 'no text'}"
    chosen = _page_set(pages, d) if pages else list(range(len(d.pages)))
    if not chosen:
      return f"error: {d.name} has {len(d.pages)} pages: {', '.join(d.labels[:40])}"
    out, size = [f"{d.name} [{d.id}] {'; '.join(d.notes)}"], 0
    for i in chosen:
      page = d.pages[i]
      room = PAGE_CHARS - size
      if room < 400:
        out.append(f"[... stopped before {d.labels[i]}; ask for it with pages]")
        break
      out.append(f"--- {d.labels[i]} of {len(d.pages)}")
      if len(page) > room:
        page = page[:room] + "\n[... cut; use search_docs to find the rest]"
      out.append(page)
      size += len(page)
    return "\n".join(out)

  async def bytes(self, path: str, fresh: bool = False) -> bytes:
    """A file's bytes, with the last few kept in memory."""
    if not fresh and path in self._bytes:
      self._bytes.move_to_end(path)
      return self._bytes[path]
    data = await fetch(self.session, path)
    self._bytes[path] = data
    while len(self._bytes) > 1 and sum(map(len, self._bytes.values())) > 120e6:
      self._bytes.popitem(last=False)
    return data

  # ---- does the clause say that?

  def audit_citation(self, document: str, clause: str, value: str) -> str:
    """Checks a citation against the text. Returns "" when it holds.

    This is plain text matching, so it can only say "not found where you
    said"; the engineer decides what to do about it.
    """
    d = self.resolve(document)
    if d is None:
      return f"no document in the data room matches {document!r}"
    if not d.pages or len(d.text) < 40:
      return ""  # a drawing or scan: nothing to compare with
    for note in d.notes:
      if note.startswith("says") and re.search(
          r"\b(superseded|cancell?ed|withdrawn|void|obsolete|rescinded)\b", note, re.I
      ):
        return f"{d.id} {d.name} {note}: is it still in force?"
    text = d.text
    spots = _clause_spots(text, clause)
    if clause.strip() and not spots:
      return f"{clause!r} does not appear in {d.id} {d.name}"
    wanted = numbers(value)
    if not wanted:
      return ""
    near = set()
    for spot in spots or [0]:
      near |= numbers(text[max(0, spot - 300) : spot + 3500])
    missing = [w for w in wanted if not _has(near, w)]
    if not missing:
      return ""
    everywhere = numbers(text)
    gone = [w for w in missing if not _has(everywhere, w)]
    if gone:
      shown = ", ".join(f"{w:g}" for w in gone[:4])
      return f"{shown} does not appear anywhere in {d.id} {d.name}"
    shown = ", ".join(f"{w:g}" for w in missing[:4])
    return f"{shown} is in {d.id} but not near {clause!r}: check the clause"


def _words(text: str) -> set[str]:
  return {
      w
      for w in re.findall(r"[a-z]+|\d+", text.lower())
      if len(w) > 1 or w.isdigit()
  } - {"the", "of", "and", "for", "to", "in", "pdf", "docx", "xlsx", "md"}


def _page_set(pages: str, d: Doc) -> list[int]:
  """Page numbers from "3", "2-5,9", or a sheet name."""
  for i, label in enumerate(d.labels):
    if pages.strip().lower() in (label.lower(), label.lower().split(" ", 1)[-1]):
      return [i]
  chosen = []
  for part in re.split(r"[,;\s]+", pages.strip()):
    span = re.fullmatch(r"(?:p\.?)?(\d+)(?:-(\d+))?", part)
    if span:
      first = int(span.group(1))
      last = int(span.group(2) or first)
      chosen += [i - 1 for i in range(first, last + 1) if 0 < i <= len(d.pages)]
  return list(dict.fromkeys(chosen))


def numbers(text: str) -> set[float]:
  """Every number in a text, as floats, with thousands separators removed."""
  found = set()
  for token in NUMBER_RE.findall(str(text or "")):
    try:
      found.add(abs(float(token.replace(",", ""))))
    except ValueError:
      continue
  return found


def _has(pool: set[float], wanted: float) -> bool:
  """Whether a number is in the pool, as written or as a percentage of it."""
  return any(
      any(abs(p - w) <= 1e-6 * max(1.0, abs(w)) for p in pool)
      for w in (wanted, wanted * 100, wanted / 100)
  )


def _clause_spots(text: str, clause: str) -> list[int]:
  """Where a clause reference such as "Table 5-2" or "4.2.1(b)" occurs."""
  clause = re.sub(r"[\u2010-\u2015]", "-", clause)
  text = re.sub(r"[\u2010-\u2015]", "-", text)
  named = re.findall(
      r"\b(table|figure|fig|equation|eq|note|item|sheet|appendix|annex|schedule"
      r"|chapter|article|part)\.?\s*\(?([A-Za-z]{0,3}-?\d+(?:[.\-]\d+)*[A-Za-z]?|[A-Z])\b",
      clause,
      re.I,
  )
  spots = []
  for word, number in named:
    stem = re.escape(word[:3])
    pattern = rf"\b{stem}[a-z]*\.?\s*\(?{re.escape(number)}(?![\d])"
    spots += [m.start() for m in re.finditer(pattern, text, re.I)][:12]
  for number in re.findall(r"\d+(?:[.\-]\d+)+", clause):
    pattern = rf"(?<![\d.]){re.escape(number)}(?![\d])"
    spots += [m.start() for m in re.finditer(pattern, text)][:12]
  if not spots and not named and not re.search(r"\d[.\-]\d", clause):
    for number in re.findall(r"[A-Za-z]{0,3}-?\d+", clause):
      pattern = rf"(?<![\w.]){re.escape(number)}(?![\w])"
      spots += [m.start() for m in re.finditer(pattern, text, re.I)][:6]
  if not spots and clause.strip() and not re.search(r"\d", clause):
    spots = [m.start() for m in re.finditer(re.escape(clause.strip()), text, re.I)][:6]
  return sorted(set(spots))
