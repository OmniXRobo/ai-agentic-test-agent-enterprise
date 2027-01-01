"""23.18.0 Requirement-Driven QA and Guided Browser Testing & Playwright Recorder, end to end.

TFS is the in-memory Azure DevOps double of fake_ado.py (real REST calls through the TFS client, nothing patched in
the engine). The guided recording drives a real Chromium through Playwright against a small local web page: no
recording or execution is simulated.
"""

from __future__ import annotations

import functools
import socket
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from qa_platform.config import Paths
from qa_platform.credentials import MemoryBackend
from qa_platform.main import create_app
from qa_platform.voice import mission_plan
from tests.fake_ado import PAT, FakeAzureDevOps

CR = {"System.Title": "Add department to employee registration", "System.WorkItemType": "Change Request",
      "System.State": "Active", "System.IterationPath": "Shop\\Sprint 4", "Microsoft.VSTS.Common.Priority": 1,
      "System.Description": (
          "<p>Business justification: HR needs reports per department.</p>"
          "<p>Existing functionality: Employees are registered with name and email.</p>"
          "<p>Proposed functionality:</p><ul><li>The Registration form has a mandatory Department dropdown</li>"
          "<li>The employee list can be filtered by department</li></ul>"
          "<p>Changed modules: Employee Registration, Employee Search</p><p>Impacted workflows: Approval workflow</p>"
          "<p>Database changes: new column department_id in employees</p>"
          "<p>API changes: POST /api/employees accepts departmentId</p>")}
CR_MANUAL = {"System.Title": "Welcome email for new employees", "System.WorkItemType": "Change Request",
             "System.State": "Active", "System.IterationPath": "Shop\\Sprint 4", "Microsoft.VSTS.Common.Priority": 2,
             "System.Description": "<p>Proposed functionality:</p><ul><li>A welcome email is received in the new "
                                   "employee's inbox after registration</li></ul><p>Changed modules: Employee Registration</p>"}
BUG = {"System.Title": "Save fails when email has a plus sign", "System.WorkItemType": "Bug", "System.State": "Active",
       "System.IterationPath": "Shop\\Sprint 4", "Microsoft.VSTS.Common.Severity": "2 - High",
       "Microsoft.VSTS.Common.Priority": 1, "_comments": ["Fixed the email regex in build 1.4.3"],
       "Microsoft.VSTS.TCM.ReproSteps": (
           "<ol><li>Open the Registration page</li><li>Enter Name 'Ann'</li><li>Enter Email 'ann+1@example.test'</li>"
           "<li>Click Save</li></ol><p>Expected result: The employee is saved and a success message is shown</p>"
           "<p>Actual result: An error 'Invalid email' is shown</p><p>Environment: QA, build 1.4.2</p>")}

PAGE = """<!doctype html><html><head><title>Employees</title></head><body>
<h1>Employee registration</h1>
<form id="f" novalidate>
<label>Name <input name="name" id="name"></label>
<label>Email <input name="email" id="email" type="email"></label>
<label>Password <input name="password" id="password" type="password"></label>
<label>Department <select id="dept" name="dept"><option value="">--</option><option>HR</option><option>Finance</option></select></label>
<button type="submit" id="save">Save</button>
</form>
<div id="msg" role="status"></div><div id="err" class="error" style="display:none"></div>
<script>
document.getElementById('f').addEventListener('submit', (e) => { e.preventDefault();
  const em = document.getElementById('email').value; const err = document.getElementById('err');
  if (!em.includes('@')) { err.style.display='block'; err.textContent='Enter a valid email'; console.error('validation failed'); fetch('/missing.json'); return; }
  err.style.display='none'; document.getElementById('msg').textContent='Employee saved';
});
</script></body></html>"""


