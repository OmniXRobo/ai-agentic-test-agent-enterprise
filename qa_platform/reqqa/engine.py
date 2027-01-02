"""The requirement-driven testing engine: one flow for user stories, change requests and defects.

    find work items (sprint / ids / kind)  ->  analyse (Requirements Intelligence Agent)
    ->  test strategy (Test Planning & Strategy Agent; written to the TFS test plan's description)
    ->  test plan and suites by business functionality and objective (Test Suite Design Agent)
    ->  traceable test cases with test data (Test Case Design / Test Data Intelligence Agents)
    ->  saved in TFS, linked to the work item (Tested By), in their suite, criterion links in ac_trace
    ->  automation and execution by the existing Automation Engineering and Test Execution Agents
    ->  coverage by acceptance criterion, defect verification, draft bugs (Defect Intelligence Agent)

Every TFS write is done through TfsService with the person's own permissions; a test case that already exists for
the work item (same title, or the same criterion already covered by the same kind of case) is reused, not created
again.
"""

from __future__ import annotations

import hashlib
import html
import re
from typing import Any, Callable

from ..agents.base import new_run_id
from ..clock import now_iso
from ..design import models, testing_types
from ..design.service import steps_xml
from ..design.suite_cases import similar
from ..errors import QAError
from ..logging_setup import get_logger
from ..storage.db import dumps, loads
from ..tfs import readiness
from . import analysis, data as test_data, sources, strategy

log = get_logger("reqqa")

Progress = Callable[[str], None]
PASS = {"PASSED", "PASS", "passed"}
FAIL = {"FAILED", "FAIL", "ERROR", "failed", "error"}
BLOCK = {"BLOCKED", "SKIPPED", "blocked", "skipped", "NOT_RUN_BLOCKED"}


def _quiet(_msg: str) -> None:
    pass


