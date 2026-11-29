"""23.16.0 Hybrid Fast Voice Command Engine: levels 1 and 2 (no local AI).

Level 1 (instant): "open / go to / show / take me to <page>" and "go back", in English, Arabic or both mixed, matched
           against the pages of the navigation menu (nav_registry.py + intents.PAGES). Microseconds.
Level 2 (local matching): the same, when the words are not exact: misheard Arabic ("افتا صفا" for "افتح صفحة"),
           spelling slips, hamza / alef / ta marbuta variants, Arabic or Western digits, the English page name inside
           an Arabic sentence, a wake name the recognizer split in two ("جاهب تان" for "Captain"). Every candidate gets
           a confidence; a page is opened only when one page clearly wins. When two pages are close, the person is
           asked which one (with buttons), immediately, instead of waiting for the local AI.
Level 3 is the local AI (service.py): only sentences that are not navigation (generate, analyze, compare, create...)
           go there.

Why: in 23.13 to 23.15 every Arabic sentence that the built-in word list could not translate completely was first
translated by the local model, then (if the English matched no rule) given to the model again to pick a command, then
retried with the word list (a third model call), and the reply was translated back into Arabic (a fourth). On a PC
without a GPU each call takes seconds, so "Captain, open notifications" said in Arabic stayed on "Understanding".
Navigation never needs the model.

Standard library only.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any

from . import intents
from .nav_registry import ARABIC

# ---- normalisation ---------------------------------------------------------------------------------------------

_AR_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")  # harakat, Quranic marks, tatweel
_AR_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي", "ڤ": "ف",
                          "گ": "ك", "ک": "ك", "ی": "ي", "پ": "ب", "چ": "ج"})
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_ARABIC = re.compile(r"[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-﻿]")
_TOKEN = re.compile(r"[؀-ۿݐ-ݿ]+|[a-z0-9]+")


def has_arabic(text: str | None) -> bool:
    return bool(text and _ARABIC.search(text))


def normalize(text: str) -> str:
    """One spelling for matching: lower case, no diacritics or tatweel, one alef, ه for ة, ي for ى, Western digits,
    no punctuation (Arabic or Latin), single spaces."""
    t = (text or "").lower().translate(_DIGITS)
    t = _AR_DIACRITICS.sub("", t).translate(_AR_FOLD)
    t = t.replace("الـ", "ال").replace("ـ", "")
    t = re.sub(r"[^\w\s]|_", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(normalize(text))


def _core(tok: str) -> str:
    """An Arabic word without the article or a joined preposition/conjunction (ال، وال، بال، لل، و، ب)."""
    for pre in ("وال", "بال", "فال", "كال", "لل", "ال"):
        if tok.startswith(pre) and len(tok) - len(pre) >= 2:
            return tok[len(pre):]
    if len(tok) > 3 and tok[0] in "وب" and has_arabic(tok):
        return tok[1:]
    return tok


def _ratio(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    if has_arabic(a) != has_arabic(b):
        return 0.0
    a2, b2 = _core(a), _core(b)
    if a2 == b2:
        return 0.97
    r = SequenceMatcher(None, a2, b2).ratio()
    # Arabic: a recognizer drops or swaps one letter of a short word ("العيو" for "العيوب")
    if has_arabic(a2) and min(len(a2), len(b2)) >= 3 and _lev(a2, b2) == 1:
        r = max(r, 0.86)
    return r


def _lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


# ---- what counts as "open", "go back" and filler ----------------------------------------------------------------

VERBS_EN = ("open up", "open", "go to", "goto", "go into", "take me to", "bring me to", "navigate to", "navigate",
            "show me", "show", "display", "bring up", "switch to", "jump to", "view", "load", "launch the page")
# Arabic verbs of opening / going / showing, with the spellings speech recognition writes for Gulf speech
VERBS_AR = ("افتح", "افتحي", "افتحلي", "افتحو", "افتحوا", "فتح", "افتا", "افتاح", "افتاحه", "افتحه", "افته", "افدح",
            "ابتح", "افتاء", "افتحت", "روح", "روحي", "رح", "اذهب", "اذهبي", "انتقل", "انتقلي", "اعرض", "اعرضي", "عرض",
            "اعرظ", "ورني", "وريني", "ورنى", "ورينا", "خذني", "خذنا", "وديني", "ودني", "وصلني", "طلعلي", "طلع",
            "اظهر", "شوف", "شوفني", "ابي", "ابغى", "ابا", "اريد", "ودي", "دخلني", "ادخل", "افتحيلي")
BACK_EN = re.compile(r"^(?:please )?(?:go |take me |get )?back(?: please)?$|^(?:go to |open |return to |go back to )?"
                     r"(?:the )?(?:previous|last) (?:page|screen)$|^return$")
BACK_AR = {"ارجع", "رجوع", "ارجعي", "رجعني", "ارجع للخلف", "الصفحه السابقه", "ارجع للصفحه السابقه", "ارجع ورا", "ورا",
           "رجع", "للخلف", "عود", "عد للخلف", "الرجوع"}
FILLER = {"the", "a", "an", "page", "screen", "tab", "module", "section", "please", "now", "me", "to", "my", "of", "on",
          "in", "into", "up", "for", "us", "quickly", "right", "away", "can", "you", "could", "would", "i", "want",
          "ok", "okay", "hey", "go",
          "صفحه", "الصفحه", "صفحت", "صفا", "صفح", "سفحه", "شاشه", "الشاشه", "الي", "على", "علي", "ل", "لي", "في",
          "لو", "سمحت", "فضلك", "من", "يا", "رجاء", "الحين", "الان", "بسرعه", "قسم", "واجهه", "عشان", "ممكن", "تفتح",
          "تفتحلي", "لنا", "حق", "مال", "هذي", "هذا"}
# Sentences with these words are work for the agents (level 3), even when they also name a page
WORK_EN = re.compile(r"\b(generate|create|make|build|write|run|execute|play|record|analy[sz]e|compare|delete|remove|"
                     r"save|publish|push|update|edit|fix|schedule|start|stop|book|login|log in|sign in|search|find|"
                     r"filter|explain|why|how|test case \d|story \d|plan \d|\d{2,})\b")
WORK_AR = ("ولد", "انشئ", "انشي", "سوي", "سو", "اكتب", "شغل", "نفذ", "حلل", "قارن", "احذف", "امسح", "احفظ", "عدل",
           "حدث", "جدول", "ابدا", "ابدأ", "اوقف", "وقف", "احجز", "سجل دخول", "ابحث", "دور", "ليش", "لماذا", "كيف",
           "اشرح", "صمم")


@dataclass
class Match:
    kind: str                       # "open_page" | "go_back" | "ask"
    route: str | None = None
    confidence: float = 0.0
    level: int = 1                  # 1 = exact name, 2 = fuzzy / normalised
    choices: list[tuple[str, str, float]] = field(default_factory=list)  # (route, label, score) for "ask"
    said: str = ""                  # the page words as heard
    ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "route": self.route, "confidence": round(self.confidence, 3), "level": self.level,
                "choices": [{"route": r, "label": lb, "score": round(s, 3)} for r, lb, s in self.choices],
                "said": self.said, "ms": round(self.ms, 2)}


@lru_cache(maxsize=1)
def _names() -> tuple[tuple[str, str, tuple[tuple[str, ...], ...]], ...]:
    """(route, label, names as token tuples) for every page; built once from the menu, the aliases and Arabic."""
    out = []
    for route, label, aliases in intents.PAGES:
        names = {tuple(tokens(a)) for a in (*aliases, label, route.replace("-", " "))}
        names |= {tuple(tokens(a)) for a in ARABIC.get(route, ())}
        out.append((route, label, tuple(n for n in names if n)))
    return tuple(out)


@lru_cache(maxsize=1)
def _titles() -> dict[str, str]:
    """Spoken menu title (fillers removed) -> route."""
    from . import nav_registry

    out: dict[str, str] = {}
    for r, title, _g in nav_registry.menu():
        words = [w for w in tokens(nav_registry.spoken_title(title)) if w not in FILLER]
        out.setdefault(" ".join(words), r)
    return out


def labels() -> dict[str, str]:
    return {r: lb for r, lb, _n in _names()}


def arabic_label(route: str) -> str | None:
    names = ARABIC.get(route)
    return names[0] if names else None


def _score(said: list[str], name: tuple[str, ...]) -> float:
    """How well the page words heard match one name of a page (0..1). Every word of the name must be found, in any
    order; extra words heard lower the score a little."""
    if not said or not name:
        return 0.0
    if tuple(said) == name:
        return 1.0
    used: set[int] = set()
    total = 0.0
    for w in name:
        best, at = 0.0, -1
        for i, s in enumerate(said):
            if i in used:
                continue
            r = _ratio(s, w)
            if r > best:
                best, at = r, i
        if at >= 0 and best >= 0.6:
            used.add(at)
        total += best
    covered = total / len(name)
    extra = len(said) - len(used)
    # a one-word name ("reports") against a longer phrase must not win over a name that covers the phrase
    return max(0.0, covered - 0.07 * extra - (0.04 if len(name) == 1 and len(said) > 1 else 0.0))


def _strip_lead(toks: list[str], wake_names: tuple[str, ...]) -> list[str]:
    """Drop a call of the agent's name at the start (any spelling, also split in two words by the recognizer)."""
    from skyguard_agent.translate import name_sound

    sounds = {name_sound(n) for n in wake_names if n}
    sounds.discard("")
    if not toks or not sounds:
        return toks
    if toks[0] in ("يا", "هي", "hey", "ok", "okay", "hi"):
        toks = toks[1:]
    for size in (2, 1):
        if len(toks) <= size:
            continue
        heard = name_sound("".join(toks[:size]))
        for s in sounds:
            limit = 1 if len(s) <= 3 else 2
            if heard and _lev(heard, s) <= limit and abs(len(heard) - len(s)) <= 2:
                return toks[size:]
    return toks