@pytest.fixture()
def env(tmp_path):
    ado = FakeAzureDevOps(severity=True, hierarchy=True)
    ado.extra_types = ["Change Request"]
    ado.items[501] = dict(CR)
    ado.items[502] = dict(CR_MANUAL)
    ado.items[601] = dict(BUG)
    ado.relations[601] = [("System.LinkTypes.Related", 201)]
    app = create_app(Paths(tmp_path / "data").ensure(), secret_backend=MemoryBackend(), tfs_transport=ado.transport())
    with TestClient(app) as c:
        r = c.put("/api/tfs/profiles/online", json={"url": "https://dev.azure.com/acme", "project": "Shop", "pat": PAT,
                                                    "make_active": True})
        assert r.status_code == 200, r.text
        yield c, app.state.runtime, ado


def test_story_change_request_and_defect_are_analysed_by_kind(env):
    c, rt, ado = env
    story = c.get("/api/reqqa/requirements/201").json()
    assert story["requirement"]["kind"] == "story" and story["requirement"]["criteria"]
    cr = c.get("/api/reqqa/requirements/501").json()
    req = cr["requirement"]
    assert req["kind"] == "cr" and req["ref"] == "CR501"
    assert [x["text"] for x in req["criteria"]] == ["The Registration form has a mandatory Department dropdown",
                                                  "The employee list can be filtered by department"]
    cats = {x["category"] for x in cr["cases"]}
    assert {"new_functionality", "negative", "regression", "api", "database"} <= cats  # impact drives the cases
    assert any("Employee Search" in str(v) or "Approval workflow" in str(v) for v in cr["impact"].values())
    keys = {t["key"]: t["reason"] for t in cr["testing_types"]}
    assert "api" in keys and "database" in keys and "regression" in keys and all(keys.values())
    assert "performance" not in keys  # only the types the requirement calls for
    bug = c.get("/api/reqqa/requirements/601").json()
    d = bug["requirement"]
    assert d["kind"] == "defect" and d["defect"]["expected"].startswith("The employee is saved")
    assert "Invalid email" in d["defect"]["actual"] and d["defect"]["environment"].startswith("QA")
    assert any("regex" in (x.get("text") if isinstance(x, dict) else x) for x in d["defect"]["developer_comments"])
    assert d["defect"]["steps_to_reproduce"][0] == "Open the Registration page"
    assert [x["id"] for x in d["defect"]["related_requirements"]] == [201]
    assert {x["category"] for x in bug["cases"]} >= {"reproduction", "fix_verification", "regression"}
    # synthetic data only, credentials by reference
    for case in cr["cases"] + bug["cases"]:
        assert case["data"].get("synthetic") is True
        assert "password" not in str(case["data"]).lower() or "{{CRED:" in str(case["data"])
    manual = c.get("/api/reqqa/requirements/502").json()
    assert all(x["automation_status"] == "manual" and x["not_automatable_reason"] for x in manual["cases"]
               if x["category"] in ("new_functionality", "positive"))


