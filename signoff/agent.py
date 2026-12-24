"""One engineer at a desk: a model, its tools and its conversation.

Streaming, tool-call assembly, MCP discovery and note-taking when the context
fills up come from Google's `custom-openai` sample (upstream/engine.py, kept
unmodified). This subclass changes what we found to matter on long engineering
tasks:

- a reply without a tool call is an *offer* to finish, not the end of the run
  (office.py decides);
- a failed model call is waited out for up to 45 minutes, honouring the
  server's own retry hint, instead of ending the task;
- the model can look at drawings, search the indexed documents and keep the
  requirements register;
- every answer from a tool ends with the state of the job: time, files on
  disk, open requirements.
"""

from __future__ import annotations

import asyncio
import base64
import collections
import json
import random
import re
import time
from typing import Any

import engine
import openai
import taskbridge

from . import eyes, settings

LADDER = ("max", "xhigh", "high", "medium", "low")
IMAGE_TOKENS = 1200  # estimate for one picture in the context
RETRY_HINT = re.compile(
    r"retry(?:Delay|[ _-]?after| in)\W{0,6}(\d+(?:\.\d+)?)\s*(ms|s|m)?", re.I
)
DAY_LIMIT = re.compile(r"PerDay|per day|daily limit", re.I)
# Logged once; practice runs with this line are not counted as scores.
DAY_OVER = "office: stopped by a daily limit of the model's API"
READ_VERB = re.compile(
    r"(^|__|_)(get|list|read|search|find|fetch|view|show|query|describe|check"
    r"|count|export|download|open)(_|$)",
    re.I,
)


class PhaseOver(Exception):  # pylint: disable=g-bad-exception-name
  """The time or money set aside for this phase is used up."""


class ModelDown(Exception):  # pylint: disable=g-bad-exception-name
  """The model cannot continue this conversation; a new one may work."""


class Meter:
  """Counts tokens over the whole task and prices them."""

  def __init__(self):
    self.calls = self.input = self.cached = self.output = 0

  def add(self, usage: Any) -> None:
    details = getattr(usage, "prompt_tokens_details", None)
    prompt = usage.prompt_tokens or 0
    answer = usage.completion_tokens or 0
    # some endpoints leave hidden reasoning out of completion_tokens
    total = getattr(usage, "total_tokens", None) or 0
    self.calls += 1
    self.input += prompt
    self.cached += getattr(details, "cached_tokens", 0) or 0
    self.output += max(answer, total - prompt)

  @property
  def usd(self) -> float:
    price = settings.price(engine.MODEL)
    if price is None:
      return 0.0
    fresh, cached, out = price
    return (
        (self.input - self.cached) * fresh + self.cached * cached + self.output * out
    ) / 1e6

  @property
  def spent(self) -> float:
    """What counts against the budget: dollars, or the token cap if that is nearer."""
    share = (self.input + self.output) / settings.MAX_TOKENS
    return max(self.usd, share * settings.MAX_USD)

  def line(self) -> str:
    return (
        f"{self.calls} calls, {self.input / 1e6:.2f}M in ({self.cached / 1e6:.2f}M"
        f" cached), {self.output / 1e3:.0f}k out, ${self.usd:.2f}"
    )


