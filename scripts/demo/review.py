#!/usr/bin/env python3
"""Reviewer helper for the LOCAL demo API (loopback only). Standard library only.

It is a thin client over the normal, governed API: the server still enforces roles, separation of duties (nobody
reviews their own work), the written note for EXTERNAL_MARKETING_OK, PUBLIC-source rules and audit trails. This tool adds
two guard rails of its own:

  * every action that APPROVES something or GRANTS a permission needs a HUMAN at a terminal who types a confirmation word.
    It refuses to run non-interactively, so scripts and agents cannot approve on a person's behalf;
  * it sends only the ONE role an action needs, under the identity you name with --as.

Examples (run `demo.sh start` first):
  review.py constitution load docs/brand/evolutyz-brand-constitution.minimal.json --as alice
  review.py constitution check <id>
  review.py constitution submit <id> --as alice
  review.py constitution approve <id> --as rita --comment "Confirmed with Darahas"
  review.py sources list | sources approve <source-id> --as <reviewer> --comment "..."
  review.py docs list --candidates
  review.py docs show <doc-id>
  review.py docs approve <doc-id> --as rhea --comment "Checked"
  review.py docs permit <doc-id> EXTERNAL_MARKETING_OK --as rhea --note "Company-owned page; client claims reviewed"
"""
import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

DEFAULT_API = "http://127.0.0.1:8099"
MARKER = "[TO CONFIRM]"
# The five website pages proposed as external-marketing candidates (a proposal; reviewers decide).
CANDIDATE_PATHS = ("/", "/our-story/", "/services/digital-product-engineering", "/services/data-ai-engineering",
                   "/services/quality-engineering")
CLIENT_NAMES = ("MOTOR", "Meijer", "Domino", "Delta Dental", "Keypath", "Travogram", "Affinitiv", "Worthington", "Vixxo",
                "Aspen Dental", "Mastercard", "Perdoceo", "Wendy")
CLAIM_PATTERNS = [
    ("client name", re.compile("|".join(re.escape(n) for n in CLIENT_NAMES), re.I)),
    ("money figure", re.compile(r"\$\s?\d[\d,.]*\s?(?:[KMB]\b|million|billion)?\+?", re.I)),
    ("percentage", re.compile(r"\b\d+(?:\.\d+)?\s?%")),
    ("scale figure", re.compile(r"\b\d[\d,]*\+?\s?(?:countries|markets|locations|stores|facilities|universities|dealerships|systems|"
                                r"servers|applications|students|destinations|years?)\b", re.I)),
    ("testimonial / quote", re.compile(r"[\"“][^\"”]{40,}[\"”]|testimonial", re.I)),
    ("superlative / award", re.compile(r"award[- ]winning|world'?s (?:first|largest)|\bfirst\b.*\bplatform|#1|leading", re.I)),
    ("company statistic", re.compile(r"attrition|average partnership|in production|since 20\d\d", re.I)),
]


class ReviewError(Exception):
    pass


def require_loopback(api: str) -> str:
    m = re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\]):(\d{2,5})$", api.rstrip("/"))
    if not m:
        raise ReviewError("the helper only talks to a local demo API (http://127.0.0.1:<port>), never to a remote host")
    return api.rstrip("/")


def find_markers(value: Any) -> int:
    """Number of '[TO CONFIRM]' markers anywhere in a JSON-like structure."""
    if isinstance(value, str):
        return value.count(MARKER)
    if isinstance(value, dict):
        return sum(find_markers(v) for v in value.values())
    if isinstance(value, list):
        return sum(find_markers(v) for v in value)
    return 0


def flag_claims(text: str) -> Dict[str, List[str]]:
    """Client-related claims and metrics a human should look at before a document may be used externally."""
    out: Dict[str, List[str]] = {}
    for label, rx in CLAIM_PATTERNS:
        hits: List[str] = []
        for m in rx.finditer(text):
            s = text[max(0, m.start() - 20): m.end() + 30].replace("\n", " ").strip()
            if s not in hits:
                hits.append(s)
        if hits:
            out[label] = hits[:6]
    return out


def confirm(word: str, what: str, stdin=None) -> None:
    """A person must type ``word``. Refuses when not attached to a terminal (scripts / agents)."""
    stdin = stdin or sys.stdin
    if not stdin.isatty():
        raise ReviewError("refusing to continue without a person at a terminal: approvals and permissions are human decisions")
    print(f"\n{what}")
    answer = input(f"Type {word} to confirm (anything else cancels): ")
    if answer.strip() != word:
        raise ReviewError("cancelled; nothing was changed")


class Api:
    def __init__(self, base: str, user: Optional[str], role: Optional[str]) -> None:
        self.base, self.user, self.role = require_loopback(base), user, role

    def call(self, method: str, path: str, body: Optional[dict] = None) -> Any:
        headers = {"Accept": "application/json"}
        if self.user:
            headers["X-Dev-User-Id"], headers["X-Dev-Roles"] = self.user, self.role or ""
        data = None
        if body is not None:
            data = json.dumps(body).encode(); headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base}/api/v1{path}", data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read())
            except Exception:
                detail = {}
            raise ReviewError(f"HTTP {exc.code} {detail.get('code', '')}: {detail.get('error') or detail.get('detail') or 'request failed'}")
        except urllib.error.URLError:
            raise ReviewError(f"cannot reach {self.base}; is the demo running? (scripts/demo/demo.sh start)")


