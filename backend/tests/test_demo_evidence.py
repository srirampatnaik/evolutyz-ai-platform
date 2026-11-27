"""Evidence-set builder and loader: verbatim-only, verified against the source chunks, hash-checked, human-gated.
Pure logic and a fake HTTP layer; nothing here touches a database."""
import importlib.util
import json
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "demo" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


build, loader, review = load("build_evidence_set"), load("load_evidence_set"), load("review")
SET = ROOT / "docs" / "knowledge" / "evidence-set"
needs_set = pytest.mark.skipif(not (SET / "manifest.json").exists(), reason="evidence set not generated in this checkout")


class FakeApi:
    """Serves 'current' and 'previous' documents/chunks like the real API."""

    def __init__(self, docs):
        self.docs = docs

    def call(self, method, path, body=None):
        if path.startswith("/knowledge/documents?superseded="):
            flag = "previous" if "true" in path else "current"
            return [d["doc"] for d in self.docs if d["version"] == flag]
        did = path.split("/")[3]
        return next(d["chunks"] for d in self.docs if d["doc"]["id"] == did)


def fake_site(drop=None, tamper=None):
    docs = []

    def add(version, path, chunks, heading=None):
        did = f"{version}-{path}".replace("/", "_")
        docs.append({"version": version, "doc": {"id": did, "title": path, "source_url": "https://www.evolutyz.com" + (path if path != "/" else "/")},
                     "chunks": [{"chunk_index": i, "content": c, "heading_path": h} for i, (c, h) in enumerate(chunks)]})

    quotes = {}
    for spec in build.DOCS:
        for _, items in spec["sections"]:
            for kind, version, path, q in items:
                quotes.setdefault((version, path), []).append((kind, q))
    for (version, path), items in quotes.items():
        chunks = []
        for kind, q in items:
            if drop and q == drop:
                continue
            text = f"- {q}" if kind == "bullet" else (q if q != tamper else q.replace("platform", "PLATFORM"))
            chunks.append((text, ["Digital Product Engineering", "Data & AI Engineering", "Quality Engineering & Automation", "DISCOVERY", "STRATEGY & DESIGN",
                                  "DEVELOPMENT", "LAUNCH", "SCALE"]))
        add(version, path, chunks)
    return FakeApi(docs)


def test_the_normaliser_ignores_whitespace_only():
    assert build.norm("a  b\n c") == "a b c"


@needs_set
def test_the_generated_set_matches_its_manifest_and_every_passage_is_traceable():
    manifest = loader.verify_manifest(SET)
    assert len(manifest["documents"]) == 6
    for doc in manifest["documents"]:
        text = (SET / doc["file"]).read_text()
        for p in doc["passages"]:
            assert p["text"] in text and p["source_document_id"] and len(p["source_chunk_sha256"]) == 64 and len(p["quote_sha256"]) == 64
            assert p["source_url"].startswith("https://www.evolutyz.com")


@needs_set
def test_the_evidence_set_contains_no_client_claims_and_none_of_the_blocked_statistics():
    for f in SET.glob("*.md"):
        if f.name == "exclusions.md":
            continue
        text = f.read_text()
        assert review.flag_claims(text) == {}, f.name
        for banned in ("award", "since 2011", "38 AI", "attrition", "world's first", "Domino", "Mastercard", "testimonial"):
            assert banned.lower() not in text.lower(), (f.name, banned)


@needs_set
def test_a_changed_derived_file_is_refused_by_the_loader(tmp_path):
    import shutil

    d = tmp_path / "set"
    shutil.copytree(SET, d)
    (d / "company-overview.md").write_text((d / "company-overview.md").read_text() + "\nAn extra sentence nobody reviewed.\n")
    with pytest.raises(loader.review.ReviewError, match="does not match the manifest"):
        loader.verify_manifest(d)


def test_building_succeeds_only_when_every_quote_is_found_verbatim():
    result = build.build(fake_site())
    assert len(result["manifest"]["documents"]) == 6 and all(len(d["passages"]) > 0 for d in result["manifest"]["documents"])
    first = result["manifest"]["documents"][0]["passages"][0]
    assert first["source_document_id"] and len(first["quote_sha256"]) == 64 and len(first["source_chunk_sha256"]) == 64


