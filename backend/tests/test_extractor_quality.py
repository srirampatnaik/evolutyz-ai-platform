"""Extraction quality for JavaScript-built sites: H1 titles for rendered pages, scroll-reveal text kept, hidden-text
defence intact, low-recall recovery. Synthetic HTML (placeholder content)."""
from app.brain.crawler.extractor import _hidden_by_style, extract_page

SENTENCE = "Placeholder engineering content describing delivery of a platform to enterprise teams in measurable steps. "


def page(body: str, title: str = "Site | Generic Title") -> bytes:
    return (f"<html><head><title>{title}</title><meta property='og:title' content='{title}'></head>"
            f"<body><div id='root'>{body}</div></body></html>").encode()


def test_rendered_pages_prefer_the_h1_over_the_static_spa_title():
    html = page("<h1>Real Page Heading</h1><p>" + SENTENCE * 4 + "</p>")
    assert extract_page(html, "https://x.example/a").title == "Site | Generic Title"                 # default behaviour unchanged
    ex = extract_page(html, "https://x.example/a", prefer_h1=True)
    assert ex.title == "Real Page Heading" and ex.markdown.startswith("# Real Page Heading")


def test_without_a_usable_h1_a_rendered_page_gets_a_unique_title_from_its_url_slug():
    para = "<p>" + SENTENCE * 4 + "</p>"
    assert extract_page(page(para), "https://x.example/our-story/", prefer_h1=True).title == "Our Story"
    assert extract_page(page("<h1>Hi</h1>" + para), "https://x.example/case-studies/acme-platform", prefer_h1=True).title == "Acme Platform"
    assert extract_page(page(f"<h1>{'x' * 300}</h1>{para}"), "https://x.example/a_b", prefer_h1=True).title == "A B"


def test_the_site_root_keeps_its_meta_title_and_carousel_h1s_are_not_used():
    para = "<p>" + SENTENCE * 4 + "</p>"
    assert extract_page(page(para), "https://x.example/", prefer_h1=True).title == "Site | Generic Title"
    assert extract_page(page("<h1>Slide one heading</h1><h1>Slide two heading</h1>" + para), "https://x.example/", prefer_h1=True).title == "Site | Generic Title"
    assert extract_page(page("<h1>Slide one heading</h1><h1>Slide two heading</h1>" + para), "https://x.example/a/b-c", prefer_h1=True).title == "B C"
    assert extract_page(page("<h1>Same heading</h1><h1>Same heading</h1>" + para), "https://x.example/a", prefer_h1=True).title == "Same heading"


def test_scroll_reveal_animation_text_is_kept_but_real_hiding_is_still_dropped():
    reveal = '<div style="opacity: 0; transform: translateY(20px);"><p>REVEALED ' + SENTENCE * 3 + "</p></div>"
    hidden = ['<div style="opacity: 0;"><p>INJECTED opacity ' + SENTENCE + "</p></div>",
              '<div style="display: none"><p>INJECTED display ' + SENTENCE + "</p></div>",
              '<div style="visibility:hidden"><p>INJECTED visibility ' + SENTENCE + "</p></div>",
              '<div style="font-size:0"><p>INJECTED font ' + SENTENCE + "</p></div>",
              '<div aria-hidden="true"><p>INJECTED aria ' + SENTENCE + "</p></div>"]
    ex = extract_page(page("<h1>Heading here</h1>" + reveal + "".join(hidden)), "https://x.example/a")
    assert "REVEALED" in ex.markdown and "INJECTED" not in ex.markdown


def test_style_classifier():
    assert _hidden_by_style("opacity: 0;") and _hidden_by_style("display:none") and _hidden_by_style("opacity:0; display:none")
    assert not _hidden_by_style("opacity: 0; transform: translateY(10px);") and not _hidden_by_style("opacity:0; transition: opacity .3s")
    assert not _hidden_by_style("") and not _hidden_by_style("color: red")
    assert _hidden_by_style("opacity: 0; transform: none; display: none")          # a reveal animation never excuses display:none


def test_a_fragmentary_extraction_falls_back_to_the_full_structural_text():
    # No <main>/<article>, content in many sibling divs: precision extraction keeps a fragment, the walker recovers the rest.
    blocks = "".join(f"<div><h3>Section {i}</h3><div>{SENTENCE * 2}Unique marker {i}.</div></div>" for i in range(14))
    ex = extract_page(page("<h1>Case Study Heading</h1><p>" + SENTENCE + "</p>" + blocks), "https://x.example/a", prefer_h1=True)
    assert "Unique marker 13" in ex.markdown and "Unique marker 0" in ex.markdown


def test_repeated_blocks_from_carousels_are_deduplicated_in_fallback():
    para = "<p>" + SENTENCE * 3 + "</p>"
    html = page("<div><h2>Alpha service</h2>" + para + "</div>" * 1 + "<div><h2>Alpha service</h2>" + para + "</div>")
    ex = extract_page(html, "https://x.example/a")
    assert ex.markdown.count("Placeholder engineering content") == 1 or ex.method == "trafilatura"