def _verb_at(toks: list[str]) -> tuple[int, int] | None:
    """(start, length) of an opening verb within the first three words, or None."""
    for i in range(min(3, len(toks))):
        for v in sorted(VERBS_EN, key=lambda x: -len(x.split())):
            vt = v.split()
            if toks[i:i + len(vt)] == vt:
                return i, len(vt)
        t = toks[i]
        if has_arabic(t):
            if t in VERBS_AR:
                return i, 1
            # "افتح" misheard by one letter ("افتء", "أفتح" is folded already); only for the opening verb
            if len(t) >= 3 and min(_lev(t, "افتح"), _lev(t, "افتحي")) == 1:
                return i, 1
    return None


SOLE_AT = 0.78       # a verb and a single clear candidate: opened
NAMED_ASK_AT = 0.78  # Arabic page name heard without a verb: asked


def route(text: str, wake_names: tuple[str, ...] = (), *, execute_at: float = 0.86, ask_at: float = 0.6,
          margin: float = 0.06) -> Match | None:
    """Level 1/2 match of a navigation sentence, or None when it is not navigation (the caller goes on to the rules
    and the local AI)."""
    t0 = time.perf_counter()
    toks = _strip_lead(tokens(text), tuple(wake_names))
    if not toks:
        return None
    joined = " ".join(toks)

    def done(m: Match) -> Match:
        m.ms = (time.perf_counter() - t0) * 1000
        return m

    if BACK_EN.match(joined) or joined in BACK_AR:
        return done(Match("go_back", confidence=1.0, level=1, said=joined))
    verb0 = _verb_at(toks)
    if verb0 is not None:  # a page whose menu title has a work word ("Application Discovery & Update"), said exactly
        tail = tuple(w for w in toks[verb0[0] + verb0[1]:] if w not in FILLER and _core(w) not in FILLER)
        titled = _titles().get(" ".join(tail))
        if titled:  # the exact menu title wins over another page's alias ("Application Discovery")
            return done(Match("open_page", route=titled, confidence=1.0, level=1, said=" ".join(tail)))
        for r, _label, names in _names():
            if tail and tail in names:
                return done(Match("open_page", route=r, confidence=1.0, level=1, said=" ".join(tail)))
    if WORK_EN.search(joined) or any(w in toks or (len(w) >= 3 and any(t.startswith(w) and len(t) - len(w) <= 2
                                                                         for t in toks)) for w in WORK_AR):
        return None
    verb = _verb_at(toks)
    if verb is not None:
        rest = toks[verb[0] + verb[1]:]
    else:
        rest = toks  # "dashboard", "لوحة التحكم": a page named alone
    said = [w for w in rest if w not in FILLER and _core(w) not in FILLER]
    if not said or len(said) > 7:
        return None
    if any(w.isdigit() for w in said) or set(said) & {"it", "this", "that", "first", "second", "last", "one"}:
        return None  # "open test case 118", "open it": the rules of intents.py
    scored: list[tuple[float, str, str]] = []
    for r, label, names in _names():
        best = max((_score(said, n) for n in names), default=0.0)
        if best > 0:
            scored.append((best, r, label))
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    top, second = scored[0], (scored[1] if len(scored) > 1 else (0.0, "", ""))
    exact = top[0] >= 0.999
    need = execute_at if verb is not None else max(execute_at, 0.95)  # a page named without a verb: near exact only
    if top[0] >= need and (exact or top[0] - second[0] >= margin):
        return done(Match("open_page", route=top[1], confidence=top[0], level=1 if exact else 2, said=" ".join(said)))
    close = [x for x in scored[:3] if x[0] >= ask_at and top[0] - x[0] <= 0.15]
    if verb is not None and top[0] >= SOLE_AT and len(close) == 1 and top[0] - second[0] >= 0.15:
        # "افتح لوها اتحكم": a verb, and only one page anywhere near what was heard (opening a page is undone by
        # going back, so a clear single candidate is opened instead of asked)
        return done(Match("open_page", route=top[1], confidence=top[0], level=2, said=" ".join(said)))
    if verb is not None and top[0] >= ask_at:
        return done(Match("ask", confidence=top[0], level=2, said=" ".join(said),
                          choices=[(r, lb, s) for s, r, lb in close[:3]]))
    if verb is None and has_arabic(joined) and len(said) <= 4 and top[0] >= NAMED_ASK_AT:
        # Arabic speech recognition often drops the opening verb ("لوها اتحكم"): ask with the page as a button
        # instead of sending a page name to the local AI
        return done(Match("ask", confidence=top[0], level=2, said=" ".join(said),
                          choices=[(r, lb, s) for s, r, lb in close[:3]]))
    return None
