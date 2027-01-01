"""Guided Browser Testing & Playwright Recorder.

The tester picks a user story, change request or defect (and optionally one of its generated test cases), opens the
application in the SkyGuard browser and presses Start Recording. The existing Guided Browser Automation recorder
captures every action (navigation, clicks, typing, selections, checkboxes, radios, uploads, dialogs, tabs), and for a
guided test also: a screenshot at the start, after each action and navigation, when a validation message appears, and
at the end (password, token, OTP and card fields masked), the URL changes, console errors and failed requests.

Stop Recording turns the actions into structured test steps, each with its screenshots (before = the state after the
previous step). Expected results are never assumed from what happened: an assertion step keeps its check, a visible
validation message is offered as "observed", and the tester confirms or writes each expected result. The steps
become a reusable Playwright script (the existing recorded-script runner and the exported Playwright Python), which
is validated by playing it once in a headless browser. If the script does not validate, the recorded steps and the
evidence stay and the test stays a manual test; nothing the tester did is lost.

Approve saves the test case in TFS (new, or the generated case it was for), linked to the work item, with the
screenshots and the Playwright script attached. A failed step becomes a draft bug on Defect Review.
"""

from __future__ import annotations

import html
import uuid
from pathlib import Path
from typing import Any

from ..auth import current_user
from ..clock import now, now_iso
from ..design import models
from ..design.service import steps_xml
from ..automation.discovery import default_application
from ..errors import QAError
from ..events import names
from ..logging_setup import get_logger
from ..storage.db import dumps, loads
from ..automation.dsl import describe

log = get_logger("reqqa.guided")

EXPECT_ACTIONS = ("expect_text", "expect_visible", "expect_hidden", "expect_value", "expect_url", "expect_file_name",
                  "expect_file_text", "expect_excel_cell")
SECRET_VALUE = ("{{CRED:", "__PASSWORD__")