def need_user(args) -> str:
    if not args.as_user:
        raise ReviewError("--as <your-name> is required (your reviewer identity; it is recorded in the audit trail)")
    return args.as_user


# ------------------------------------------------------------------------------------------------ constitution
def c_load(args) -> None:
    body = json.load(open(args.file))
    n = find_markers(body)
    api = Api(args.api, need_user(args), "brand_editor")
    created = api.call("POST", "/brand/constitutions", body)
    print(f"Loaded as DRAFT: id={created['id']} scope={created['scope']} version={created.get('version_number')} status={created['status']}")
    if n:
        print(f"NOTE: it still contains {n} '{MARKER}' markers. It cannot be submitted until they are resolved.")


def c_check(args) -> None:
    c = Api(args.api, args.as_user or "viewer", "brand_editor").call("GET", f"/brand/constitutions/{args.id}")
    n = find_markers(c.get("rules", {}))
    r = c["rules"]
    print(f"{c['title']} | status={c['status']} | version={c.get('version_number')}")
    print(f"unresolved '{MARKER}' markers: {n}")
    for key in ("banned_phrases", "approved_claims", "restricted_claims", "preferred_terminology", "services", "target_audiences"):
        print(f"  {key}: {len(r.get(key) or [])}")
    print("  vision/mission set:", bool(r['vision_mission'].get('vision')), "/", bool(r['vision_mission'].get('mission')))
    print("  voice attributes:", len(r['voice_and_tone'].get('voice_attributes') or []))


def c_submit(args) -> None:
    api = Api(args.api, need_user(args), "brand_editor")
    c = api.call("GET", f"/brand/constitutions/{args.id}")
    n = find_markers(c.get("rules", {}))
    if n:
        raise ReviewError(f"not submitted: {n} '{MARKER}' markers are still in the text. Resolve them (with Darahas's answers) first.")
    out = api.call("POST", f"/brand/constitutions/{args.id}/submit")
    print(f"Submitted for review: status={out['status']}")


def c_approve(args) -> None:
    user = need_user(args)
    api = Api(args.api, user, "brand_reviewer")
    c = api.call("GET", f"/brand/constitutions/{args.id}")
    n = find_markers(c.get("rules", {}))
    if n:
        raise ReviewError(f"not approved: {n} '{MARKER}' markers remain in the constitution")
    summary = (c.get("change_summary") or "").strip()
    confirm("APPROVE", f"{user} is about to APPROVE the Brand Constitution '{c['title']}' (scope {c['scope']}, status {c['status']}).\n"
            + (f"Change summary: {summary[:400]}\n" if summary else "")
            + "The writing agent will treat every rule in it as authoritative.")
    out = api.call("POST", f"/brand/constitutions/{args.id}/approve", {"comment": args.comment})
    print(f"Approved by {user}: status={out['status']} active={out.get('is_active')}")


