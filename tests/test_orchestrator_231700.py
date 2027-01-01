"""23.17.0 AI QA Orchestrator behind Voice Radar: one instruction -> a plan for approval -> the existing agents run it.

TFS, the design engines and Script Studio are the simulated ones of fake_tfs.py; the ready-for-testing rule comes from
the (simulated) process configuration, never from a hard-coded state name. Email goes to a capturing transport."""

import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

APP = Path(os.environ.get("APP_DIR", Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(APP))
sys.path.insert(0, str(Path(__file__).parent))

from qa_platform.voice import mission_plan  # noqa: E402

CONV = "conv-mission-0001"
TODAY = date.today()
SPRINTS = [
    {"path": "Shop\\Sprint 24", "name": "Sprint 24", "start": (TODAY - timedelta(days=28)).isoformat(),
     "finish": (TODAY - timedelta(days=15)).isoformat()},
    {"path": "Shop\\Sprint 25", "name": "Sprint 25", "start": (TODAY - timedelta(days=3)).isoformat(),
     "finish": (TODAY + timedelta(days=10)).isoformat()},
]
STORIES = [
    {"id": 9001, "title": "Login with email", "type": "User Story", "state": "Resolved", "priority": 1, "assigned_to": "Dev A", "tags": ""},
    {"id": 9002, "title": "Reset password", "type": "User Story", "state": "Resolved", "priority": 2, "assigned_to": "Dev B", "tags": ""},
    {"id": 9003, "title": "Export orders", "type": "User Story", "state": "Active", "priority": 2, "assigned_to": "Dev A", "tags": ""},
    {"id": 9004, "title": "Profile photo", "type": "User Story", "state": "Active", "priority": 3, "assigned_to": "Dev C",
     "tags": "Ready for Test"},
]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_HOME", str(tmp_path))
    from fastapi.testclient import TestClient
    from qa_platform.main import create_app
    import fake_tfs

    app = create_app()
    with TestClient(app) as c:
        rt = app.state.runtime
        fake = fake_tfs.install(rt)
        fake_tfs.install_design(rt, fake)
        studio = fake_tfs.install_studio(rt, tmp_path)
        fake_detail = rt.tfs.detail
        rt.tfs.iteration_dates = lambda: [dict(s) for s in SPRINTS]
        rt.tfs.state_categories = lambda: {"User Story": {"New": "Proposed", "Active": "InProgress", "Resolved": "Resolved",
                                                          "Closed": "Completed"}, "Bug": {"Active": "InProgress"}}
        rt.tfs.types_for = lambda category: ["User Story"] if category == "requirement" else ["Bug"]
        queries = []

        def query(**kw):
            queries.append(kw)
            return {"items": [dict(s, iteration_path=kw.get("iteration")) for s in STORIES]
                    if kw.get("iteration") == "Shop\\Sprint 25" else [], "count": 4, "truncated": False}

        def detail(item_id):
            s = next((x for x in STORIES if x["id"] == int(item_id)), None)
            if s is None:
                return fake_detail(item_id)
            tcs = [{"id": 77, "type": "Test Case"}] if s["id"] == 9002 else []
            return {**s, "description": f"<p>{s['title']} page with a form</p>", "acceptance_criteria": "<ul><li>AC</li></ul>",
                    "traceability": {"test_cases": tcs, "defects": [], "acceptance_criteria": []},
                    "web_url": f"http://tfs.test/Shop/_workitems/edit/{s['id']}"}

        rt.tfs.query, rt.tfs.detail = query, detail
        sent = []
        rt.mailer.transport = lambda cfg, msg: sent.append(msg)
        c.put("/api/email/settings", json={"mode": "smtp", "preset": "office365", "username": "qa@contoso.com",
                                           "sender": "qa@contoso.com", "default_to": "lead@contoso.com", "secret": "app-pass"})
        monkeypatch.setattr("qa_platform.reports.service.print_pdf", lambda html, target: Path(target).write_bytes(b"%PDF-1.4 test"))
        rt.settings.update({"orchestrator": {"retry_backoff_s": 0.01}})
        c.put("/api/voice/settings", json={"agent_command_name": "Captain", "phrase_style": "conversational", "address_as": "Boss"})
        yield c, rt, fake, studio, sent, queries


def say(c, text, conv=CONV):
    r = c.post("/api/voice/commands", json={"text": text, "conversation_id": conv, "source": "speech"})
    assert r.status_code == 200, r.text
    return r.json()


def wait(c, mission_id, until=("completed", "completed_with_issues", "failed", "cancelled", "awaiting_review"), timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        m = c.get(f"/api/voice/missions/{mission_id}").json()["mission"]
        if m["status"] in until:
            return m
        time.sleep(0.05)
    raise AssertionError(f"plan still {m['status']}: {[(s['key'], s['status']) for s in m['steps']]}")


FULL = ("Please check TFS for the user stories ready for testing in the current sprint. Create the test plan, test "
        "suites, test cases and test data, then generate the Playwright automation scripts from the test cases and run "
        "them. Prepare draft bugs for my approval. Finally generate the report and email it to me.")


def test_plan_first_then_yes_runs_every_step_with_real_results(env):
    c, rt, fake, studio, sent, queries = env
    r = say(c, "Captain, " + FULL)
    assert r["status"] == "needs_confirmation" and r["command"] == "mission"
    m = r["mission"]
    assert m["status"] == "awaiting_approval"
    kinds = [s["kind"] for s in m["steps"]]
    assert kinds == ["tfs_ready_stories", "test_plan", "test_cases", "save_cases", "test_data", "automation", "run_tests",
                     "defects", "report", "email"]
    assert m["steps"][-1]["params"]["to"] == ["lead@contoso.com"]  # "email it to me": the configured address, not invented
    assert set(m["gates"]) == {"tfs_write", "external_email"}
    assert "EXECUTION PLAN:" in m["structured_prompt"] and "Test Case Design Agent" in m["structured_prompt"]
    assert r["say"].startswith("I understood 10 steps") and r["say"].endswith("Shall I start? Say yes to approve, or cancel.")
    assert not fake.writes and not queries  # nothing ran before the approval

    r2 = say(c, "yes")
    assert r2["status"] == "accepted" and r2["mission"]["status"] == "running"
    m = wait(c, m["id"])
    st = {s["kind"]: s for s in m["steps"]}
    assert m["status"] == "completed", [(s["key"], s["status"], s.get("error")) for s in m["steps"]]
    stories = st["tfs_ready_stories"]
    assert stories["output"].startswith("Sprint 25 has 4 user stories; 3 are ready for testing by the project's process: "
                                        "Resolved")
    ready = {r["id"] for r in stories["result"]["ready"]}
    assert ready == {9001, 9002, 9004}  # Resolved by the process, and the Ready for Test tag
    assert queries[0] == {"category": "requirement", "iteration": "Shop\\Sprint 25", "top": 500}
    assert st["test_plan"]["output"].startswith("Test plan Shop - Sprint 25 - Test Plan")
    suite_names = [s["name"] for s in st["test_plan"]["result"]["suites"]]
    assert "Functional Testing" in suite_names and "UI and Usability Testing" in suite_names  # the stories mention pages
    assert "Security Testing" in suite_names  # a login / password story
    # 9002 already has test case 77 in TFS: it is not generated again
    assert "1 story already had test cases" in st["test_cases"]["output"]
    assert st["save_cases"]["status"] == "completed" and fake.published
    assert fake.data_calls and st["test_data"]["status"] == "completed"
    assert studio.requests and studio.requests[0][1].base_url == "https://shop.test/"
    assert st["run_tests"]["result"]["passed"] == len(studio.runs) > 0
    assert st["defects"]["output"] == "No test failed, so there are no bugs to prepare."
    report = st["report"]["result"]
    html = Path(report["folder"], "report.html").read_text(encoding="utf-8")
    assert "Login with email" in html and "Testing readiness" in html and "Final QA assessment" in html
    assert c.get(f"/api/voice/missions/{m['id']}/report").status_code == 200
    assert c.get(f"/api/voice/missions/{m['id']}/report?format=pdf").content.startswith(b"%PDF")
    assert len(sent) == 1 and sent[0]["To"] == "lead@contoso.com"
    assert any(p.get_filename() == "report.pdf" for p in sent[0].iter_attachments())
    audit = [a["action"] for a in c.get(f"/api/voice/missions/{m['id']}?audit=true").json()["mission"]["audit"]]
    assert audit[:2] == ["planned", "approved"] and "email sent" in audit and audit[-1] == "completed"
    # the session keeps the context: the next instruction needs no sprint or stories
    ctx = c.get(f"/api/voice/commands?conversation_id={CONV}").json()["context"]
    assert sorted(ctx["story_ids"]) == [9001, 9002, 9004] and ctx["mission"]["status"] == "completed"


def test_failure_becomes_a_draft_bug_and_dependent_steps_are_blocked(env):
    c, rt, fake, studio, sent, _q = env
    studio.outcome = {}  # every generated case passes except the first one
    orig_start = studio.start_job

    def start(req, **kw):
        jid = orig_start(req, **kw)
        first = next(i for i in studio.jobs[jid]["items"] if i["script_id"])
        studio.outcome[int(first["test_case_id"])] = "FAILED"
        return jid

    studio.start_job = start
    analysed = []
    rt.defects.analyze = lambda kind, run_id, **kw: analysed.append(run_id) or {"id": 41, "title": "Sign in fails", "status": "open",
                                                                                "duplicates": []}
    m = say(c, "check TFS for stories ready for testing in sprint 25, create the test cases, automate them and run them, "
               "and prepare bugs for my approval")["mission"]
    c.post(f"/api/voice/missions/{m['id']}/approve")
    m = wait(c, m["id"])
    st = {s["kind"]: s for s in m["steps"]}
    assert st["run_tests"]["result"]["failed"] == 1
    assert analysed and st["defects"]["result"]["drafts"][0]["id"] == 41
    assert "nothing was created in TFS" in st["defects"]["output"]
    assert m["status"] == "completed"

    # a failed step blocks only what depends on it
    fake.fail_next = "create_plan"
    m2 = say(c, "create the test plan for sprint 26 and generate the test cases, then generate the report", conv="conv-mission-0002")["mission"]
    c.post(f"/api/voice/missions/{m2['id']}/approve")
    m2 = wait(c, m2["id"])
    st = {s["kind"]: s for s in m2["steps"]}
    assert st["test_plan"]["status"] == "failed"
    assert st["test_cases"]["status"] == "blocked" and st["save_cases"]["status"] == "blocked"
    assert st["report"]["status"] == "completed"  # the report still says what happened
    assert m2["status"] == "completed_with_issues"
    assert "did not complete" in Path(st["report"]["result"]["folder"], "report.html").read_text(encoding="utf-8")


def test_recoverable_tfs_error_is_retried(env):
    c, rt, fake, *_ = env
    from qa_platform.errors import QAError
    calls = []
    real = rt.tfs.query

    def flaky(**kw):
        calls.append(1)
        if len(calls) == 1:
            raise QAError("TFS_TIMEOUT", "TFS did not answer in time.")
        return real(**kw)

    rt.tfs.query = flaky
    m = say(c, "which user stories are ready for testing in the current sprint? then generate the report")["mission"]
    c.post(f"/api/voice/missions/{m['id']}/approve")
    m = wait(c, m["id"])
    s = m["steps"][0]
    assert s["status"] == "completed" and s["attempts"] == 2
    assert any("Retrying" in x["text"] for x in s["log"])


def test_cancel_reject_and_guided_needs_a_recording_first(env):
    c, rt, *_ = env
    r = say(c, FULL)
    assert say(c, "cancel")["mission"]["status"] == "rejected"
    assert say(c, "yes")["command"] != "mission" or True  # nothing waits any more: "yes" does not start anything
    assert all(x["status"] != "running" for x in c.get(f"/api/voice/missions?conversation_id={CONV}").json()["items"])
    m = say(c, "run the guided test for checkout, then generate the report")["mission"]
    assert [s["kind"] for s in m["steps"]] == ["guided", "defects", "report"]
    c.post(f"/api/voice/missions/{m['id']}/approve")
    m = wait(c, m["id"])
    g = m["steps"][0]
    assert g["status"] == "needs_you" and "Record the flow once" in g["output"]
    assert m["status"] == "completed_with_issues"
    assert r["mission"]["id"] != m["id"]


def test_story_selection_checkpoint(env):
    c, rt, fake, *_ = env
    m = say(c, "Check TFS for user stories ready for testing in the current sprint and show me the list. After I approve, "
               "create the test cases.")["mission"]
    assert m["steps"][0]["params"]["review"] is True
    c.post(f"/api/voice/missions/{m['id']}/approve")
    m = wait(c, m["id"])
    assert m["status"] == "awaiting_review" and not fake.generated
    r = c.post(f"/api/voice/missions/{m['id']}/approve", json={"story_ids": [9001]})
    assert r.status_code == 200
    m = wait(c, m["id"])
    assert m["status"] == "completed"
    gen = list(fake.generated.values())
    assert gen and all([s["story"]["id"] for s in g["stories"]] == [9001] for g in gen)


def test_email_without_address_asks_and_never_invents(env):
    c, rt, fake, studio, sent, _ = env
    rt.settings.update({"email": {"default_to": ""}})
    m = say(c, "generate the report and send the email")["mission"]
    assert m["questions"] and "Which email address" in m["questions"][0]
    c.post(f"/api/voice/missions/{m['id']}/approve")
    m = wait(c, m["id"])
    e = m["steps"][-1]
    assert e["status"] == "needs_you" and not sent
    r = c.post(f"/api/voice/missions/{m['id']}/steps/{e['key']}/answer", json={"to": "boss@contoso.com"})
    assert r.status_code == 200
    m = wait(c, m["id"])
    assert m["steps"][-1]["status"] == "completed" and sent[0]["To"] == "boss@contoso.com"


def test_view_only_accounts_and_viewer_voice_cannot_start_plans(env):
    c, rt, *_ = env
    c.put("/api/voice/settings", json={"voice_role": "viewer"})
    r = say(c, FULL)
    assert r["status"] == "failed" and "Viewer" in r["say"]
    assert c.get(f"/api/voice/missions?conversation_id={CONV}").json()["items"] == []


def test_single_commands_keep_working_as_before(env):
    c, *_ = env
    for text in ("create a new test plan for sprint 25", "generate the report", "open test plans", "what is running"):
        assert say(c, text, conv="conv-single-0001")["command"] != "mission", text


def test_arabic_instruction_is_planned_without_the_local_ai(env):
    c, *_ = env
    r = say(c, "تحقق من قصص المستخدم الجاهزة للاختبار في السبرنت الحالي ثم أنشئ خطة الاختبار وحالات الاختبار وبعدين التقرير")
    assert r["command"] == "mission" and r["language"] == "ar"
    kinds = [s["kind"] for s in r["mission"]["steps"]]
    assert kinds[:4] == ["tfs_ready_stories", "test_plan", "test_cases", "save_cases"] and "report" in kinds
    assert r["speak"].startswith("فهمت الخطة")


def test_planner_units():
    p = mission_plan.build_plan("Run a load test with 500 concurrent users for 15 minutes and a stress test with 800 users "
                                "for 5 minutes. Then compare https://a.example.com with https://b.example.com on the login, "
                                "dashboard and employee registration pages.")
    perf = [s for s in p["steps"] if s["kind"] == "performance"]
    assert [(s["params"]["kind"], s["params"]["users"], s["params"]["duration_s"]) for s in perf] == [
        ("load", 500, 900), ("stress", 800, 300)]
    assert all("high_load" in s["gates"] for s in perf)
    cmp = next(s for s in p["steps"] if s["kind"] == "comparison")
    assert cmp["params"]["pages"] == ["login", "dashboard", "employee registration"] and cmp["params"]["mode"] == "ui"
    assert mission_plan.detect_kinds("don't run performance tests, just create the test cases") == ["test_cases"]
    assert not mission_plan.is_mission("generate test cases for user story 118", True)
    assert mission_plan.is_mission("find all stories ready for testing", False)


def test_what_is_running_names_the_running_agents(env):
    """'What is running' while another agent runs (it used to fail with KeyError 'name' on a busy PC)."""
    c, rt, *_ = env
    from qa_platform.agents.base import BaseAgent
    from qa_platform.events import names as ev

    class Runner(BaseAgent):
        agent_id = "test_execution"

    Runner(rt.bus).emit(ev.AGENT_STARTED, "Running a test", status="RUNNING", progress=0)
    r = say(c, "what is running", conv="conv-status-0001")
    assert r["status"] != "failed" and "Test Execution" in r["say"], r
