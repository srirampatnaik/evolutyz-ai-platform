#!/usr/bin/env python3
"""REAL-PROVIDER END-TO-END TEST of the HOSTED generation workflow (paid). Run by you, once, against the deployed site.

    python scripts/hosted/real_e2e_test.py --base-url https://<service>.onrender.com --access-link 'https://<service>/access#t=...' --i-approve-paid-calls
    python scripts/hosted/real_e2e_test.py --base-url https://<service>.onrender.com --access-link '<NEW link>' --verify-draft <draft-id>     # later: free, checks persistence

It drives the real HTTP API like a browser, as ONE dedicated test editor (create it from the admin screen with the Content Editor role and
use its private link; the link is spent by this script). With --i-approve-paid-calls AND a typed confirmation it creates ONE article in the
"Complete blog with visuals" mode, i.e. exactly what a marketing user triggers:
   company-context retrieval -> outline (1 writing call) -> article (1 writing call) -> hero + up to 2 section images (<= 3 image calls)
   -> draft saved -> images stored in the bucket -> Markdown / HTML / ZIP exports with the images.
Worst case: 2 text calls + 3 image calls. It makes no other paid call, never retries a paid call, and counts against the test editor's daily quota.
It checks every stage from the persisted job record, reads each image back through the authenticated API (PNG/JPEG/WEBP magic bytes),
verifies the exports contain the images, and prints the usage the server recorded. No key is ever needed here: the SERVER holds them.
"""
import argparse
import io
import re
import sys
import time
import uuid
import zipfile

import httpx


def die(msg: str, code: int = 1):
    print(f"\nFAILED: {msg}")
    sys.exit(code)


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.http = httpx.Client(timeout=600, follow_redirects=False)
        self.csrf = ""
        self.cookie = ""

    def req(self, method, path, **kw):
        h = {"Origin": self.base, **kw.pop("headers", {})}
        if self.cookie:
            h["Cookie"] = self.cookie
        if method != "GET" and self.csrf:
            h["X-CSRF-Token"] = self.csrf
        return self.http.request(method, f"{self.base}{path}", headers=h, **kw)

    def redeem(self, link: str):
        m = re.search(r"#t=([^&\s]+)", link)
        if not m:
            die("the access link must contain '#t=<token>'")
        r = self.req("POST", "/api/v1/auth/access/redeem", json={"token": m.group(1)})
        if r.status_code != 200:
            die(f"could not use the access link ({r.status_code}): {r.text[:160]}. Links work once: ask an administrator for a new one.")
        self.cookie = r.headers["set-cookie"].split(";")[0]
        self.csrf = r.json()["csrf_token"]
        print(f"signed in as {r.json()['email']} (roles: {', '.join(r.json()['roles'])})")


IMG = (b"\x89PNG", b"\xff\xd8\xff", b"RIFF")


