#!/usr/bin/env python3
"""Preflight for the first real generation. Read-only; makes NO provider call and changes nothing.

Checks (PASS/FAIL, exit code 1 if any FAIL):
  * the demo API is up and the NORMAL backend still rejects development headers
  * readiness: approved Brand Constitution, approved externally usable knowledge, text provider configured, image provider configured
  * (optional --check-image) the backend image contains the Anthropic and OpenAI SDKs
Keys are never read or printed: configuration is reported only as configured / not configured by the API itself."""
import argparse
import importlib.util
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("review", HERE / "review.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


def live_rejects_dev_headers(port: int = 8005) -> bool:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1/blog/drafts",
                                 headers={"X-Dev-User-Id": "probe", "X-Dev-Roles": "content_editor"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status != 200
    except urllib.error.HTTPError as exc:
        return exc.code != 200
    except urllib.error.URLError:
        return True                                                       # down counts as "not accepting dev headers"


def image_has_sdks(image: str = "evolutyz-ai-platform-backend:latest") -> bool:
    r = subprocess.run(["docker", "run", "--rm", "--entrypoint", "python", image, "-c", "import anthropic, openai"],
                       capture_output=True, timeout=120)
    return r.returncode == 0


def run(api_url: str, check_image: bool, live_port: int = 8005) -> int:
    results = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append(bool(ok))
        print(("PASS  " if ok else "FAIL  ") + name + (f"   [{detail}]" if detail and not ok else ""))

    check("normal backend rejects development headers", live_rejects_dev_headers(live_port))
    api = review.Api(api_url, "preflight", "content_editor")
    try:
        rd = api.call("GET", "/blog/readiness")
    except review.ReviewError as exc:
        check("demo API reachable (scripts/demo/demo.sh start)", False, str(exc))
        return 1
    check("demo API reachable", True)
    codes = {b["code"] for b in rd["blockers"]}
    check("Brand Constitution approved", rd["constitution"]["approved"], "NO_APPROVED_CONSTITUTION" if "NO_APPROVED_CONSTITUTION" in codes else "")
    check("approved, externally usable knowledge exists", rd["evidence"]["approved_documents"] > 0,
          f"{rd['evidence']['approved_documents']} documents; see docs/APPROVAL-PACK.md")
    tm, im = rd["text_model"], rd["image_model"]
    check(f"text provider configured ({tm['provider']} / {tm['model']})", tm["configured"], "set the key in .env, then restart the demo")
    check(f"image provider configured ({im['provider']} / {im['model']})", im["configured"], "set the key in .env, then restart the demo")
    check("expected providers selected (anthropic text, openai images)", tm["provider"] == "anthropic" and im["provider"] == "openai",
          f"text={tm['provider']} image={im['provider']}")
    if check_image:
        check("backend image has the Anthropic and OpenAI SDKs", image_has_sdks(), "rebuild: scripts/compose.sh build backend")
    print("\nREADY for the controlled real-generation test." if all(results) else "\nNOT ready. Fix the FAIL lines above first.")
    return 0 if all(results) else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api", default="http://127.0.0.1:8099")
    p.add_argument("--check-image", action="store_true")
    args = p.parse_args(argv)
    review.require_loopback(args.api)
    return run(args.api, args.check_image)


if __name__ == "__main__":
    sys.exit(main())
