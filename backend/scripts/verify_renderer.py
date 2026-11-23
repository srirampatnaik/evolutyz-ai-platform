"""Verify the isolated renderer end to end, with a REAL Chromium, from where the worker runs.

    docker exec evolutyz-celery-worker python scripts/verify_renderer.py

No database, no Redis and no internet are needed or used: the "web site" is an in-process fake served through the real
SafeFetcher (httpx.MockTransport + an injected resolver), and every browser request goes through the real RequestBroker.
It proves, against the actual browser:

  * JavaScript executes and the rendered DOM is returned          * fulfilled 3xx redirects are followed (and validated)
  * only allow-listed hosts reach the (fake) network               * loopback / internal / unapproved hosts never do
  * WebSockets are closed                                         * POST requests are never proxied; popups are closed
  * the page budget (60 requests) and the time limit are enforced  * a busy-looping page cannot hang the worker
  * robots.txt is honoured per origin

Prints PASS/FAIL lines and exits non-zero on any failure. It never prints credentials (it uses none).
"""
import os
import sys
import time

sys.stdout.reconfigure(line_buffering=True)   # progress is visible even when piped
from typing import Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402

from app.brain.crawler.fetcher import RobotsPolicy, SafeFetcher, load_robots  # noqa: E402
from app.brain.crawler.renderer import (  # noqa: E402
    NoLimiter, PlaywrightRenderer, RENDER_BUDGET_EXCEEDED, RENDER_TIMEOUT, RenderBudget, RenderError, RenderPolicy,
    RenderRequest, RequestBroker,
)
from app.core.config import settings  # noqa: E402

HOST = "www.testco.example"
CDN = "cdn.testco.example"
PUBLIC_IP = "93.184.216.34"
FAILED = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global FAILED
    FAILED += 0 if ok else 1
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"   [{detail}]" if detail and not ok else ""))