def test_strategy_plan_suites_cases_coverage_and_no_duplicates(env):
    c, rt, ado = env
    ids = [201, 501, 601]
    st = c.post("/api/reqqa/strategy", json={"ids": ids, "scope": "sprint", "label": "Sprint 4"}).json()["strategy"]
    for section in ("objectives", "scope", "out_of_scope", "approach", "testing_types", "environments", "browsers",
                    "test_data", "automation", "regression", "risks", "entry_criteria", "exit_criteria",
                    "defect_management", "roles", "execution"):
        assert st.get(section), section
    assert "<h2" in st["html"] and c.get(f"/api/reqqa/strategy/{st['id']}?format=html").status_code == 200
    p = c.post("/api/reqqa/plan", json={"ids": ids, "plan_name": "Shop - Sprint 4 - Requirement QA",
                                        "iteration": "Shop\\Sprint 4", "strategy_id": st["id"]}).json()
    names = [s["name"] for s in p["suites"]]
    assert "Negative Testing Suite" in names and "CR501 Regression Suite" in names and "BUG601 - Fix Verification" in names
    assert "Test strategy" in ado.plans[p["plan_id"]].get("description", "") or ado.plans[p["plan_id"]].get("description")
    first = c.post("/api/reqqa/save-cases", json={"ids": ids, "plan_id": p["plan_id"]}).json()
    assert first["created"] and not first["failed"]
    tc = first["created"][0]["id"]
    rels = ado.relations.get(tc) or []
    assert any(r[0] == "Microsoft.VSTS.Common.TestedBy-Reverse" for r in rels)
    assert "SkyGuard" in ado.items[tc]["System.Tags"]
    again = c.post("/api/reqqa/save-cases", json={"ids": ids, "plan_id": p["plan_id"]}).json()
    assert again["created"] == []  # no duplicate work items
    # a second plan request reuses the plan and its suites
    p2 = c.post("/api/reqqa/plan", json={"ids": ids, "plan_name": "Shop - Sprint 4 - Requirement QA",
                                         "iteration": "Shop\\Sprint 4"}).json()
    assert p2["plan_id"] == p["plan_id"] and not p2["created"] and not any(s.get("created") for s in p2["suites"])
    cov = c.get("/api/reqqa/coverage?ids=201,501,601").json()
    t = cov["totals"]
    assert t["criteria"] > 0 and t["coverage"] == 100.0 and t["covered_requirements"] == 3
    assert t["automated"] == 0 and t["not_run"] == t["test_cases"]  # nothing is claimed as automated or executed
    assert "not the number of generated test cases" in cov["note"]
    # defects are verified from results, never closed
    v = c.post("/api/reqqa/verify-defects", json={"ids": ids}).json()["results"]
    assert v[0]["ref"] == "BUG601" and v[0]["verdict"] == "not_verified"
    assert ado.items[601]["System.State"] == "Active"
    # a failure becomes a draft bug waiting for approval, not a TFS bug
    fix = next(x for x in c.get("/api/reqqa/requirements/601").json()["cases"] if x["category"] == "fix_verification")
    before = {i for i, f in ado.items.items() if f.get("System.WorkItemType") == "Bug"}
    d = c.post(f"/api/reqqa/cases/{fix['id']}/draft-bug", json={"actual": "The error Invalid email is still shown"}).json()["draft"]
    assert d["status"] in ("draft", "needs_review") and not d.get("tfs_id")
    assert {i for i, f in ado.items.items() if f.get("System.WorkItemType") == "Bug"} == before


def test_voice_instruction_runs_the_requirement_workflow(env):
    c, rt, ado = env
    text = ("Analyse change request 501, change request 502 and defect 601, create the test strategy, the test plan, "
            "suites and test cases in TFS, identify the test cases that cannot be automated for guided browser testing, "
            "and link all results to the work items with the coverage.")
    kinds = mission_plan.detect_kinds(text)
    assert kinds == ["work_items", "analysis", "strategy", "test_plan", "test_cases", "guided_testing", "traceability"]
    r = c.post("/api/voice/commands", json={"text": text, "conversation_id": "conv-reqqa-0001", "source": "typed"}).json()
    m = r["mission"]
    assert m["status"] == "awaiting_approval" and m["gates"] == ["tfs_write"]
    assert not any(f.get("System.WorkItemType") == "Test Case" and i >= 2000 for i, f in ado.items.items())
    c.post(f"/api/voice/missions/{m['id']}/approve")
    end = time.time() + 60
    while time.time() < end:
        m = c.get(f"/api/voice/missions/{m['id']}").json()["mission"]
        if m["status"] not in ("running", "awaiting_approval"):
            break
        time.sleep(0.05)
    st = {s["kind"]: s for s in m["steps"]}
    assert st["work_items"]["result"]["items"] and {i["id"] for i in st["work_items"]["result"]["items"]} == {501, 502, 601}
    assert st["analysis"]["status"] == "completed" and st["strategy"]["status"] == "completed"
    assert st["test_plan"]["status"] == "completed" and "CR501" in st["test_plan"]["output"]
    assert st["save_cases"]["status"] == "completed" and st["save_cases"]["result"]["created"] > 0
    # CR 502 needs a person: the plan waits for the tester, it does not pretend to have tested it
    assert st["guided_testing"]["status"] == "needs_you" and "cannot be automated" in st["guided_testing"]["output"]
    assert st["guided_testing"]["link"].startswith("#/guided-testing?ids=")
    assert st["traceability"]["status"] == "completed" and "Requirement coverage is" in st["traceability"]["output"]
    assert "Their TFS state is not changed" in st["traceability"]["output"]
    assert ado.items[601]["System.State"] == "Active"


