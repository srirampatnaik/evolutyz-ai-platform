"""Optional JavaScript rendering hook (Playwright). DISABLED by default and not installed.

Used only when ALL hold: CRAWL_JS_RENDERING_ENABLED=true, the source's crawl_config.render_js is true,
robots.txt allowed the URL, and the plain-HTTP extraction found (almost) no text. Every browser
sub-request is re-validated against the SSRF policy and anything non-public is aborted. It never
fills forms, logs in, or solves challenges.
"""
from typing import Protocol

from app.brain.crawler.fetcher import FetchError
from app.brain.crawler.url_policy import UrlNotAllowed, resolve_public, validate_url_syntax


class JsRenderer(Protocol):
    def render(self, url: str) -> bytes: ...


class PlaywrightRenderer:  # pragma: no cover - requires a browser; exercised manually, tested via a fake in unit tests
    def __init__(self, timeout_ms: int = 20000) -> None:
        self.timeout_ms = timeout_ms

    def render(self, url: str) -> bytes:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise FetchError("RENDERER_UNAVAILABLE", "Playwright is not installed.") from exc
        from app.core.config import settings

        def guard(route):
            try:
                parsed = validate_url_syntax(route.request.url)
                resolve_public(parsed.host, parsed.port)
            except UrlNotAllowed:
                route.abort()
                return
            route.continue_()

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                ctx = browser.new_context(user_agent=settings.CRAWL_USER_AGENT, java_script_enabled=True,
                                          accept_downloads=False)
                ctx.route("**/*", guard)
                page = ctx.new_page()
                page.goto(url, timeout=self.timeout_ms, wait_until="networkidle")
                return page.content().encode("utf-8")
            finally:
                browser.close()