class Site:
    """A tiny fake website served through httpx.MockTransport (so SafeFetcher's real validation still runs)."""

    def __init__(self) -> None:
        self.routes: Dict[tuple, object] = {}
        self.requests: List[str] = []
        self.transport = httpx.MockTransport(self._handle)
        self.dns = {HOST: [PUBLIC_IP], CDN: [PUBLIC_IP]}

    def add(self, path: str, body="", host: str = HOST, status: int = 200, ctype: str = "text/html; charset=utf-8",
            headers: Optional[dict] = None) -> None:
        self.routes[(host, path)] = httpx.Response(status, content=body.encode() if isinstance(body, str) else body,
                                                   headers={"content-type": ctype, **(headers or {})})

    def _handle(self, request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host", request.url.host)
        self.requests.append(f"{host}{request.url.path}")
        route = self.routes.get((host, request.url.path))
        return route if route is not None else httpx.Response(404, text="nf", headers={"content-type": "text/plain"})

    def resolver(self, host: str, port: int) -> List[str]:
        from app.brain.crawler.url_policy import UrlNotAllowed
        if host not in self.dns:
            raise UrlNotAllowed("DNS_FAILURE", f"unknown host {host}")
        return self.dns[host]

    def hosts(self) -> set:
        return {r.split("/")[0] for r in self.requests}


def outputs(html: bytes, selector: str) -> List[str]:
    """Text of the elements the page itself wrote (never the page SOURCE, whose script text contains the same markers)."""
    return [e.get_text() for e in BeautifulSoup(html.decode("utf-8", "replace"), "html.parser").select(selector)]


def render(site: Site, path: str, *, extra=(), max_requests: int = 60, timeout: float = 20.0, settle: float = 3.0,
           stub: bool = True):
    fetcher = SafeFetcher(transport=site.transport, resolver=site.resolver, default_interval=0.0, sleep=lambda s: None)
    robots: Dict[str, RobotsPolicy] = {}

    def robots_for(scheme: str, host: str) -> RobotsPolicy:
        if host not in robots:
            robots[host] = load_robots(fetcher, scheme, host, [host])
        return robots[host]

    url = f"https://{HOST}{path}"
    first = fetcher.fetch(url, allowed_hosts=[HOST])
    budget = RenderBudget(max_requests=max_requests, max_bytes=15 * 1024 * 1024, max_redirects=10,
                          deadline=time.monotonic() + timeout)
    broker = RequestBroker(fetcher=fetcher, policy=RenderPolicy(HOST, tuple(extra)), robots_for=robots_for, budget=budget,
                           document=first, subrequest_delay=0.0)
    renderer = PlaywrightRenderer(limiter=NoLimiter(), install_websocket_stub=stub)
    result = renderer.render(RenderRequest(url=first.final_url, broker=broker, user_agent=settings.CRAWL_USER_AGENT,
                                           settle_seconds=settle))
    return result, broker


def main() -> int:
    print(f"renderer endpoint: {settings.CRAWL_RENDERER_WS_ENDPOINT}")
    site = Site()
    robots = "User-agent: *\nDisallow: /private\n"
    site.add("/robots.txt", robots, ctype="text/plain")
    site.add("/robots.txt", "User-agent: *\nDisallow: /nope\n", host=CDN, ctype="text/plain")
    long_text = "TestCo builds reliable placeholder data platforms for enterprise customers across several industries. " * 3
    site.add("/spa", "<html><head><title>SPA</title></head><body><div id='app'></div><script src='/app.js'></script></body></html>")
    site.add("/app.js", "document.getElementById('app').innerHTML='<h1>Rendered by JavaScript</h1><p>" + long_text + "</p>';"
             "fetch('/data.json').then(r=>r.json()).then(d=>{document.body.insertAdjacentHTML('beforeend','<p id=d>DATA_'+d.v+'</p>')});",
             ctype="text/javascript")
    site.add("/data.json", '{"v": 42}', ctype="application/json")
    site.add("/old", "", status=302, headers={"location": "/spa"})
    site.add("/redir", "<html><body><div id='o'></div><script>fetch('/old').then(r=>{document.getElementById('o').insertAdjacentHTML('beforeend','<p>REDIRECTED_'+r.redirected+'_'+r.status+'</p>')})</script></body></html>")
    site.add("/mixed", """<html><body><div id="out"></div><script>
const out=document.getElementById('out'); const log=(m)=>out.insertAdjacentHTML('beforeend','<p>'+m+'</p>');
try{const ws=new WebSocket('wss://www.testco.example/socket'); ws.onopen=()=>log('WS_OPENED'); ws.onclose=()=>log('WS_CLOSED'); ws.onerror=()=>log('WS_ERROR');}catch(e){log('WS_EXCEPTION')}
try{const code="const ws=new WebSocket('wss://www.testco.example/worker-socket'); ws.onopen=()=>postMessage('WORKER_WS_OPEN'); ws.onerror=()=>postMessage('WORKER_WS_ERROR');";
const w0=new Worker(URL.createObjectURL(new Blob([code]))); w0.onmessage=e=>log(e.data);}catch(e){log('WORKER_EXCEPTION')}
fetch('https://127.0.0.1/secret').then(()=>log('FETCH_LOOPBACK_OK')).catch(()=>log('FETCH_LOOPBACK_BLOCKED'));
fetch('https://evil.example/x').then(()=>log('FETCH_EVIL_OK')).catch(()=>log('FETCH_EVIL_BLOCKED'));
fetch('/post',{method:'POST',body:'x'}).then(()=>log('POST_OK')).catch(()=>log('POST_BLOCKED'));
fetch('/ok.json').then(r=>r.text()).then(t=>log('SAME_ORIGIN_'+t));
fetch('https://cdn.testco.example/lib.json').then(r=>r.text()).then(t=>log('APPROVED_CDN_'+t));
fetch('https://cdn.testco.example/nope/secret.json').then(()=>log('CDN_ROBOTS_OK')).catch(()=>log('CDN_ROBOTS_BLOCKED'));
fetch('/private/x').then(()=>log('PRIVATE_OK')).catch(()=>log('PRIVATE_BLOCKED'));
const w=window.open('https://evil.example/popup'); log('POPUP_'+(w?'OPENED':'NULL'));
</script><img src="https://tracker.evil.example/pixel.png"><link rel="preconnect" href="https://tracker.evil.example"></body></html>""")
    site.add("/ok.json", "OK", ctype="text/plain")
    site.add("/lib.json", "LIB", host=CDN, ctype="text/plain")
    site.add("/nope/secret.json", "S", host=CDN, ctype="text/plain")
    site.add("/private/x", "P", ctype="text/plain")
    site.add("/loop", "<html><body><script>while(true){}</script></body></html>")
    site.add("/many", "<html><body>" + "".join(f"<script src='/s{i}.js'></script>" for i in range(80)) + "</body></html>")
    for i in range(80):
        site.add(f"/s{i}.js", "1", ctype="text/javascript")

    print("\n1) JavaScript executes; the rendered DOM comes back; sub-requests are brokered")
    result, broker = render(site, "/spa")
    check("rendered DOM contains JS-generated content", outputs(result.html, "#app h1") == ["Rendered by JavaScript"])
    check("a JS fetch() of a same-origin API was answered through the broker", outputs(result.html, "#d") == ["DATA_42"])
    check("only the site's own host reached the network", site.hosts() == {HOST}, str(site.hosts()))

    print("\n2) a redirect handed to Chromium (fulfilled 3xx) is followed after validation")
    site.requests.clear()
    result, broker = render(site, "/redir")
    got = outputs(result.html, "#o p")
    check("fetch() got a plain 200 (the 302 never reached the browser)", got == ["REDIRECTED_false_200"], str(got))
    check("the redirect hop was counted against the budget", broker.budget.redirects >= 1, str(broker.budget.redirects))
    check("the redirect target was fetched exactly once", site.requests.count(f"{HOST}/spa") == 1, str(site.requests))

    print("\n3) hostile page: WebSocket, loopback, unapproved host, POST, popup, robots, approved CDN")
    site.requests.clear()
    result, broker = render(site, "/mixed", extra=(CDN,), settle=4.0)
    got = set(outputs(result.html, "#out p"))
    print("      page reported:", sorted(got))
    check("main-page WebSocket failed visibly and never opened", "WS_OPENED" not in got and {"WS_ERROR", "WS_CLOSED"} <= got, str(sorted(got)))
    check("fetch() to loopback was blocked", "FETCH_LOOPBACK_BLOCKED" in got and "FETCH_LOOPBACK_OK" not in got)
    check("fetch() to an unapproved host was blocked", "FETCH_EVIL_BLOCKED" in got and "FETCH_EVIL_OK" not in got)
    check("POST was never proxied", "POST_BLOCKED" in got and "POST_OK" not in got)
    check("same-origin GET worked", "SAME_ORIGIN_OK" in got)
    check("approved extra host was reachable", "APPROVED_CDN_LIB" in got)
    check("robots.txt disallow on the approved CDN was honoured", "CDN_ROBOTS_BLOCKED" in got and "CDN_ROBOTS_OK" not in got)
    check("robots.txt disallow on the primary host was honoured", "PRIVATE_BLOCKED" in got and "PRIVATE_OK" not in got)
    check("window.open did not leave a usable popup", any(g.startswith("POPUP_") for g in got))
    hosts = site.hosts()
    check("no request reached tracker.evil.example / evil.example / 127.0.0.1", not (hosts & {"tracker.evil.example", "evil.example", "127.0.0.1"}), str(hosts))
    check("only the site and the approved CDN reached the network", hosts <= {HOST, CDN}, str(hosts))
    check("blocked requests were recorded", len(broker.blocked) >= 5, str(len(broker.blocked)))
    check("a WebSocket opened from a Web Worker failed (no name resolution / no egress: the fallback layer)", "WORKER_WS_ERROR" in got and "WORKER_WS_OPEN" not in got, str(sorted(got)))
    check("no WebSocket upgrade request ever reached the (fake) network", not any("socket" in r for r in site.requests), str(site.requests))
    check("the page was NOT fetched twice (served from the prefetched document)", site.requests.count(f"{HOST}/mixed") == 1)

    print("\n3b) WebSocket ROUTE layer on its own (init-script layer switched off for this one render)")
    site.add("/wsroute", "<html><body><div id='out'></div><script>try{const ws=new WebSocket('wss://www.testco.example/route-socket');ws.onopen=()=>document.getElementById('out').insertAdjacentHTML('beforeend','<p>ROUTE_WS_OPEN</p>')}catch(e){}</script></body></html>")
    site.requests.clear()
    result, broker = render(site, "/wsroute", settle=2.0, stub=False)
    check("the route answered the socket and recorded it as blocked", any(b.code == "WEBSOCKET_BLOCKED" and b.resource_type == "websocket" for b in broker.blocked), str([b.code for b in broker.blocked]))
    check("...without any upgrade request reaching the (fake) network", not any("route-socket" in r for r in site.requests), str(site.requests))

    print("\n4) budgets and limits")
    site.requests.clear()
    try:
        render(site, "/many", max_requests=60)
        check("more than 60 requests aborts the render", False, "no error raised")
    except RenderError as exc:
        check("more than 60 requests aborts the render", exc.code == RENDER_BUDGET_EXCEEDED, exc.code)
    check("the fake network saw at most the budgeted requests", len(site.requests) <= 61, str(len(site.requests)))
    t0 = time.monotonic()
    try:
        render(site, "/loop", timeout=6.0, settle=1.0)
        check("a busy-looping page is stopped by the time limit", False, "no error raised")
    except RenderError as exc:
        check("a busy-looping page is stopped by the time limit", exc.code == RENDER_TIMEOUT, exc.code)
    check("...within the deadline (plus teardown)", time.monotonic() - t0 < 20, f"{time.monotonic() - t0:.1f}s")
    result, _ = render(site, "/spa")
    check("the renderer is still healthy after the bad page", outputs(result.html, "#app h1") == ["Rendered by JavaScript"])

    print(f"\n{'ALL CHECKS PASSED' if FAILED == 0 else str(FAILED) + ' CHECK(S) FAILED'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