def strip_markers(value: Any) -> Any:
    if isinstance(value, str):
        return value.replace(MARKER + " ", "").replace(MARKER, "")
    if isinstance(value, dict):
        return {k: strip_markers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [strip_markers(v) for v in value]
    return value


def c_strip(args) -> None:
    """Write a copy of the draft with the markers removed, ONLY after a person confirms the brand owner has confirmed
    every marked item (edit anything that was corrected by hand first)."""
    user = need_user(args)
    if args.out == args.file:
        raise ReviewError("--out must be a different file; the original draft is never overwritten")
    body = json.load(open(args.file))
    n = find_markers(body)
    confirm("CONFIRMED", f"{user} states that the brand owner has confirmed ALL {n} '{MARKER}' items in {args.file}\n"
            "(items that were corrected must already be edited in the file). The markers will be removed in a copy.")
    json.dump(strip_markers(body), open(args.out, "w"), indent=2, ensure_ascii=False)
    print(f"Wrote {args.out} ({n} markers removed). Load it with: review.py constitution load {args.out} --as <editor>")


def c_list(args) -> None:
    for c in Api(args.api, args.as_user or "viewer", "brand_editor").call("GET", "/brand/constitutions"):
        print(f"{c['id']} | {c['scope']} | v{c.get('version_number')} | {c['status']} | {c.get('title')}")


# ------------------------------------------------------------------------------------------------ documents
def current_docs(api: Api) -> List[dict]:
    return api.call("GET", "/knowledge/documents?superseded=false&limit=200")


def is_candidate(doc: dict) -> bool:
    url = doc.get("source_url") or ""
    return any(url.rstrip("/") == ("https://www.evolutyz.com" + p).rstrip("/") for p in CANDIDATE_PATHS)


def d_list(args) -> None:
    docs = current_docs(Api(args.api, args.as_user or "viewer", "knowledge_editor"))
    if args.candidates:
        docs = [d for d in docs if is_candidate(d)]
    for d in sorted(docs, key=lambda x: x.get("source_url") or ""):
        print(f"{d['id']} | {d['approval_status']:8} | {d['usage_permission']:22} | chunks={d['chunk_count']:<3} | {d['title'][:48]:48} | {d.get('source_url')}")
    print(f"({len(docs)} current documents; superseded versions are hidden)")


def d_show(args) -> None:
    api = Api(args.api, args.as_user or "viewer", "knowledge_editor")
    d = api.call("GET", f"/knowledge/documents/{args.id}")
    chunks = api.call("GET", f"/knowledge/documents/{args.id}/chunks")
    text = "\n".join(c["content"] for c in chunks)
    print(f"{d['title']}\n{d.get('source_url')}\napproval={d['approval_status']} permission={d['usage_permission']} provenance={d['provenance_class']} chunks={len(chunks)}\n")
    flags = flag_claims(text)
    print("CLIENT-RELATED CLAIMS TO CHECK BEFORE EXTERNAL USE:" if flags else "No client names, metrics or quotes detected by the scan (still read the text).")
    for label, hits in flags.items():
        print(f"  [{label}]")
        for h in hits:
            print(f"     ...{h}...")
    print("\nFULL TEXT\n" + "-" * 60 + "\n" + text)


def d_approve(args) -> None:
    user = need_user(args)
    api = Api(args.api, user, "knowledge_reviewer")
    d = api.call("GET", f"/knowledge/documents/{args.id}")
    confirm("APPROVE", f"{user} is about to APPROVE the document '{d['title']}'\n{d.get('source_url')}\n"
            "Approval alone does NOT allow external marketing use; that is a separate permission.")
    out = api.call("POST", f"/knowledge/documents/{args.id}/approve", {"comment": args.comment})
    print(f"Approved by {user}: approval={out['approval_status']} permission={out['usage_permission']}")


def d_permit(args) -> None:
    user = need_user(args)
    api = Api(args.api, user, "knowledge_reviewer")
    d = api.call("GET", f"/knowledge/documents/{args.id}")
    word = args.permission
    flags = flag_claims("\n".join(c["content"] for c in api.call("GET", f"/knowledge/documents/{args.id}/chunks")))
    msg = (f"{user} is about to set usage permission {word} on '{d['title']}'\n{d.get('source_url')}\n"
           f"Client-related claims detected in this document: {', '.join(flags) if flags else 'none'}.")
    confirm(word, msg)
    out = api.call("POST", f"/knowledge/documents/{args.id}/usage-permission", {"usage_permission": word, "note": args.note})
    print(f"Set by {user}: permission={out['usage_permission']} approval={out['approval_status']}")


# ------------------------------------------------------------------------------------------------ sources
def s_list(args) -> None:
    for x in Api(args.api, args.as_user or "viewer", "knowledge_editor").call("GET", "/knowledge/sources?limit=100"):
        print(f"{x['id']} | {x['approval_status']:8} | {x['access_classification']:10} | {x['source_type']:20} | {x['title']}")


def s_approve(args) -> None:
    user = need_user(args)
    api = Api(args.api, user, "knowledge_reviewer")
    x = api.call("GET", f"/knowledge/sources/{args.id}")
    confirm("APPROVE", f"{user} is about to APPROVE the knowledge SOURCE '{x['title']}' ({x['source_type']}, access {x['access_classification']}).\n"
            "Approving a source does not approve its documents or allow marketing use; both are separate decisions.")
    out = api.call("POST", f"/knowledge/sources/{args.id}/approve", {"comment": args.comment})
    print(f"Approved by {user}: source approval={out['approval_status']}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api", default=DEFAULT_API, help="local demo API (loopback only)")
    sub = p.add_subparsers(dest="area", required=True)
    for area in ("constitution", "docs", "sources"):
        sp = sub.add_parser(area); s2 = sp.add_subparsers(dest="cmd", required=True)
        def add(name, fn, *positional, extra=()):
            x = s2.add_parser(name); [x.add_argument(a) for a in positional]; x.add_argument("--as", dest="as_user")
            for flag, kw in extra: x.add_argument(flag, **kw)
            x.set_defaults(fn=fn); return x
        if area == "sources":
            add("list", s_list); add("approve", s_approve, "id", extra=[("--comment", {"required": True})])
        elif area == "constitution":
            add("load", c_load, "file"); add("check", c_check, "id")
            add("strip-markers", c_strip, "file", extra=[("--out", {"required": True})]); add("submit", c_submit, "id"); add("list", c_list)
            add("approve", c_approve, "id", extra=[("--comment", {"required": True})])
        else:
            add("list", d_list, extra=[("--candidates", {"action": "store_true"})]); add("show", d_show, "id")
            add("approve", d_approve, "id", extra=[("--comment", {"required": True})])
            add("permit", d_permit, "id", "permission", extra=[("--note", {"required": True})])
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.fn(args)
        return 0
    except ReviewError as exc:
        print(f"review: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
