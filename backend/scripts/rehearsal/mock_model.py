"""A scripted OpenAI/OpenRouter-compatible model + image server for rehearsals. It never calls any network. It writes
articles ONLY from the <evidence> blocks it receives, so the rehearsal exercises real retrieval, citation and governance.
Special markers in the brief trigger failure paths: [[bad-json]] (invalid output), [[banned]] (banned phrase)."""
import base64
import json
import re
import struct
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def gradient_png(w: int = 640, h: int = 360) -> bytes:
    rows = b"".join(b"\x00" + b"".join(bytes((40 + 180 * x // w, 60 + 120 * y // h, 200 - 100 * x // w)) for x in range(w)) for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def _evidence(user: str):
    return re.findall(r'<evidence id="(E\d+)" title="([^"]*)">\n(.*?)\n</evidence>', user, re.S)


def _field(user: str, name: str) -> str:
    m = re.search(rf"^{name}: (.*)$", user, re.M)
    return m.group(1).strip() if m else ""


def answer(system: str, user: str) -> str:
    topic, brief = _field(user, "TOPIC"), _field(user, "BRIEF")
    ev = _evidence(user)
    if "[[bad-json]]" in brief:
        return "I am sorry, here is some prose instead of JSON."
    if "Produce an outline" in user:
        return json.dumps({"title": topic, "sections": [{"heading": t, "points": [c[:80]]} for _, t, c in ev[:4]]})
    revised = "PREVIOUS DRAFT" in user
    fb = re.search(r"EDITOR FEEDBACK[^\n]*\n(.*?)\n\n", user, re.S)
    sections = []
    for label, title, content in ev[:4]:
        sentence = re.split(r"(?<=[.!?])\s", content.strip())[0][:300]
        sections.append({"heading": title, "body": f"{sentence} This is why it matters for your teams.",
                         "claims": [{"text": sentence, "evidence": [label]}]})
    intro = f"{topic}: a practical look for the people who run enterprise platforms."
    if revised and fb:
        intro += f" (Revised to address: {fb.group(1).strip()[:120]})"
    if "[[ungrounded]]" in brief and sections:
        sections[0]["claims"].append({"text": "An invented statistic that no evidence supports.", "evidence": ["E99"]})
    if "[[banned]]" in brief:
        intro += " This is a game-changing approach."
    if "[[client]]" in brief:
        intro += " Mastercard relies on this."
    return json.dumps({"title": topic + (" (revised)" if revised else ""), "introduction": intro, "sections": sections,
                       "conclusion": "Talk to us about your platform.",
                       "image_suggestions": [{"placement": "hero", "alt_text": "Abstract platform illustration", "prompt": f"Abstract illustration for: {topic}"},
                                             {"placement": "section 2", "alt_text": "Delivery pipeline", "prompt": "A delivery pipeline with stages"}]})


def _reply(handler, status: int, body: dict, headers: dict = None) -> None:
    data = json.dumps(body).encode()
    handler.send_response(status); handler.send_header("Content-Type", "application/json"); handler.send_header("Content-Length", str(len(data)))
    for k, v in (headers or {}).items():
        handler.send_header(k, v)
    handler.end_headers(); handler.wfile.write(data)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401
        pass

    def _anthropic(self, payload: dict) -> None:
        """Mock of POST /v1/messages (clearly not real Claude output). Failure markers in the BRIEF trigger provider errors."""
        user = payload["messages"][0]["content"]
        brief = _field(user, "BRIEF")
        errors = {"[[auth]]": (401, "authentication_error", {}), "[[ratelimit]]": (429, "rate_limit_error", {"retry-after": "7"}),
                  "[[overloaded]]": (529, "overloaded_error", {}), "[[notfound]]": (404, "not_found_error", {})}
        for marker, (status, etype, headers) in errors.items():
            if marker in brief:
                return _reply(self, status, {"type": "error", "error": {"type": etype, "message": "mock provider error"}}, headers)
        usage = {"input_tokens": max(1, len(user) // 4), "output_tokens": 600}
        base = {"id": "msg_mock", "type": "message", "role": "assistant", "model": payload.get("model"), "stop_sequence": None, "usage": usage}
        if "[[refuse]]" in brief:
            return _reply(self, 200, {**base, "content": [], "stop_reason": "refusal", "stop_details": {"type": "refusal", "category": "general_harms", "explanation": None}})
        if "[[truncate]]" in brief:
            return _reply(self, 200, {**base, "content": [{"type": "text", "text": '{"title": "cut'}], "stop_reason": "max_tokens"})
        _reply(self, 200, {**base, "content": [{"type": "text", "text": answer(payload.get("system", ""), user)}], "stop_reason": "end_turn"})

    def _openai_image(self, payload: dict) -> None:
        """Mock of POST /v1/images/generations (clearly not real OpenAI output)."""
        prompt = payload.get("prompt", "")
        if "[[reject]]" in prompt:
            return _reply(self, 400, {"error": {"message": "mock moderation", "type": "invalid_request_error", "code": "moderation_blocked"}})
        if "[[ratelimit]]" in prompt:
            return _reply(self, 429, {"error": {"message": "mock rate limit", "type": "rate_limit_error", "code": "rate_limit_exceeded"}}, {"retry-after": "5"})
        _reply(self, 200, {"created": 1, "data": [{"b64_json": base64.b64encode(gradient_png()).decode()}],
                           "usage": {"input_tokens": 60, "output_tokens": 800, "total_tokens": 860}})

    def do_POST(self):  # noqa: N802
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        path = self.path.rstrip("/")
        if path.endswith("/v1/messages"):
            return self._anthropic(payload)
        if path.endswith("/images/generations"):
            return self._openai_image(payload)
        msgs = payload.get("messages", [])
        if self.path.rstrip("/").endswith("/images"):          # OpenRouter dedicated Image API
            body = {"data": [{"b64_json": base64.b64encode(gradient_png()).decode()}]}
        else:
            system = next((m["content"] for m in msgs if m["role"] == "system"), "")
            user = next((m["content"] for m in msgs if m["role"] == "user"), "")
            body = {"choices": [{"message": {"content": answer(system, user)}}]}
        data = json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers()
        self.wfile.write(data)


def start(port: int = 9099) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
