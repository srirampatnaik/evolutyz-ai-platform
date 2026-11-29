"""Image slots: the stable, versioned association between article sections and generated images.

A slot lives in ``BlogDraft.image_suggestions`` (JSONB, no schema change):
  id, role (hero|section), placement, after_heading, alt_text, caption, prompt,
  state (none|queued|generating|ready|failed|uncertain), error_code, uncertain, attempts,
  placement_status (ok|unplaced|stale), asset {...} once an image exists.

Rules that protect paid work:
  * a slot that holds an image is NEVER dropped silently: when a rewrite removes its section it is kept and flagged ``stale``;
  * ``uncertain`` means a provider call may have been billed (timeout / interruption): it is never retried automatically;
  * the number of slots that hold or are producing an image is capped (hard maximum 3 per blog).
"""
import re
import uuid
from typing import Any, Dict, List, Optional

from app.core.config import settings

HARD_MAX_IMAGES = 3
MODES = ("TEXT_ONLY", "HERO_ONLY", "FULL")
STATES = ("none", "queued", "generating", "ready", "failed", "uncertain")
MAX_SLOTS = 6


def image_cap() -> int:
    return max(0, min(HARD_MAX_IMAGES, int(settings.BLOG_MAX_IMAGES_PER_JOB)))


def mode_budget(mode: str) -> int:
    return {"TEXT_ONLY": 0, "HERO_ONLY": min(1, image_cap()), "FULL": image_cap()}.get(mode, 0)


def new_id() -> str:
    return "img_" + uuid.uuid4().hex[:10]


def norm(text: Optional[str]) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[#*_`]", "", text or "")).strip().lower()


def article_headings(body_markdown: str) -> List[str]:
    return [m.group(1).strip() for m in re.finditer(r"^##\s+(.+?)\s*$", body_markdown or "", re.M)]


def _match_heading(value: str, headings: List[str]) -> Optional[str]:
    n = norm(value)
    for h in headings:
        if norm(h) == n and n:
            return h
    return None


def upgrade_slot(slot: Dict[str, Any], index: int) -> Dict[str, Any]:
    """Legacy drafts (before slots existed) get an id, role and state on first mutation. Never destroys data."""
    s = dict(slot)
    s.setdefault("id", new_id())
    s.setdefault("role", "hero" if index == 0 else "section")
    s.setdefault("after_heading", "")
    s.setdefault("caption", "")
    s.setdefault("attempts", 0)
    if "state" not in s:
        s["state"] = "ready" if s.get("asset") else "none"
    return s


def upgrade_all(slots: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [upgrade_slot(s, i) for i, s in enumerate(slots or [])]


def normalize_suggestions(raw: List[Dict[str, Any]], headings: List[str], budget: int) -> List[Dict[str, Any]]:
    """Model suggestions -> at most ``budget`` slots: the hero first, then section illustrations anchored to real headings."""
    if budget <= 0:
        return []
    items = [r for r in (raw or []) if (r.get("prompt") or "").strip()]
    hero = next((r for r in items if str(r.get("role", "")).lower() == "hero"), None)
    if hero is None and items:
        hero = items[0]
    sections = [r for r in items if r is not hero]
    chosen: List[Dict[str, Any]] = []
    if hero is not None:
        chosen.append({**hero, "role": "hero"})
    used = set()
    for r in sections:
        if len(chosen) >= budget:
            break
        h = _match_heading(r.get("after_heading", ""), headings)
        if h is not None and norm(h) in used:      # one illustration per section
            continue
        if h is not None:
            used.add(norm(h))
        chosen.append({**r, "role": "section", "after_heading": h or ""})
    out = []
    for r in chosen[:budget]:
        out.append({"id": new_id(), "role": r["role"], "placement": (r.get("placement") or "").strip()[:200],
                    "after_heading": r.get("after_heading", "") if r["role"] == "section" else "",
                    "alt_text": (r.get("alt_text") or "").strip()[:300], "caption": "", "prompt": r["prompt"].strip()[:1500],
                    "state": "none", "attempts": 0})
    return refresh_placement(out, headings)


def refresh_placement(slots: List[Dict[str, Any]], headings: List[str]) -> List[Dict[str, Any]]:
    """Flag slots whose section no longer exists. Never removes a slot."""
    out = []
    for s in slots:
        s = dict(s)
        if s.get("role") != "hero" and not s.get("after_heading") and s.get("placement"):
            # drafts made before slots existed only have a free-text placement such as "Section: <heading>"
            guess = next((h for h in headings if norm(h) and norm(h) in norm(s["placement"])), None)
            if guess:
                s["after_heading"] = guess
        if s.get("role") == "hero":
            s["placement_status"] = "ok"
        elif not s.get("after_heading"):
            s["placement_status"] = "unplaced"
        elif _match_heading(s["after_heading"], headings) is None:
            s["placement_status"] = "stale"
            s.setdefault("stale_reason", "The section this image belonged to is no longer in the article.")
        else:
            s["placement_status"] = "ok"
            s.pop("stale_reason", None)
        out.append(s)
    return out


def merge_after_rewrite(old: List[Dict[str, Any]], fresh: List[Dict[str, Any]], headings: List[str]) -> List[Dict[str, Any]]:
    """Carry generated images across article versions. Same role (+ same section) keeps its image; an image whose section
    disappeared is kept and flagged stale (the user may reassign, regenerate or remove it); nothing is dropped silently."""
    old = upgrade_all(old)
    with_assets = [s for s in old if s.get("asset")]
    used: set = set()
    result: List[Dict[str, Any]] = []
    for n in fresh:
        m = next((o for o in with_assets if o["id"] not in used and o.get("role") == n["role"]
                  and (n["role"] == "hero" or norm(o.get("after_heading")) == norm(n.get("after_heading")))), None)
        if m is None:
            result.append(n)
            continue
        used.add(m["id"])
        carried = dict(m)
        carried["after_heading"] = n.get("after_heading", "") if n["role"] == "section" else ""
        if n.get("prompt") and n["prompt"] != m.get("prompt"):
            carried["suggested_prompt"] = n["prompt"]          # the new concept; the image keeps the prompt it was made from
        carried["carried_over"] = True
        result.append(carried)
    for o in with_assets:
        if o["id"] not in used:                                  # keep it, flagged: never silently discarded
            result.append({**o, "carried_over": True})
    return refresh_placement(result[:MAX_SLOTS], headings)


def holds_or_makes_image(slot: Dict[str, Any]) -> bool:
    return bool(slot.get("asset")) or slot.get("state") == "generating"


def image_count(slots: List[Dict[str, Any]]) -> int:
    return sum(1 for s in slots if holds_or_makes_image(s))
