"""23.17.0 AI QA Orchestrator API (Voice Radar): plan an instruction, approve or reject it, follow, pause, resume,
cancel and retry it, answer a waiting step, and open its consolidated report and comparison evidence.

A plan never runs before POST .../approve (or "yes" said to a waiting plan). Approval, rejection and every step are
written to the plan's audit trail. View-only accounts may read plans but not create, approve or control them (the
sign-in guard refuses their POST requests).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from ..errors import QAError
from ..runtime import Runtime
from ..voice.service import public_mission
from .deps import runtime

router = APIRouter(prefix="/api/voice")

_ID = r"^MSN-[0-9]{8}-[0-9]{6}-[0-9A-F]{4}$"


class PlanIn(BaseModel):
    text: str = Field(min_length=1, max_length=6000)
    conversation_id: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")
    source: Literal["speech", "typed"] = "typed"


class ApproveIn(BaseModel):
    story_ids: list[int] | None = Field(default=None, max_length=500)
    skip: list[str] | None = Field(default=None, max_length=30)
    email_to: str | None = Field(default=None, max_length=1000)


class AnswerIn(BaseModel):
    to: str | None = Field(default=None, max_length=1000)
    cc: str | None = Field(default=None, max_length=1000)
    bcc: str | None = Field(default=None, max_length=1000)


class OrchestratorSettingsIn(BaseModel):
    high_load_users: int | None = Field(default=None, ge=1, le=100000)
    max_retries: int | None = Field(default=None, ge=0, le=5)
    retry_backoff_s: float | None = Field(default=None, ge=0, le=300)
    approve_each_gate: bool | None = None
    auto_run_without_gates: bool | None = None
    ready_states: list[str] | None = Field(default=None, max_length=30)
    ready_tags: list[str] | None = Field(default=None, max_length=30)
    security_wait_s: int | None = Field(default=None, ge=60, le=86400)


def _svc(rt: Runtime) -> Any:
    ms = getattr(rt.voice, "missions", None)
    if ms is None:
        raise QAError("MISSIONS_UNAVAILABLE", "The AI QA Orchestrator did not start; see the application log.", status=503)
    return ms


def _check(mission_id: str) -> str:
    if not re.match(_ID, mission_id):
        raise QAError("VALIDATION_FAILED", "Invalid plan id.", status=422)
    return mission_id


@router.post("/missions")
def plan(body: PlanIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    """Plan an instruction through the orchestrator directly (also when it names a single step)."""
    from skyguard_agent.translate import has_arabic, to_english

    text = body.text.strip()
    english = None
    if has_arabic(text):
        english = to_english(rt.voice.strip_wake_name(text), rt.voice._ai_chat())[0]
    denied = rt.voice._mission_denied()
    if denied:
        raise QAError("VIEW_ONLY", denied, status=403)
    m = _svc(rt).plan(text, conversation_id=body.conversation_id, english=english,
                      language="ar" if english else "en", source=body.source)
    from ..voice import mission_plan

    return {"mission": public_mission(m), "say": mission_plan.summary_line(m["plan"])}


@router.get("/missions")
def missions(conversation_id: str | None = Query(default=None, max_length=64, pattern=r"^[\w-]+$"),
             limit: int = Query(default=30, ge=1, le=200), rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"items": _svc(rt).list(conversation_id, limit)}


@router.get("/missions/{mission_id}")
def mission(mission_id: str, audit: bool = False, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    m = _svc(rt).get(_check(mission_id))
    out = public_mission(m)
    if audit:
        out["audit"] = m["audit"]
    return {"mission": out}


@router.post("/missions/{mission_id}/approve")
def approve(mission_id: str, body: ApproveIn | None = None, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    denied = rt.voice._mission_denied()
    if denied:
        raise QAError("VIEW_ONLY", denied, status=403)
    b = body or ApproveIn()
    m = _svc(rt).approve(_check(mission_id), story_ids=b.story_ids, skip=b.skip,
                         answers={"email_to": b.email_to} if b.email_to else None)
    return {"mission": public_mission(m)}


@router.post("/missions/{mission_id}/{action}")
def control(mission_id: str, action: Literal["reject", "cancel", "pause", "resume"],
            rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    ms = _svc(rt)
    m = getattr(ms, action)(_check(mission_id))
    return {"mission": public_mission(m), "pause_requested": bool(m.get("pause_requested"))}


@router.post("/missions/{mission_id}/steps/{step_key}/retry")
def retry(mission_id: str, step_key: str, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    if not re.match(r"^[a-z_]{3,30}\d?$", step_key):
        raise QAError("VALIDATION_FAILED", "Invalid step.", status=422)
    return {"mission": public_mission(_svc(rt).retry(_check(mission_id), step_key))}


@router.post("/missions/{mission_id}/steps/{step_key}/answer")
def answer(mission_id: str, step_key: str, body: AnswerIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    if not re.match(r"^[a-z_]{3,30}\d?$", step_key):
        raise QAError("VALIDATION_FAILED", "Invalid step.", status=422)
    return {"mission": public_mission(_svc(rt).answer(_check(mission_id), step_key, body.model_dump(exclude_none=True)))}


@router.get("/missions/{mission_id}/report")
def report(mission_id: str, format: str = Query("html", pattern="^(html|pdf)$"), rt: Runtime = Depends(runtime)) -> Any:
    m = _svc(rt).get(_check(mission_id))
    rep = (m.get("context") or {}).get("report") or {}
    folder = Path(rep["folder"]) if rep.get("folder") else None
    if folder is None or not folder.is_dir():
        raise QAError("MISSION_NO_REPORT", "This plan has no report yet.", status=404)
    if format == "pdf":
        pdf = folder / "report.pdf"
        if not pdf.is_file():
            raise QAError("MISSION_NO_PDF", "The PDF could not be made; the HTML report is available.", status=404)
        return FileResponse(pdf, media_type="application/pdf", filename=f"{m['id']}-QA-report.pdf")
    return HTMLResponse((folder / "report.html").read_text(encoding="utf-8"))


@router.get("/missions/{mission_id}/evidence/{step_key}/{name}")
def evidence(mission_id: str, step_key: str, name: str, rt: Runtime = Depends(runtime)) -> Any:
    """A screenshot or diff image of the comparison step."""
    if not re.match(r"^[a-z_]{3,30}\d?$", step_key) or not re.match(r"^[a-z0-9-]{1,60}\.(png|json)$", name):
        raise QAError("VALIDATION_FAILED", "Invalid evidence name.", status=422)
    path = rt.paths.evidence / _check(mission_id) / step_key / name
    if not path.is_file():
        raise QAError("EVIDENCE_NOT_FOUND", "That evidence file does not exist.", status=404)
    return FileResponse(path, media_type="image/png" if name.endswith(".png") else "application/json")


@router.get("/orchestrator-settings")
def get_settings(rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    return {"settings": _svc(rt).config()}


@router.put("/orchestrator-settings")
def put_settings(body: OrchestratorSettingsIn, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
    patch = body.model_dump(exclude_none=True)
    for k in ("ready_states", "ready_tags"):
        if k in patch:
            patch[k] = [" ".join(str(x).split())[:60] for x in patch[k] if str(x).strip()]
    rt.settings.update({"orchestrator": patch})
    return {"settings": _svc(rt).config()}