def check_draft(c: Client, did: str, expect_images: int | None = None) -> dict:
    d = c.req("GET", f"/api/v1/blog/drafts/{did}").json()
    ready = [s for s in d["image_suggestions"] if (s.get("asset") and s.get("state") == "ready")]
    print(f"draft '{d['title'][:70]}' status={d['status']} evaluation={d.get('is_evaluation')} images ready={len(ready)}/{len(d['image_suggestions'])}")
    if not d.get("is_evaluation") or d["status"] != "DRAFT":
        die("the draft must be an unapproved EVALUATION draft")
    if expect_images is not None and len(ready) < expect_images:
        die(f"expected at least {expect_images} stored image(s), found {len(ready)}")
    for i, s in enumerate(d["image_suggestions"]):
        if s.get("asset"):
            r = c.req("GET", f"/api/v1/blog/drafts/{did}/images/{i}")
            if r.status_code != 200 or not r.content.startswith(IMG):
                die(f"image {i} could not be read back from storage ({r.status_code})")
            print(f"  image {i} ({s.get('role')}): {len(r.content)//1024} KB from persistent storage, served only to a signed-in user")
    z = c.req("GET", f"/api/v1/blog/drafts/{did}/export?format=zip")
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist() if z.status_code == 200 else []
    n_img = sum(1 for n in names if n.startswith("images/"))
    h = c.req("GET", f"/api/v1/blog/drafts/{did}/export?format=html")
    md = c.req("GET", f"/api/v1/blog/drafts/{did}/export?format=markdown")
    print(f"  exports: zip images={n_img} ({z.status_code}), html embedded images={h.text.count('data:image/')} ({h.status_code}), markdown ({md.status_code}), warnings={md.headers.get('x-export-warnings')}")
    if n_img != len(ready) or h.text.count("data:image/") != len(ready):
        die("an export is missing images")
    if "EVALUATION DRAFT" not in h.text:
        die("the export does not carry the evaluation warning")
    return d


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--access-link", required=True, help="a fresh private link for the dedicated test editor")
    ap.add_argument("--i-approve-paid-calls", action="store_true")
    ap.add_argument("--verify-draft", help="draft id: re-check storage, images and exports later (no paid call)")
    args = ap.parse_args()

    c = Client(args.base_url)
    c.redeem(args.access_link)
    if args.verify_draft:
        check_draft(c, args.verify_draft)
        print("\nPERSISTENCE VERIFIED (no paid call was made).")
        return
    rd = c.req("GET", "/api/v1/blog/readiness").json()
    print(f"readiness: can_generate={rd['can_generate']} text={rd['text_model']['provider']}/{rd['text_model']['model']} image={rd['image_model']['provider']}/{rd['image_model']['model']} "
          f"constitution={rd['constitution'].get('status')} documents={rd['evidence']['approved_documents']}")
    if not rd["can_generate"] or not rd["can_generate_images"]:
        die(f"not ready: {rd['blockers']}")
    usage = c.req("GET", "/api/v1/blog/usage").json()
    print(f"your remaining articles today: {usage['user_daily']['jobs']['remaining']}")
    if not args.i_approve_paid_calls:
        print("\nNothing was spent. Re-run with --i-approve-paid-calls to create ONE real article (worst case 2 writing calls + 3 image calls).")
        return
    print("\nThis will make REAL PAID calls: up to 2 writing calls and up to 3 image calls, once, with no retries.")
    if input("Type SPEND to continue: ").strip() != "SPEND":
        die("cancelled, nothing was spent", 2)

    body = {"topic": "How Evolutyz approaches quality engineering", "audience": "Engineering leaders at enterprise companies",
            "brief": "Explain, using only the provided company evidence, how Evolutyz approaches quality engineering and what leaders should consider.",
            "visual_mode": "FULL"}
    t0 = time.time()
    r = c.req("POST", "/api/v1/blog/jobs", json=body, headers={"Idempotency-Key": uuid.uuid4().hex})
    if r.status_code not in (200, 202):
        die(f"the job was refused ({r.status_code}): {r.text[:200]}")
    jid, seen = r.json()["id"], set()
    while True:
        j = c.req("GET", f"/api/v1/blog/jobs/{jid}").json()
        for st in j["steps"]:
            key = (st["key"], st["status"])
            if key not in seen and st["status"] in ("running", "done", "failed", "skipped"):
                seen.add(key)
                print(f"  [{time.time() - t0:5.1f}s] {st['key']}: {st['status']}")
        if j["status"] not in ("QUEUED", "RUNNING"):
            break
        time.sleep(2)
    print(f"job {j['status']} in {time.time() - t0:.0f}s; usage recorded by the server: {j.get('usage')}")
    if j["status"] != "SUCCEEDED" or not j["draft_id"]:
        die(f"the job ended as {j['status']} ({j.get('error_code')}): {j.get('error_message')}. NOTHING was retried.")
    expected = {"retrieve", "outline", "write", "validate", "save"}
    done = {s["key"] for s in j["steps"] if s["status"] == "done"}
    if not expected <= done:
        die(f"stages not completed: {sorted(expected - done)}")
    d = check_draft(c, j["draft_id"], expect_images=1)
    roles = sorted(s.get("role") for s in d["image_suggestions"] if s.get("asset"))
    print(f"  stored images by role: {roles}")
    print(f"\nEND-TO-END PASSED. Draft id: {j['draft_id']}\nAfter you redeploy / restart the service, run again with a NEW access link and --verify-draft {j['draft_id']} to prove persistence (free).")


if __name__ == "__main__":
    main()
