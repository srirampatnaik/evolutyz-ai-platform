#!/usr/bin/env python3
"""MOCK AI providers for resource tests and hosted-mode rehearsals: ZERO paid calls, ZERO network, stdlib only.

Speaks just enough of two public APIs for the REAL application clients (official anthropic / openai SDKs) to work:
  POST /v1/messages            Anthropic Messages  -> an outline, or an article grounded in the evidence label E1
  POST /v1/images/generations  OpenAI Images       -> a real PNG (default 1536x864) as base64, like the real service
Every article says it is a mock. Optional delay (MOCK_DELAY_SECONDS) imitates provider latency.
Run:  python scripts/hosted/mock_providers.py 9099
"""
import base64
import hashlib
import json
import os
import re
import struct
import sys
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DELAY = float(os.environ.get("MOCK_DELAY_SECONDS", "0.3"))
CALLS = {"messages": 0, "images": 0}
DELAYS = {"messages": DELAY, "images": DELAY}      # changeable at run time: POST /control {"images": 40}


def png(seed: str, w: int = 1536, h: int = 864) -> bytes:
    k = int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16)
    base = [(38, 99, 120), (53, 120, 104), (70, 96, 140), (110, 90, 130)][k % 4]
    rows = []
    for y in range(h):
        t = y / h
        r, g, b = [int(c + (235 - c) * (0.15 + 0.75 * t)) for c in base]
        px = bytearray(bytes((r, g, b)) * w)
        for x in range(0, w * 3, 3 * 37):                      # texture so the PNG is not trivially tiny (realistic size)
            px[x] = (px[x] + (k >> (x % 7))) % 256
        rows.append(b"\x00" + bytes(px))
    raw = zlib.compress(b"".join(rows), 3)

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")


def outline() -> dict:
    return {"title": "MOCK: evaluation outline", "sections": [{"heading": "What the evidence says", "points": ["a point"]},
                                                              {"heading": "Why it matters", "points": ["another point"]}]}


def article(evidence_hint: str) -> dict:
    claim = evidence_hint or "The platform consolidates reporting."
    return {"title": "MOCK ARTICLE: written by the mock provider", "introduction": "This text was produced by the MOCK provider for a resource test.",
            "sections": [{"heading": h, "body": f"{h}. This is mock text.", "claims": [{"text": claim, "evidence": ["E1"]}]}
                         for h in ("What the evidence says", "Why it matters", "Next steps")],
            "conclusion": "Mock conclusion.",
            "image_suggestions": [{"placement": "Article header", "alt_text": "mock hero", "prompt": "a calm abstract header", "role": "hero"},
                                  {"placement": "After first", "alt_text": "mock one", "prompt": "abstract shapes one", "role": "section", "after_heading": "What the evidence says"},
                                  {"placement": "After second", "alt_text": "mock two", "prompt": "abstract shapes two", "role": "section", "after_heading": "Why it matters"}]}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # quiet
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send({"status": "ok", "calls": CALLS})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(n) or b"{}")
        if self.path.rstrip("/").endswith("/control"):
            DELAYS.update({k: float(v) for k, v in data.items() if k in DELAYS})
            return self._send({"delays": DELAYS})
        time.sleep(DELAYS["images"] if self.path.rstrip("/").endswith("/images/generations") else DELAYS["messages"])
        if self.path.rstrip("/").endswith("/messages"):
            CALLS["messages"] += 1
            user = "".join(m.get("content", "") if isinstance(m.get("content"), str) else "" for m in data.get("messages", []))
            ev = re.search(r"\[E1\][^\n]*\n(.*?)(?:\n\[E2\]|\n\n)", user, re.S)
            hint = (ev.group(1).strip() if ev else "")[:160]
            out = outline() if "Produce an outline" in user else article(hint)
            self._send({"id": "msg_mock", "type": "message", "role": "assistant", "model": data.get("model", "mock"),
                        "content": [{"type": "text", "text": json.dumps(out)}], "stop_reason": "end_turn", "stop_sequence": None,
                        "usage": {"input_tokens": max(1, len(user) // 4), "output_tokens": 600}})
        elif self.path.rstrip("/").endswith("/images/generations"):
            CALLS["images"] += 1
            size = str(data.get("size") or "1536x864")
            w, h = (int(x) for x in size.split("x")) if re.fullmatch(r"\d+x\d+", size) else (1536, 864)
            self._send({"created": int(time.time()), "data": [{"b64_json": base64.b64encode(png(str(data.get("prompt")), w, h)).decode()}],
                        "usage": {"input_tokens": 10, "output_tokens": 100}})
        else:
            self._send({"error": "not found"}, 404)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9099
    ThreadingHTTPServer((os.environ.get("MOCK_HOST", "127.0.0.1"), port), H).serve_forever()
