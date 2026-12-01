#!/usr/bin/env python3
"""Free, read-only checks of a DEPLOYED Early Access site (no sign-in, no paid call, no data created).

    python scripts/hosted/post_deploy_check.py https://<service>.onrender.com

Checks: liveness and cold-start time, API documentation not public, every API route refuses anonymous callers, security headers,
no CORS, cross-origin POST refused, sign-in throttling per account (with a made-up e-mail address), generic sign-in errors, and
that an unknown access link is refused. It uses a random e-mail address for the throttle test, so no real account is ever locked.
"""
import secrets
import sys
import time

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else "").rstrip("/")
if not BASE.startswith("http"):
    sys.exit(__doc__)
ok = True


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok
    ok &= bool(cond)
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{(' - ' + detail) if detail else ''}")


c = httpx.Client(timeout=180)
t = time.perf_counter()
r = c.get(f"{BASE}/health")
first = time.perf_counter() - t
check("liveness /health answers ok", r.status_code == 200 and r.json().get("status") == "ok", f"first request took {first:.1f}s (a wake-up from idle takes about a minute on Render Free)")
t = time.perf_counter(); c.get(f"{BASE}/health"); warm = time.perf_counter() - t
check("warm requests are fast", warm < 3, f"{warm:.2f}s")
check("health reveals no database details", "database" not in r.text and "redis" not in r.text)

for path in ("/api/v1/docs", "/api/v1/redoc", "/api/v1/openapi.json"):
    check(f"API documentation is not public ({path})", c.get(f"{BASE}{path}").status_code == 404)
for path in ("/api/v1/blog/drafts", "/api/v1/blog/readiness", "/api/v1/blog/usage", "/api/v1/admin/users", "/api/v1/admin/feedback",
             "/api/v1/evaluation/overview", "/api/v1/health"):
    r = c.get(f"{BASE}{path}")
    check(f"anonymous request refused ({path})", r.status_code == 401, f"HTTP {r.status_code}")
# /auth/me: 401 normally; in the temporary public demo it starts an anonymous visitor (use a separate client so its cookie is not reused)
with httpx.Client(timeout=c.timeout) as anon:
    r = anon.get(f"{BASE}/api/v1/auth/me")
    demo = r.status_code == 200 and r.json().get("visitor") is True
    print(f"      public demo mode is {'ON' if demo else 'off'}")
    check("anonymous identity is refused, or is a demo visitor without owner rights",
          r.status_code == 401 or (demo and r.json()["roles"] == ["content_editor"]), f"HTTP {r.status_code}")
    if demo:
        check("a demo visitor sees no existing articles", anon.get(f"{BASE}/api/v1/blog/drafts").json() == [])
        for path in ("/api/v1/admin/users", "/api/v1/admin/feedback", "/api/v1/evaluation/candidates", "/api/v1/health"):
            r = anon.get(f"{BASE}{path}")
            check(f"demo visitor refused ({path})", r.status_code == 403, f"HTTP {r.status_code}")
for path in ("/api/v1/brand/constitutions", "/api/v1/knowledge/sources"):
    check(f"management API not mounted ({path})", c.get(f"{BASE}{path}").status_code in (401, 404))
r = c.post(f"{BASE}/api/v1/blog/jobs", json={"topic": "x", "audience": "y", "brief": "z" * 12})
check("anonymous paid generation refused", r.status_code in (401, 403, 422) and r.status_code != 202, f"HTTP {r.status_code}")

h = c.get(BASE + "/login")
need = {"x-content-type-options": "nosniff", "x-frame-options": "DENY", "referrer-policy": "no-referrer"}
check("security headers on pages", all(h.headers.get(k, "").lower() == v.lower() for k, v in need.items()) and "content-security-policy" in h.headers
      and "strict-transport-security" in h.headers)
check("no wildcard CORS", "access-control-allow-origin" not in c.get(f"{BASE}/api/v1/auth/me", headers={"Origin": "https://evil.example"}).headers)
r = c.post(f"{BASE}/api/v1/auth/login", json={"email": "nobody@example.com", "password": "x" * 14}, headers={"Origin": "https://evil.example"})
check("cross-origin sign-in refused", r.status_code == 403, f"HTTP {r.status_code}")

email = f"check-{secrets.token_hex(4)}@example.com"
codes, msgs = [], set()
for i in range(8):
    r = c.post(f"{BASE}/api/v1/auth/login", json={"email": email, "password": f"wrong-password-{i}-xx"}, headers={"Origin": BASE})
    codes.append(r.status_code)
    if r.status_code == 401:
        msgs.add(r.json().get("error"))
check("sign-in failures are generic (no account enumeration)", len(msgs) == 1, str(msgs))
check("sign-in is throttled per account", 429 in codes and codes.index(429) <= 5, f"status sequence {codes}")
r = c.post(f"{BASE}/api/v1/auth/access/redeem", json={"token": secrets.token_urlsafe(32)}, headers={"Origin": BASE})
check("an unknown access link is refused", r.status_code in (404, 429), f"HTTP {r.status_code}")

print("\nALL CHECKS PASSED" if ok else "\nSOME CHECKS FAILED")
print("Still to do by hand (needs your administrator session): open /api/v1/admin/client-info and set TRUSTED_XFF_INDEX; run real_e2e_test.py; "
      "restart the service and run it again with --verify-draft; wait 20 minutes and time the first page load (cold start).")
sys.exit(0 if ok else 1)