class RequirementQAService:
    def __init__(self, rt: Any) -> None:
        self.rt = rt
        self.db = rt.db

    # ---- helpers --------------------------------------------------------------------------------------------------

    def project(self) -> str:
        return self.rt.design.cases.project()

    @property
    def agents(self) -> Any:
        return self.rt.design

    # ---- finding work items ----------------------------------------------------------------------------------------

    def find(self, *, sprint: str | None = None, kinds: list[str] | None = None, ids: list[int] | None = None,
             ready_only: bool = True) -> dict[str, Any]:
        """Work items to test. With ids: exactly those. Otherwise the sprint's user stories ready for testing (the
        process rule of readiness.py), its change requests, and its defects ready for verification (resolved)."""
        kinds = [k for k in (kinds or list(sources.KINDS)) if k in sources.KINDS]
        tfs = self.rt.tfs
        if ids:
            out = []
            for i in ids:
                d = tfs.detail(int(i))
                out.append({"id": int(d["id"]), "title": d.get("title"), "type": d.get("type"), "state": d.get("state"),
                            "kind": sources.kind_of(tfs, d), "ready": True, "readiness": "named in the instruction",
                            "priority": d.get("priority"), "url": d.get("web_url")})
            return {"sprint": None, "items": out, "ready": out, "rule": None}
        sp = readiness.resolve_sprint(tfs, sprint or "@current")
        rule = readiness.rules(tfs, self.rt.settings)
        items: list[dict[str, Any]] = []
        if "story" in kinds or "cr" in kinds:
            res = readiness.ready_stories(tfs, self.rt.settings, sp)
            for s in res["stories"]:
                k = sources.kind_of(tfs, s)
                if k in kinds:
                    items.append({**s, "kind": k})
        if "cr" in kinds:
            cr_types = [t for t in (tfs.meta().get("work_item_types") or []) if sources.CR_TYPE.search(t)]
            seen = {i["id"] for i in items}
            for t in cr_types:
                for it in tfs.query(type_name=t, iteration=sp["path"], top=300).get("items") or []:
                    if int(it["id"]) in seen:
                        continue
                    ready = _ready(it, rule)
                    items.append({**it, "id": int(it["id"]), "kind": "cr", "ready": ready[0], "readiness": ready[1]})
        if "defect" in kinds:
            try:
                bugs = tfs.query(category="bug", iteration=sp["path"], top=300).get("items") or []
            except QAError:
                bugs = []
            cats = _safe(tfs.state_categories, {})
            for it in bugs:
                cat = (cats.get(it.get("type") or "") or {}).get(it.get("state") or "", "")
                ready = cat == "Resolved" or _ready(it, rule)[0]
                why = (f"state {it.get('state')} (resolved: ready for verification)" if cat == "Resolved" else
                       _ready(it, rule)[1])
                items.append({**it, "id": int(it["id"]), "kind": "defect", "ready": ready, "readiness": why})
        ready = [i for i in items if i.get("ready")] if ready_only else items
        return {"sprint": sp, "items": items, "ready": ready, "rule": rule}

    # ---- analysis ---------------------------------------------------------------------------------------------------

    def analyze(self, ids: list[int], *, scope: str = "item", progress: Progress = _quiet) -> list[dict[str, Any]]:
        out = []
        agent = self.agents.requirements
        with agent.activity(f"Analysing {len(ids)} work item{'s' if len(ids) != 1 else ''} from TFS",
                            run_id=new_run_id("REQ")) as act:
            for n, i in enumerate(ids, 1):
                progress(f"Reading and analysing work item #{i} ({n} of {len(ids)}).")
                act.progress(int(100 * (n - 1) / max(1, len(ids))), f"Analysing #{i}", user_story_id=str(i))
                req = sources.read(self.rt, int(i))
                out.append(self._analyse(req, scope))
            act.complete(f"Analysed {len(out)} work items: " + ", ".join(
                f"{a['requirement']['ref']} ({len(a['requirement']['criteria'])} criteria, {len(a['cases'])} scenarios)"
                for a in out[:6]))
        return out

    def _analyse(self, req: dict[str, Any], scope: str) -> dict[str, Any]:
        types = analysis.testing_types(req, scope=scope)
        cases = analysis.scenarios(req, types)
        crit_text = {c["id"]: c["text"] for c in req["criteria"]}
        roles = list(dict.fromkeys(m.group(0).lower().rstrip("s") for m in analysis._ROLE.finditer(analysis.text_of(req))))[:3]
        for n, c in enumerate(cases, 1):
            c["key"] = hashlib.sha1(f"{c['category']}|{c['title'].lower()}".encode(), usedforsecurity=False).hexdigest()[:12]
            c["local_id"] = f"{req['ref']}-TC{n:02d}"
            c["data"] = test_data.for_case(c, " ".join(crit_text.get(a, "") for a in c["ac_ids"]), roles, n)
        a = {"requirement": req, "testing_types": types, "cases": cases, "impact": analysis.impact(req),
             "dependencies": analysis.dependencies(req), "area": analysis.functional_area(req),
             "automatable": sum(1 for c in cases if c["automatable"]),
             "manual": [{"title": c["title"], "reason": c["not_automatable_reason"]} for c in cases if not c["automatable"]],
             "analysed_at": now_iso()}
        self.db.execute("INSERT OR REPLACE INTO reqqa_requirements (project, work_item_id, kind, title, snapshot, analysis,"
                        " analysed_at) VALUES (?,?,?,?,?,?,?)",
                        (self.project(), req["id"], req["kind"], req["title"], dumps(req), dumps(a), a["analysed_at"]))
        self._sync_cases(req, cases)
        return a

    def _sync_cases(self, req: dict[str, Any], cases: list[dict[str, Any]]) -> None:
        """Keep one row per generated case. A case the tester edited, or one already in TFS, is not overwritten."""
        ts = now_iso()
        project = self.project()
        for c in cases:
            row = self.db.query_one("SELECT id, body, tfs_test_case_id FROM reqqa_cases WHERE project = ? AND "
                                    "requirement_id = ? AND case_key = ?", (project, req["id"], c["key"]))
            body = {k: c[k] for k in ("local_id", "objective", "preconditions", "steps", "priority", "expected_source")}
            if row:
                old = loads(row["body"])
                if old.get("edited") or row["tfs_test_case_id"]:
                    continue
                self.db.execute("UPDATE reqqa_cases SET title = ?, testing_type = ?, ac_ids = ?, body = ?, data = ?, "
                                "automation_status = CASE WHEN script_id IS NULL THEN ? ELSE automation_status END, "
                                "not_automatable_reason = ?, updated_at = ? WHERE id = ?",
                                (c["title"], c["testing_type"], dumps(c["ac_ids"]), dumps(body), dumps(c["data"]),
                                 "not_automated" if c["automatable"] else "manual", c["not_automatable_reason"], ts,
                                 row["id"]))
            else:
                self.db.execute("INSERT INTO reqqa_cases (project, requirement_id, ref, case_key, title, category, "
                                "testing_type, ac_ids, body, data, automation_status, not_automatable_reason, "
                                "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (project, req["id"], req["ref"], c["key"], c["title"], c["category"], c["testing_type"],
                                 dumps(c["ac_ids"]), dumps(body), dumps(c["data"]),
                                 "not_automated" if c["automatable"] else "manual", c["not_automatable_reason"], ts, ts))

    def stored(self, item_id: int) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT analysis FROM reqqa_requirements WHERE project = ? AND work_item_id = ?",
                                (self.project(), int(item_id)))
        return loads(row["analysis"]) if row else None

    def analysis_of(self, item_id: int, *, refresh: bool = False) -> dict[str, Any]:
        a = None if refresh else self.stored(item_id)
        return a or self.analyze([int(item_id)])[0]

    def cases(self, item_id: int) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM reqqa_cases WHERE project = ? AND requirement_id = ? ORDER BY id",
                             (self.project(), int(item_id)))
        return [_case_row(r) for r in rows]

    def case(self, case_id: int) -> dict[str, Any]:
        row = self.db.query_one("SELECT * FROM reqqa_cases WHERE id = ?", (int(case_id),))
        if not row:
            raise QAError("REQQA_CASE_NOT_FOUND", f"Generated test case {case_id} does not exist.", status=404)
        return _case_row(row)

    def update_case(self, case_id: int, changes: dict[str, Any]) -> dict[str, Any]:
        """The tester edits a generated case before it is saved (title, steps, expected results, data, priority)."""
        c = self.case(case_id)
        body = dict(c["body"])
        for k in ("objective", "preconditions", "priority"):
            if k in changes and changes[k] is not None:
                body[k] = changes[k]
        if isinstance(changes.get("steps"), list):
            body["steps"] = [{"action": str(s.get("action") or "").strip(), "expected": str(s.get("expected") or "").strip()}
                             for s in changes["steps"] if str(s.get("action") or "").strip()]
            if not body["steps"]:
                raise QAError("VALIDATION_FAILED", "A test case needs at least one step.", status=422)
        body["edited"] = True
        title = str(changes.get("title") or c["title"]).strip()[:240]
        self.db.execute("UPDATE reqqa_cases SET title = ?, body = ?, data = COALESCE(?, data), updated_at = ? WHERE id = ?",
                        (title, dumps(body), dumps(changes["data"]) if isinstance(changes.get("data"), dict) else None,
                         now_iso(), int(case_id)))
        return self.case(case_id)

    # ---- strategy ---------------------------------------------------------------------------------------------------

    def strategy(self, ids: list[int], *, scope: str = "item", scope_label: str | None = None,
                 progress: Progress = _quiet) -> dict[str, Any]:
        analyses = {a["requirement"]["id"]: a for a in (self.analysis_of(i) for i in ids)}
        reqs = [analyses[int(i)]["requirement"] for i in ids]
        label = scope_label or ", ".join(f"{r['ref']} {r['title']}" for r in reqs[:3])
        progress(f"Writing the test strategy for {label}.")
        browsers = _browsers(self.rt)
        base_url = self._base_url(reqs)
        with self.agents.planning.activity(f"Test strategy for {label}", run_id=new_run_id("STRAT")) as act:
            doc = strategy.build(reqs, analyses, scope=scope, scope_label=label, browsers=browsers, base_url=base_url,
                                 automation_ready=bool(self.rt.ai.config().get("base_url")))
            cur = self.db.execute("INSERT INTO reqqa_strategies (project, scope, scope_key, doc, created_at) VALUES "
                                  "(?,?,?,?,?)", (self.project(), scope, _scope_key(ids), dumps(doc), now_iso()))
            doc["id"] = cur.lastrowid
            act.complete(f"Test strategy ready: {len(doc['testing_types'])} testing types, {len(doc['risks'])} risks")
        return doc

    def strategy_doc(self, strategy_id: int) -> dict[str, Any]:
        row = self.db.query_one("SELECT * FROM reqqa_strategies WHERE id = ?", (int(strategy_id),))
        if not row:
            raise QAError("REQQA_STRATEGY_NOT_FOUND", f"Strategy {strategy_id} does not exist.", status=404)
        return {**loads(row["doc"]), "id": row["id"], "plan_id": row["plan_id"]}

    def latest_strategy(self, ids: list[int]) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT id FROM reqqa_strategies WHERE project = ? AND scope_key = ? ORDER BY id DESC "
                                "LIMIT 1", (self.project(), _scope_key(ids)))
        return self.strategy_doc(row["id"]) if row else None

    # ---- test plan and suites ---------------------------------------------------------------------------------------

    def plan_and_suites(self, ids: list[int], *, plan_id: int | None = None, plan_name: str | None = None,
                        iteration: str | None = None, strategy_id: int | None = None,
                        progress: Progress = _quiet) -> dict[str, Any]:
        """Find or create the test plan, then one suite per business functionality / objective. The strategy goes into
        the plan's description."""
        tfs = self.rt.tfs
        analyses = [self.analysis_of(i) for i in ids]
        reqs = [a["requirement"] for a in analyses]
        with self.agents.suite.activity(f"Test plan and suites for {len(reqs)} work items", run_id=new_run_id("SUITES")) as act:
            if plan_id:
                plan = next((p for p in tfs.test_plans() if int(p["id"]) == int(plan_id)), None)
                if plan is None:
                    raise QAError("PLAN_NOT_FOUND", f"Test plan {plan_id} does not exist in TFS.", status=404)
                plan = {"id": plan["id"], "name": plan["name"], "created": False}
            else:
                name = plan_name or (f"{tfs.profile()['project']} - {', '.join(r['ref'] for r in reqs)} - Test Plan"
                                     if len(reqs) <= 3 else f"{tfs.profile()['project']} - Requirement QA - Test Plan")
                progress(f"Creating or reusing the test plan {name}.")
                plan = tfs.ensure_test_plan(name, iteration=iteration or reqs[0].get("sprint"))
            doc = self.strategy_doc(strategy_id) if strategy_id else self.latest_strategy(ids)
            if doc:
                try:  # the strategy travels with the plan in TFS
                    tfs.update_test_plan(int(plan["id"]), description=_plain_strategy(doc)[:30000])
                    self.db.execute("UPDATE reqqa_strategies SET plan_id = ? WHERE id = ?", (int(plan["id"]), doc["id"]))
                except QAError as exc:
                    log.info(f"Strategy not written to the plan description: {exc.message}")
            groups = analysis.suite_plan(reqs, {a["requirement"]["id"]: a["cases"] for a in analyses})
            progress("Creating the test suites: " + ", ".join(g["name"] for g in groups) + ".")
            made = tfs.ensure_suites(int(plan["id"]), [g["name"] for g in groups])
            by_req = {a["requirement"]["id"]: a for a in analyses}
            for g, s in zip(groups, made):
                key = g["testing_type"] if g["testing_type"] in testing_types.BY_KEY else "functional"
                self.rt.design.cases.set_suite_type(int(plan["id"]), int(s["id"]), key)
                s.update(testing_type=key, why=g["why"], cases=len(g["cases"]))
                for rid, idx in g["cases"]:
                    c = by_req[rid]["cases"][idx]
                    self.db.execute("UPDATE reqqa_cases SET plan_id = ?, suite_id = ? WHERE project = ? AND "
                                    "requirement_id = ? AND case_key = ?",
                                    (int(plan["id"]), int(s["id"]), self.project(), rid, c["key"]))
            act.complete(f"Test plan {plan['name']} with {len(made)} suites ({sum(1 for s in made if s.get('created'))} new)")
        return {"plan_id": int(plan["id"]), "plan": plan["name"], "created": bool(plan.get("created")), "suites": made}

    # ---- test cases in TFS -------------------------------------------------------------------------------------------

    def save_cases(self, ids: list[int], *, plan_id: int | None = None, progress: Progress = _quiet,
                   only_case_ids: list[int] | None = None) -> dict[str, Any]:
        """Create the generated cases as TFS Test Cases linked (Tested By) to their work item, in their suite. Cases
        already in TFS, or matching an existing test case of the work item, are reused."""
        tfs = self.rt.tfs
        tc_type = tfs.default_type("testcase")
        created, reused, failed = [], [], []
        run_id = new_run_id("REQCASE")
        with self.agents.case_design.activity(f"Saving the generated test cases of {len(ids)} work items",
                                              run_id=run_id) as act:
            for rid in ids:
                a = self.analysis_of(rid)
                req = a["requirement"]
                existing = _fresh_cases(tfs, req)
                traced = {(r["ac_id"], r["testing_type"]) for r in self.rt.design.cases._trace(rid)}
                rows = [c for c in self.cases(rid) if not only_case_ids or c["id"] in set(only_case_ids)]
                for c in rows:
                    if c["tfs_test_case_id"]:
                        reused.append({"id": c["tfs_test_case_id"], "title": c["title"], "requirement": req["ref"],
                                       "why": "already saved"})
                        continue
                    same = next((e for e in existing if similar(e.get("title") or "", c["title"]) >= 0.85), None)
                    if same:
                        self._link_case(c, int(same["id"]), req, plan_id or c.get("plan_id"), run_id)
                        reused.append({"id": int(same["id"]), "title": same.get("title"), "requirement": req["ref"],
                                       "why": "an existing test case of the work item has the same title"})
                        continue
                    if c["category"] == "positive" and c["ac_ids"] and all((ac, c["testing_type"]) in traced
                                                                           for ac in c["ac_ids"]):
                        reused.append({"id": None, "title": c["title"], "requirement": req["ref"],
                                       "why": "the criterion already has a generated test case of this type"})
                        continue
                    progress(f"Creating the test case {c['title'][:80]}.")
                    try:
                        tc_id = self._create_case(tc_type, req, c)
                    except QAError as exc:
                        failed.append({"title": c["title"], "requirement": req["ref"], "error": exc.message})
                        continue
                    self._link_case(c, tc_id, req, plan_id or c.get("plan_id"), run_id)
                    created.append({"id": tc_id, "title": c["title"], "requirement": req["ref"], "ac_ids": c["ac_ids"]})
            # suite membership, one request per suite
            by_suite: dict[tuple[int, int], list[int]] = {}
            for c in [x for rid in ids for x in self.cases(rid)]:
                if c["tfs_test_case_id"] and c.get("suite_id") and c.get("plan_id"):
                    by_suite.setdefault((int(c["plan_id"]), int(c["suite_id"])), []).append(int(c["tfs_test_case_id"]))
            not_added = []
            for (pid, sid), tcs in by_suite.items():
                try:
                    res = tfs.add_to_suite(pid, sid, list(dict.fromkeys(tcs))) or {}
                    not_added += res.get("failed") or []
                except QAError as exc:
                    not_added.append({"suite_id": sid, "message": exc.message})
            act.complete(f"{len(created)} test cases created, {len(reused)} reused" +
                         (f", {len(failed)} failed" if failed else ""))
        ids_out = [c["id"] for c in created] + [c["id"] for c in reused if c["id"]]
        return {"created": created, "reused": reused, "failed": failed, "not_added": not_added,
                "test_case_ids": list(dict.fromkeys(ids_out)), "run_id": run_id}

    def _create_case(self, tc_type: str, req: dict[str, Any], c: dict[str, Any]) -> int:
        tfs = self.rt.tfs
        body = c["body"]
        tname = testing_types.BY_KEY.get(analysis.SUITE_TYPE.get(c["testing_type"], "functional"), {}).get("name", "Functional Testing")
        values = {
            "title": c["title"], "priority": int(body.get("priority") or 2),
            "iteration_path": req.get("sprint"), "area_path": req.get("area_path"),
            "tags": "; ".join(["SkyGuard", req["ref"], tname, *c["ac_ids"]]),
            "Microsoft.VSTS.TCM.Steps": steps_xml([models.TestStep(action=s["action"], expected=s["expected"] or "")
                                                   for s in body["steps"]]),
            "description": case_html(req, c),
        }
        patch, _skipped = tfs.build_patch(tc_type, values)
        patch.append({"op": "add", "path": "/relations/-",
                      "value": {"rel": "Microsoft.VSTS.Common.TestedBy-Reverse", "url": tfs.work_item_url(req["id"])}})
        made = tfs.create_raw(tc_type, patch)
        return int(made["id"])

    def _link_case(self, c: dict[str, Any], tc_id: int, req: dict[str, Any], plan_id: int | None, run_id: str) -> None:
        self.db.execute("UPDATE reqqa_cases SET tfs_test_case_id = ?, plan_id = COALESCE(?, plan_id), updated_at = ? "
                        "WHERE id = ?", (tc_id, plan_id, now_iso(), c["id"]))
        suite_type = analysis.SUITE_TYPE.get(c["testing_type"], "functional")
        self.rt.design.cases._trace_case(str(req["id"]), req["criteria"],
                                         {"ac_ids": c["ac_ids"], "title": c["title"], "condition_ids": []},
                                         {"id": c.get("suite_id") or 0, "testing_type": suite_type},
                                         int(plan_id or c.get("plan_id") or 0), tc_id, run_id)

    def saved_case_ids(self, ids: list[int], *, automatable_only: bool = False) -> list[int]:
        out = []
        for rid in ids:
            for c in self.cases(rid):
                if c["tfs_test_case_id"] and (not automatable_only or c["automation_status"] != "manual"):
                    out.append(int(c["tfs_test_case_id"]))
        return list(dict.fromkeys(out))

    def manual_cases(self, ids: list[int]) -> list[dict[str, Any]]:
        """Cases to do with Guided Browser Testing: not automatable, or their script could not be generated."""
        out = []
        scripted = self._scripts_by_case()
        for rid in ids:
            for c in self.cases(rid):
                if c["automation_status"] in ("automated", "guided_validated"):
                    continue
                tc = c["tfs_test_case_id"]
                if c["automation_status"] == "manual" or (tc and tc not in scripted and c["automation_status"] == "generation_failed"):
                    out.append(c)
        return out

    def mark_generation(self, ids: list[int]) -> dict[str, Any]:
        """After the Automation Engineering Agent ran: which saved cases have a script now, which do not."""
        scripted = self._scripts_by_case()
        done, missing = [], []
        for rid in ids:
            for c in self.cases(rid):
                tc = c["tfs_test_case_id"]
                if not tc or c["automation_status"] == "manual":
                    continue
                s = scripted.get(int(tc))
                if s:
                    self.db.execute("UPDATE reqqa_cases SET automation_status = 'automated', script_id = ?, "
                                    "updated_at = ? WHERE id = ?", (s["id"], now_iso(), c["id"]))
                    done.append(c["id"])
                elif c["automation_status"] == "not_automated":
                    self.db.execute("UPDATE reqqa_cases SET automation_status = 'generation_failed', updated_at = ? "
                                    "WHERE id = ?", (now_iso(), c["id"]))
                    missing.append(c["id"])
        return {"automated": done, "not_generated": missing}

    def _scripts_by_case(self) -> dict[int, dict[str, Any]]:
        out: dict[int, dict[str, Any]] = {}
        studio = getattr(self.rt, "studio", None)
        try:
            inv = studio.inventory() if studio is not None else []
        except Exception:  # noqa: BLE001 - coverage still shows the TFS side
            inv = []
        if not inv:
            inv = [{**s, "last_result": None, "last_run_id": None} for s in self.rt.automation.scripts.list()]
        for s in inv:
            try:
                tc = int(str(s.get("test_case_id") or "").lstrip("#") or 0)
            except ValueError:
                continue
            if tc and (tc not in out or (s.get("last_run_at") or "") > (out[tc].get("last_run_at") or "")):
                out[tc] = s
        return out

    def sync_results(self, ids: list[int]) -> dict[str, int]:
        """The last execution result of each saved case's script becomes the case's execution status."""
        scripted = self._scripts_by_case()
        counts = {"passed": 0, "failed": 0, "blocked": 0, "not_run": 0}
        for rid in ids:
            for c in self.cases(rid):
                tc = c["tfs_test_case_id"]
                s = scripted.get(int(tc)) if tc else None
                status = c["execution_status"]
                if s and s.get("last_result"):
                    r = str(s["last_result"])
                    status = "passed" if r in PASS else "failed" if r in FAIL else "blocked" if r in BLOCK else status
                    self.db.execute("UPDATE reqqa_cases SET execution_status = ?, last_run_id = ?, script_id = "
                                    "COALESCE(script_id, ?), updated_at = ? WHERE id = ?",
                                    (status, s.get("last_run_id"), s.get("id"), now_iso(), c["id"]))
                counts[status if status in counts else "not_run"] += 1
        return counts

    # ---- coverage ---------------------------------------------------------------------------------------------------

    def coverage(self, ids: list[int]) -> dict[str, Any]:
        """Requirement coverage measured on acceptance criteria: a criterion is covered when at least one test case
        (generated here, by the AI generator, or made by hand and tagged / matched) traces to it."""
        scripted = self._scripts_by_case()
        unvalidated = {r["script_id"] for r in self.db.query("SELECT script_id, validation FROM reqqa_guided WHERE "
                                                              "script_id IS NOT NULL")
                       if (loads(r["validation"]) or {}).get("status") != "PASSED"}
        rows, gaps = [], []
        totals = {"requirements": 0, "covered_requirements": 0, "criteria": 0, "covered_criteria": 0, "test_cases": 0,
                  "automated": 0, "manual": 0, "passed": 0, "failed": 0, "blocked": 0, "not_run": 0}
        for rid in ids:
            a = self.analysis_of(rid)
            req = a["requirement"]
            local = {c["tfs_test_case_id"]: c for c in self.cases(rid) if c["tfs_test_case_id"]}
            try:
                links = self.rt.design.cases.case_links(rid, {"criteria": req["criteria"],
                                                              "existing": _fresh_cases(self.rt.tfs, req)})["links"]
            except QAError:
                links = [{"ac_id": r["ac_id"], "tfs_test_case_id": int(r["tfs_test_case_id"]), "title": r["test_case_title"],
                          "source": "stored"} for r in self.rt.design.cases._trace(rid)]
            by_ac: dict[str, set[int]] = {c["id"]: set() for c in req["criteria"]}
            titles: dict[int, str] = {}
            for ln in links:
                if ln["ac_id"] in by_ac:
                    by_ac[ln["ac_id"]].add(int(ln["tfs_test_case_id"]))
                    titles[int(ln["tfs_test_case_id"])] = ln.get("title") or ""
            tcs = sorted({t for s in by_ac.values() for t in s})
            counts = {"automated": 0, "manual": 0, "passed": 0, "failed": 0, "blocked": 0, "not_run": 0}
            cases_out = []
            for t in tcs:
                s = scripted.get(t)
                lc = local.get(t)
                auto = (bool(s) and s.get("id") not in unvalidated) or bool(
                    lc and lc["automation_status"] in ("automated", "guided_validated"))
                counts["automated" if auto else "manual"] += 1
                res = str((s or {}).get("last_result") or "")
                st = ("passed" if res in PASS else "failed" if res in FAIL else "blocked" if res in BLOCK else
                      (lc["execution_status"] if lc and lc["execution_status"] in counts else "not_run"))
                counts[st] += 1
                cases_out.append({"id": t, "title": titles.get(t) or (lc or {}).get("title"), "automated": auto,
                                  "status": st, "script_id": (s or {}).get("id") or (lc or {}).get("script_id")})
            uncovered = [{"ac_id": k, "text": next(c["text"] for c in req["criteria"] if c["id"] == k)}
                         for k, v in by_ac.items() if not v]
            gaps += [{"requirement": req["ref"], **u} for u in uncovered]
            n_ac = len(req["criteria"])
            covered = n_ac - len(uncovered)
            rows.append({"id": req["id"], "ref": req["ref"], "kind": req["kind_label"], "title": req["title"],
                         "url": req.get("url"), "criteria": n_ac, "covered_criteria": covered,
                         "coverage": round(100 * covered / n_ac, 1) if n_ac else 0.0, "test_cases": len(tcs), **counts,
                         "automation_coverage": round(100 * counts["automated"] / len(tcs), 1) if tcs else 0.0,
                         "uncovered": uncovered, "cases": cases_out,
                         "by_criterion": [{"ac_id": k, "test_cases": sorted(v)} for k, v in by_ac.items()],
                         "note": None if n_ac else "No acceptance criteria: coverage cannot be measured"})
            totals["requirements"] += 1
            totals["covered_requirements"] += int(bool(n_ac) and not uncovered)
            totals["criteria"] += n_ac
            totals["covered_criteria"] += covered
            totals["test_cases"] += len(tcs)
            for k in counts:
                totals[k] += counts[k]
        totals["not_covered_requirements"] = totals["requirements"] - totals["covered_requirements"]
        totals["coverage"] = round(100 * totals["covered_criteria"] / totals["criteria"], 1) if totals["criteria"] else 0.0
        totals["automation_coverage"] = (round(100 * totals["automated"] / totals["test_cases"], 1)
                                         if totals["test_cases"] else 0.0)
        return {"rows": rows, "totals": totals, "gaps": gaps,
                "note": "Coverage = acceptance criteria with at least one traced test case / all criteria. It is not "
                        "the number of generated test cases; execution results are counted separately."}

    def traceability(self, ids: list[int], *, title: str, progress: Progress = _quiet) -> dict[str, Any]:
        """Record the latest execution result of every saved case in TFS (a test run on the plan's test points), then
        measure coverage. Screenshots and scripts are already attached to the test cases and failed-run drafts."""
        self.sync_results(ids)
        rows = []
        for rid in ids:
            for c in self.cases(rid):
                if c["tfs_test_case_id"] and c["execution_status"] in ("passed", "failed", "blocked"):
                    rows.append({"test_case_id": c["tfs_test_case_id"], "name": c["title"], "run_id": c.get("last_run_id"),
                                 "status": {"passed": "PASSED", "failed": "FAILED", "blocked": "SKIPPED"}[c["execution_status"]]})
        published: dict[str, Any] = {"runs": [], "errors": []}
        if rows:
            progress(f"Recording {len(rows)} execution results in TFS.")
            try:
                published = self.rt.tfs.publish_results(title, rows)
            except QAError as exc:
                published = {"runs": [], "errors": [exc.message]}
        progress("Measuring requirement coverage by acceptance criterion.")
        cov = self.coverage(ids)
        return {"coverage": cov, "published": published, "results": len(rows)}

    # ---- defects ----------------------------------------------------------------------------------------------------

    def verify_defects(self, ids: list[int]) -> list[dict[str, Any]]:
        """For each defect: did its reproduction and fix verification cases pass? Nothing is changed in TFS."""
        out = []
        for rid in ids:
            a = self.analysis_of(rid)
            if a["requirement"]["kind"] != "defect":
                continue
            cs = [c for c in self.cases(rid) if c["category"] in ("reproduction", "fix_verification")]
            st = [c["execution_status"] for c in cs]
            if cs and all(s == "passed" for s in st):
                verdict, say = "fixed", "the reproduction and fix verification tests passed: the fix is verified"
            elif any(s == "failed" for s in st):
                verdict, say = "not_fixed", "a reproduction or fix verification test failed: the defect still occurs"
            else:
                verdict, say = "not_verified", "the verification tests have not run yet (or need a person)"
            out.append({"id": rid, "ref": a["requirement"]["ref"], "verdict": verdict, "say": say,
                        "cases": [{"id": c["id"], "title": c["title"], "status": c["execution_status"]} for c in cs],
                        "note": "The defect's state in TFS is not changed: close or reopen it through your workflow."})
        return out

    def draft_bug_for_case(self, case_id: int, *, actual: str, run_id: str | None = None,
                           evidence: list[dict[str, Any]] | None = None, browser: str | None = None,
                           console: list[str] | None = None, network: list[str] | None = None,
                           step_index: int | None = None) -> dict[str, Any]:
        """A draft bug for a failed generated case (automated or guided). It waits on Defect Review for approval."""
        c = self.case(case_id)
        a = self.analysis_of(c["requirement_id"])
        req = a["requirement"]
        steps = c["body"]["steps"]
        upto = steps if step_index is None else steps[:step_index + 1]
        expected = (steps[step_index]["expected"] if step_index is not None and step_index < len(steps) else
                    steps[-1]["expected"] if steps else "") or "As the requirement states"
        repro = "<ol>" + "".join(f"<li>{html.escape(s['action'])}</li>" for s in upto) + "</ol>" + \
                f"<p><strong>Expected:</strong> {html.escape(expected)}</p><p><strong>Actual:</strong> {html.escape(actual)}</p>" + \
                f"<p><strong>Requirement:</strong> {html.escape(req['ref'])} {html.escape(req['title'])}</p>" + \
                (f"<p><strong>Test case:</strong> #{c['tfs_test_case_id']} {html.escape(c['title'])}</p>" if c["tfs_test_case_id"] else "") + \
                (f"<p><strong>Browser:</strong> {html.escape(browser)}</p>" if browser else "") + \
                (f"<p><strong>Console errors:</strong></p><pre>{html.escape(chr(10).join(console[:20]))}</pre>" if console else "") + \
                (f"<p><strong>Network failures:</strong></p><pre>{html.escape(chr(10).join(network[:20]))}</pre>" if network else "")
        sev = 2 if int(c["body"].get("priority") or 2) <= 1 else 3
        d = self.rt.defects.evidence_draft(
            source="functional", module="Requirement-Driven QA", title=f"{req['ref']}: {c['title'][:160]} - {actual[:60]}",
            severity=sev, priority=int(c["body"].get("priority") or 2), repro_steps=repro,
            facts={"requirement_id": req["id"], "requirement": req["ref"], "test_case": c["tfs_test_case_id"],
                   "expected": expected, "actual": actual, "browser": browser, "environment":
                   (req.get("defect") or {}).get("environment") or None, "console": (console or [])[:20],
                   "network": (network or [])[:20]},
            run_id=run_id or f"REQQA-{c['id']}", signature_seed=f"{req['id']}|{c['case_key']}|{actual[:80]}",
            test_case_id=str(c["tfs_test_case_id"]) if c["tfs_test_case_id"] else None, source_ref=f"WI:{req['id']}",
            evidence=evidence or [])
        return d

    # ---- misc -------------------------------------------------------------------------------------------------------

    def _base_url(self, reqs: list[dict[str, Any]]) -> str | None:
        try:
            scripts = self.rt.automation.scripts.list()
        except Exception:  # noqa: BLE001
            scripts = []
        return next((s.get("base_url") for s in scripts if s.get("base_url")), None)


