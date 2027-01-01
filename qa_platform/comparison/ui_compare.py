"""23.17.0 Application comparison (UI, content and behaviour) of two web applications or two versions of one.

Playwright opens application A and application B, goes to the same pages in both (the start page, then each page the
tester named, reached through the link or button with that name, or an explicit path), and records for every page:
title, headings, field labels and placeholders, required fields, buttons, links, table headings, images, fonts and
colours, element positions, browser console errors and failed network requests, and a full-page screenshot. It then
lists each difference with its category (UI, Content, Functional, Workflow) and its likely impact. A pixel comparison
of the two screenshots is made inside the browser (no extra library) and saved as a diff image.

Only reading actions are used: pages are opened and links followed; no form is submitted and nothing is typed, so the
comparison never changes either application. Differences are proposals for the tester to accept or reject; none is
called a defect here.
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from ..errors import QAError

SNAPSHOT_JS = r"""
() => {
  const vis = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const txt = (e) => (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 120);
  const box = (e) => { const r = e.getBoundingClientRect(); return [Math.round(r.x), Math.round(r.y + scrollY), Math.round(r.width), Math.round(r.height)]; };
  const all = (sel) => [...document.querySelectorAll(sel)].filter(vis);
  const labelOf = (i) => {
    if (i.id) { const l = document.querySelector(`label[for="${CSS.escape(i.id)}"]`); if (l) return txt(l); }
    const p = i.closest('label'); if (p) return txt(p);
    return i.getAttribute('aria-label') || i.getAttribute('placeholder') || i.getAttribute('name') || '';
  };
  const btn = all('button, input[type=submit], input[type=button], [role=button], a.btn');
  const body = getComputedStyle(document.body);
  return {
    title: document.title,
    url: location.href,
    headings: all('h1, h2, h3').map((e) => ({ tag: e.tagName.toLowerCase(), text: txt(e), box: box(e) })).filter((h) => h.text),
    fields: all('input:not([type=hidden]), select, textarea').map((i) => ({
      label: labelOf(i).slice(0, 80), type: (i.getAttribute('type') || i.tagName).toLowerCase(), required: i.required || i.getAttribute('aria-required') === 'true',
      name: i.getAttribute('name') || i.id || '', placeholder: i.getAttribute('placeholder') || '', box: box(i),
      options: i.tagName === 'SELECT' ? [...i.options].map((o) => o.text.trim()).slice(0, 40) : undefined })),
    buttons: btn.map((b) => ({ text: (txt(b) || b.value || b.getAttribute('aria-label') || '').slice(0, 60), box: box(b),
      color: getComputedStyle(b).backgroundColor, font: getComputedStyle(b).fontFamily })).filter((b) => b.text),
    links: all('a[href]').map((a) => ({ text: txt(a).slice(0, 60), href: a.getAttribute('href') })).filter((a) => a.text).slice(0, 150),
    tables: all('table').map((t) => [...t.querySelectorAll('th')].map(txt)),
    images: all('img').length,
    messages: all('[role=alert], .error, .alert, .message, .help-block, .hint, small').map(txt).filter(Boolean).slice(0, 40),
    font: body.fontFamily, color: body.color, background: body.backgroundColor,
    width: document.documentElement.scrollWidth, height: document.documentElement.scrollHeight,
  };
}
"""

PIXEL_DIFF_HTML = """<!doctype html><html><body style="margin:0;background:#fff"><canvas id="d"></canvas><script>
async function load(src){const i=new Image();i.src=src;await i.decode();return i;}
window.diff = async (a, b) => {
  const A = await load(a), B = await load(b);
  const w = Math.max(A.width, B.width), h = Math.max(A.height, B.height);
  const ca = new OffscreenCanvas(w, h), cb = new OffscreenCanvas(w, h);
  const xa = ca.getContext('2d'), xb = cb.getContext('2d');
  xa.fillStyle = xb.fillStyle = '#fff'; xa.fillRect(0,0,w,h); xb.fillRect(0,0,w,h);
  xa.drawImage(A, 0, 0); xb.drawImage(B, 0, 0);
  const da = xa.getImageData(0,0,w,h).data, db = xb.getImageData(0,0,w,h).data;
  const out = document.getElementById('d'); out.width = w; out.height = h;
  const xo = out.getContext('2d'); xo.drawImage(A, 0, 0); xo.fillStyle = 'rgba(255,255,255,0.7)'; xo.fillRect(0,0,w,h);
  const img = xo.getImageData(0,0,w,h); let diff = 0;
  for (let p = 0; p < da.length; p += 4) {
    const d = Math.abs(da[p]-db[p]) + Math.abs(da[p+1]-db[p+1]) + Math.abs(da[p+2]-db[p+2]);
    if (d > 60) { diff++; img.data[p] = 230; img.data[p+1] = 30; img.data[p+2] = 60; img.data[p+3] = 255; }
  }
  xo.putImageData(img, 0, 0);
  return { width: w, height: h, changed: diff, ratio: diff / (w * h) };
};
</script></body></html>"""


def _norm(s: Any) -> str:
    return " ".join(str(s or "").lower().split())


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "page"


def _diff_list(kind: str, a: list[str], b: list[str], category: str, impact_missing: str,
               impact_extra: str = "low") -> list[dict[str, Any]]:
    na, nb = {_norm(x): x for x in a if _norm(x)}, {_norm(x): x for x in b if _norm(x)}
    out = []
    for k, v in na.items():
        if k not in nb:
            out.append({"category": category, "item": kind, "a": v, "b": None, "impact": impact_missing,
                        "note": f"{kind} '{v}' is in A but not in B"})
    for k, v in nb.items():
        if k not in na:
            out.append({"category": category, "item": kind, "a": None, "b": v, "impact": impact_extra,
                        "note": f"{kind} '{v}' is in B but not in A"})
    return out


def compare_snapshots(a: dict[str, Any], b: dict[str, Any]) -> list[dict[str, Any]]:
    """Every difference between two page snapshots, each with its category and likely impact (deterministic)."""
    diffs: list[dict[str, Any]] = []
    if _norm(a.get("title")) != _norm(b.get("title")):
        diffs.append({"category": "Content", "item": "page title", "a": a.get("title"), "b": b.get("title"),
                      "impact": "low", "note": "The page titles differ"})
    diffs += _diff_list("heading", [h["text"] for h in a.get("headings", [])], [h["text"] for h in b.get("headings", [])],
                        "Content", "medium")
    diffs += _diff_list("field", [f["label"] or f["name"] for f in a.get("fields", [])],
                        [f["label"] or f["name"] for f in b.get("fields", [])], "Functional", "high", "medium")
    diffs += _diff_list("button", [x["text"] for x in a.get("buttons", [])], [x["text"] for x in b.get("buttons", [])],
                        "Functional", "high", "medium")
    diffs += _diff_list("link", [x["text"] for x in a.get("links", [])], [x["text"] for x in b.get("links", [])],
                        "Workflow", "medium")
    diffs += _diff_list("message or help text", a.get("messages", []), b.get("messages", []), "Content", "low")
    ta, tb = [" | ".join(t) for t in a.get("tables", []) if t], [" | ".join(t) for t in b.get("tables", []) if t]
    diffs += _diff_list("table headings", ta, tb, "Content", "medium")
    fb = {_norm(f["label"] or f["name"]): f for f in b.get("fields", [])}
    for f in a.get("fields", []):
        other = fb.get(_norm(f["label"] or f["name"]))
        if not other:
            continue
        name = f["label"] or f["name"]
        if bool(f.get("required")) != bool(other.get("required")):
            diffs.append({"category": "Functional", "item": "validation", "a": "required" if f.get("required") else "optional",
                          "b": "required" if other.get("required") else "optional", "impact": "high",
                          "note": f"Field '{name}' is {'required' if f.get('required') else 'optional'} in A but "
                                  f"{'required' if other.get('required') else 'optional'} in B"})
        if f.get("type") != other.get("type"):
            diffs.append({"category": "Functional", "item": "field type", "a": f.get("type"), "b": other.get("type"),
                          "impact": "medium", "note": f"Field '{name}' is {f.get('type')} in A and {other.get('type')} in B"})
        if (f.get("options") or other.get("options")) and f.get("options") != other.get("options"):
            diffs.append({"category": "Content", "item": "dropdown values", "a": ", ".join(f.get("options") or []),
                          "b": ", ".join(other.get("options") or []), "impact": "medium",
                          "note": f"The choices of '{name}' differ"})
        if _moved(f.get("box"), other.get("box")):
            diffs.append({"category": "UI", "item": "position", "a": f.get("box"), "b": other.get("box"), "impact": "low",
                          "note": f"Field '{name}' is placed differently"})
    bb = {_norm(x["text"]): x for x in b.get("buttons", [])}
    for x in a.get("buttons", []):
        other = bb.get(_norm(x["text"]))
        if other and x.get("color") != other.get("color"):
            diffs.append({"category": "UI", "item": "button colour", "a": x.get("color"), "b": other.get("color"),
                          "impact": "low", "note": f"Button '{x['text']}' has another colour"})
        if other and _moved(x.get("box"), other.get("box")):
            diffs.append({"category": "UI", "item": "position", "a": x.get("box"), "b": other.get("box"), "impact": "low",
                          "note": f"Button '{x['text']}' is placed differently"})
    for key, label in (("font", "font"), ("color", "text colour"), ("background", "background colour")):
        if a.get(key) != b.get(key):
            diffs.append({"category": "UI", "item": label, "a": a.get(key), "b": b.get(key), "impact": "low",
                          "note": f"The page {label} differs"})
    if a.get("images") != b.get("images"):
        diffs.append({"category": "UI", "item": "images", "a": a.get("images"), "b": b.get("images"), "impact": "low",
                      "note": f"{a.get('images')} images in A, {b.get('images')} in B"})
    ea, eb = a.get("console_errors") or [], b.get("console_errors") or []
    if len(eb) > len(ea):
        diffs.append({"category": "Functional", "item": "console errors", "a": len(ea), "b": len(eb), "impact": "high",
                      "note": "B logs more browser errors: " + "; ".join(eb[:3])})
    elif len(ea) > len(eb):
        diffs.append({"category": "Functional", "item": "console errors", "a": len(ea), "b": len(eb), "impact": "medium",
                      "note": "A logs more browser errors: " + "; ".join(ea[:3])})
    na, nb = a.get("failed_requests") or [], b.get("failed_requests") or []
    if len(na) != len(nb):
        diffs.append({"category": "Functional", "item": "failed requests", "a": len(na), "b": len(nb),
                      "impact": "high" if len(nb) > len(na) else "medium",
                      "note": "Failed network requests: " + "; ".join((nb if len(nb) > len(na) else na)[:3])})
    if a.get("status") != b.get("status"):
        diffs.append({"category": "Functional", "item": "HTTP status", "a": a.get("status"), "b": b.get("status"),
                      "impact": "high", "note": f"The page answered {a.get('status')} in A and {b.get('status')} in B"})
    for i, d in enumerate(diffs):
        d["id"] = i + 1
        d["decision"] = "review"
    return diffs


def _moved(a: list[int] | None, b: list[int] | None, tolerance: int = 24) -> bool:
    if not a or not b:
        return False
    return abs(a[0] - b[0]) > tolerance or abs(a[1] - b[1]) > tolerance or abs(a[2] - b[2]) > tolerance * 2


class _Side:
    def __init__(self, browser: Any, base: str, headless: bool) -> None:
        from ..automation import browser as bm

        self.base = base
        self.page = bm.new_page(browser, headless=headless)
        self.console: list[str] = []
        self.failed: list[str] = []
        self.status: int | None = None
        self.page.on("console", lambda m: self.console.append(m.text[:200]) if m.type == "error" else None)
        self.page.on("pageerror", lambda e: self.console.append(str(e)[:200]))
        self.page.on("requestfailed", lambda r: self.failed.append(f"{r.method} {r.url[:120]} ({r.failure or 'failed'})"))
        self.page.on("response", lambda r: self.failed.append(f"{r.request.method} {r.url[:120]} -> {r.status}")
                     if r.status >= 400 else None)

    def reset(self) -> None:
        self.console, self.failed = [], []

    def goto(self, url: str, timeout: float) -> None:
        self.reset()
        resp = self.page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        self.status = resp.status if resp else None
        try:
            self.page.wait_for_load_state("networkidle", timeout=min(timeout, 8000))
        except Exception:  # noqa: BLE001 - a page that keeps polling is still compared
            pass

    def follow(self, name: str, timeout: float) -> bool:
        """Open the page called ``name`` through its link (or a button that is not in a form). Reading only."""
        pat = re.compile(re.escape(name), re.I)
        for loc in (self.page.get_by_role("link", name=pat), self.page.get_by_role("menuitem", name=pat),
                    self.page.get_by_role("tab", name=pat), self.page.locator("a", has_text=pat)):
            try:
                if loc.count():
                    first = loc.first
                    href = first.get_attribute("href")
                    if href and not href.startswith(("#", "javascript:")):
                        self.goto(urljoin(self.page.url, href), timeout)
                    else:
                        self.reset()
                        first.click(timeout=timeout)
                        self.page.wait_for_load_state("domcontentloaded", timeout=timeout)
                    return True
            except Exception:  # noqa: BLE001 - try the next way to find the page
                continue
        return False

    def snapshot(self, shot: Path) -> dict[str, Any]:
        snap = self.page.evaluate(SNAPSHOT_JS)
        self.page.screenshot(path=str(shot), full_page=True)
        snap.update(console_errors=list(self.console), failed_requests=list(dict.fromkeys(self.failed)), status=self.status,
                    screenshot=shot.name)
        return snap


def compare_apps(url_a: str, url_b: str, pages: list[str] | None, folder: Path, *, headless: bool = True,
                 browser_name: str | None = None, timeout_ms: float = 30000,
                 progress: Callable[[str], None] | None = None, pw_factory: Callable[[], Any] | None = None,
                 matching: dict[str, tuple[str, str]] | None = None) -> dict[str, Any]:
    """Compare ``url_a`` and ``url_b`` page by page. ``pages``: page names to reach from the start page;
    ``matching``: {page name: (path in A, path in B)} when the routes differ between the two applications."""
    for u in (url_a, url_b):
        if urlsplit(u).scheme not in ("http", "https"):
            raise QAError("CMP_URL", f"{u} is not an http or https address.", status=422)
    from ..automation import browser as bm

    say = progress or (lambda _m: None)
    folder.mkdir(parents=True, exist_ok=True)
    pw = (pw_factory or bm.start_playwright)()
    results: list[dict[str, Any]] = []
    try:
        br = bm.launch(pw, browser_name, headless=headless)
        try:
            a, b = _Side(br, url_a, headless), _Side(br, url_b, headless)
            targets = [("Start page", None)] + [(p, (matching or {}).get(p)) for p in (pages or [])]
            for name, paths in targets:
                say(f"Comparing the {name.lower() if name == 'Start page' else name + ' page'} of both applications.")
                entry: dict[str, Any] = {"page": name, "reached": {}}
                try:
                    for side, base, idx in ((a, url_a, 0), (b, url_b, 1)):
                        if name == "Start page":
                            side.goto(base, timeout_ms)
                            entry["reached"]["ab"[idx]] = True
                        elif paths:
                            side.goto(urljoin(base, paths[idx]), timeout_ms)
                            entry["reached"]["ab"[idx]] = True
                        else:
                            side.goto(base, timeout_ms)
                            entry["reached"]["ab"[idx]] = side.follow(name, timeout_ms)
                    slug = _slug(name)
                    if not (entry["reached"]["a"] and entry["reached"]["b"]):
                        missing = [x.upper() for x in "ab" if not entry["reached"][x]]
                        entry["differences"] = [{"id": 1, "category": "Workflow", "item": "navigation", "impact": "high",
                                                 "a": "found" if entry["reached"]["a"] else "not found",
                                                 "b": "found" if entry["reached"]["b"] else "not found", "decision": "review",
                                                 "note": f"No link or menu entry named '{name}' was found in {' and '.join(missing)}"}]
                        results.append(entry)
                        continue
                    sa, sb = a.snapshot(folder / f"{slug}-A.png"), b.snapshot(folder / f"{slug}-B.png")
                    entry.update(a=_public(sa), b=_public(sb), differences=compare_snapshots(sa, sb))
                    entry["pixels"] = _pixel_diff(br, folder / f"{slug}-A.png", folder / f"{slug}-B.png",
                                                  folder / f"{slug}-diff.png")
                except Exception as exc:  # noqa: BLE001 - one page failing is reported and the rest go on
                    entry["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:200]}"
                    entry.setdefault("differences", [])
                results.append(entry)
        finally:
            br.close()
    finally:
        pw.stop()
    total = sum(len(r.get("differences") or []) for r in results)
    high = sum(1 for r in results for d in r.get("differences") or [] if d["impact"] == "high")
    out = {"url_a": url_a, "url_b": url_b, "pages": results, "differences": total, "high_impact": high,
           "errors": [f"{r['page']}: {r['error']}" for r in results if r.get("error")]}
    (folder / "comparison.json").write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    return out


def _public(snap: dict[str, Any]) -> dict[str, Any]:
    return {k: snap.get(k) for k in ("title", "url", "status", "screenshot", "font", "images")} | {
        "headings": len(snap.get("headings") or []), "fields": len(snap.get("fields") or []),
        "buttons": len(snap.get("buttons") or []), "links": len(snap.get("links") or []),
        "console_errors": snap.get("console_errors") or [], "failed_requests": snap.get("failed_requests") or []}


def _pixel_diff(browser: Any, a: Path, b: Path, out: Path) -> dict[str, Any] | None:
    try:
        page = browser.new_page()
        try:
            page.set_content(PIXEL_DIFF_HTML)
            data = lambda p: "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode()  # noqa: E731
            res = page.evaluate("([a, b]) => window.diff(a, b)", [data(a), data(b)])
            page.locator("#d").screenshot(path=str(out))
            res["image"] = out.name
            res["ratio"] = round(float(res["ratio"]), 4)
            return res
        finally:
            page.close()
    except Exception:  # noqa: BLE001 - the structural comparison stands without the pixel one
        return None