def test_a_missing_or_altered_quote_fails_the_whole_build_and_writes_nothing(tmp_path, monkeypatch, capsys):
    one = "We work alongside enterprise platform teams who need partners that understand both legacy modernization and AI integration."
    with pytest.raises(build.review.ReviewError, match="not found verbatim"):
        build.build(fake_site(drop=one))
    with pytest.raises(build.review.ReviewError, match="not found verbatim"):
        build.build(fake_site(tamper=one))
    monkeypatch.setattr(build.review, "Api", lambda *a, **k: fake_site(drop=one))
    assert build.main(["--out", str(tmp_path / "out")]) == 1 and not (tmp_path / "out").exists()


def test_exclusions_report_names_what_was_left_out():
    site = fake_site()
    site.docs.append({"version": "current", "doc": {"id": "x", "title": "X", "source_url": "https://www.evolutyz.com/our-story/"},
                      "chunks": [{"chunk_index": 9, "content": "Domino's grew 40% to $1.2M. \"Evolutyz transformed our data business, truly.\"", "heading_path": []}]})
    # merge the extra chunk into the existing our-story source so the report sees it
    for d in site.docs:
        if d["doc"]["id"] == "current-_our-story_":
            d["chunks"].append(site.docs[-1]["chunks"][0])
    report = build.exclusion_report(build.build(site))
    assert "client name" in report and "percentage" in report and "Left out by design" in report


def test_the_loader_needs_a_person_an_identity_and_never_duplicates_the_source(monkeypatch, capsys):
    assert loader.main(["--dry-run"]) == 0 if (SET / "manifest.json").exists() else True
    if not (SET / "manifest.json").exists():
        pytest.skip("evidence set not generated")
    assert loader.main([]) == 1                                                             # no --as
    assert "--as" in capsys.readouterr().err
    calls = []

    class Api:
        def __init__(self, *a, **k):
            self.base = "http://127.0.0.1:8099"; self.user = "erin"; self.role = "knowledge_editor"

        def call(self, method, path, body=None):
            calls.append((method, path))
            return [{"id": "s1", "title": loader.SOURCE_TITLE}] if method == "GET" else {}

    monkeypatch.setattr(loader.review, "Api", Api)
    assert loader.main(["--as", "erin"]) == 1 and "already exists" in capsys.readouterr().err
    assert all(m == "GET" for m, _ in calls)                                                # nothing was written


def test_the_loader_refuses_without_a_terminal_and_sends_nothing(monkeypatch, capsys):
    if not (SET / "manifest.json").exists():
        pytest.skip("evidence set not generated")
    posts = []

    class Api:
        def __init__(self, *a, **k):
            self.base = "http://127.0.0.1:8099"; self.user = "erin"; self.role = "knowledge_editor"

        def call(self, method, path, body=None):
            if method != "GET":
                posts.append((method, path))
            return []

    monkeypatch.setattr(loader.review, "Api", Api)
    monkeypatch.setattr(loader, "upload", lambda *a, **k: posts.append("upload"))
    assert loader.main(["--as", "erin"]) == 1 and "person at a terminal" in capsys.readouterr().err and posts == []


def test_multipart_body_is_well_formed():
    body, ctype = loader.multipart({"title": "T", "source_id": "s"}, "x.md", b"# Hi\n")
    boundary = ctype.split("boundary=")[1].encode()
    assert body.count(b"--" + boundary) == 4 and b'name="title"\r\n\r\nT' in body and b'filename="x.md"' in body and body.endswith(b"--" + boundary + b"--\r\n")


def test_the_minimal_constitution_is_valid_has_no_markers_and_invents_no_approved_claims():
    path = ROOT / "docs" / "brand" / "evolutyz-brand-constitution.minimal.json"
    if not path.exists():
        pytest.skip("constitution file not present")
    from app.schemas.brand import ConstitutionCreate

    data = json.loads(path.read_text())
    model = ConstitutionCreate.model_validate(data)
    assert review.find_markers(data) == 0 and model.rules.approved_claims == [] and "PROPOSED, NOT APPROVED" in (model.change_summary or "")
    assert model.rules.vision_mission.vision is None and model.rules.vision_mission.mission is None            # nothing invented
    prohibited = {c.claim.lower() for c in model.rules.restricted_claims if c.restriction == "prohibited"}
    assert {"domino", "mastercard", "award winning", "38 ai systems", "since 2011"} <= prohibited
    assert all(b.severity == "warn" for b in model.rules.banned_phrases)                                          # clichés warn, never block
    if SET.exists():
        text = " ".join(f.read_text().lower() for f in SET.glob("*.md") if f.name != "exclusions.md")
        assert [c for c in prohibited if c in text] == []                                                         # the evidence never trips its own rules
