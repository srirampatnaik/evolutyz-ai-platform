#!/usr/bin/env python3
"""Build the SAFE evidence set for the first Blog Writing Agent: a small, traceable derivative of the crawled official website
pages that contains only general company and service information.

Nothing is invented or paraphrased. Every passage is an allow-listed, VERBATIM quote that must be found in a named source
document (current or previous version) of the already-ingested website; if one is not found, the build fails and writes
nothing. Client names, client metrics, testimonials, superlatives, company statistics and incomplete animated counters are
excluded by construction, and an exclusion report shows what was left out of each source page and why.

Output (written under docs/knowledge/evidence-set/): one Markdown file per derived document, manifest.json (document ->
passages -> source document id, chunk index, SHA-256 of the quote and of the source chunk) and exclusions.md.

Read-only against the demo API; it changes nothing in the database. Loading the result is a separate, human-run step
(scripts/demo/load_evidence_set.py) and approval/permissions remain human decisions."""
import argparse
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("review", HERE / "review.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)

OUT = HERE.parent.parent / "docs" / "knowledge" / "evidence-set"
SITE = "https://www.evolutyz.com"

# (document title, category, filename, primary source URL, [ (section heading, [ item ]) ])
# item = ("text", version, path, quote) | ("bullet", version, path, quote) | ("heading", version, path, heading-start)
# version: "current" or "previous" (the superseded earlier extraction of the same page, which still has the section headings)
HOME_PREV = ("previous", "/")
DOCS: List[Dict[str, Any]] = [
    {"title": "Evolutyz: company overview", "category": "COMPANY_INFORMATION", "file": "company-overview.md", "url": f"{SITE}/our-story/", "sections": [
        ("Who we work with", [("text", "current", "/our-story/", "We work alongside enterprise platform teams who need partners that understand both legacy modernization and AI integration.")]),
        ("How our engineers are trained", [("text", "current", "/our-story/", "Your platform team works in cross-functional pods where everyone touches everything. But most vendors still send single-skilled specialists: AI people who don't understand your legacy systems, or modernization teams who can't integrate ML models. We train our engineers across the full stack - product engineering, data pipelines, quality automation, DevOps - because that's how your teams actually operate.")]),
        ("How we build", [("text", "current", "/our-story/", "We build AI-native applications from day one with the architecture, testing, and DevOps maturity required for enterprise scale.")]),
        ("Legacy platforms", [("text", "current", "/our-story/", "Our teams understand how to evolve legacy systems incrementally - adding cloud-native architecture, API layers, and AI capabilities without rip-and-replace risk.")]),
        ("Our teams", [("text", "current", "/our-story/", "We hire W2 employees who build careers with us, not contractors chasing the next gig.")]),
    ]},
    {"title": "Service: Digital Product Engineering", "category": "SERVICE_INFORMATION", "file": "service-digital-product-engineering.md", "url": f"{SITE}/services/digital-product-engineering", "sections": [
        ("What it is", [("text", "current", "/services/digital-product-engineering", "Let's build the product that will move your business forward. When you're ready to build at the speed your business demands, we're ready to partner with you end to end. We help you identify effective digital strategies, accelerate your time to market, and release more intelligent features."),
                        ("text", "current", "/services/digital-product-engineering", "We bring deep technical expertise across the full product development lifecycle, from initial concept to scaled production systems.")]),
        ("Capabilities", [("bullet", "previous", "/", q) for q in ("Application Development (Web, Mobile, API)", "Platform Engineering & Modernization", "Cloud-Native Architecture", "DevOps & CI/CD Automation")][:4]),
    ]},
    {"title": "Service: Data & AI Engineering", "category": "SERVICE_INFORMATION", "file": "service-data-ai-engineering.md", "url": f"{SITE}/services/data-ai-engineering", "sections": [
        ("What it is", [("text", "current", "/services/data-ai-engineering", "Transform your data into competitive advantage. We build enterprise AI systems that deliver measurable business impact - from predictive analytics to production ML pipelines and generative AI solutions."),
                        ("text", "current", "/services/data-ai-engineering", "Deep expertise in data engineering, machine learning, and AI systems.")]),
        ("Capabilities", [("bullet", "previous", "/", q) for q in ("Data Platform Architecture", "ML/AI Implementation & MLOps", "Predictive Analytics", "Cloud Data Warehouses")]),
    ]},
    {"title": "Service: Quality Engineering & Automation", "category": "SERVICE_INFORMATION", "file": "service-quality-engineering.md", "url": f"{SITE}/services/quality-engineering", "sections": [
        ("What it is", [("text", "current", "/services/quality-engineering", "Ship faster without sacrificing quality. We build enterprise test automation frameworks and QE practices that accelerate your releases while ensuring rock-solid reliability at scale.")]),
        ("Capabilities", [("bullet", "previous", "/", q) for q in ("Test Automation Frameworks", "Performance & Load Testing", "CI/CD Integration", "Autonomous Testing & AI-Powered QA")]),
    ]},
    {"title": "Evolutyz delivery process", "category": "COMPANY_INFORMATION", "file": "delivery-process.md", "url": f"{SITE}/", "sections": [
        ("Discovery", [("bullet", "previous", "/", q) for q in ("Platform Assessment", "Discovery Workshops", "Technical Architecture Review", "Roadmap Planning")]),
        ("Strategy & Design", [("bullet", "previous", "/", q) for q in ("System Architecture", "API & Integration Design", "Data Pipeline Design", "Technical Specifications")]),
        ("Development", [("bullet", "previous", "/", q) for q in ("Agile Engineering", "CI/CD & Automated Testing", "Code & Security Reviews", "Quality Assurance")]),
        ("Launch", [("bullet", "previous", "/", q) for q in ("Production Deployment", "Performance Tuning", "Knowledge Transfer", "Documentation")]),
        ("Scale", [("bullet", "previous", "/", q) for q in ("Feature Expansion", "Infrastructure Scaling", "Production Support", "AI/ML Optimization")]),
    ]},
    {"title": "Industries Evolutyz serves", "category": "INDUSTRY_INFORMATION", "file": "industries.md", "url": f"{SITE}/industries/automotive", "sections": [
        ("Automotive", [("text", "current", "/industries/automotive", "From dealership networks to connected vehicles, we help automotive leaders modernize their technology stack, unlock data-driven insights, and deliver seamless customer experiences.")]),
        ("Education", [("text", "current", "/industries/education", "From higher education to career training, we help education leaders modernize their technology infrastructure, enhance student experiences, and leverage data to improve outcomes.")]),
        ("Financial services", [("text", "current", "/industries/financial-services", "From global payment networks to insurance modernization, we help financial services leaders build secure, scalable platforms that meet the highest standards of reliability and compliance.")]),
        ("Quick service restaurants (QSR)", [("text", "current", "/industries/qsr", "From order management to quality assurance, we help QSR leaders build the technology that powers millions of transactions daily.")]),
        ("Retail and CPG", [("text", "current", "/industries/retail-cpg", "From customer loyalty to supply chain optimization, we help retail and CPG leaders harness data and AI to deliver personalized experiences at scale.")]),
    ]},
]

# The process steps are checked against the earlier extraction's section headings, one chunk per step.
PROCESS_CHUNK = {"Discovery": "DISCOVERY", "Strategy & Design": "STRATEGY & DESIGN", "Development": "DEVELOPMENT", "Launch": "LAUNCH", "Scale": "SCALE"}
CAPABILITY_HEADINGS = {"Digital Product Engineering", "Data & AI Engineering", "Quality Engineering & Automation"}


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def load_sources(api: "review.Api") -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for version, flag in (("current", "false"), ("previous", "true")):
        for d in api.call("GET", f"/knowledge/documents?superseded={flag}&limit=200"):
            path = (d.get("source_url") or "").replace(SITE, "") or "/"
            chunks = api.call("GET", f"/knowledge/documents/{d['id']}/chunks")
            out.setdefault((version, path), {"doc": d, "chunks": chunks})
    return out


def find_chunk(src: Dict[str, Any], quote: str, kind: str, heading_hint: str = "") -> int:
    q = norm(quote)
    for c in src["chunks"]:
        body = norm(c["content"])
        if kind == "bullet":
            lines = [norm(x[2:]) for x in c["content"].splitlines() if x.startswith("- ")]
            if q in lines and (not heading_hint or any(h.startswith(heading_hint) for h in c["heading_path"])):
                return c["chunk_index"]
        elif q in body:
            return c["chunk_index"]
    return -1


def build(api: "review.Api") -> Dict[str, Any]:
    sources = load_sources(api)
    manifest: Dict[str, Any] = {"generated_by": "scripts/demo/build_evidence_set.py", "documents": []}
    files: Dict[str, str] = {}
    used: Dict[Any, List[str]] = {}
    errors: List[str] = []
    for spec in DOCS:
        lines = [f"# {spec['title']}", ""]
        passages = []
        for section, items in spec["sections"]:
            lines += [f"## {section}", ""]
            bullets = []
            for kind, version, path, quote in items:
                src = sources.get((version, path))
                if src is None:
                    errors.append(f"{spec['title']}: no {version} document for {path}"); continue
                hint = PROCESS_CHUNK.get(section, "") if path == "/" else ""
                if path == "/" and not hint:                                   # capability lists: the chunk heading names the service
                    hint = {"Digital Product Engineering": "Digital", "Data & AI Engineering": "Data", "Quality Engineering & Automation": "Quality"}.get(
                        spec["title"].replace("Service: ", ""), "")
                idx = find_chunk(src, quote, kind, hint)
                if idx < 0:
                    errors.append(f"{spec['title']} / {section}: quote not found verbatim in the {version} version of {path}: {quote[:70]!r}"); continue
                chunk = next(c for c in src["chunks"] if c["chunk_index"] == idx)
                used.setdefault((version, path), []).append(norm(quote))
                passages.append({"section": section, "kind": kind, "text": quote, "source_url": src["doc"]["source_url"], "source_version": version,
                                 "source_document_id": src["doc"]["id"], "source_chunk_index": idx,
                                 "source_chunk_sha256": sha(chunk["content"]), "quote_sha256": sha(quote)})
                if kind == "bullet":
                    bullets.append(quote)
                else:
                    lines += [quote, ""]
            if bullets:
                lines += [f"- {b}" for b in bullets] + [""]
        text = "\n".join(lines).rstrip() + "\n"
        files[spec["file"]] = text
        manifest["documents"].append({"title": spec["title"], "file": spec["file"], "document_category": spec["category"], "source_url": spec["url"],
                                      "file_sha256": sha(text), "passages": passages})
    if errors:
        raise review.ReviewError("evidence set NOT written:\n  " + "\n  ".join(errors))
    return {"manifest": manifest, "files": files, "sources": sources, "used": used}


def exclusion_report(result: Dict[str, Any]) -> str:
    lines = ["# What was left out of the evidence set, and why", "",
             "For every source page used, each text block that is NOT in the derived documents is listed with the reason. Nothing excluded is deleted: "
             "the original crawled documents, their versions and their review status are untouched.", ""]
    for (version, path), included in sorted(result["used"].items()):
        src = result["sources"][(version, path)]
        text = "\n\n".join(c["content"] for c in src["chunks"])
        blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
        left, flagged = 0, []
        for b in blocks:
            if any(norm(i) in norm(b) for i in included):
                continue
            left += 1
            flags = review.flag_claims(b)
            if flags:
                flagged.append((b, sorted(flags)))
        lines += [f"## {src['doc']['title']} ({path}, {version} version; document `{src['doc']['id']}`)", "",
                  f"{len(included)} passages used; {left} other blocks left out, of which {len(flagged)} contain client names, metrics, testimonials, superlatives or company statistics:", ""]
        for b, flags in flagged[:12]:
            lines.append(f"- [{', '.join(flags)}] {b[:160].replace(chr(10), ' ')}")
        if len(flagged) > 12:
            lines.append(f"- ... and {len(flagged) - 12} more")
        lines.append("")
    lines += ["## Left out by design (never in any derived document)", "",
              "- Client names, client results and figures, named executives and testimonials (the website's case studies, industry pages and home page).",
              "- Company statistics: 38 AI systems in production, 2% vs 18% attrition, 7-8 year partnerships, $10M+ annual client impact, 53K+ images, '87% faster regression', '1,200+ test cases', '43 markets', '1,800 servers'.",
              "- Superlatives and awards: 'Award Winning', 'World's First', 'since 2011' (pending the brand owner).",
              "- Statistic labels whose numbers were missing in the snapshot (animated counters had not finished).",
              "- Contact details, job postings, navigation and boilerplate.", ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api", default="http://127.0.0.1:8099")
    p.add_argument("--out", default=str(OUT))
    args = p.parse_args(argv)
    try:
        result = build(review.Api(args.api, "viewer", "knowledge_editor"))
    except review.ReviewError as exc:
        print(f"build_evidence_set: {exc}", file=sys.stderr)
        return 1
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, text in result["files"].items():
        (out / name).write_text(text)
    (out / "manifest.json").write_text(json.dumps(result["manifest"], indent=2, ensure_ascii=False) + "\n")
    (out / "exclusions.md").write_text(exclusion_report(result))
    n = sum(len(d["passages"]) for d in result["manifest"]["documents"])
    print(f"wrote {len(result['files'])} documents, {n} verified passages, manifest.json and exclusions.md to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
