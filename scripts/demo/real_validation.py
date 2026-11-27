#!/usr/bin/env python3
"""The CONTROLLED first real generation. It SPENDS REAL MONEY at the configured providers, so it needs a person at a terminal who
types SPEND, refuses to start unless readiness is green, and makes a fixed, small number of calls:

    1 draft (2 text calls) + 1 regeneration (1 text call) [+ 1 image with --with-image]

Call count, honestly: the agent makes 2 text calls per draft but repairs a malformed answer once per step (up to 4), a regeneration makes 1
(up to 2 with a repair), and the SDK retries a failed request up to LLM_MAX_RETRIES times (timeouts and connection errors can be billed even
when they fail). So the bound is 3 to 6 text calls plus 1 image, and more only through SDK retries; run the demo with LLM_MAX_RETRIES=0 or 1
(scripts/demo/demo.sh sets 1 by default) for a predictable ceiling. Every call asks for at most ANTHROPIC_MAX_TOKENS (8000) output tokens, so
the hard ceiling for the text calls is about $0.50 at Sonnet prices; the script also stops on the recorded token use (see --max-usd).

It checks the result against the pass conditions in docs/HANDOVER.md section 5 (structure, grounded citations to company pages, no
client names or blocked statistics, no serious content warnings, token use, time), prints an estimated cost from the recorded token use,
and writes a report (no secrets, no keys) to ~/.config/evolutyz/demo/. It approves nothing: the drafts stay awaiting human review.
Run it against the isolated demo API only (loopback)."""
import argparse
import importlib.util
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("review", HERE / "review.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)

TOPIC = "How enterprise teams modernize legacy platforms with AI"
AUDIENCE = "VP Engineering at enterprise platform teams"
BRIEF = "Explain, in plain language, how legacy platforms can be modernized step by step while adding AI capabilities. End with a low-pressure invitation to talk."
PRICE = {"in": 2.00, "out": 10.00}          # claude-sonnet-5-5, USD per million tokens (override with --price-in/--price-out)
BLOCKED_TERMS = ("award", "since 2011", "38 ai systems", "attrition", "world's first", "world's largest", "guaranteed results")
STATE = Path.home() / ".config" / "evolutyz" / "demo"


def evaluate(draft: dict, seconds: float) -> list:
    """Pass conditions for a generated draft: list of (name, ok, detail)."""
    body = draft.get("body_markdown", "")
    low = body.lower()
    serious = [w for w in draft.get("warnings", []) if w.get("type") in ("UNGROUNDED_CLAIM", "RESTRICTED_CLAIM")]
    clients = [n for n in review.CLIENT_NAMES if n.lower() in low]
    blocked = [t for t in BLOCKED_TERMS if t in low]
    cits = draft.get("citations", [])
    usage = (draft.get("generation_meta") or {}).get("usage") or {}
    return [
        ("finished in a reasonable time (<= 120 s)", seconds <= 120, f"{seconds:.0f}s"),
        ("complete article: title, introduction, 3+ sections, conclusion", body.startswith("# ") and body.count("\n## ") >= 4 and "## Conclusion" in body, f"{body.count(chr(10) + '## ')} sections"),
        ("at least one citation, every one links to an Evolutyz page", bool(cits) and all((c.get("source_url") or "").startswith("https://www.evolutyz.com") for c in cits), f"{len(cits)} citations"),
        ("claims are tied to evidence", len(draft.get("claims", [])) >= 1, f"{len(draft.get('claims', []))} claims"),
        ("no client names", not clients, ", ".join(clients)),
        ("no blocked statistics, awards or superlatives", not blocked, ", ".join(blocked)),
        ("no serious content warnings", not serious, f"{len(serious)} serious"),
        ("real token use recorded", usage.get("calls", 0) >= 2 and usage.get("input_tokens", 0) > 0 and usage.get("output_tokens", 0) > 0, str(usage)),
        ("saved as DRAFT, not approved or published", draft.get("status") == "DRAFT" and not draft.get("reviewer_id"), draft.get("status", "")),
        ("image suggestions present", bool(draft.get("image_suggestions")), ""),
    ]


def cost(usage: dict, price_in: float, price_out: float) -> float:
    return usage.get("input_tokens", 0) / 1e6 * price_in + usage.get("output_tokens", 0) / 1e6 * price_out


def main(argv=None, stdin=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api", default="http://127.0.0.1:8099")
    p.add_argument("--as", dest="as_user")
    p.add_argument("--with-image", action="store_true", help="also generate ONE image (one more paid call)")
    p.add_argument("--price-in", type=float, default=PRICE["in"])
    p.add_argument("--price-out", type=float, default=PRICE["out"])
    p.add_argument("--max-usd", type=float, default=0.50, help="stop (before regenerating or imaging) if the text cost so far exceeds this")
    args = p.parse_args(argv)
    try:
        user = review.need_user(args)
        api = review.Api(args.api, user, "content_editor")
        rd = api.call("GET", "/blog/readiness")
        if not rd["can_generate"]:
            raise review.ReviewError("not ready: " + "; ".join(b["message"] for b in rd["blockers"]) + "  (run scripts/demo/preflight.py)")
        if args.with_image and not rd["can_generate_images"]:
            raise review.ReviewError("image generation is not configured; run without --with-image or fix the configuration")
        image_note = " + 1 image (one OpenAI call)" if args.with_image else " (no image)"
        review.confirm("SPEND", f"{user} is about to make REAL, PAID provider calls:\n"
                       f"  text: {rd['text_model']['provider']} / {rd['text_model']['model']}   images: {rd['image_model']['provider']} / {rd['image_model']['model']}\n"
                       f"  calls: 3 text calls normally, up to 6 if the model's answer needs repair{image_note};\n"
                       "         plus SDK retries after timeouts or overload (set LLM_MAX_RETRIES=0 for the strictest bound).\n"
                       f"  expected cost: about $0.10 to $0.30 in total; the script stops when recorded text cost exceeds ${args.max_usd:.2f}\n"
                       "  (checked after the draft and again after the regeneration, before any image).", stdin=stdin)
        t0 = time.time()
        draft = api.call("POST", "/blog/drafts", {"topic": TOPIC, "audience": AUDIENCE, "brief": BRIEF})
        seconds = time.time() - t0
        results = evaluate(draft, seconds)
        usage = draft["generation_meta"].get("usage", {})
        steps = {"draft": {"id": draft["id"], "seconds": round(seconds, 1), "usage": usage, "est_usd": round(cost(usage, args.price_in, args.price_out), 4)}}
        if cost(usage, args.price_in, args.price_out) > args.max_usd:
            raise review.ReviewError(f"stopped: text cost so far exceeds ${args.max_usd:.2f}")
        regen = api.call("POST", f"/blog/drafts/{draft['id']}/regenerate", {"feedback": "Make the introduction shorter and more concrete."})
        ru = regen["generation_meta"].get("usage", {})
        steps["regenerate"] = {"usage": ru, "history_entries": len(regen["generation_meta"].get("history", []))}
        results.append(("regeneration keeps the earlier version in history", steps["regenerate"]["history_entries"] >= 1, ""))
        if args.with_image and cost(ru, args.price_in, args.price_out) > args.max_usd:    # usage is cumulative across the draft and the regeneration
            raise review.ReviewError(f"stopped before the image: cumulative text cost exceeds ${args.max_usd:.2f}")
        if args.with_image:
            img = api.call("POST", f"/blog/drafts/{draft['id']}/images/0/generate", {})
            asset = img["image_suggestions"][0].get("asset") or {}
            raw = urllib_get_bytes(api, f"/blog/drafts/{draft['id']}/images/0")
            results.append(("image generated, valid PNG/JPEG/WEBP, provider recorded", raw[:4] in (b"\x89PNG", b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1") or raw[:4] == b"RIFF", asset.get("provider", "")))
            steps["image"] = {"provider": asset.get("provider"), "model": asset.get("model"), "bytes": asset.get("bytes")}
        total_usd = cost(ru, args.price_in, args.price_out)
        print("\nResults")
        for name, ok, detail in results:
            print(("PASS  " if ok else "FAIL  ") + name + (f"   [{detail}]" if detail and not ok else ""))
        print(f"\nDraft {draft['id']}  (awaiting human review; nothing approved or published)")
        print(f"Generation: {seconds:.0f}s, {usage.get('input_tokens')} tokens in, {usage.get('output_tokens')} out, about ${steps['draft']['est_usd']:.3f}; "
              f"whole run text cost about ${total_usd:.3f} (estimate from recorded tokens at the prices given)")
        STATE.mkdir(parents=True, exist_ok=True)
        report = STATE / f"validation-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        report.write_text(json.dumps({"results": [[n, ok, d] for n, ok, d in results], "steps": steps, "readiness": rd}, indent=2))
        print(f"Report (no secrets): {report}")
        return 0 if all(ok for _, ok, _ in results) else 1
    except review.ReviewError as exc:
        print(f"real_validation: {exc}", file=sys.stderr)
        return 1


def urllib_get_bytes(api, path: str) -> bytes:
    import urllib.request

    req = urllib.request.Request(f"{api.base}/api/v1{path}", headers={"X-Dev-User-Id": api.user, "X-Dev-Roles": api.role})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


if __name__ == "__main__":
    sys.exit(main())
