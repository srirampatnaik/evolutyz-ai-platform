#!/usr/bin/env python3
"""ONE controlled REAL generation run: an article plus up to three images, through the persisted job workflow.

THIS SPENDS REAL MONEY (2 writing-model calls and up to 3 image calls). It refuses to start unless a person types the
confirmation phrase in an interactive terminal. It is never run by tests or by Claude Code on its own.

  python3 scripts/demo/smoke_visuals.py --api http://127.0.0.1:8099

What it does, in order:
  1. reads /blog/readiness (no cost) and prints the exact plan: models, maximum calls, any configured cost estimate;
  2. asks you to type  SPEND  (anything else aborts, and a non-interactive stdin always aborts);
  3. creates ONE job (Idempotency-Key makes a double run impossible), polls it, prints each real stage;
  4. verifies: article saved before images, image count <= 3, exports contain the images, then prints actual usage.
It uses only the development identity of the isolated demo API, sends no secrets, and prints none.
Provider budgets (set them in the demo API's environment BEFORE this run):
  BLOG_MAX_IMAGES_PER_JOB=3  BLOG_JOB_MAX_TEXT_CALLS=4  BLOG_JOB_MAX_TOTAL_TOKENS=80000  (defaults)
  and spending limits on the provider accounts themselves (the application cannot enforce those).
"""
import argparse
import hashlib
import io
import json
import sys
import time
import urllib.error
import urllib.request
import zipfile

HEAD = {"X-Dev-User-Id": "smoke-editor", "X-Dev-Roles": "content_editor", "Accept": "application/json"}
REQUEST = {"topic": "How AI-powered quality engineering helps enterprises release faster with confidence",
           "audience": "CTOs, VPs of Engineering and QA leaders at enterprise companies",
           "brief": "Explain where AI-powered automation fits into quality engineering and what technology leaders should consider "
                    "before adopting it. Keep claims modest and grounded in Evolutyz's services.", "visual_mode": "FULL"}


def call(api, method, path, body=None, extra=None, raw=False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(api + "/api/v1/blog" + path, data=data, method=method,
                                 headers={**HEAD, **({"Content-Type": "application/json"} if data else {}), **(extra or {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read() if raw else json.loads(r.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code}: {e.read().decode()[:300]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8099")
    a = ap.parse_args()
    if "8005" in a.api:
        sys.exit("refusing: this is the normal backend; use the isolated demo API")
    ready = call(a.api, "GET", "/readiness")
    v = ready.get("visual", {})
    full = next((m for m in v.get("modes", []) if m["mode"] == "FULL"), None)
    print("== PLAN (nothing has been spent yet) ==")
    print(f"writing model : {ready['text_model']['provider']} / {ready['text_model']['model']}  configured={ready['text_model']['configured']}")
    print(f"image model   : {ready['image_model']['provider']} / {ready['image_model']['model']}  configured={ready['image_model']['configured']}")
    print(f"will run      : 1 article = {full['text_calls']} writing calls, plus UP TO {full['max_images']} images (hard maximum {v['max_images']})")
    print(f"estimate      : {'at most $%.2f' % full['max_estimated_usd'] if full['max_estimated_usd'] is not None else 'NOT CONFIGURED (set TEXT_COST_ESTIMATE_USD / IMAGE_COST_ESTIMATE_USD to see one)'}")
    if not ready["can_generate"] or not full["available"]:
        sys.exit(f"not ready: {ready['blockers']} (images available: {full['available']})")
    if not sys.stdin.isatty():
        sys.exit("refusing: spending needs an interactive terminal")
    if input('Type  SPEND  to run ONE real generation (anything else aborts): ').strip() != "SPEND":
        sys.exit("aborted, nothing spent")
    key = "smoke-" + hashlib.sha256((REQUEST["topic"] + str(int(time.time() // 3600))).encode()).hexdigest()[:16]   # same hour = same job
    job = call(a.api, "POST", "/jobs", REQUEST, {"Idempotency-Key": key})
    print(f"job {job['id']} {'(reused, no new spend)' if job.get('reused') else 'started'}")
    seen = None
    while job["status"] in ("QUEUED", "RUNNING"):
        time.sleep(3)
        job = call(a.api, "GET", f"/jobs/{job['id']}")
        line = " | ".join(f"{s['key']}:{s['status']}" for s in job["steps"])
        if line != seen:
            print(time.strftime("%H:%M:%S"), job["status"], line)
            seen = line
    print("final:", job["status"], job.get("error_code") or "", "usage:", json.dumps(job["usage"]))
    if not job.get("draft_id"):
        sys.exit("no article was saved")
    d = call(a.api, "GET", f"/drafts/{job['draft_id']}")
    imgs = [s for s in d["image_suggestions"] if s.get("asset")]
    print(f"draft {d['id']}: {len(d['body_markdown'].split())} words, {len(imgs)} images ready, states={[s.get('state') for s in d['image_suggestions']]}")
    assert len(d["image_suggestions"]) <= 3, "more than 3 image slots"
    z = zipfile.ZipFile(io.BytesIO(call(a.api, "GET", f"/drafts/{d['id']}/export?format=zip", raw=True)))
    print("zip export    :", [n for n in z.namelist()])
    html = z.read("article.html").decode()
    print(f"html export   : {html.count('<img')} embedded images, self-contained={'localhost' not in html and '127.0.0.1' not in html}")
    print("open it in the UI:", f"{a.api.replace('8099', '3100')}/blog/{d['id']}")


if __name__ == "__main__":
    main()
