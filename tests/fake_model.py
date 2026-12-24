"""A scripted model behind an OpenAI-compatible endpoint. No intelligence, no cost.

`brain(request)` returns what the model does next:
  {"text": "..."}                       an answer
  {"calls": [("bash", {...}), ...]}     tool calls
  {"status": 429, "error": "..."}       an HTTP error
  {"drop": True}                        a stream that breaks off
"""

import contextlib
import http.server
import json
import threading


class Server:

  def __init__(self, brain, host="127.0.0.1", port=0):
    self.requests = []
    outer = self

    class Handler(http.server.BaseHTTPRequestHandler):
      protocol_version = "HTTP/1.1"

      def do_GET(self):
        self._json(200, {"object": "list", "data": [{"id": "fake", "object": "model"}]})

      def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        outer.requests.append(body)
        act = brain(body)
        if act.get("status"):
          return self._json(act["status"], {"error": {"message": act["error"], "code": act["status"]}})
        calls = [
            {"id": f"call_{len(outer.requests)}_{i}", "type": "function",
             "function": {"name": n, "arguments": json.dumps(a)}}
            for i, (n, a) in enumerate(act.get("calls") or [])
        ]
        size = len(json.dumps([{k: v for k, v in m.items()} for m in body["messages"]])) // 4
        usage = {
            "prompt_tokens": size, "completion_tokens": 50, "total_tokens": size + 60,
            "prompt_tokens_details": {"cached_tokens": size // 2},
        }
        finish = act.get("finish") or ("tool_calls" if calls else "stop")
        if not body.get("stream"):
          message = {"role": "assistant", "content": act.get("text")}
          if calls:
            message["tool_calls"] = calls
          return self._json(200, {
              "id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
              "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage,
          })
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        text = act.get("text") or ""
        self._event({"role": "assistant", "content": text[: len(text) // 2]})
        if act.get("drop"):
          self.close_connection = True
          with contextlib.suppress(OSError):
            self.connection.shutdown(2)
          return None
        self._event({"content": text[len(text) // 2 :]})
        for i, c in enumerate(calls):
          args = c["function"]["arguments"]
          self._event({"tool_calls": [{"index": i, "id": c["id"], "type": "function",
                                       "function": {"name": c["function"]["name"], "arguments": args[:9]}}]})
          self._event({"tool_calls": [{"index": i, "function": {"arguments": args[9:]}}]})
        self._event({}, finish)
        self._chunk({"id": "x", "object": "chat.completion.chunk", "created": 0,
                     "model": body["model"], "choices": [], "usage": usage})
        self._raw(b"data: [DONE]\n\n")
        self._raw(b"")
        return None

      def _event(self, delta, finish=None):
        self._chunk({"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "fake",
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

      def _chunk(self, data):
        self._raw(b"data: " + json.dumps(data).encode() + b"\n\n")

      def _raw(self, data):
        with contextlib.suppress(OSError):
          self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
          self.wfile.flush()

      def _json(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

      def log_message(self, *args):
        pass

    self.http = http.server.ThreadingHTTPServer((host, port), Handler)
    self.url = f"http://127.0.0.1:{self.http.server_address[1]}/v1"
    threading.Thread(target=self.http.serve_forever, daemon=True).start()

  def close(self):
    self.http.shutdown()
    self.http.server_close()


def role(request):
  system = request["messages"][0]["content"]
  system = system if isinstance(system, str) else system[0]["text"]
  return "checker" if "independent checker" in system[:80] else "maker"


class Script:
  """Plays a list of steps for each role; the last step repeats."""

  def __init__(self, maker, checker=()):
    self.steps = {"maker": list(maker), "checker": list(checker)}
    self.seen = {"maker": [], "checker": []}

  def __call__(self, request):
    who = role(request)
    self.seen[who].append(request["messages"])
    steps = self.steps[who]
    step = steps.pop(0) if len(steps) > 1 else steps[0]
    return step(request) if callable(step) else step