def marked(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Claude cache marks, also on a message made of parts (one with pictures)."""
  out = _marked(messages)
  if out is messages:
    return out
  for i in {0, len(out) - 1}:
    content = messages[i].get("content")
    if isinstance(content, list) and content:
      parts = [dict(p) for p in content]
      parts[-1]["cache_control"] = {"type": "ephemeral"}
      out[i] = {**messages[i], "content": parts}
  return out


_marked = engine.marked
engine.marked = marked


class Agent(engine.Agent):
  """A role with its own conversation. The desk (documents, register, gate) is shared."""

  def __init__(self, desk, *, role: str, effort: str, spend_until: float):
    super().__init__(desk.session)
    self.desk, self.role = desk, role
    self.spend_until = spend_until  # USD on the shared meter that ends the phase
    self.effort = {"reasoning_effort": effort or engine.EFFORT}
    self.vision = settings.sees(engine.MODEL)
    self.pictures: list[tuple[str, bytes, str]] = []
    self.turns = 0
    self.answer: str | None = None  # set by a tool that ends the work
    self.own: dict[str, Any] = {}  # tool name: method
    self._repeats: collections.deque[str] = collections.deque(maxlen=10)

  def give(self, definition: dict[str, Any], method: Any) -> None:
    """Adds a tool to this desk."""
    self.tools.append(definition)
    self.own[definition["function"]["name"]] = method

  # ---- the loop

  async def work(self, stop_at: float) -> str:
    """Runs turns until the model answers without a tool call.

    Args:
      stop_at: Seconds left on the task's clock at which this phase ends.

    Returns:
      The model's answer. The caller decides whether it is accepted.

    Raises:
      PhaseOver: When the time or the money of this phase is used up.
      ModelDown: When the model cannot continue this conversation.
    """
    self.finish_margin = stop_at
    self.answer = None
    empty, head = 0, ""
    while True:
      left = self.session.time_left()
      if left is not None and left <= stop_at:
        raise PhaseOver("time")
      if self.desk.meter.spent >= self.spend_until:
        raise PhaseOver("budget")
      try:
        reply = await self.complete()
      except (engine.OutOfTime, engine.CutOff):
        raise PhaseOver("time") from None
      except (openai.OpenAIError, engine.StreamCut) as exc:
        raise ModelDown(f"{type(exc).__name__}: {str(exc)[:300]}") from exc
      arguments = [engine.parse_arguments(c) for c in reply.calls.values()]
      if reply.text or reply.calls:
        self.messages.append(reply.message())
      if not reply.calls:
        said = engine.visible(reply.text)
        if said and reply.finish != "length":
          return engine.visible(head + reply.text)
        if said:
          head += reply.text
          self.say("Your reply was cut off. Continue where it stopped; put long"
                   " content in files.")
          continue
        empty += 1
        if empty > 3:
          raise ModelDown("four empty replies in a row")
        self.say("Continue the task with a tool call, or give your closing summary.")
        continue
      empty, head = 0, ""
      self.turns += 1
      for call, args in zip(reply.calls.values(), arguments):
        result = (
            await self.run_tool(call["name"], args) if isinstance(args, dict) else args
        )
        if reply.finish == "length" and isinstance(args, str):
          result += " Your reply hit the output limit: write large files in parts."
        self.messages.append({
            "role": "tool",
            "tool_call_id": call["id"],
            "content": result + self.repeated(call),
        })
      self.messages[-1]["content"] += f"\n[{await self.desk.status(self)}]"
      self.show_pictures()
      if self.answer is not None:
        return self.answer
      if self.prompt_tokens > self.compact_at():
        await self.compact()

  def say(self, text: str) -> None:
    self.messages.append({"role": "user", "content": text})

  def repeated(self, call: dict[str, Any]) -> str:
    """A nudge when the same call is made again and again."""
    key = call["name"] + (call.get("arguments") or "")
    self._repeats.append(key)
    if self._repeats.count(key) < 3:
      return ""
    return (
        "\n[You have made this exact call three times. The answer will not"
        " change: try another approach, or move on.]"
    )

  # ---- model calls that survive a bad hour

  async def complete(
      self,
      tool_choice: str = "auto",
      reserve: float | None = None,
      head: str | None = None,
  ) -> engine.Reply:
    """One model call. Waits out rate limits and outages while time remains."""
    reserve = self.finish_margin if reserve is None else reserve
    tries = 0
    while True:
      await self.desk.pace()
      try:
        reply = await self.stream(self.messages, tool_choice, reserve, head)
        if reply.finish is None:
          raise engine.StreamCut("the stream ended without a finish reason")
        await self.record(reply)
        return reply
      except openai.APIStatusError as exc:
        if exc.status_code == 400 and await self.remedy(str(exc)):
          continue
        if not (exc.status_code in (408, 409, 429) or exc.status_code >= 500):
          raise
        failure = exc
      except engine.StreamBadRequest as exc:
        if await self.remedy(str(exc)):
          continue
        raise
      except (openai.APIError, engine.StreamCut) as exc:
        failure = exc
      tries += 1
      text = str(failure)
      if tries > settings.MAX_RETRIES or DAY_LIMIT.search(text):
        if DAY_LIMIT.search(text) and not self.desk.quota_gone:
          self.desk.quota_gone = True
          await self.session.log(DAY_OVER)
        raise failure
      wait = min(300.0, 5.0 * 2 ** (tries - 1)) * random.uniform(0.8, 1.2)
      hint = RETRY_HINT.search(text)
      if hint:
        unit = {"ms": 0.001, "m": 60.0}.get((hint.group(2) or "s").lower(), 1.0)
        wait = max(wait, min(600.0, float(hint.group(1)) * unit + 1))
      left = self.session.time_left()
      if left is not None and left - wait < reserve:
        raise engine.OutOfTime(text[:300]) from failure
      await self.session.log(
          f"{self.role}: model call failed ({text[:200]}); again in {wait:.0f}s"
      )
      await asyncio.sleep(wait)

  async def remedy(self, error: str) -> bool:
    if self.vision and re.search(r"image|vision|multimodal|inline_?data", error, re.I):
      if self.drop_pictures(0):
        self.vision = False
        self.tools = [t for t in self.tools if t["function"]["name"] != "look"]
        return True
    return await super().remedy(error)

  def drop_effort(self, error: str) -> bool:
    """Steps the reasoning effort down when an endpoint refuses the level."""
    if not self.effort or not re.search(r"reasoning[._ ]?effort|thinking", error, re.I):
      return False
    level = self.effort["reasoning_effort"]
    lower = LADDER[LADDER.index(level) + 1 :] if level in LADDER else ()
    self.effort = {"reasoning_effort": lower[0]} if lower else {}
    return True

  async def report(self, reply: engine.Reply) -> None:
    if reply.usage is not None:
      self.desk.meter.add(reply.usage)
    await super().report(reply)

  # ---- pictures

  async def look(self, path: str, page: int = 1, box: Any = None) -> str:
    """Queues a picture; it is shown right after the tool results."""
    if not self.vision:
      return "error: this model takes no pictures; measure the file with code"
    doc = self.desk.room.resolve(path)
    file = path if path.startswith("/") else doc.path if doc else path
    if not file.startswith("/"):
      file = self.desk.gate.absolute(file)
    if isinstance(box, str):
      box = [v for v in re.split(r"[^\d.]+", box) if v]
    if file.lower().endswith((".docx", ".xlsx", ".pptx")):
      data = await self.desk.as_pdf(file)
    else:
      data = await self.desk.room.bytes(file, doc is None or doc.path != file)
    image, mime, note = await asyncio.to_thread(
        eyes.picture, file, data, int(page or 1), box
    )
    caption = f"{file} ({note})" + (f", box {box}" if box else "")
    self.pictures.append((caption, image, mime))
    return f"{caption}: the picture follows"

  def show_pictures(self) -> None:
    if not self.pictures:
      return
    parts: list[dict[str, Any]] = []
    for caption, data, mime in self.pictures[-6:]:
      parts.append({"type": "text", "text": caption})
      url = f"data:{mime};base64,{base64.b64encode(data).decode()}"
      parts.append({"type": "image_url", "image_url": {"url": url}})
    self.pictures = []
    self.messages.append({"role": "user", "content": parts})

  def drop_pictures(self, keep: int) -> bool:
    """Replaces all but the last `keep` pictures with their captions."""
    holders = [m for m in self.messages if isinstance(m.get("content"), list)]
    dropped = False
    for m in holders[: len(holders) - keep if keep else None]:
      captions = [p["text"] for p in m["content"] if p.get("type") == "text"]
      m["content"] = "[shown earlier: " + "; ".join(captions) + ". Use look to see it again]"
      dropped = True
    return dropped

  # ---- context

  def estimate_prompt_tokens(self) -> int:
    total = 0
    for m in self.messages:
      if isinstance(m.get("content"), list):
        total += sum(
            IMAGE_TOKENS if p.get("type") == "image_url" else len(p.get("text", "")) // 4
            for p in m["content"]
        )
      else:
        total += len(json.dumps(m)) // 4
    return total

  async def compact(self, force: bool = False) -> bool:
    """Frees context: old pictures, then old tool results, then old turns."""
    dropped = self.drop_pictures(0 if force else 2)
    if dropped and not force:
      self.prompt_tokens = self.estimate_prompt_tokens()
      if self.prompt_tokens <= self.compact_at():
        return True
    before = len(self.messages)
    done = await super().compact(force)
    if len(self.messages) < before and isinstance(self.messages[2].get("content"), str):
      self.messages[2]["content"] += "\n\n" + self.desk.memory()
    return done or dropped

  # ---- tools

  async def run_tool(self, name: str, args: dict[str, Any]) -> str:
    method = self.own.get(name)
    if method is None:
      return await super().run_tool(name, args)
    await self.session.log(f"{self.role}: {name}")
    try:
      return engine.clip(await method(**args))
    except taskbridge.TaskError as exc:
      return f"error: {exc}"
    except (
        AttributeError, IndexError, KeyError, OSError, RuntimeError, TypeError, ValueError,
    ) as exc:
      return f"error: {type(exc).__name__}: {str(exc)[:400]}"

  def only_reading_apps(self) -> None:
    """Limits the project's own apps to tools that read (for the checker)."""
    allowed = {n: v for n, v in self.mcp.items() if READ_VERB.search(v[1]["name"])}
    blocked = set(self.mcp) - set(allowed)
    self.mcp = allowed
    self.tools = [t for t in self.tools if t["function"]["name"] not in blocked]


def started() -> float:
  return time.monotonic()
