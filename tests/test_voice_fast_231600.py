"""23.16.0 Hybrid Fast Voice Command Engine.

* every route of the navigation menu (web/js/app.js) can be opened by voice, in English and in Arabic, without a
  hand-written list ("open scheduled runs" was missing before)
* the 49 sentences of the voice regression dataset (tests/voice_dataset) go where they should: navigation is matched
  locally (level 1/2), real requests go on to the rules and the local AI (level 3)
* a navigation command never calls the local AI, in English or in Arabic (the 23.15 path made up to 4 calls of up to
  60 s each for one Arabic command), and the reply carries a timing breakdown
* the sentence from the screenshot ("جاهب تان افتا الالانات", stuck on "Understanding...") answers at once: the page,
  or a question with the likely pages as buttons
* the speech server encodes the audio once per command (detect + transcribe used to encode it twice)
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from qa_platform.voice import fast_router, intents, nav_registry

DATASET = json.loads((Path(__file__).resolve().parent / "voice_dataset" / "voice_commands.json").read_text(encoding="utf-8"))
CASES = DATASET["cases"]


def _got(m):
    if m is None:
        return "none"
    if m.kind == "open_page":
        return m.route
    if m.kind == "go_back":
        return "go_back"
    return "ask:" + ",".join(r for r, _, _ in m.choices)


def test_every_menu_route_is_a_voice_page():
    menu = nav_registry.menu()
    assert len(menu) >= 50, menu
    routes = {r for r, _t, _g in menu}
    page_routes = {p[0] for p in intents.PAGES}
    assert "scheduled-runs" in routes and "scheduled-runs" in page_routes
    missing = sorted(routes - page_routes)
    assert not missing, missing
    for route, title, _g in menu:
        m = fast_router.route("open " + nav_registry.spoken_title(title))
        assert m is not None and m.kind == "open_page" and m.route == route, (title, _got(m))


def test_every_menu_route_has_an_arabic_name():
    routes = {r for r, _t, _g in nav_registry.menu()}
    assert not sorted(routes - set(nav_registry.ARABIC))
    for route, names in nav_registry.ARABIC.items():
        if route not in routes:
            continue
        m = fast_router.route("افتح " + names[0])
        assert m is not None and m.route == route, (route, names[0], _got(m))


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_regression_dataset(case):
    m = fast_router.route(case["text"], ("Captain",))
    got = _got(m)
    want = case.get("route") or case.get("command") or "level3"
    if want == "level3":
        assert m is None, got                       # left to the rules and the local AI
        return
    if case.get("ask_ok") and got.startswith("ask:"):
        assert want in got.split(":")[1].split(","), got
        return
    if m is None and case["lang"] == "en":          # English the rules already understand
        i = intents.parse(case["text"])
        assert i and ((i.command == "open_page" and i.params.get("route") == want) or i.command == want), (got, i)
        return
    assert got == want, (got, m and m.as_dict())


def test_matching_is_fast():
    fast_router.route("open dashboard")  # builds the name table once
    t = time.perf_counter()
    for c in CASES:
        fast_router.route(c["text"], ("Captain",))
    per = (time.perf_counter() - t) * 1000 / len(CASES)
    assert per < 20, f"{per:.1f} ms per command"


def test_arabic_normalization():
    n = fast_router.normalize
    assert n("إِفْتَحْ") == n("افتح")
    assert n("لوحة") == n("لوحه")
    assert n("الأمان") == n("الامان")
    assert n("١٢٣") == n("123")


@pytest.fixture()
def counted_ai(rt, monkeypatch):
    """The local AI, replaced by one that counts its calls (and would take 2 s each)."""
    calls = []
    ai = rt.voice.ai

    def chat(messages, **kw):
        calls.append("chat")
        return "ok"

    def complete_json(system, user, model, **kw):
        calls.append("json")
        raise RuntimeError("no model in tests")

    monkeypatch.setattr(ai, "config", lambda: {**ai.__class__.config(ai), "base_url": "http://127.0.0.1:9"})
    monkeypatch.setattr(ai, "chat", chat)
    monkeypatch.setattr(ai, "complete_json", complete_json)
    return calls


@pytest.mark.parametrize("said,route", [
    ("open scheduled runs", "scheduled-runs"),
    ("captain open agent workflow", "workflow"),
    ("افتح الإشعارات", "notifications"),
    ("كابتن افتح سير عمل الوكلاء", "workflow"),
    ("افتح لوحة التحكم", "dashboard"),
    ("open الاشعارات", "notifications"),          # mixed English and Arabic
])
def test_navigation_never_calls_the_local_ai(rt, counted_ai, said, route):
    r = rt.voice.handle(said, conversation_id="t-nav", source="voice")
    assert counted_ai == [], counted_ai
    assert r.get("command") == "open_page" and str(r.get("navigate") or "").startswith(f"#/{route}"), r
    t = r["timings"]
    assert t["llm_calls"] == 0 and t["level"] in (1, 2) and t["server_ms"] < 2000, t
    if any("؀" <= ch <= "ۿ" for ch in said):
        assert any("؀" <= ch <= "ۿ" for ch in r.get("say", "")), r.get("say")   # answered in Arabic


def test_the_screenshot_sentence_answers_at_once(rt, counted_ai):
    r = rt.voice.handle("جاهب تان افتا الالانات", conversation_id="t-hd", source="voice")
    assert counted_ai == []
    assert r["timings"]["llm_calls"] == 0
    routes = [c["route"] for c in r.get("choices") or []]
    assert "notifications" in routes or "notifications" in json.dumps(r), r


def test_interpret_reports_the_level(rt):
    out = rt.voice.interpret("open scheduled runs")
    assert out.get("level") in (1, 2) and out.get("uses_local_ai") is False, out


def test_whisper_server_encodes_once():
    src = (Path(__file__).resolve().parents[1] / "qa_platform" / "voice" / "whisper_server.py").read_text(encoding="utf-8")
    assert "encode_once" in src and "detect_language(encoded" in src
    assert "MAX_NEW_TOKENS" in src and "_speech_only" in src


def test_whisper_engine_on_real_audio_if_available():
    """Runs only where the multilingual model and faster-whisper are installed (the benchmark machine)."""
    import os
    model = os.environ.get("SKYGUARD_FW_MODEL", "/tmp/claude-0/models/faster-whisper-small")
    if not Path(model, "model.bin").exists():
        pytest.skip("no Faster-Whisper model here")
    pytest.importorskip("faster_whisper")
    from qa_platform.voice import whisper_server as ws
    eng = ws.Engine(model, device="cpu", compute_type="int8", threads=0, language="auto", beam_size=2)
    eng.load()
    assert eng.model is not None, eng.error
    calls = {"n": 0}
    real = eng.model.encode

    def counting(*a, **k):
        calls["n"] += 1
        return real(*a, **k)

    eng.model.encode = counting
    out = eng.run(ws._tone(1.0), None, None)
    assert calls["n"] <= 1, calls
    assert "timings" in out and out["timings"]["total_ms"] > 0
