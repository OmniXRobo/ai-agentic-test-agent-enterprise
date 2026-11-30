"""23.16.0 Universal Element Identification Engine: the Python side, shared by playback, self-healing, scheduled runs,
AI-Driven / Hybrid automation and the exported pytest scripts (copied there verbatim; standard library only, and it
only calls Playwright objects it is given).

The browser side (js/locator_engine.js, window.__sgLocator) records a fingerprint for every element: role,
accessible name, text, stable attributes, label, container, the table row's business key, shadow-DOM hosts and a
ranked list of independent locators. Here a recorded step finds its element again:

1. each recorded locator, most stable first, is used only when it matches exactly ONE visible element now;
2. a locator that matches several elements (three "Select" buttons) is never clicked blindly on the first match:
   the matches are scored against the fingerprint (row key, container, text ...) and one is used only when it clearly
   wins;
3. when no locator works (ids or classes regenerated, a wrapper added, the layout or the window size changed), the
   whole page (and the step's iframe, and open shadow roots) is scored against the fingerprint;
4. an element is only used when its confidence is high enough AND it is clearly ahead of the runner-up; otherwise
   the step stops safely with the candidates in the error, and nothing is clicked.

No fixed X/Y position is ever used: every element is acted on through its DOM locator.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

THRESHOLD = 0.66      # confidence needed to use an element found by its fingerprint alone
MARGIN = 0.08         # ... and how far ahead of the next candidate it must be
PICK_MARGIN = 0.06    # choosing among the several matches of one recorded locator


@dataclass
class Found:
    locator: Any
    selector: str
    how: str                     # "primary" | "alternate" | "disambiguated" | "fingerprint"
    confidence: float = 1.0
    candidates: list[dict[str, Any]] = field(default_factory=list)

    @property
    def recovered(self) -> bool:
        return self.how in ("disambiguated", "fingerprint")


class Ambiguous(Exception):
    """Several elements match the recorded element about equally well: nothing is clicked."""

    def __init__(self, message: str, candidates: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.candidates = candidates


def fingerprint_of(target: Any) -> dict[str, Any]:
    """The recorded fingerprint as the browser engine reads it (works for old and new recordings)."""
    keys = ("tag", "role", "name", "text", "element_id", "test_id", "label", "placeholder", "input_type", "href", "title",
            "nearby_text", "shadow_host", "row_key", "column", "container", "classes", "interactive")
    get = (lambda k: target.get(k)) if isinstance(target, dict) else (lambda k: getattr(target, k, None))
    fp = {k: get(k) for k in keys}
    if fp.get("interactive") is None:
        fp["interactive"] = (fp.get("tag") in ("a", "button", "input", "select", "textarea")) or bool(fp.get("role"))
    return {k: v for k, v in fp.items() if v not in (None, "", [])}


def ordered_selectors(target: Any) -> list[str]:
    """The recorded selector, then its alternates and the newer ranked locators, without duplicates."""
    out: list[str] = []
    sel = getattr(target, "selector", None) if not isinstance(target, dict) else target.get("selector")
    alts = (getattr(target, "alternates", None) if not isinstance(target, dict) else target.get("alternates")) or []
    locs = (getattr(target, "locators", None) if not isinstance(target, dict) else target.get("locators")) or []
    for s in [sel, *alts, *[l.get("selector") for l in locs if isinstance(l, dict)]]:
        if s and s not in out:
            out.append(s)
    return out


def _engine_ready(root: Any) -> bool:
    try:
        return bool(root.evaluate("() => !!window.__sgLocator"))
    except Exception:
        return False


def score_matches(root: Any, selector: str, fp: dict[str, Any]) -> list[dict[str, Any]]:
    """Every visible element the selector matches, scored against the fingerprint (best first)."""
    try:
        return root.evaluate("([fp, sel]) => window.__sgLocator.find(fp, {selector: sel, limit: 8})", [fp, selector]) or []
    except Exception:
        return []


def find_by_fingerprint(root: Any, fp: dict[str, Any], limit: int = 5) -> list[dict[str, Any]]:
    try:
        return root.evaluate("([fp, n]) => window.__sgLocator.find(fp, {limit: n})", [fp, limit]) or []
    except Exception:
        return []


def choose(ranked: list[dict[str, Any]], threshold: float = THRESHOLD, margin: float = MARGIN) -> dict[str, Any] | None:
    if not ranked or ranked[0].get("confidence", 0) < threshold or not ranked[0].get("unique", True):
        return None
    if len(ranked) > 1 and ranked[0]["confidence"] - ranked[1]["confidence"] < margin:
        return None
    if (len(ranked) > 1 and ranked[0].get("same_parent_as_next") and ranked[1].get("confidence", 0) >= threshold
            and _only_nearby_differs(ranked[0], ranked[1])):
        return None  # two alike elements side by side, told apart only by the text just before them: a person confirms
    return ranked[0]


def _only_nearby_differs(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """True when two candidates score the same on every signal except the nearby text. For two elements in the same
    parent that is a weak hint (the second identical button has the first one before it); for elements in two
    different cards it is the card's own heading, which does tell them apart."""
    sa, sb = a.get("signals") or {}, b.get("signals") or {}
    if not sa or not sb:
        return False
    differ = {k for k in set(sa) | set(sb) if abs(float(sa.get(k) or 0) - float(sb.get(k) or 0)) > 1e-6}
    return bool(differ) and differ <= {"nearby_text", "nearby"}