def test_existing_orchestrator_instruction_plan_is_unchanged():
    full = ("Please check TFS for the user stories ready for testing in the current sprint. Create the test plan, test "
            "suites, test cases and test data, then generate the Playwright automation scripts from the test cases and "
            "run them. Prepare draft bugs for my approval. Finally generate the report and email it to me.")
    assert mission_plan.detect_kinds(full) == ["tfs_ready_stories", "test_plan", "test_cases", "test_data",
                                               "automation", "run_tests", "defects", "report", "email"]


@pytest.fixture()
def site(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    (root / "employee.html").write_text(PAGE, encoding="utf-8")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(root))
    handler.log_message = lambda *a: None  # type: ignore[attr-defined]
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}/employee.html"
    srv.shutdown()


def test_guided_recording_in_a_real_browser_becomes_a_linked_playwright_test(env, site):
    pytest.importorskip("playwright.sync_api")
    c, rt, ado = env
    rt.settings.update({"playback": {"visual_delay_ms": 0, "headless": True}})
    case = c.get("/api/reqqa/requirements/501").json()["cases"][0]
    r = c.post("/api/reqqa/guided", json={"requirement_id": 501, "case_id": case["id"], "start_url": site, "headless": True})
    assert r.status_code == 202, r.text
    g = r.json()["guided"]
    sid = g["id"]
    sess = rt.automation.recording(g["run_id"])["session"]
    for _ in range(150):
        try:
            sess.command("eval", "1", timeout=5)
            break
        except Exception:  # noqa: BLE001 - the browser is still starting
            time.sleep(0.2)
    time.sleep(0.5)
    for cmd, arg, wait in (("fill", ("#name", "Ann"), 0.4), ("fill", ("#email", "ann"), 0.4),
                           ("fill", ("#password", "S3cret!"), 0.4), ("select", ("#dept", "HR"), 0.4),
                           ("click", "#save", 1.0), ("fill", ("#email", "ann@example.test"), 0.4),
                           ("click", "#save", 1.0)):
        sess.command(cmd, arg)
        time.sleep(wait)
    live = c.get(f"/api/reqqa/guided/{sid}").json()["guided"]["live"]
    assert live["active"] and live["steps"] >= 7 and live["screenshots"] >= 7  # real status, from the session
    g = c.post(f"/api/reqqa/guided/{sid}/stop", json={"validate": False}).json()["guided"]
    assert g["status"] == "review" and g["script_id"]
    steps = [s for s in g["steps"] if not s["wait"]]
    assert [s["number"] for s in steps] == list(range(1, len(steps) + 1))
    assert all(s["before"] or s["after"] for s in steps)
    pw_step = next(s for s in steps if "assword" in s["action"])
    assert pw_step["value"] == "(saved credential)"
    assert any("Enter a valid email" in o for s in steps for o in s["observed"])
    assert any("validation failed" in x for s in steps for x in s["console"])
    assert any("404" in x for s in steps for x in s["network"])
    script = c.get(f"/api/reqqa/guided/{sid}/script").text
    assert "S3cret!" not in script and "def test_" in script and "page." in script
    folder = Path(g["folder"])
    assert not any(b"S3cret!" in p.read_bytes() for p in folder.rglob("*") if p.is_file())
    # the script needs the password from Application Credentials to play back
    app_name = rt.automation.scripts.get(g["script_id"]).application
    rt.automation.creds.save(app_name, "user", "ann", "S3cret!", None)
    v = c.post(f"/api/reqqa/guided/{sid}/validate").json()["guided"]["validation"]
    assert v["status"] == "PASSED", v
    # expected results are confirmed by the tester, not assumed
    r = c.post(f"/api/reqqa/guided/{sid}/approve", json={})
    assert r.status_code == 422 and r.json()["error_code"] == "GUIDED_EXPECTED_MISSING"
    edits = [{"index": s["index"], "expected": s["expected"] or "The value is accepted", "status": "passed"} for s in steps]
    assert c.put(f"/api/reqqa/guided/{sid}/steps", json={"steps": edits}).status_code == 200
    # a failed step becomes a draft bug with its evidence
    fail = c.post(f"/api/reqqa/guided/{sid}/steps/{steps[4]['index']}/fail",
                  json={"actual": "The message does not say which field is wrong"}).json()
    assert fail["draft"]["id"] and any(e.get("kind") == "screenshot" for e in fail["draft"].get("evidence") or [])
    g = c.post(f"/api/reqqa/guided/{sid}/approve", json={"title": "CR501 department registration (guided)"}).json()["guided"]
    assert g["status"] == "approved" and g["test_case_id"]
    tc = g["test_case_id"]
    assert ("Microsoft.VSTS.Common.TestedBy-Reverse", 501) in [(r[0], r[1]) for r in ado.relations.get(tc) or []] or \
        any(r[0] == "Microsoft.VSTS.Common.TestedBy-Reverse" for r in ado.relations.get(tc) or [])
    assert len(ado.attachments) >= len(steps)  # step screenshots, the script and the browser log
    row = c.get("/api/reqqa/coverage?ids=501").json()["rows"][0]
    mine = next(x for x in row["cases"] if x["id"] == tc)
    assert mine["automated"] is True  # validated by playing it back


