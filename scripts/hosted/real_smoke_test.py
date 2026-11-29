#!/usr/bin/env python3
"""REAL-PROVIDER SMOKE TEST (paid). Run it ONCE, by you, before inviting the team. It is never run automatically.

    cd backend && ANTHROPIC_API_KEY=... OPENAI_API_KEY=... python ../scripts/hosted/real_smoke_test.py --i-approve-paid-calls

It makes exactly TWO small paid calls with the application's own clients and the models configured in the environment:
  1. one short writing call (max 300 output tokens, JSON mode) through AnthropicClient;
  2. one image at LOW quality through OpenAIImageClient.
It prints what answered (model, tokens, bytes, seconds), checks the answer parses and is a real PNG/JPEG/WEBP, and (with --storage)
stores and re-reads the image through the configured S3 bucket. Keys are read from the environment only, never printed, never written.
Typical cost: a few cents. Without --i-approve-paid-calls it only checks that the configuration is complete and exits.
"""
import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--i-approve-paid-calls", action="store_true", help="required: confirms you accept the two small paid calls")
    ap.add_argument("--storage", action="store_true", help="also write and read back the image through the configured S3 bucket")
    args = ap.parse_args()

    from app.core.config import settings
    from app.llm.client import get_llm_client, text_provider_status
    from app.llm.images import get_image_client, image_provider_status, sniff_image

    text, image = text_provider_status(), image_provider_status()
    print(f"writing model : provider={text['provider']} model={text['model']} configured={text['configured']}")
    print(f"image model   : provider={image['provider']} model={image['model']} configured={image['configured']}")
    if not (text["configured"] and image["configured"]):
        print("Not ready: set LLM_PROVIDER / IMAGE_PROVIDER and the matching API keys (see deploy/hosted.env.example).")
        return 2
    if not args.i_approve_paid_calls:
        print("Configuration looks complete. Nothing was called. Re-run with --i-approve-paid-calls to make the two small paid calls.")
        return 0

    llm = get_llm_client()
    t = time.perf_counter()
    out = await llm.complete_json("You answer with one JSON object only.", 'Return {"ok": true, "company": "<the word Evolutyz>"} and nothing else.', max_tokens=300)
    print(f"[1/2] writing call ok in {time.perf_counter() - t:.1f}s: {out} usage={getattr(llm, 'usage', None) and llm.usage.to_dict()}")
    assert isinstance(out, dict) and out.get("ok") is True, "unexpected writing answer"

    img = get_image_client()
    t = time.perf_counter()
    data = await img.generate("A calm abstract editorial illustration of connected blue and teal shapes. No text, no logos.")
    ext, ctype = sniff_image(data)
    print(f"[2/2] image call ok in {time.perf_counter() - t:.1f}s: {len(data)} bytes, {ctype}")

    if args.storage:
        from app.brain.ingestion.storage import get_storage
        st = get_storage()
        key = "selftest/smoke.%s" % ext
        st.put(key, data)
        assert st.get(key) == data
        st.delete(key)
        print(f"storage round trip ok ({st.backend_name})")
    print("SMOKE TEST PASSED. Two paid calls were made; nothing was stored in the database.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