def _case_row(r: dict[str, Any]) -> dict[str, Any]:
    return {**r, "ac_ids": loads(r["ac_ids"]) if r.get("ac_ids") else [], "body": loads(r["body"]),
            "data": loads(r["data"]) if r.get("data") else {}}


def _ready(item: dict[str, Any], rule: dict[str, Any]) -> tuple[bool, str]:
    state = item.get("state") or ""
    tags = [t.strip().lower() for t in str(item.get("tags") or "").split(";") if t.strip()]
    if state.lower() in {s.lower() for s in rule.get("states") or []}:
        return True, f"state {state}"
    tag = next((t for t in tags if t in (rule.get("tags") or [])), None)
    if tag:
        return True, f"tag {tag}"
    return False, f"state {state or 'unknown'} is not a ready-for-testing state"


def _safe(fn: Callable[[], Any], default: Any) -> Any:
    try:
        return fn()
    except QAError:
        return default


def _fresh_cases(tfs: Any, req: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        d = tfs.detail(int(req["id"]))
        return [{"id": int(t["id"]), "title": t.get("title"), "state": t.get("state")}
                for t in (d.get("traceability") or {}).get("test_cases") or []]
    except QAError:
        return list(req.get("existing_test_cases") or [])


def _scope_key(ids: list[int]) -> str:
    return ",".join(str(i) for i in sorted({int(x) for x in ids}))


def _browsers(rt: Any) -> list[str]:
    try:
        from ..automation import browser as bm

        avail = bm.available() if hasattr(bm, "available") else None
    except Exception:  # noqa: BLE001
        avail = None
    names = [b.get("name") if isinstance(b, dict) else str(b) for b in (avail or [])]
    out = [n for n in names if n] or ["Chromium (Microsoft Edge / Google Chrome)", "Firefox", "WebKit (Safari engine)"]
    return out


def _plain_strategy(doc: dict[str, Any]) -> str:
    t = [f"Test Strategy ({doc['scope_label']}), generated by SkyGuard {doc['generated_at']}"]
    t.append("Objectives: " + "; ".join(doc["objectives"]))
    t.append("Testing types: " + "; ".join(f"{x['name']} ({x['reason']})" for x in doc["testing_types"]))
    t.append("Out of scope: " + "; ".join(doc["out_of_scope"]))
    t.append("Risks: " + "; ".join(f"{r['ref']} {r['level']}: {r['why']}" for r in doc["risks"]))
    t.append("Entry: " + "; ".join(doc["entry_criteria"]))
    t.append("Exit: " + "; ".join(doc["exit_criteria"]))
    return "\n".join(t)


def case_html(req: dict[str, Any], c: dict[str, Any]) -> str:
    body = c["body"]
    crit = {x["id"]: x["text"] for x in req["criteria"]}
    e = html.escape
    rows = "".join(f"<li><strong>{e(a)}</strong>: {e(crit.get(a, ''))}</li>" for a in c["ac_ids"])
    data_lines = test_data.lines(c.get("data") or {})
    return (sources.summary_html(req)
            + f"<p><strong>Objective:</strong> {e(body.get('objective') or '')}</p>"
            + f"<p><strong>Testing type:</strong> {e(analysis.TYPE_NAME.get(c['testing_type'], c['testing_type']))}"
            f" &middot; <strong>Category:</strong> {e(c['category'].replace('_', ' '))}</p>"
            + f"<p><strong>Preconditions:</strong> {e(body.get('preconditions') or '')}</p>"
            + (f"<p><strong>Covers:</strong></p><ul>{rows}</ul>" if rows else "")
            + (f"<h3>Test Data</h3><ul>{''.join(f'<li>{e(x)}</li>' for x in data_lines)}</ul>" if data_lines else "")
            + (f"<p><em>Expected results: {e(body.get('expected_source'))}.</em></p>" if body.get("expected_source") else "")
            + (f"<p><em>Not automatable: {e(c['not_automatable_reason'])}. Run it with Guided Browser Testing.</em></p>"
               if c.get("not_automatable_reason") else "")
            + f"<p><em>Generated by SkyGuard Requirement-Driven QA ({e(body.get('local_id') or '')}).</em></p>")
