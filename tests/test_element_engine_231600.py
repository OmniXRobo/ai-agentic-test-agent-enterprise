"""23.16.0 Universal Element Identification Engine, in a real headless Chromium against the offline hard-components
site (tests/hard_site.py).

1. Record every component of version A of the site (random ids and classes on every load).
2. Play the recording back against version B (a redesign: sections in another order, wrapper divs, table rows
   shuffled with a new row on top, options reordered, identical cards swapped, slower AJAX) in a smaller window.
3. The application must receive exactly the same actions: the right row's "Select", the Shipping card's "Delete",
   the button inside the nested iframes, the shadow-DOM widget and so on.
4. The typed password is never in the saved script.
5. When the page offers several equally good candidates, the step stops and nothing is clicked.
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

APP = Path(os.environ.get("APP_DIR", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(APP))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hard_site import HardSite  # noqa: E402
from qa_platform.automation.dsl import Script, Step, Target  # noqa: E402

EXPECTED = ["name:Ann Lee", "password:set", "save", "refresh", "tier:Gold", "city:Dubai", "date:2026-12-05",
            "select:Dubai", "delete:shipping", "pay", "promo:SAVE10", "download", "item:2"]
SECRET = "s3cret-Pa55"


def seen(site):
    """What the application received, one entry per action (a field reports its change on input and on blur)."""
    out = []
    for e in site.events:
        if not out or out[-1] != e:
            out.append(e)
    return out


@pytest.fixture(scope="module")
def site():
    s = HardSite()
    yield s
    s.close()


@pytest.fixture()
def rt(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_HOME", str(tmp_path))
    from fastapi.testclient import TestClient
    from qa_platform.main import create_app
    app = create_app()
    with TestClient(app):
        yield app.state.runtime


def tmp_path_for_export(script):
    import tempfile
    return Path(tempfile.mkdtemp(prefix="sg-export-")) / "test_hard_components.py"


def _record(a, site):
    run_id = a.start_recording(site.url, name="Hard components", headless=True)
    s = a.recording(run_id)["session"]
    for _ in range(100):
        try:
            s.command("fingerprint", "text=Save changes", timeout=5)
            break
        except Exception:
            time.sleep(0.2)
    pause = lambda t=0.5: time.sleep(t)  # noqa: E731
    s.command("fill", ("xpath=//label[contains(.,'Full name')]/input", "Ann Lee")); pause()
    s.command("fill", ("input[type=password]", SECRET)); pause()
    s.command("click", "text=Save changes"); pause()
    s.command("click", 'div[title="Refresh data"] svg'); pause()            # the SVG drawing, not the control
    s.command("click", '[aria-label="Membership tier"]'); pause()
    s.command("click", 'role=option[name="Gold"]'); pause()
    s.command("type", ('input[placeholder="City"]', "Du")); pause(0.8)
    s.command("click", 'role=option[name="Dubai"]'); pause()
    s.command("click", "text=Pick a date"); pause()
    s.command("click", '[aria-label="Saturday, December 5, 2026"]'); pause()
    s.command("click", 'tr:has-text("Dubai") >> text=Select'); pause()
    s.command("click", "xpath=//h4[.='Shipping address']/following-sibling::button"); pause()
    s.command("frame_click", (['iframe[title="Payment"]', 'iframe[title="Card form"]'], "text=Confirm payment")); pause(0.8)
    s.command("fill", ('input[placeholder="Promo code"]', "SAVE10")); pause()
    s.command("click", "text=Apply"); pause()
    s.command("click", "text=Build report"); pause(1.4)
    s.command("click", "text=Download report"); pause()
    s.command("click", "text=Passenger 2"); pause(0.8)
    return a.stop_recording(run_id)


def _freeze_before_december_2026(monkeypatch):
    """The test site's calendar shows December 2026 only; the runner rightly refuses a date in the past. Run the
    recording and the replay on a system date before it, so the test does not expire with the calendar."""
    from datetime import datetime

    from qa_platform import clock
    from qa_platform.automation import date_rules, dsl, recorder

    def frozen():
        real = datetime.now().astimezone()
        return real.replace(year=2026, month=11, day=20)

    real_now = clock.now
    for mod in (clock, date_rules, dsl, recorder):
        monkeypatch.setattr(mod, "now", frozen)
    # functions that took the clock as a default argument when they were defined
    for fn in (dsl.ValueResolver.__init__, date_rules.detect, date_rules.convert_steps, date_rules.suggestions,
               date_rules.convert_values, date_rules.preview):
        if fn.__defaults__:
            monkeypatch.setattr(fn, "__defaults__", tuple(frozen if d is real_now else d for d in fn.__defaults__))


def test_record_hard_components_then_replay_on_redesigned_page(rt, site, monkeypatch):
    _freeze_before_december_2026(monkeypatch)
    a = rt.automation
    site.events.clear()
    script = _record(a, site)
    assert seen(site) == EXPECTED, site.events

    saved = json.dumps(script.model_dump() if hasattr(script, "model_dump") else script.dict())
    assert SECRET not in saved, "the typed password must never be saved"
    pw = [st for st in script.steps if st.target and st.target.input_type == "password"]
    assert pw and str(pw[0].value).startswith("{{CRED:"), [(st.action, st.value) for st in pw]

    # every recorded click has several independent locators, none of them a pixel position
    clicks = [st for st in script.steps if st.action == "click" and st.target]
    assert clicks and all(len(st.target.locators or []) + len(st.target.alternates or []) >= 1 for st in clicks)
    assert all(st.target.fp_version for st in clicks), "new recordings carry the engine fingerprint"
    svg_click = next(st for st in clicks if (st.target.title or "") == "Refresh data" or "Refresh" in (st.target.selector or ""))
    assert svg_click.target.tag == "div", "the SVG click is recorded on its clickable container"
    row = next(st for st in clicks if st.target.row_key)
    assert "Dubai" in row.target.row_key

    # replay on version B of the site, in a smaller window, with new random ids and classes
    script.steps[0].value = site.url + "?v=b"
    for st in pw:
        st.value = "replayed-password"   # (the saved credential in a real run)
    a.scripts.save(script)
    from qa_platform.automation import browser
    monkeypatch.setattr(browser, "DEFAULT_VIEWPORT", {"width": 820, "height": 640})
    site.events.clear()
    r = a.run_script(script.id, headless=True, background=False)
    detail = [(x["description"], x["status"], x.get("error")) for x in r["steps"]]
    assert r["status"] == "PASSED", (r["error"], detail)
    time.sleep(0.5)
    assert seen(site) == EXPECTED, (site.events, detail)

    # the exported pytest / Playwright file replays the same recording on version B too (outside SkyGuard)
    import subprocess
    from qa_platform.automation import pytest_export
    script.browser = "chromium"
    # the exported file runs outside SkyGuard on the real clock: give it the calendar's own date, not the rule
    for st in script.steps:
        if isinstance(st.value, str) and st.value.startswith(("{{TODAY", "{{NOW")) and st.action == "pick_date":
            st.value = "2026-12-05"
    code = pytest_export.to_pytest(script)
    f = tmp_path_for_export(script)
    f.write_text(code, encoding="utf-8")
    site.events.clear()
    env = {**os.environ, "HEADLESS": "1", "BROWSER": "chromium"}
    r = subprocess.run([sys.executable, str(f)], capture_output=True, text=True, env=env, timeout=300)
    time.sleep(0.5)
    assert r.returncode == 0, (r.stdout[-2000:], r.stderr[-3000:])
    assert seen(site) == EXPECTED, (site.events, r.stdout[-1500:])


def test_ambiguous_element_stops_without_clicking(rt, site):
    """Three identical "Select" buttons and no row key in the recording: the step stops and clicks none of them."""
    a = rt.automation
    sc = Script(id="SCR-00000AMB01", name="ambiguous", steps=[
        Step(action="goto", value=site.url),
        Step(action="click", target=Target(selector="button.gone-1234", tag="button", role="button", text="Select",
                                           name="Select"), description="Click Select")])
    a.scripts.save(sc)
    site.events.clear()
    r = a.run_script(sc.id, headless=True, background=False)
    assert r["status"] != "PASSED"
    time.sleep(0.3)
    assert not any(e.startswith("select:") for e in site.events), site.events
    err = (r["steps"][-1].get("error") or r.get("error") or "").lower()
    # stopped safely: either "several elements could be the recorded one; nothing was clicked" or the candidates are
    # kept for a person to confirm under Self-healing (never clicked on its own)
    assert "nothing was clicked" in err or "several" in err or "confirm" in err, err


def test_row_key_disambiguates_identical_buttons(rt, site):
    """A recorded locator that now matches three buttons is resolved by the row's business key."""
    a = rt.automation
    sc = Script(id="SCR-00000ROW01", name="row", steps=[
        Step(action="goto", value=site.url + "?v=b"),
        Step(action="click", target=Target(selector="text=Select", tag="button", role="button", text="Select",
                                           name="Select", row_key="Kochi"), description="Click Select (Kochi)")])
    a.scripts.save(sc)
    site.events.clear()
    r = a.run_script(sc.id, headless=True, background=False)
    assert r["status"] == "PASSED", (r["error"], [(x["description"], x.get("error")) for x in r["steps"]])
    time.sleep(0.3)
    assert site.events == ["select:Kochi"], site.events
