"""MOCK-PROVIDER API for UI verification. Runs the real application code and the real (scratch) database, but replaces the
paid writing-model and image providers with scripted fakes, so the complete visual-generation journey can be exercised and
photographed with ZERO paid calls. NEVER used for real content: every article it writes says so.

Started by scripts/demo/mock.sh inside the backend container (port 8098). Behaviour switches, by words in the topic/brief:
  "FAILIMAGE"  -> the second image is declined by the (fake) provider, to show partial completion and per-image retry
  "SLOWIMAGE"  -> images take longer, to show skeletons and staged reveal
"""
import asyncio
import re
import struct
import zlib
import hashlib

from app.llm.client import Usage, get_llm_client
from app.llm.images import ImageRejectedError, get_image_client
from app.main import app


def _png(seed: str, w: int = 960, h: int = 540) -> bytes:
    """A calm abstract illustration (gradient + soft shapes), pure Python, no dependencies."""
    k = int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16)
    base = [(38, 99, 120), (53, 120, 104), (70, 96, 140), (110, 90, 130)][k % 4]
    rows = []
    shapes = [((k >> (3 * i)) % (w - 200) + 40, (k >> (5 * i)) % (h - 160) + 30, 90 + (k >> (2 * i)) % 140, 50 + (k >> i) % 90) for i in range(1, 6)]
    for y in range(h):
        t = y / h
        r, g, b = [int(c + (235 - c) * (0.15 + 0.75 * t)) for c in base]
        row = bytearray(bytes((r, g, b)) * w)
        for (sx, sy, sw, sh) in shapes:
            if sy <= y < sy + sh:
                shade = 255 - ((y - sy) * 40 // sh)
                row[sx * 3:(sx + sw) * 3] = bytes((shade, min(255, shade + 4), min(255, shade + 10))) * sw
        rows.append(b"\x00" + bytes(row))
    raw = zlib.compress(b"".join(rows), 6)

    def chunk(tag: bytes, data: bytes) -> bytes:
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")


class MockImages:
    model = "mock/image (no provider, no cost)"
    provider = "mock"

    def __init__(self) -> None:
        self.calls = 0
        self.failed = set()

    async def generate(self, prompt: str) -> bytes:
        self.calls += 1
        n = self.calls
        await asyncio.sleep(9 if "SLOWIMAGE" in prompt else 3 + (n % 3))
        if "[FAILONCE]" in prompt and prompt not in self.failed:
            self.failed.add(prompt)                       # declined the first time only, so "Retry this image" visibly works
            raise ImageRejectedError("Mock provider declined this prompt (demonstration of a partial failure).")
        return _png(prompt + str(n))


class MockLLM:
    model = "mock/writer (no provider, no cost)"
    provider = "mock"

    def __init__(self) -> None:
        self.usage = Usage()

    async def complete_json(self, system: str, user: str, *, max_tokens=None, schema=None):
        self.usage.add(1000, 800)
        await asyncio.sleep(2.2)
        ev = re.findall(r'<evidence id="(E\d+)" title="([^"]*)">\n(.*?)\n</evidence>', user, re.S)
        topic = (re.search(r"TOPIC: (.*)", user) or [None, "the topic"])[1]
        heads = []
        for eid, title, text in ev:
            if title not in [h[1] for h in heads]:
                heads.append((eid, title, text))
        heads = heads[:3] or [("E1", "Overview", "")]
        if "Produce an outline" in user:
            return {"title": topic, "sections": [{"heading": h[1][:80], "points": [f"Explain {h[1].lower()} ({h[0]})"]} for h in heads]}
        slots = re.search(r"AT MOST (\d+) items", user)
        budget = int(slots.group(1)) if slots else 0
        sections = [{"heading": h[1][:80], "body": f"{h[2][:420].strip()}\n\nThis section is MOCK demonstration text assembled from the approved evidence, not a real draft.",
                     "claims": [{"text": h[2][:140].strip(), "evidence": [h[0]]}]} for h in heads]
        sug = []
        if budget >= 1:
            sug.append({"placement": "Article header", "alt_text": f"Abstract illustration for {topic}"[:120], "role": "hero",
                        "prompt": f"Calm abstract editorial illustration about {topic}"[:200]})
        for i, sec in enumerate(sections[: max(0, budget - 1)]):
            mark = " [FAILONCE]" if ("FAILIMAGE" in topic and i == 0) else ""
            sug.append({"placement": f"After {sec['heading']}", "alt_text": f"Illustration: {sec['heading']}", "role": "section", "after_heading": sec["heading"],
                        "prompt": f"Editorial illustration (section) for {sec['heading']}{mark}"})
        return {"title": topic[:120], "introduction": f"This is MOCK demonstration content about {topic}, produced without any paid model so the interface can be verified.",
                "sections": sections, "conclusion": "Mock conclusion. Replace with real generation after the approved smoke test.", "image_suggestions": sug}


_llm, _img = MockLLM(), MockImages()
app.dependency_overrides[get_llm_client] = lambda: MockLLM()
app.dependency_overrides[get_image_client] = lambda: _img