def _visible_unique(root: Any, selector: str, timeout: int, state: str = "visible") -> Any | None:
    try:
        loc = root.locator(selector)
        loc.first.wait_for(state=state, timeout=timeout)
        if loc.count() == 1:
            return loc.first
    except Exception:
        return None
    return None


def locate(root: Any, target: Any, *, timeout: int = 10000, state: str = "visible", heal: bool = True,
           log: Any = None) -> Found:
    """Find the recorded element in ``root`` (a Page, a Frame or a FrameLocator). Raises LookupError when it is not
    there, Ambiguous when several elements fit equally well."""
    say = log or (lambda _m: None)
    fp = fingerprint_of(target)
    sels = ordered_selectors(target)
    engine = hasattr(root, "evaluate") and _engine_ready(root)
    for i, sel in enumerate(sels):
        wait = timeout if i == 0 else 1200
        try:
            loc = root.locator(sel)
            loc.first.wait_for(state=state, timeout=wait)
            n = loc.count()
        except Exception:
            continue
        if n == 1:
            return Found(loc.first, sel, "primary" if i == 0 else "alternate")
        if n > 1 and engine and fp:
            ranked = score_matches(root, sel, fp)
            best = choose(ranked, threshold=0.5, margin=PICK_MARGIN)
            if best:
                got = _visible_unique(root, best["selector"], 1500, state)
                if got is not None:
                    say(f"{n} elements match {sel[:80]}; chose the one matching the recorded element "
                        f"(confidence {best['confidence']:.2f})")
                    return Found(got, best["selector"], "disambiguated", best["confidence"], ranked)
    if heal and engine and fp:
        ranked = find_by_fingerprint(root, fp)
        best = choose(ranked)
        if best:
            got = _visible_unique(root, best["selector"], 2000, state)
            if got is not None:
                say(f"Recorded locators failed; found the element by its fingerprint (confidence {best['confidence']:.2f})")
                return Found(got, best["selector"], "fingerprint", best["confidence"], ranked)
        if ranked and ranked[0].get("confidence", 0) >= 0.5:
            raise Ambiguous("Several elements could be the recorded one; nothing was clicked: " +
                            "; ".join(f"{c['selector'][:70]} ({c['confidence']:.2f})" for c in ranked[:3]), ranked)
    raise LookupError("Element not found by any recorded locator or its fingerprint.")
