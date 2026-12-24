"""A free stand-in model for `kit check`: it proves the plumbing, not the brains.

    python tools/plumbing_model.py 8099
    uv run python -m kit check ../signoff-local --model-base-url http://localhost:8099/v1

It knows only the kit's own smoke, app-server and cancel tasks.
"""

import json
import pathlib
import re
import sys
import threading

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

import fake_model  # pylint: disable=wrong-import-position


def brain(request):
  if not request.get("tools"):
    return {"text": "OK"}
  text = json.dumps(request["messages"])
  results = [m["content"] for m in request["messages"] if m["role"] == "tool"]
  if "hello.txt" in text:
    if not results:
      return {"calls": [("write_file", {"path": "hello.txt", "content": "HELLO\n"})]}
    return {"text": "done"}
  if "secret_word" in text:
    if not results:
      return {"calls": [("apps__secret_word", {})]}
    word = re.search(r"MCP-[0-9A-F]{8}", " ".join(map(str, results)))
    if len(results) == 1 and word:
      return {"calls": [("write_file", {"path": "mcp.txt", "content": word.group(0)})]}
    return {"text": "done"}
  return {"calls": [("bash", {"command": "sleep 5; date"})]}


if __name__ == "__main__":
  port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
  server = fake_model.Server(brain, "0.0.0.0", port)
  print(f"stand-in model on port {port}", flush=True)
  threading.Event().wait()
