"""23.18.0 Requirement-Driven QA and Guided Browser Testing API.

Work items (user stories, change requests, defects) from TFS -> analysis -> test strategy -> test plan and suites ->
traceable test cases and data -> saved in TFS; coverage by acceptance criterion; defect verification; draft bugs.
Guided Browser Testing records a tester's actions with screenshots per step and turns them into a Playwright script
linked to the work item. View-only accounts can read; the sign-in guard refuses their writes.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

from ..errors import QAError
from ..runtime import Runtime
from .deps import runtime

router = APIRouter(prefix="/api/reqqa")
_SID = r"^GTS-[0-9]{8}-[0-9]{6}-[0-9A-F]{4}$"


def _ids(value: str | None) -> list[int]:
    out = []
    for x in (value or "").replace(";", ",").split(","):
        x = x.strip().lstrip("#")
        if x.isdigit():
            out.append(int(x))
    return out[:200]


class IdsIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=200)
    scope: Literal["item", "sprint"] = "item"
    label: str | None = Field(default=None, max_length=200)


class PlanIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=200)
    plan_id: int | None = None
    plan_name: str | None = Field(default=None, max_length=256)
    iteration: str | None = Field(default=None, max_length=400)
    strategy_id: int | None = None


class SaveIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=200)
    plan_id: int | None = None
    case_ids: list[int] | None = Field(default=None, max_length=2000)


class CaseIn(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    objective: str | None = Field(default=None, max_length=2000)
    preconditions: str | None = Field(default=None, max_length=2000)
    priority: int | None = Field(default=None, ge=1, le=4)
    steps: list[dict[str, Any]] | None = Field(default=None, max_length=100)
    data: dict[str, Any] | None = None


class FailIn(BaseModel):
    actual: str = Field(min_length=3, max_length=2000)


class GuidedIn(BaseModel):
    requirement_id: int
    case_id: int | None = None
    start_url: str = Field(min_length=8, max_length=2000, pattern=r"^https?://")
    browser: Literal["chromium", "firefox", "webkit", "msedge", "chrome"] = "chromium"
    headless: bool = False
    credential_role: str | None = Field(default=None, max_length=60)


class StopIn(BaseModel):
    validate_script: bool = Field(default=True, alias="validate")


class StepsIn(BaseModel):
    steps: list[dict[str, Any]] = Field(max_length=500)


class ApproveIn(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    ac_ids: list[str] | None = Field(default=None, max_length=100)
    publish: bool = True


def _svc(rt: Runtime) -> Any:
    svc = getattr(rt, "reqqa", None)
    if svc is None:
        raise QAError("REQQA_UNAVAILABLE", "Requirement-Driven QA is not available in this runtime.", status=503)
    return svc


# ---- work items, analysis ----------------------------------------------------------------------------------------


@router.get("/work-items")
def work_items(sprint: str | None = None, kinds: str | None = None, ids: str | None = None, all: bool = False,
               rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    kind_list = [k for k in (kinds or "story,cr,defect").split(",") if k]
    return {"ok": True, **_svc(rt).find(sprint=sprint, kinds=kind_list, ids=_ids(ids) or None, ready_only=not all)}


@router.post("/analyze")
def analyze(body: IdsIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    out = _svc(rt).analyze(body.ids, scope=body.scope)
    return {"ok": True, "analyses": [_public(a, _svc(rt)) for a in out]}


@router.get("/requirements/{item_id}")
def requirement(item_id: int, refresh: bool = False, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    svc = _svc(rt)
    return {"ok": True, **_public(svc.analysis_of(item_id, refresh=refresh), svc)}


def _public(a: dict[str, Any], svc: Any) -> dict[str, Any]:
    rid = a["requirement"]["id"]
    return {"requirement": a["requirement"], "testing_types": a["testing_types"], "impact": a["impact"],
            "dependencies": a["dependencies"], "area": a["area"], "analysed_at": a["analysed_at"],
            "cases": svc.cases(rid), "manual": a["manual"],
            "guided": svc.rt.guided_testing.list(rid) if getattr(svc.rt, "guided_testing", None) else []}


@router.put("/cases/{case_id}")
def update_case(case_id: int, body: CaseIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"ok": True, "case": _svc(rt).update_case(case_id, body.model_dump(exclude_none=True))}


@router.post("/cases/{case_id}/draft-bug")
def case_bug(case_id: int, body: FailIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"ok": True, "draft": _svc(rt).draft_bug_for_case(case_id, actual=body.actual)}


# ---- strategy, plan, cases ---------------------------------------------------------------------------------------


@router.post("/strategy")
def make_strategy(body: IdsIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    doc = _svc(rt).strategy(body.ids, scope=body.scope, scope_label=body.label)
    return {"ok": True, "strategy": doc}


@router.get("/strategy/{strategy_id}", response_model=None)
def get_strategy(strategy_id: int, format: Literal["json", "html"] = "json",
                 rt: Runtime = Depends(runtime)) -> Any:
    doc = _svc(rt).strategy_doc(strategy_id)
    if format == "html":
        return HTMLResponse("<!doctype html><meta charset=utf-8><title>Test Strategy</title><style>body{font-family:"
                            "Segoe UI,Arial,sans-serif;max-width:1000px;margin:24px auto}table{border-collapse:collapse;"
                            "width:100%}td,th{border:1px solid #ccc;padding:4px 6px;text-align:left}</style>" + doc["html"])
    return {"ok": True, "strategy": doc}


@router.post("/plan")
def plan(body: PlanIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"ok": True, **_svc(rt).plan_and_suites(body.ids, plan_id=body.plan_id, plan_name=body.plan_name,
                                                   iteration=body.iteration, strategy_id=body.strategy_id)}


@router.post("/save-cases")
def save_cases(body: SaveIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"ok": True, **_svc(rt).save_cases(body.ids, plan_id=body.plan_id, only_case_ids=body.case_ids)}


@router.get("/coverage")
def coverage(ids: str = Query(min_length=1), rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    svc = _svc(rt)
    wanted = _ids(ids)
    if not wanted:
        raise QAError("VALIDATION_FAILED", "Give the work item ids.", status=422)
    svc.sync_results(wanted)
    return {"ok": True, **svc.coverage(wanted)}


@router.post("/verify-defects")
def verify(body: IdsIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    svc = _svc(rt)
    svc.sync_results(body.ids)
    return {"ok": True, "results": svc.verify_defects(body.ids)}


# ---- guided browser testing --------------------------------------------------------------------------------------


def _guided(rt: Runtime) -> Any:
    g = getattr(rt, "guided_testing", None)
    if g is None:
        raise QAError("GUIDED_UNAVAILABLE", "Guided Browser Testing is not available in this runtime.", status=503)
    return g


@router.post("/guided", status_code=202)
def guided_start(body: GuidedIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"ok": True, "guided": _guided(rt).start(requirement_id=body.requirement_id, case_id=body.case_id,
                                                    start_url=body.start_url, browser=body.browser,
                                                    headless=body.headless, credential_role=body.credential_role)}


@router.get("/guided")
def guided_list(requirement_id: int | None = None, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"ok": True, "sessions": _guided(rt).list(requirement_id)}


@router.get("/guided/{sid}")
def guided_get(sid: str, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"ok": True, "guided": _guided(rt).get(_check(sid))}


def _check(sid: str) -> str:
    import re

    if not re.match(_SID, sid or ""):
        raise QAError("GUIDED_NOT_FOUND", "Unknown guided test.", status=404)
    return sid


@router.post("/guided/{sid}/stop")
def guided_stop(sid: str, body: StopIn | None = None, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"ok": True, "guided": _guided(rt).stop(_check(sid), validate=(body.validate_script if body else True))}


@router.post("/guided/{sid}/validate")
def guided_validate(sid: str, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"ok": True, "guided": _guided(rt).validate(_check(sid))}


@router.put("/guided/{sid}/steps")
def guided_steps(sid: str, body: StepsIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"ok": True, "guided": _guided(rt).update(_check(sid), body.steps)}


@router.post("/guided/{sid}/approve")
def guided_approve(sid: str, body: ApproveIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"ok": True, "guided": _guided(rt).approve(_check(sid), title=body.title, ac_ids=body.ac_ids,
                                                      publish=body.publish)}


@router.post("/guided/{sid}/steps/{index}/fail")
def guided_fail(sid: str, index: int, body: FailIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"ok": True, **_guided(rt).report_failure(_check(sid), index, body.actual)}


@router.get("/guided/{sid}/screenshots/{name}")
def guided_shot(sid: str, name: str, rt: Runtime = Depends(runtime)) -> FileResponse:
    return FileResponse(_guided(rt).screenshot(_check(sid), name), media_type="image/png")


@router.get("/guided/{sid}/script", response_class=PlainTextResponse)
def guided_script(sid: str, rt: Runtime = Depends(runtime)) -> str:
    return _guided(rt).script_source(_check(sid))
