#!/usr/bin/env python3
"""Load the derived evidence set (docs/knowledge/evidence-set/) through the NORMAL governed upload flow, as a person.

Creates ONE knowledge source (internal document, PUBLIC access, corporate scope) and uploads each derived Markdown file as a
document, all as the editor identity you give with --as. Everything starts PENDING approval and UNDETERMINED usage permission:
nothing here approves a source or a document or grants any permission; those stay with a different human reviewer
(review.py sources approve / docs approve / docs permit). Needs a person at a terminal (type LOAD). Loopback API only."""
import argparse
import hashlib
import importlib.util
import json
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("review", HERE / "review.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)
SET = HERE.parent.parent / "docs" / "knowledge" / "evidence-set"
SOURCE_TITLE = "Evolutyz website: approved general company and service information (derived)"


def verify_manifest(directory: Path) -> dict:
    manifest = json.loads((directory / "manifest.json").read_text())
    for doc in manifest["documents"]:
        text = (directory / doc["file"]).read_text()
        if hashlib.sha256(text.encode()).hexdigest() != doc["file_sha256"]:
            raise review.ReviewError(f"{doc['file']} does not match the manifest (changed since it was built). Rebuild it with build_evidence_set.py.")
        for p in doc["passages"]:
            if hashlib.sha256(p["text"].encode()).hexdigest() != p["quote_sha256"]:
                raise review.ReviewError(f"manifest passage hash mismatch in {doc['file']}")
    return manifest


def multipart(fields: dict, filename: str, content: bytes) -> tuple:
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: text/markdown\r\n\r\n'.encode()
                 + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def upload(api: "review.Api", fields: dict, filename: str, content: bytes) -> dict:
    body, ctype = multipart(fields, filename, content)
    req = urllib.request.Request(f"{api.base}/api/v1/knowledge/documents/upload", data=body, method="POST",
                                 headers={"Content-Type": ctype, "Accept": "application/json", "X-Dev-User-Id": api.user, "X-Dev-Roles": api.role})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read())
        except Exception:
            detail = {}
        raise review.ReviewError(f"upload refused: HTTP {exc.code} {detail.get('code', '')}: {detail.get('error') or detail.get('detail')}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api", default="http://127.0.0.1:8099")
    p.add_argument("--as", dest="as_user")
    p.add_argument("--dir", default=str(SET))
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    try:
        manifest = verify_manifest(Path(args.dir))
        label = "derived-" + hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:8]
        print(f"Evidence set verified: {len(manifest['documents'])} documents, "
              f"{sum(len(d['passages']) for d in manifest['documents'])} passages, version label {label}")
        for d in manifest["documents"]:
            print(f"  - {d['title']} [{d['document_category']}] <- {d['source_url']}")
        if args.dry_run:
            print("dry run: nothing was sent")
            return 0
        user = review.need_user(args)
        api = review.Api(args.api, user, "knowledge_editor")
        existing = [x for x in api.call("GET", "/knowledge/sources?limit=100") if x["title"] == SOURCE_TITLE]
        if existing:
            raise review.ReviewError(f"the source already exists ({existing[0]['id']}); not loading a second copy")
        review.confirm("LOAD", f"{user} is about to CREATE the source '{SOURCE_TITLE}' and upload {len(manifest['documents'])} derived documents.\n"
                       "They start PENDING and UNDETERMINED; a different reviewer must approve them and decide permissions.")
        source = api.call("POST", "/knowledge/sources", {"title": SOURCE_TITLE, "source_type": "INTERNAL_DOCUMENT", "scope": "corporate",
                                                          "access_classification": "PUBLIC"})
        print(f"Source created (PENDING approval): {source['id']}")
        for d in manifest["documents"]:
            content = (Path(args.dir) / d["file"]).read_bytes()
            out = upload(api, {"source_id": source["id"], "title": d["title"], "access_classification": "PUBLIC",
                               "document_category": d["document_category"], "version_label": label, "source_url": d["source_url"]},
                         d["file"], content)
            print(f"  uploaded {d['title']}: document {out['document_id']} ({out['document_status']})")
        print("\nNext (a DIFFERENT person, the reviewer): review.py sources approve <source-id>, then docs approve and docs permit for each document.")
        return 0
    except review.ReviewError as exc:
        print(f"load_evidence_set: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