class GuidedTestingService:
    def __init__(self, rt: Any) -> None:
        self.rt = rt
        self.db = rt.db

    # ---- storage --------------------------------------------------------------------------------------------------

    def get(self, sid: str) -> dict[str, Any]:
        row = self.db.query_one("SELECT * FROM reqqa_guided WHERE id = ?", (sid,))
        if not row:
            raise QAError("GUIDED_NOT_FOUND", f"Guided test {sid} does not exist.", status=404)
        for k in ("steps", "evidence", "console", "network", "validation", "bug_draft_ids"):
            row[k] = loads(row[k]) if row.get(k) else ([] if k in ("steps", "console", "network", "bug_draft_ids") else {})
        row["folder"] = str(self._folder(sid))
        if row["status"] == "recording" and row.get("run_id"):
            try:
                live = self.rt.automation.recording_status(row["run_id"])
                row["live"] = {"active": live["active"], "steps": live["count"], "state": live["state"],
                               "error": live.get("error"),
                               "screenshots": len(self.rt.automation.recording(row["run_id"])["session"].evidence)}
            except QAError:
                row["live"] = None
        return row

    def list(self, requirement_id: int | None = None, limit: int = 50) -> list[dict[str, Any]]:
        sql = ("SELECT id, requirement_id, case_id, test_case_id, status, start_url, script_id, created_by, created_at, "
               "updated_at FROM reqqa_guided")
        args: tuple[Any, ...] = ()
        if requirement_id:
            sql += " WHERE requirement_id = ?"
            args = (int(requirement_id),)
        return self.db.query(sql + " ORDER BY created_at DESC LIMIT ?", args + (limit,))

    def _folder(self, sid: str) -> Path:
        return self.rt.paths.evidence / "guided-testing" / sid

    def _save(self, sid: str, **values: Any) -> None:
        cols = ", ".join(f"{k} = ?" for k in values)
        self.db.execute(f"UPDATE reqqa_guided SET {cols}, updated_at = ? WHERE id = ?",
                        (*[dumps(v) if isinstance(v, (list, dict)) else v for v in values.values()], now_iso(), sid))

    # ---- recording ------------------------------------------------------------------------------------------------

    def start(self, *, requirement_id: int, start_url: str, case_id: int | None = None, browser: str = "chromium",
              headless: bool = False, credential_role: str | None = None) -> dict[str, Any]:
        engine = self.rt.reqqa
        a = engine.analysis_of(int(requirement_id))
        req = a["requirement"]
        case = engine.case(case_id) if case_id else None
        if case and int(case["requirement_id"]) != req["id"]:
            raise QAError("GUIDED_CASE_MISMATCH", "That test case belongs to another work item.", status=422)
        sid = f"GTS-{now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
        folder = self._folder(sid)
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{req['ref']} {case['title'] if case else req['title']}"[:150]
        run_id = self.rt.automation.start_recording(
            start_url, name=name, browser=browser, headless=headless, credential_role=credential_role,
            test_case_id=str(case["tfs_test_case_id"]) if case and case.get("tfs_test_case_id") else None,
            evidence_dir=folder, user_story_id=str(req["id"]), application=default_application(start_url))
        u = current_user()
        ts = now_iso()
        self.db.execute("INSERT INTO reqqa_guided (id, project, requirement_id, case_id, test_case_id, run_id, status, "
                        "start_url, browser, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (sid, engine.project(), req["id"], case_id, case.get("tfs_test_case_id") if case else None,
                         run_id, "recording", start_url, browser, getattr(u, "username", None), ts, ts))
        self.rt.automation.guided_agent.emit(names.AGENT_LOG, f"Guided test {sid} for {req['ref']}: recording in the browser",
                                             run_id=run_id, user_story_id=str(req["id"]))
        return self.get(sid)

    def stop(self, sid: str, *, validate: bool = True) -> dict[str, Any]:
        g = self.get(sid)
        if g["status"] != "recording":
            raise QAError("GUIDED_STATE", f"Guided test {sid} is {g['status']}; only a recording can be stopped.",
                          status=409)
        auto = self.rt.automation
        try:
            script = auto.stop_recording(g["run_id"])
        except QAError as exc:
            self._save(sid, status="failed", validation={"status": "FAILED", "error": exc.message})
            raise
        ev = auto.last_evidence.pop(script.id, None) or {}
        steps = self._steps(script, ev)
        conv = (ev.get("maps") or [[]])[0] if ev.get("maps") else []
        for key in ("navigation", "validation", "console", "network", "screenshots"):
            for item in ev.get(key) or []:
                if isinstance(item.get("step"), int) and item["step"] < len(conv):
                    item["step"] = conv[item["step"]]
        source, compiled = self._python(script)
        file = self._folder(sid) / _py_name(script)
        file.write_text(source, encoding="utf-8")
        # the tester's work is stored before anything is validated
        self._save(sid, status="review", script_id=script.id, steps=steps,
                   evidence={"screenshots": ev.get("screenshots") or [], "navigation": ev.get("navigation") or [],
                             "validation": ev.get("validation") or []},
                   console=ev.get("console") or [], network=ev.get("network") or [], script_file=file.name,
                   validation={"status": "NOT_VALIDATED", "compiled": compiled})
        if validate:
            return self.validate(sid)
        return self.get(sid)

    def _steps(self, script: Any, ev: dict[str, Any]) -> list[dict[str, Any]]:
        """Recorded actions -> test steps with their screenshots, messages, console and network notes."""
        shots = ev.get("screenshots") or []
        maps = ev.get("maps") or [[]]
        raw_to_step = {raw: conv for raw, conv in enumerate(maps[0] if maps else [])}
        by_step: dict[int, list[dict[str, Any]]] = {}
        for s in shots:
            by_step.setdefault(raw_to_step.get(s["step"], s["step"]), []).append(s)
        console_by: dict[int, list[str]] = {}
        for c in ev.get("console") or []:
            console_by.setdefault(raw_to_step.get(c["step"], c["step"]), []).append(c["text"])
        net_by: dict[int, list[str]] = {}
        for n in ev.get("network") or []:
            net_by.setdefault(raw_to_step.get(n["step"], n["step"]), []).append(
                f"{n.get('method')} {n.get('url')} {n.get('status') or n.get('failure')}")
        out: list[dict[str, Any]] = []
        last_after: str | None = None
        number = 0
        for i, st in enumerate(script.steps):
            mine = by_step.get(i, [])
            after = mine[-1]["file"] if mine else None
            observed = [m for s in mine for m in s.get("validation") or []]
            expected, source = "", "to confirm"
            if st.action in EXPECT_ACTIONS:
                expected, source = describe(st).replace("Verify ", "", 1), "recorded check"
            value = st.value
            if isinstance(value, str) and value.startswith(SECRET_VALUE):
                value = "(saved credential)"
            wait = st.action == "wait_until"
            number += 0 if wait else 1
            out.append({"index": i, "number": None if wait else number, "action": describe(st), "kind": st.action, "value": value if st.action in (
                "fill", "select", "type", "pick_date", "choose_option", "upload_file", "goto") else None,
                        "expected": expected, "expected_source": source, "observed": observed,
                        "screenshots": [s["file"] for s in mine], "before": last_after, "after": after,
                        "url": mine[-1]["url"] if mine else None, "console": console_by.get(i, [])[:5],
                        "network": net_by.get(i, [])[:5], "status": "not_set", "actual": None, "wait": wait})
            if after:
                last_after = after
        first = next((s for s in out if not s["wait"]), None)
        if first and first["kind"] == "goto" and not first["expected"]:
            first["observed"] = first["observed"] or ["The page opened"]
        return out

    def _python(self, script: Any) -> tuple[str, bool]:
        from ..automation import pytest_export

        source = pytest_export.to_pytest(script)
        try:
            compile(source, _py_name(script), "exec")
            return source, True
        except SyntaxError as exc:
            log.warning(f"Exported Playwright script does not compile: {exc}")
            return source, False

    def validate(self, sid: str, *, headless: bool = True) -> dict[str, Any]:
        """Play the generated script once in a real (headless) browser. Pass: it is a reusable automated test."""
        g = self.get(sid)
        if not g.get("script_id"):
            raise QAError("GUIDED_STATE", "Stop the recording first.", status=409)
        try:
            record = self.rt.automation.run_script(g["script_id"], headless=headless, background=False)
        except QAError as exc:
            record = {"status": "ERROR", "error": exc.message}
        status = record.get("status") if isinstance(record, dict) else "ERROR"
        val = {"status": status, "run_id": record.get("run_id") if isinstance(record, dict) else None,
               "error": (record.get("error") or "")[:400] if isinstance(record, dict) else None,
               "compiled": (g.get("validation") or {}).get("compiled", True), "at": now_iso(),
               "say": "The Playwright script played back successfully: it can run as an automated test." if status == "PASSED"
               else "The Playwright script did not play back. The recorded steps and evidence are kept; fix the script "
                    "on Guided Browser Automation, or keep this as a manual test."}
        self._save(sid, validation=val)
        return self.get(sid)

    # ---- review ---------------------------------------------------------------------------------------------------

    def update(self, sid: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        """The tester edits steps: action wording, expected result, pass / fail with the actual result, screenshots
        kept or removed, steps removed."""
        g = self.get(sid)
        if g["status"] not in ("review", "approved"):
            raise QAError("GUIDED_STATE", f"Guided test {sid} is {g['status']}; edit it after stopping the recording.",
                          status=409)
        old = {s["index"]: s for s in g["steps"]}
        out = []
        for s in steps:
            base = old.get(int(s.get("index", -1)))
            if base is None:
                continue
            if s.get("remove"):
                continue
            item = dict(base)
            for k in ("action", "expected", "actual"):
                if k in s and s[k] is not None:
                    item[k] = str(s[k]).strip()[:1000]
            if "expected" in s and s["expected"] is not None:
                item["expected_source"] = "confirmed by the tester" if item["expected"] else "to confirm"
            if s.get("status") in ("passed", "failed", "blocked", "not_set"):
                item["status"] = s["status"]
            if isinstance(s.get("screenshots"), list):
                item["screenshots"] = [x for x in s["screenshots"] if x in base["screenshots"]]
                item["after"] = item["screenshots"][-1] if item["screenshots"] else None
            out.append(item)
        self._save(sid, steps=out)
        return self.get(sid)

    def screenshot(self, sid: str, name: str) -> Path:
        folder = self._folder(sid).resolve()
        path = (folder / name).resolve()
        if path.parent != folder or path.suffix.lower() != ".png" or not path.is_file():
            raise QAError("GUIDED_FILE_NOT_FOUND", "That screenshot does not exist.", status=404)
        return path

    def script_source(self, sid: str) -> str:
        g = self.get(sid)
        if not g.get("script_file"):
            raise QAError("GUIDED_STATE", "The script is made when the recording stops.", status=409)
        return (self._folder(sid) / g["script_file"]).read_text(encoding="utf-8")

    # ---- approve, link to TFS ---------------------------------------------------------------------------------------

    def approve(self, sid: str, *, title: str | None = None, ac_ids: list[str] | None = None,
                publish: bool = True) -> dict[str, Any]:
        g = self.get(sid)
        if g["status"] not in ("review", "approved"):
            raise QAError("GUIDED_STATE", f"Guided test {sid} is {g['status']}; stop the recording first.", status=409)
        steps = [s for s in g["steps"] if not s.get("wait")]
        todo = [s.get("number") or s["index"] + 1 for s in steps if not (s.get("expected") or "").strip()]
        if todo:
            raise QAError("GUIDED_EXPECTED_MISSING", "Confirm or write the expected result of step"
                          + ("s " if len(todo) > 1 else " ") + ", ".join(map(str, todo[:20]))
                          + ". Expected results are not assumed from what the application did.", status=422,
                          details={"steps": todo})
        engine = self.rt.reqqa
        a = engine.analysis_of(int(g["requirement_id"]))
        req = a["requirement"]
        case = engine.case(g["case_id"]) if g.get("case_id") else None
        ac = [x for x in (ac_ids or (case["ac_ids"] if case else [])) if x in {c["id"] for c in req["criteria"]}]
        validated = (g.get("validation") or {}).get("status") == "PASSED"
        result = {"tfs_test_case_id": g.get("test_case_id"), "attached": [], "not_attached": []}
        if publish:
            result = self._publish(g, req, case, steps, title, ac, validated)
        exec_status = ("failed" if any(s["status"] == "failed" for s in steps) else
                       "blocked" if any(s["status"] == "blocked" for s in steps) else
                       "passed" if steps and all(s["status"] == "passed" for s in steps) else "not_run")
        if case:
            self.db.execute("UPDATE reqqa_cases SET automation_status = ?, script_id = ?, execution_status = ?, "
                            "tfs_test_case_id = COALESCE(?, tfs_test_case_id), updated_at = ? WHERE id = ?",
                            ("guided_validated" if validated else "manual", g["script_id"], exec_status,
                             result.get("tfs_test_case_id"), now_iso(), case["id"]))
        try:  # the recorded script knows its test case and work item from now on
            script = self.rt.automation.scripts.get(g["script_id"])
            script.test_case_id = str(result["tfs_test_case_id"]) if result.get("tfs_test_case_id") else script.test_case_id
            script.user_story_id = str(req["id"])
            script.name = (title or script.name)[:200]
            self.rt.automation.scripts.save(script, reason=f"guided test {sid} approved")
        except QAError:
            pass
        self._save(sid, status="approved", test_case_id=result.get("tfs_test_case_id"),
                   validation={**(g.get("validation") or {}), "approved_at": now_iso(),
                               "execution_status": exec_status, "publish": {k: v for k, v in result.items()
                                                                            if k != "tfs_test_case_id"}})
        return self.get(sid)

    def _publish(self, g: dict[str, Any], req: dict[str, Any], case: dict[str, Any] | None, steps: list[dict[str, Any]],
                 title: str | None, ac: list[str], validated: bool) -> dict[str, Any]:
        tfs = self.rt.tfs
        tc_type = tfs.default_type("testcase")
        xml = steps_xml([models.TestStep(action=s["action"], expected=s["expected"]) for s in steps])
        tc_id = g.get("test_case_id") or (case or {}).get("tfs_test_case_id")
        desc = (f"<p><strong>Guided browser test</strong> of {html.escape(req['kind_label'])} {html.escape(req['ref'])}: "
                f"{html.escape(req['title'])}. Recorded by {html.escape(g.get('created_by') or 'the tester')} on "
                f"{html.escape(g['created_at'])} at {html.escape(g.get('start_url') or '')} "
                f"({html.escape(g.get('browser') or 'chromium')}).</p>"
                f"<p>Playwright script: SkyGuard {html.escape(g['script_id'] or '')} "
                f"({'validated by playback' if validated else 'not validated: manual test'}), attached as "
                f"{html.escape(g.get('script_file') or '')}.</p>"
                + (f"<p><strong>Covers:</strong> {html.escape(', '.join(ac))}</p>" if ac else ""))
        tags = "; ".join(["SkyGuard", "Guided", req["ref"], *(["Automated: SkyGuard"] if validated else []), *ac])
        if tc_id:
            tfs.update(int(tc_id), {"Microsoft.VSTS.TCM.Steps": xml, "description": desc, "tags": tags})
        else:
            values = {"title": (title or f"{req['ref']}: {req['title']} (guided)")[:240],
                      "priority": int(req.get("priority") or 2), "iteration_path": req.get("sprint"),
                      "area_path": req.get("area_path"), "tags": tags, "Microsoft.VSTS.TCM.Steps": xml,
                      "description": desc}
            patch, _ = tfs.build_patch(tc_type, values)
            patch.append({"op": "add", "path": "/relations/-",
                          "value": {"rel": "Microsoft.VSTS.Common.TestedBy-Reverse", "url": tfs.work_item_url(req["id"])}})
            tc_id = int(tfs.create_raw(tc_type, patch)["id"])
            if case and case.get("plan_id") and case.get("suite_id"):
                try:
                    tfs.add_to_suite(int(case["plan_id"]), int(case["suite_id"]), [tc_id])
                except QAError as exc:
                    log.info(f"Guided test case not added to its suite: {exc.message}")
        # evidence: screenshots linked to their step (file name says the step), the Playwright script, the logs
        folder = self._folder(g["id"])
        files: list[tuple[str, bytes, str]] = []
        for s in steps:
            for f in s.get("screenshots") or []:
                p = folder / f
                if p.is_file():
                    n = s.get("number") or s["index"] + 1
                    files.append((f"step{n:02d}-{f}", p.read_bytes(), f"Step {n}: {s['action'][:120]}"))
        if g.get("script_file") and (folder / g["script_file"]).is_file():
            files.append((g["script_file"], (folder / g["script_file"]).read_bytes(), "Playwright script (SkyGuard)"))
        logs = {"console": g.get("console") or [], "network": g.get("network") or [],
                "navigation": (g.get("evidence") or {}).get("navigation") or []}
        files.append((f"{g['id']}-browser-log.json", dumps(logs).encode("utf-8"), "Console errors, failed requests, URLs"))
        relations, attached, not_attached = [], [], []
        for name, data, comment in files[:40]:
            try:
                up = tfs.upload_attachment(name, data)
                relations.append({"rel": "AttachedFile", "url": up["url"], "attributes": {"comment": comment}})
                attached.append(name)
            except QAError as exc:
                not_attached.append({"name": name, "error": exc.message})
        if relations:
            try:
                tfs.add_links(int(tc_id), relations, comment=f"SkyGuard guided test {g['id']}: {len(attached)} files "
                                                             "attached (screenshots per step, Playwright script, logs).")
            except QAError as exc:
                not_attached += [{"name": n, "error": exc.message} for n in attached]
                attached = []
        if ac:
            self.rt.design.cases._trace_case(str(req["id"]), req["criteria"],
                                             {"ac_ids": ac, "title": title or req["title"], "condition_ids": []},
                                             {"id": (case or {}).get("suite_id") or 0, "testing_type": "functional"},
                                             int((case or {}).get("plan_id") or 0), int(tc_id), g["id"])
        return {"tfs_test_case_id": int(tc_id), "attached": attached, "not_attached": not_attached,
                "linked_to": req["ref"]}

    # ---- defects ----------------------------------------------------------------------------------------------------

    def report_failure(self, sid: str, step_index: int, actual: str) -> dict[str, Any]:
        """A step did not do what it should: a draft bug with the steps up to it, expected and actual result, the
        step's screenshots, console and network notes. It waits for approval on Defect Review."""
        g = self.get(sid)
        step = next((s for s in g["steps"] if s["index"] == int(step_index)), None)
        if step is None:
            raise QAError("GUIDED_STEP", f"Step {int(step_index) + 1} is not in this guided test.", status=404)
        n = step.get("number") or step["index"] + 1
        if not (actual or "").strip():
            raise QAError("VALIDATION_FAILED", "Describe what actually happened.", status=422)
        steps = [s for s in g["steps"] if s["index"] <= step["index"] and not s.get("wait")]
        engine = self.rt.reqqa
        req = engine.analysis_of(int(g["requirement_id"]))["requirement"]
        folder = self._folder(sid)
        evidence = [{"path": str(folder / f), "name": f, "kind": "screenshot"} for f in
                    ([step["before"]] if step.get("before") else []) + (step.get("screenshots") or []) if (folder / f).is_file()]
        console = [c["text"] for c in g.get("console") or []][:20]
        network = [f"{n.get('method')} {n.get('url')} {n.get('status') or n.get('failure')}" for n in g.get("network") or []][:20]
        expected = step.get("expected") or "As the requirement states"
        repro = ("<ol>" + "".join(f"<li>{html.escape(s['action'])}</li>" for s in steps) + "</ol>"
                 + f"<p><strong>Expected:</strong> {html.escape(expected)}</p>"
                 + f"<p><strong>Actual:</strong> {html.escape(actual.strip())}</p>"
                 + f"<p><strong>Requirement:</strong> {html.escape(req['ref'])} {html.escape(req['title'])}</p>"
                 + (f"<p><strong>Test case:</strong> #{g['test_case_id']}</p>" if g.get("test_case_id") else "")
                 + f"<p><strong>Browser:</strong> {html.escape(g.get('browser') or 'chromium')} &middot; "
                 f"<strong>URL:</strong> {html.escape(step.get('url') or g.get('start_url') or '')}</p>"
                 + (f"<p><strong>Console errors:</strong></p><pre>{html.escape(chr(10).join(console))}</pre>" if console else "")
                 + (f"<p><strong>Network failures:</strong></p><pre>{html.escape(chr(10).join(network))}</pre>" if network else ""))
        d = self.rt.defects.evidence_draft(
            source="functional", module="Guided Browser Testing",
            title=f"{req['ref']}: step {n} - {actual.strip()[:120]}",
            severity=2 if int(req.get("priority") or 2) <= 1 else 3, priority=int(req.get("priority") or 2),
            repro_steps=repro, facts={"requirement_id": req["id"], "requirement": req["ref"], "expected": expected,
                                      "actual": actual.strip(), "browser": g.get("browser"), "url": step.get("url"),
                                      "guided_test": sid, "console": console, "network": network},
            run_id=g.get("run_id") or sid, signature_seed=f"{sid}|{step['index']}|{actual.strip()[:80]}",
            test_case_id=str(g["test_case_id"]) if g.get("test_case_id") else None, source_ref=f"WI:{req['id']}",
            evidence=evidence)
        ids = list(dict.fromkeys([*(g.get("bug_draft_ids") or []), d["id"]]))
        steps_all = [dict(s, status="failed", actual=actual.strip()) if s["index"] == step["index"] else s for s in g["steps"]]
        self._save(sid, bug_draft_ids=ids, steps=steps_all)
        return {"draft": d, "guided": self.get(sid)}


def _py_name(script: Any) -> str:
    from ..automation import pytest_export

    return pytest_export.file_name(script)