def test_pages_render_in_a_real_browser(tmp_path):
    """Requirement-Driven QA and Guided Browser Testing pages, served in-process, opened in Chromium."""
    pytest.importorskip("playwright.sync_api")
    import httpx
    import uvicorn
    from playwright.sync_api import sync_playwright

    from qa_platform.auth import COOKIE
    from tests.auth_helper import session_token

    ado = FakeAzureDevOps(severity=True, hierarchy=True)
    ado.extra_types = ["Change Request"]
    ado.items[501] = dict(CR)
    ado.items[601] = dict(BUG)
    app = create_app(Paths(tmp_path / "ui").ensure(), secret_backend=MemoryBackend(), tfs_transport=ado.transport())
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(80):
        try:
            if httpx.get(base + "/api/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.25)
    token = session_token(base)
    api = httpx.Client(base_url=base, headers={"Origin": base, "Sec-Fetch-Site": "same-origin"}, timeout=60,
                       cookies={COOKIE: token})
    assert api.put("/api/tfs/profiles/online", json={"url": "https://dev.azure.com/acme", "project": "Shop", "pat": PAT,
                                                     "make_active": True}).status_code == 200
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            ctx = b.new_context(viewport={"width": 1440, "height": 1000})
            ctx.add_cookies([{"name": COOKIE, "value": token, "url": base + "/"}])
            p = ctx.new_page()
            errors: list[str] = []
            p.on("pageerror", lambda e: errors.append(str(e)))
            p.goto(base + "/#/requirement-qa?ids=501,601")
            p.wait_for_selector("text=CR501", timeout=20000)
            assert p.locator(".nav-link[data-route='requirement-qa']").count() == 1
            assert p.locator(".nav-link[data-route='guided-testing']").count() == 1
            p.get_by_text("Requirements Intelligence Agent").first.wait_for()
            p.locator("[data-tab='strategy']").click()
            p.get_by_role("button", name="Create the test strategy").click()
            p.wait_for_selector(".strategy-doc h2", timeout=20000)
            p.get_by_role("button", name="Create test plan & suites in TFS").click()
            p.wait_for_selector("text=Negative Testing Suite", timeout=20000)
            p.locator("[data-tab='cases']").click()
            p.get_by_role("button", name="Save the test cases in TFS").click()
            p.wait_for_selector("td:has-text('#20')", timeout=20000)
            p.locator("[data-tab='coverage']").click()
            p.wait_for_selector("text=Requirement coverage", timeout=20000)
            assert "100%" in p.locator(".kpis").inner_text()
            p.wait_for_selector("text=Defect verification")
            p.goto(base + "/#/guided-testing?ids=501")
            p.wait_for_selector("text=Record a guided test", timeout=20000)
            assert p.locator("select[name='case'] option").count() > 1
            assert not errors, errors
            b.close()
    finally:
        api.close()
        server.should_exit = True
        th.join(10)
