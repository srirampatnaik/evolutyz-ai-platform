"""RFC 9309 robots.txt parsing and matching.

Python's urllib.robotparser is NOT used for matching: it applies first-match ordering and ignores the
``*`` and ``$`` wildcards, which would make us fetch paths a site asked crawlers to avoid.

Rules: the group whose user-agent token equals ours wins (else ``*``); within a group the MOST SPECIFIC
(longest) matching pattern wins and ``Allow`` wins a tie; ``*`` matches any characters and a trailing
``$`` anchors the end. No matching rule => allowed.
"""
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple
from urllib.parse import unquote, urlsplit


@dataclass
class _Group:
    agents: List[str] = field(default_factory=list)
    rules: List[Tuple[bool, str]] = field(default_factory=list)   # (is_allow, pattern)
    crawl_delay: Optional[float] = None
    _open: bool = True                                           # still collecting user-agent lines


@dataclass
class RobotsRules:
    groups: List[_Group] = field(default_factory=list)
    sitemaps: List[str] = field(default_factory=list)

    def _select(self, token: str) -> List[_Group]:
        token = token.lower()
        specific = [g for g in self.groups if token in g.agents]
        if specific:
            return specific
        return [g for g in self.groups if "*" in g.agents]

    def crawl_delay(self, token: str) -> Optional[float]:
        for g in self._select(token):
            if g.crawl_delay is not None:
                return g.crawl_delay
        return None

    def allowed(self, url: str, token: str) -> bool:
        parts = urlsplit(url)
        target = unquote(parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        best_len, best_allow = -1, True
        for g in self._select(token):
            for is_allow, pattern in g.rules:
                if _matches(pattern, target):
                    length = len(pattern)
                    if length > best_len or (length == best_len and is_allow):
                        best_len, best_allow = length, is_allow
        return best_allow


def _matches(pattern: str, target: str) -> bool:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    regex = "".join(".*" if ch == "*" else re.escape(ch) for ch in unquote(body))
    return re.match(regex + ("$" if anchored else ""), target) is not None


def parse_robots(text: str) -> RobotsRules:
    rules = RobotsRules()
    current: Optional[_Group] = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        name, _, value = line.partition(":")
        name, value = name.strip().lower(), value.strip()
        if name == "user-agent":
            if current is None or not current._open:
                current = _Group()
                rules.groups.append(current)
            current.agents.append(value.lower())
        elif name in ("allow", "disallow"):
            if current is None:
                continue
            current._open = False
            if value:   # an empty Disallow means "allow everything": no rule needed
                current.rules.append((name == "allow", value))
        elif name == "crawl-delay":
            if current is not None:
                current._open = False
                try:
                    current.crawl_delay = float(value)
                except ValueError:
                    pass
        elif name == "sitemap" and value:
            rules.sitemaps.append(value)
    return rules
