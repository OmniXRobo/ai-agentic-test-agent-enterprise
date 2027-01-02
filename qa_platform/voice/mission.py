"""23.17.0 AI QA Orchestrator (Master QA Orchestrator): runs an approved plan with the agents that already exist.

Voice Radar (the AI Voice Command Center) sends one instruction. ``MissionService.plan`` turns it into a plan
(mission_plan.py) and keeps it waiting for approval; nothing runs yet. After the person approves (the Approve button,
or "yes" / "confirm" / "نعم" said or typed while the plan waits), the plan's steps run one after the other on a
background thread, in dependency order:

* each step is done by an existing agent through the same code the pages and the single voice commands use
  (TFS service, Test Planning, Test Case Design, Test Data, Script Studio, the Playwright runner, the recorded-script
  runner, Defect Intelligence, JMeter, Security Testing, Integration Comparison, Reporting, the configured email);
* the conversation is the shared context: the stories found, the plan created, the test cases saved and the scripts
  generated are used by the next steps and by the next instruction ("now automate them");
* a step whose hard dependency failed is blocked, not run on missing input; a recoverable TFS or AI error is retried;
* a step that needs the person (a guided flow not recorded yet, a missing email address) waits for them and the plan
  goes on with the steps that do not depend on it;
* every change is an event (the Agent Workflow cards and the Command Center update live) and an audit row.

Nothing here is simulated: a step reports what its agent really returned, and a step that did not run says why.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from ..agents.base import BaseAgent, new_run_id
from ..auth import carry_user, current_user
from ..clock import now, now_iso
from ..design import testing_types
from ..design.service import plan_name
from ..errors import QAError
from ..events import names
from ..logging_setup import get_logger
from ..storage.db import dumps, loads
from ..tfs import readiness
from . import mission_plan, privacy
from .intents import Intent
from .model import Conversation

log = get_logger("voice.mission")

RECOVERABLE = {"TFS_UNREACHABLE", "TFS_TIMEOUT", "TFS_HTTP_ERROR", "AI_TIMEOUT", "AI_UNREACHABLE", "LLM_TIMEOUT",
               "AI_UNAVAILABLE"}
FINAL = {"completed", "completed_with_issues", "failed", "cancelled", "rejected"}
YES = re.compile(r"^\s*(yes|yeah|yep|ok|okay|sure|go|go ahead|start|proceed|confirm(ed)?|approve(d)?|do it|yes please|"
                 r"نعم|أيوه|ايوه|اي|موافق|تمام|ابدأ|ابدا|أكد|اكد)\s*[.!]*\s*$", re.I)
NO = re.compile(r"^\s*(no|nope|cancel|stop|reject|don't|do not|abort|لا|الغ|ألغ|إلغاء|الغاء|وقف)\b", re.I)
DEFAULTS = {"high_load_users": 100, "max_retries": 2, "retry_backoff_s": 5.0, "step_timeout_s": 4 * 3600,
            "approve_each_gate": False, "auto_run_without_gates": False, "ready_states": [], "ready_tags": ["ready for test", "ready for testing", "ready for qa"],
            "bugs_in_tfs_without_review": False, "security_wait_s": 3600}


class MasterOrchestrator(BaseAgent):
    """The existing QA Orchestration Agent card, now coordinating approved plans (no second orchestrator agent)."""
    agent_id = "orchestration"


class _Cancelled(Exception):
    pass


class _NeedsYou(Exception):
    """The step cannot go on without the person (record a flow, give an address). Not a failure of the agent."""


def _n(n: int, word: str) -> str:
    if n == 1:
        return f"{n} {word}"
    return f"{n} {word[:-1]}ies" if word.endswith("y") and word[-2:-1] not in "aeiou" else f"{n} {word}s"


class MissionService:
    def __init__(self, voice: Any, rt: Any) -> None:
        self.voice = voice
        self.rt = rt
        self.db = rt.db
        self.agent = MasterOrchestrator(rt.bus)
        self._threads: dict[str, threading.Thread] = {}
        self._flags: dict[str, dict[str, threading.Event]] = {}
        self._lock = threading.Lock()
        self.pw_factory: Any = None  # tests: a Playwright stand-in for the comparison

    # ---- settings -------------------------------------------------------------------------------------------------

    def config(self) -> dict[str, Any]:
        return {**DEFAULTS, **(self.rt.settings.section("orchestrator") or {})}

    # ---- storage --------------------------------------------------------------------------------------------------

    def _save(self, m: dict[str, Any]) -> None:
        self.db.execute("UPDATE missions SET status = ?, steps = ?, context = ?, approved_by = ?, approved_at = ?, "
                        "started_at = ?, finished_at = ?, summary = ?, plan = ? WHERE id = ?",
                        (m["status"], dumps(m["steps"]), dumps(m["context"]), m.get("approved_by"), m.get("approved_at"),
                         m.get("started_at"), m.get("finished_at"), m.get("summary"), dumps(m["plan"]), m["id"]))

    def get(self, mission_id: str) -> dict[str, Any]:
        row = self.db.query_one("SELECT * FROM missions WHERE id = ?", (mission_id,))
        if not row:
            raise QAError("MISSION_NOT_FOUND", f"Plan {mission_id} does not exist.", status=404)
        for k in ("steps", "context", "plan"):
            row[k] = loads(row[k]) if row.get(k) else ({} if k != "steps" else [])
        row["audit"] = self.db.query("SELECT at, actor, action, detail FROM mission_audit WHERE mission_id = ? ORDER BY id",
                                     (mission_id,))
        return row

    def list(self, conversation_id: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        sql = "SELECT id, conversation_id, instruction, status, created_at, finished_at, summary, created_by FROM missions"
        args: tuple[Any, ...] = ()
        if conversation_id:
            sql += " WHERE conversation_id = ?"
            args = (conversation_id,)
        return self.db.query(sql + " ORDER BY created_at DESC LIMIT ?", args + (limit,))

    def _audit(self, mission_id: str, action: str, detail: str = "") -> None:
        u = current_user()
        self.db.execute("INSERT INTO mission_audit (mission_id, at, actor, action, detail) VALUES (?,?,?,?,?)",
                        (mission_id, now_iso(), getattr(u, "username", None) or "local user", action, detail[:2000]))

    def recover(self) -> int:
        """Plans that were running when SkyGuard stopped become interrupted; Resume continues them."""
        cur = self.db.execute("UPDATE missions SET status = 'interrupted' WHERE status IN ('running', 'paused')")
        return cur.rowcount or 0

    # ---- planning -------------------------------------------------------------------------------------------------

    def awaiting(self, conversation_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT id FROM missions WHERE conversation_id = ? AND status IN ('awaiting_approval', "
                                "'awaiting_review') ORDER BY created_at DESC LIMIT 1", (conversation_id,))
        return self.get(row["id"]) if row else None

    def in_session(self, conversation_id: str) -> bool:
        row = self.db.query_one("SELECT id FROM missions WHERE conversation_id = ? AND created_at > ? LIMIT 1",
                                (conversation_id, _hours_ago(8)))
        return row is not None

    def plan(self, text: str, *, conversation_id: str, english: str | None = None, language: str = "en",
             source: str = "typed", kinds: list[str] | None = None) -> dict[str, Any]:
        conv: Conversation = self.voice._conv(conversation_id)
        instruction = english or text
        cfg = self.config()
        u = current_user()
        mine = getattr(u, "email", None) or None
        if not mine and getattr(self.rt, "mailer", None) is not None:
            mine = (mission_plan.EMAIL_RE.findall(str(self.rt.mailer.config().get("default_to") or "")) or [None])[0]
        plan = mission_plan.build_plan(instruction, self._context(conv), self_email=mine,
                                       high_load_users=int(cfg["high_load_users"]), kinds=kinds)
        if not plan["steps"]:
            raise QAError("MISSION_EMPTY", "I couldn't find a QA task in that instruction. Say, for example: check TFS for "
                                           "the user stories ready for testing and create their test cases.", status=422)
        # an older plan still waiting in this conversation is replaced, never run by a later "yes"
        self.db.execute("UPDATE missions SET status = 'rejected', finished_at = ? WHERE conversation_id = ? AND status IN "
                        "('awaiting_approval')", (now_iso(), conversation_id))
        mission_id = f"MSN-{now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
        steps = [{**s, "status": "pending", "attempts": 0, "log": [], "output": None, "result": None, "error": None,
                  "link": None, "started_at": None, "finished_at": None} for s in plan["steps"]]
        stored = privacy.redact(text)
        self.db.execute("INSERT INTO missions (id, conversation_id, instruction, english, language, source, status, plan, "
                        "steps, context, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (mission_id, conversation_id, stored, privacy.redact(instruction), language, source,
                         "awaiting_approval", dumps(plan), dumps(steps), dumps({}), getattr(u, "username", None),
                         now_iso()))
        self._audit(mission_id, "planned", f"{len(steps)} steps: " + ", ".join(s["kind"] for s in steps))
        self.agent.emit(names.MISSION_PLANNED, f"Plan ready for approval: {len(steps)} steps",
                        run_id=mission_id, details={"conversation_id": conversation_id, "mission_id": mission_id})
        m = self.get(mission_id)
        if cfg["auto_run_without_gates"] and not plan["gates"] and not plan["questions"]:
            return self.approve(mission_id, auto=True)
        return m

    def _context(self, conv: Conversation) -> dict[str, Any]:
        return {"sprint": conv.sprint, "story_ids": list(getattr(conv, "story_ids", []) or []),
                "work_item_ids": list(getattr(conv, "work_item_ids", []) or []),
                "test_plan_id": conv.test_plan_id, "test_plan_name": conv.test_plan_name, "base_url": conv.base_url,
                "saved_case_ids": list(conv.saved_case_ids), "script_ids": list(conv.script_ids)}

    # ---- control --------------------------------------------------------------------------------------------------

    def approve(self, mission_id: str, *, auto: bool = False, answers: dict[str, Any] | None = None,
                story_ids: list[int] | None = None, skip: list[str] | None = None) -> dict[str, Any]:
        m = self.get(mission_id)
        answers = answers or {}
        if m["status"] == "awaiting_review":
            return self._continue_after_review(m, story_ids)
        if m["status"] != "awaiting_approval":
            raise QAError("MISSION_STATE", f"This plan is {m['status'].replace('_', ' ')}; only a plan waiting for approval "
                                           "can be approved.", status=409)
        for s in m["steps"]:
            if skip and s["key"] in skip:
                s["status"] = "skipped"
                s["output"] = "Left out when the plan was approved."
            if s["kind"] == "email" and answers.get("email_to"):
                addrs = mission_plan.EMAIL_RE.findall(str(answers["email_to"]))
                if addrs:
                    s["params"]["to"] = addrs
        u = current_user()
        m["status"] = "running"
        m["approved_by"] = "automatic policy (no approval gates)" if auto else (getattr(u, "username", None) or "local user")
        m["approved_at"] = m["started_at"] = now_iso()
        self._save(m)
        self._audit(mission_id, "approved", "automatic: the plan has no approval gates" if auto else
                    "gates: " + (", ".join(m["plan"].get("gate_labels") or []) or "none"))
        self._start(m)
        return self.get(mission_id)

    def reject(self, mission_id: str, reason: str = "") -> dict[str, Any]:
        m = self.get(mission_id)
        if m["status"] not in ("awaiting_approval", "awaiting_review"):
            raise QAError("MISSION_STATE", "Only a plan that waits for you can be rejected; stop a running one with Cancel.",
                          status=409)
        m["status"], m["finished_at"] = "rejected", now_iso()
        for s in m["steps"]:
            if s["status"] in ("pending", "waiting"):
                s["status"] = "cancelled"
        self._save(m)
        self._audit(mission_id, "rejected", reason)
        self._emit(m, None, "The plan was cancelled. Nothing more was done.", final=True)
        return self.get(mission_id)

    def cancel(self, mission_id: str) -> dict[str, Any]:
        m = self.get(mission_id)
        if m["status"] in ("awaiting_approval", "awaiting_review"):
            return self.reject(mission_id, "cancelled")
        flags = self._flags.get(mission_id)
        if m["status"] in FINAL:
            return m
        if flags:
            flags["cancel"].set()
            flags["resume"].set()
        else:  # interrupted: nothing runs, so it is cancelled at once
            m["status"], m["finished_at"] = "cancelled", now_iso()
            self._save(m)
        self._audit(mission_id, "cancel requested")
        self._stop_running_work()
        return self.get(mission_id)

    def pause(self, mission_id: str) -> dict[str, Any]:
        flags = self._flags.get(mission_id)
        if not flags:
            raise QAError("MISSION_STATE", "This plan is not running.", status=409)
        flags["resume"].clear()
        self._audit(mission_id, "pause requested", "the step that is running finishes first")
        m = self.get(mission_id)
        self._emit(m, None, "Pausing. The step that is running finishes; the next one waits until you resume.")
        return {**m, "pause_requested": True}

    def resume(self, mission_id: str) -> dict[str, Any]:
        m = self.get(mission_id)
        flags = self._flags.get(mission_id)
        if flags and not flags["resume"].is_set():
            flags["resume"].set()
            self._audit(mission_id, "resumed")
            return self.get(mission_id)
        if m["status"] in ("interrupted", "completed_with_issues", "failed"):
            for s in m["steps"]:
                if s["status"] in ("running", "blocked", "failed", "needs_you", "cancelled"):
                    s["status"] = "pending"
            m["status"], m["finished_at"] = "running", None
            self._save(m)
            self._audit(mission_id, "resumed", "from the first step that did not complete")
            self._start(m)
            return self.get(mission_id)
        raise QAError("MISSION_STATE", f"This plan is {m['status'].replace('_', ' ')} and cannot be resumed.", status=409)

    def retry(self, mission_id: str, step_key: str) -> dict[str, Any]:
        m = self.get(mission_id)
        if self._flags.get(mission_id):
            raise QAError("MISSION_STATE", "Wait until the plan stops, then retry the step.", status=409)
        step = next((s for s in m["steps"] if s["key"] == step_key), None)
        if step is None:
            raise QAError("MISSION_STEP", f"The plan has no step {step_key}.", status=404)
        if step["status"] not in ("failed", "needs_you", "blocked", "cancelled", "completed"):
            raise QAError("MISSION_STATE", "Only a failed, waiting or finished step can be retried.", status=409)
        keys = _downstream(m["steps"], step_key)
        for s in m["steps"]:
            if s["key"] in keys and s["status"] != "skipped":
                s["status"] = "pending"
        m["status"], m["finished_at"] = "running", None
        self._save(m)
        self._audit(mission_id, "retry", step_key)
        self._start(m, only=keys)
        return self.get(mission_id)

    def answer(self, mission_id: str, step_key: str, values: dict[str, Any]) -> dict[str, Any]:
        """Give what a waiting step asked for (an email address), then retry it."""
        m = self.get(mission_id)
        step = next((s for s in m["steps"] if s["key"] == step_key), None)
        if step is None:
            raise QAError("MISSION_STEP", f"The plan has no step {step_key}.", status=404)
        if step["kind"] == "email":
            addrs = mission_plan.EMAIL_RE.findall(str(values.get("to") or ""))
            if not addrs:
                raise QAError("EMAIL_NO_RECIPIENT", "Give at least one email address.", status=422)
            step["params"]["to"] = addrs
            for k in ("cc", "bcc"):
                if values.get(k):
                    step["params"][k] = mission_plan.EMAIL_RE.findall(str(values[k]))
        self._save(m)
        return self.retry(mission_id, step_key)

    def _stop_running_work(self) -> None:
        for fn in (lambda: [self.rt.performance.stop(r) for r in self.rt.performance.running()],
                   lambda: [self.rt.automation.runner.stop(r) for r in self.rt.automation.runner.running()]):
            try:
                fn()
            except Exception:  # noqa: BLE001 - stopping is best effort; the plan itself stops after the step
                pass

    # ---- running --------------------------------------------------------------------------------------------------

    def _start(self, m: dict[str, Any], only: set[str] | None = None) -> None:
        with self._lock:
            if m["id"] in self._threads and self._threads[m["id"]].is_alive():
                return
            flags = {"cancel": threading.Event(), "resume": threading.Event()}
            flags["resume"].set()
            self._flags[m["id"]] = flags
            t = threading.Thread(target=carry_user(lambda: self._run(m["id"], only)), name=f"mission-{m['id']}", daemon=True)
            self._threads[m["id"]] = t
        t.start()

    def wait(self, mission_id: str, timeout: float = 60) -> dict[str, Any]:
        """Tests and the API's ?wait: block until the plan stops running (or the timeout)."""
        t = self._threads.get(mission_id)
        if t:
            t.join(timeout)
        return self.get(mission_id)

    def _run(self, mission_id: str, only: set[str] | None) -> None:
        m = self.get(mission_id)
        conv: Conversation = self.voice._conv(m["conversation_id"])
        flags = self._flags[mission_id]
        self._emit(m, None, f"Plan approved. Starting {_n(len([s for s in m['steps'] if s['status'] == 'pending']), 'step')}.")
        try:
            with self.agent.activity(f"Coordinating the QA plan: {_short(m['english'] or m['instruction'])}",
                                     run_id=mission_id, conversation_id=m["conversation_id"]) as act:
                for step in m["steps"]:
                    if only is not None and step["key"] not in only:
                        continue
                    if step["status"] != "pending":
                        continue
                    if flags["cancel"].is_set():
                        raise _Cancelled()
                    if not flags["resume"].is_set():
                        m["status"] = "paused"
                        self._save(m)
                        self._audit(mission_id, "paused", f"before {step['key']}")
                        self._emit(m, step, f"Paused before step {self._num(m, step)}: {step['title']}. Say resume or press Resume.")
                        while not flags["resume"].wait(0.5):
                            pass
                        if flags["cancel"].is_set():
                            raise _Cancelled()
                        m["status"] = "running"
                        self._save(m)
                        self._emit(m, step, "Resumed.")
                    blocked = self._blocked_by(m, step)
                    if blocked:
                        step.update(status="blocked", finished_at=now_iso(),
                                    output=f"Not run, because {blocked} did not complete.")
                        self._save(m)
                        self._audit(mission_id, "step blocked", f"{step['key']}: {step['output']}")
                        self._emit(m, step, f"Step {self._num(m, step)} not run: {step['output']}")
                        continue
                    self._run_step(m, step, conv, act, flags)
                    if m["status"] == "awaiting_review":
                        return  # the person chooses the stories; approve() continues the plan
                act.complete(self._final_line(m))
        except _Cancelled:
            for s in m["steps"]:
                if s["status"] in ("pending", "running"):
                    s["status"] = "cancelled"
            m["status"], m["finished_at"] = "cancelled", now_iso()
            self._save(m)
            self._audit(mission_id, "cancelled")
            self._emit(m, None, "The plan was cancelled. Finished steps and their results are kept.", final=True)
            return
        except Exception as exc:  # noqa: BLE001 - reported, never silent
            log.exception("Mission failed")
            m["status"], m["finished_at"] = "failed", now_iso()
            m["summary"] = f"The orchestrator stopped because of an unexpected error: {type(exc).__name__}."
            self._save(m)
            self._emit(m, None, m["summary"], final=True)
            return
        finally:
            with self._lock:
                self._flags.pop(mission_id, None)
                self._threads.pop(mission_id, None)
        states = [s["status"] for s in m["steps"]]
        m["status"] = "completed" if all(s in ("completed", "skipped") for s in states) else (
            "failed" if not any(s == "completed" for s in states) else "completed_with_issues")
        m["finished_at"] = now_iso()
        m["summary"] = self._final_line(m)
        self._save(m)
        self._audit(mission_id, m["status"], m["summary"])
        self._emit(m, None, m["summary"], final=True)

    def _blocked_by(self, m: dict[str, Any], step: dict[str, Any]) -> str | None:
        by_key = {s["key"]: s for s in m["steps"]}
        for d in step.get("depends") or []:
            dep = by_key.get(d)
            if dep and dep["status"] not in ("completed",):
                if dep["status"] == "skipped" and self._skipped_ok(step, dep):
                    continue
                return f"step {self._num(m, dep)} ({dep['title'][0].lower() + dep['title'][1:]})"
        return None

    @staticmethod
    def _skipped_ok(step: dict[str, Any], dep: dict[str, Any]) -> bool:
        return dep["kind"] == "tfs_ready_stories"  # stories can come from the conversation or the sprint

    @staticmethod
    def _num(m: dict[str, Any], step: dict[str, Any]) -> int:
        return next(i for i, s in enumerate(m["steps"]) if s["key"] == step["key"]) + 1

    def _run_step(self, m: dict[str, Any], step: dict[str, Any], conv: Conversation, act: Any,
                  flags: dict[str, threading.Event]) -> None:
        cfg = self.config()
        handler: Callable[..., dict[str, Any]] = getattr(self, f"_step_{step['kind']}")
        n = self._num(m, step)
        if cfg["approve_each_gate"] and step.get("gates") and not step.get("gate_approved"):
            step.update(status="needs_you", output="This step " + ", ".join(step.get("gate_labels") or []) +
                        ". Approve it on the plan to run it (Retry).")
            self._save(m)
            self._emit(m, step, f"Step {n} waits for your approval: {step['title']}.")
            return
        step.update(status="running", started_at=now_iso(), error=None)
        self._save(m)
        self._audit(m["id"], "step started", step["key"])
        self._emit(m, step, f"Step {n} of {len(m['steps'])}: {step['title']}.", speak=False)
        act.progress(int(100 * (n - 1) / max(1, len(m["steps"]))), f"Step {n}: {step['title']}", mission_id=m["id"],
                     step=step["key"], conversation_id=m["conversation_id"])

        def progress(message: str) -> None:
            step["log"] = (step.get("log") or [])[-19:] + [{"at": now_iso(), "text": message}]
            self._save(m)
            self._emit(m, step, message, speak=False)

        attempts = 0
        while True:
            attempts += 1
            step["attempts"] = attempts
            try:
                out = handler(m, step, conv, progress) or {}
                step.update(status="completed", output=out.get("say"), result=out.get("result"), link=out.get("link"),
                            finished_at=now_iso())
                self._save(m)
                self._audit(m["id"], "step completed", f"{step['key']}: {out.get('say') or ''}")
                self._emit(m, step, f"Step {n} done. {out.get('say') or ''}".strip())
                if step["kind"] == "tfs_ready_stories" and step["params"].get("review") and (out.get("result") or {}).get("ready"):
                    m["status"] = "awaiting_review"
                    self._save(m)
                    self._audit(m["id"], "waiting for story selection")
                    self._emit(m, step, "Here is the list. Choose the stories to use and press Approve, or say yes to "
                                        "use all the ready ones.")
                return
            except _NeedsYou as exc:
                step.update(status="needs_you", output=str(exc), finished_at=now_iso())
                self._save(m)
                self._audit(m["id"], "step needs you", f"{step['key']}: {exc}")
                self._emit(m, step, f"Step {n} needs you: {exc}")
                return
            except QAError as exc:
                if exc.error_code in RECOVERABLE and attempts <= int(cfg["max_retries"]) and not flags["cancel"].is_set():
                    wait = float(cfg["retry_backoff_s"]) * attempts
                    progress(f"{exc.message} Retrying in {int(wait)} seconds (attempt {attempts + 1}).")
                    self._audit(m["id"], "step retry", f"{step['key']}: {exc.error_code}")
                    time.sleep(wait)
                    continue
                self._fail(m, step, exc.message, n)
                return
            except Exception as exc:  # noqa: BLE001
                log.exception(f"Mission step {step['key']} failed")
                self._fail(m, step, f"unexpected error {type(exc).__name__}: {str(exc)[:200]}", n)
                return

    def _fail(self, m: dict[str, Any], step: dict[str, Any], message: str, n: int) -> None:
        step.update(status="failed", error=message, output=f"Failed: {message}", finished_at=now_iso())
        self._save(m)
        self._audit(m["id"], "step failed", f"{step['key']}: {message}")
        self._emit(m, step, f"Step {n} failed: {message}")

    def _continue_after_review(self, m: dict[str, Any], story_ids: list[int] | None) -> dict[str, Any]:
        conv: Conversation = self.voice._conv(m["conversation_id"])
        step = next(s for s in m["steps"] if s["kind"] == "tfs_ready_stories")
        ready = [int(r["id"]) for r in ((step.get("result") or {}).get("ready") or [])]
        chosen = [int(i) for i in (story_ids or []) if int(i) in {int(r["id"]) for r in (step["result"] or {}).get("stories", [])}]
        conv.story_ids = chosen or ready
        m["context"]["story_ids"] = conv.story_ids
        m["status"] = "running"
        self._save(m)
        self._audit(m["id"], "stories approved", ", ".join(map(str, conv.story_ids)))
        self._start(m)
        return self.get(m["id"])

    # ---- events ---------------------------------------------------------------------------------------------------

    def _emit(self, m: dict[str, Any], step: dict[str, Any] | None, message: str, *, final: bool = False,
              speak: bool = True) -> None:
        name = names.MISSION_STEP if step else names.MISSION_UPDATED
        if final:
            name = names.MISSION_COMPLETED if m["status"] in ("completed", "completed_with_issues") else names.MISSION_FAILED
        details = {"conversation_id": m["conversation_id"], "mission_id": m["id"], "mission_status": m["status"],
                   "step": step["key"] if step else None, "step_status": step["status"] if step else None,
                   "say": message}
        if speak:
            details["speak"] = message
        if final and m["status"] in ("completed", "completed_with_issues"):
            report = next((s for s in m["steps"] if s["kind"] == "report" and s["status"] == "completed"), None)
            details["navigate"] = report.get("link") if report else None
        self.agent.emit(name, message, run_id=m["id"], details=details)

    def _final_line(self, m: dict[str, Any]) -> str:
        done = [s for s in m["steps"] if s["status"] == "completed"]
        failed = [s for s in m["steps"] if s["status"] == "failed"]
        waiting = [s for s in m["steps"] if s["status"] == "needs_you"]
        blocked = [s for s in m["steps"] if s["status"] == "blocked"]
        line = f"The plan finished: {len(done)} of {_n(len(m['steps']), 'step')} completed."
        if failed:
            line += " Failed: " + "; ".join(f"step {self._num(m, s)}, {s['error']}" for s in failed[:3]) + "."
        if waiting:
            line += " Waiting for you: " + "; ".join(f"step {self._num(m, s)}" for s in waiting) + "."
        if blocked:
            line += f" {_n(len(blocked), 'step')} could not run because an earlier step did not complete."
        return line

    # ---- dispatch helpers -----------------------------------------------------------------------------------------

    def _voice(self, conv: Conversation, command: str, params: dict[str, Any], progress: Callable[[str], None]) -> dict[str, Any]:
        """Run one registered voice command as a plan step: the same handler, checks and agent as when it is said alone.
        The plan's approval is the confirmation; a command that still needs input fails the step with its question."""
        outcome = self.voice._dispatch(conv, Intent(command, {**params, "confirmed": True}, via="mission"), "")
        conv.pending = None
        if outcome.status in ("failed", "unsupported"):
            raise QAError("MISSION_STEP_FAILED", outcome.say)
        if outcome.status in ("unclear", "needs_input", "needs_confirmation"):
            raise QAError("MISSION_STEP_INPUT", outcome.say)
        if outcome.job is None:
            return {"say": outcome.say, "link": outcome.navigate}
        say, link = outcome.job(progress)
        return {"say": say, "link": link or outcome.navigate}

    # ---- steps ----------------------------------------------------------------------------------------------------

    def _sprint(self, m: dict[str, Any], conv: Conversation, said: str | None) -> dict[str, Any]:
        cached = m["context"].get("sprint")
        if cached and (not said or said == "@current" or said.lower() == cached["name"].lower()):
            return cached
        sp = readiness.resolve_sprint(self.rt.tfs, said)
        m["context"]["sprint"] = sp
        conv.sprint = sp["name"]
        return sp

    def _step_tfs_ready_stories(self, m, step, conv, progress):
        sp = self._sprint(m, conv, step["params"].get("sprint"))
        progress(f"Reading the user stories of {sp['name']} from TFS and the project's workflow rules.")
        res = readiness.ready_stories(self.rt.tfs, self.rt.settings, sp, step["params"].get("story_ids"))
        ready = res["ready"]
        conv.story_ids = [r["id"] for r in ready]
        m["context"]["story_ids"] = conv.story_ids
        covered = [r for r in ready if r.get("test_cases")]
        say = (f"{sp['name']} has {_n(res['total'], 'user story')}; {len(ready)} {'is' if len(ready) == 1 else 'are'} ready "
               f"for testing by {res['rule']['explain']}.")
        if covered:
            say += f" {len(covered)} of them already {'has' if len(covered) == 1 else 'have'} test cases."
        if not ready:
            say += " There is nothing to test yet."
        return {"say": say, "result": res, "link": f"#/user-stories?sprint={sp['path']}"}

    def _iteration(self, m: dict[str, Any], conv: Conversation, said: str | None) -> dict[str, Any]:
        return self._sprint(m, conv, said or "@current")

    def _step_test_plan(self, m, step, conv, progress):
        if self._reqqa(m):
            return self._reqqa_test_plan(m, step, conv, progress)
        sp = self._iteration(m, conv, step["params"].get("sprint"))
        project = self.rt.tfs.profile()["project"]
        name = plan_name(project, sp["path"])
        progress(f"Creating or reusing the test plan {name} in TFS.")
        plan = self.rt.tfs.ensure_test_plan(name, iteration=sp["path"])
        saved = self.voice._plan_by_id(plan["id"], fresh=True)
        if not saved:
            raise QAError("PLAN_NOT_VERIFIED", f"TFS did not list test plan {plan['id']} after creating it")
        keys = self._suite_types(m, step)
        progress("Creating the test suites: " + ", ".join(testing_types.BY_KEY[k]["name"] for k in keys) + ".")
        made = self.rt.design.cases.create_suites(saved["id"], keys)
        self.voice._focus_plan(conv, saved)
        conv.suite_selection = {k: True for k in keys}
        m["context"]["test_plan"] = {"id": saved["id"], "name": saved["name"]}
        new = sum(1 for s in made if s.get("created"))
        head = (f"Test plan {saved['name']} ({saved['id']}) was created for {sp['name']}" if plan.get("created") else
                f"Test plan {saved['name']} ({saved['id']}) already existed for {sp['name']}, so it is reused")
        return {"say": f"{head}, with {_n(len(made), 'suite')} ({new} new): " + ", ".join(s["name"] for s in made) + ".",
                "link": f"#/test-plans?id={saved['id']}",
                "result": {"plan_id": saved["id"], "plan": saved["name"], "suites": made, "created": bool(plan.get("created"))}}

    def _suite_types(self, m: dict[str, Any], step: dict[str, Any]) -> list[str]:
        """The default testing types, plus those the instruction names or the ready stories' text calls for."""
        keys = list(testing_types.DEFAULT_CHECKED) + list(step["params"].get("testing_types") or [])
        stories = next((s.get("result") or {} for s in m["steps"] if s["kind"] == "tfs_ready_stories"), {}).get("ready") or []
        text = " ".join(f"{r.get('title') or ''} {r.get('description') or ''}" for r in stories).lower()
        for key, words in (("api", r"\b(api|endpoint|service|rest|json)\b"), ("database", r"\b(database|db|table|record)\b"),
                           ("ui_usability", r"\b(page|screen|form|button|ui)\b"),
                           ("security", r"\b(password|permission|role|login|authori[sz]|secur)"),
                           ("performance", r"\b(performance|response time|load|concurrent)\b")):
            if re.search(words, text):
                keys.append(key)
        return [k for k in dict.fromkeys(keys) if k in testing_types.BY_KEY]

    def _plan_for(self, m: dict[str, Any], conv: Conversation) -> dict[str, Any]:
        plan = self.voice._current_plan(conv)
        if not plan:
            raise QAError("MISSION_NO_PLAN", "There is no test plan in this session. Add create the test plan to the "
                                             "instruction, or open the plan first.")
        return plan

    def _step_test_cases(self, m, step, conv, progress):
        if self._reqqa(m):
            return self._reqqa_test_cases(m, step, conv, progress)
        plan = self._plan_for(m, conv)
        if not self.rt.ai.config()["base_url"]:
            raise QAError("AI_NOT_CONFIGURED", "test case generation needs the On-Premise AI, and no AI server is configured")
        story_ids = list(step["params"].get("story_ids") or getattr(conv, "story_ids", None) or [])
        if not story_ids:
            sprint = self.voice._sprint_of(plan)
            if not plan.get("iteration") or not sprint:
                raise QAError("MISSION_NO_STORIES", f"{plan['name']} is not linked to a sprint and no user stories were found.")
            story_ids = [int(s["id"]) for s in self.rt.design.cases.sprint_stories(plan["iteration"])][:50]
        if not story_ids:
            raise QAError("MISSION_NO_STORIES", "there are no user stories ready for testing, so there is nothing to generate")
        ready = {r["id"]: r for r in next((s.get("result") or {} for s in m["steps"] if s["kind"] == "tfs_ready_stories"),
                                          {}).get("ready") or []}
        existing = {i: ready[i]["test_cases"] for i in story_ids if ready.get(i, {}).get("test_cases")}
        todo = [i for i in story_ids if i not in existing]
        if not todo:
            ids = [c for cs in existing.values() for c in cs]
            conv.saved_case_ids = list(dict.fromkeys(ids))
            conv.focus = "test_cases"
            return {"say": f"All {_n(len(story_ids), 'user story')} already have test cases in TFS ({_n(len(ids), 'test case')}), "
                           "so none were generated again; the existing ones are used.",
                    "result": {"reused": conv.saved_case_ids, "runs": []}}
        suites = [s for s in self.rt.design.cases.suites(plan["id"]) if s.get("parent_id") and s.get("testing_type")]
        chosen = [k for k, v in (conv.suite_selection or {}).items() if v]
        if chosen:
            suites = [s for s in suites if s["testing_type"] in chosen] or suites
        if not suites:
            raise QAError("MISSION_NO_SUITES", f"{plan['name']} has no testing-type suites")
        runs, totals, failures = [], [], []
        for s in suites:
            run_id = new_run_id("TCGEN")
            self.rt.runs.start(run_id, "design", f"{s['testing_type_name']} test cases for {len(todo)} user stories",
                               user_story_id=str(todo[0]))
            progress(f"Generating {s['testing_type_name']} test cases for {_n(len(todo), 'user story')}.")
            try:
                result = self.rt.design.cases.run(int(plan["id"]), int(s["id"]), todo, run_id=run_id)
            except QAError as exc:
                failures.append(f"{s['testing_type_name']}: {exc.message}")
                continue
            runs.append(run_id)
            totals.append((s["testing_type_name"], sum(len(st.get("test_cases") or []) for st in result.get("stories", []))))
        conv.case_runs = runs
        if not runs:
            raise QAError("GENERATION_FAILED", "; ".join(failures) or "no test cases were generated")
        made = sum(n for _, n in totals)
        say = (f"{_n(made, 'test case')} generated from the acceptance criteria of {_n(len(todo), 'user story')}: "
               + ", ".join(f"{n} {t}" for t, n in totals) + ".")
        if existing:
            say += f" {_n(len(existing), 'story')} already had test cases and were left as they are."
        if failures:
            say += " Not generated: " + "; ".join(failures) + "."
        return {"say": say, "link": f"#/test-cases?plan={plan['id']}&runs={','.join(runs)}",
                "result": {"runs": runs, "totals": totals, "failures": failures, "existing": existing}}

    def _step_save_cases(self, m, step, conv, progress):
        if self._reqqa(m):
            return self._reqqa_save_cases(m, step, conv, progress)
        if not conv.case_runs and conv.saved_case_ids:
            return {"say": f"The {_n(len(conv.saved_case_ids), 'existing test case')} are already in TFS.",
                    "result": {"ids": list(conv.saved_case_ids)}}
        out = self._voice(conv, "save_test_cases", {}, progress)
        if not conv.saved_case_ids:
            raise QAError("MISSION_NOT_SAVED", out["say"] or "no test case was saved")
        out["result"] = {"ids": list(conv.saved_case_ids)}
        return out

    def _step_test_data(self, m, step, conv, progress):
        if not conv.saved_case_ids:
            raise QAError("MISSION_NO_CASES", "there are no saved test cases to make test data for")
        params = {"which": "these", **({"rows": step["params"]["rows"]} if step["params"].get("rows") else {})}
        out = self._voice(conv, "generate_test_data", params, progress)
        out["result"] = {"test_case_ids": list(conv.data_case_ids)}
        return out

    def _step_automation(self, m, step, conv, progress):
        from .commands_automation import MAX_CASES

        ids = list(conv.saved_case_ids)
        if not ids and self._reqqa(m) and self._reqqa_ids(m):
            return {"say": "None of the saved test cases can be automated; they are left for guided browser testing.",
                    "result": {"script_ids": []}}
        if not ids:
            raise QAError("MISSION_NO_CASES", "there are no saved test cases to automate")
        if step["params"].get("base_url"):
            conv.base_url = step["params"]["base_url"]
        if self.voice.studio is None:
            raise QAError("STUDIO_UNAVAILABLE", "AI-Driven Automation is not available in this runtime")
        if not self.rt.ai.config()["base_url"]:
            raise QAError("AI_NOT_CONFIGURED", "automation generation needs the On-Premise AI, and no AI server is configured")
        base_url, why = self.voice._automation_base_url(conv, ids[0])
        if not base_url:
            raise _NeedsYou("I don't know the application's address. Give it in the instruction (https://...), or run "
                            "Application Discovery once, then press Retry.")
        conv.base_url = base_url
        scripts: list[str] = []
        lines = []
        for i in range(0, len(ids), MAX_CASES):
            chunk = ids[i:i + MAX_CASES]
            progress(f"Generating Playwright scripts for {_n(len(chunk), 'test case')} at {base_url} ({why}).")
            say, link = self.voice._generation_job(conv, chunk, base_url, _n(len(chunk), "test case"))(progress)
            scripts += list(conv.script_ids)
            lines.append(say)
        conv.script_ids = list(dict.fromkeys(scripts))
        say = " ".join(lines)
        result: dict[str, Any] = {"script_ids": conv.script_ids, "base_url": base_url}
        if self._reqqa(m):
            marked = self.rt.reqqa.mark_generation(self._reqqa_ids(m))
            result["not_generated"] = marked["not_generated"]
            if marked["not_generated"]:
                say += (f" {_n(len(marked['not_generated']), 'test case')} got no script; they go to guided browser "
                        "testing with their manual steps kept.")
        return {"say": say, "link": link, "result": result}

    def _step_run_tests(self, m, step, conv, progress):
        sids = list(conv.script_ids)
        if not sids:
            raise QAError("MISSION_NO_SCRIPTS", "there are no generated scripts to run")
        play = bool(step["params"].get("play"))
        passed, failed, runs = 0, 0, []
        for i, sid in enumerate(sids, 1):
            progress(f"Running script {i} of {len(sids)}.")
            try:
                result = self.voice.studio.run(sid, headless=False if play else None, background=False)
            except QAError as exc:
                failed += 1
                runs.append({"script_id": sid, "status": "ERROR", "error": exc.message})
                continue
            ok = result.get("status") == "PASSED"
            passed, failed = passed + ok, failed + (not ok)
            runs.append({"script_id": sid, "run_id": result.get("run_id"), "status": result.get("status"),
                         "error": (result.get("error") or "")[:300] or None})
        conv.run_id, conv.run_kind = (runs[-1].get("run_id"), "functional") if runs else (conv.run_id, conv.run_kind)
        m["context"].setdefault("failed_runs", [])
        m["context"]["failed_runs"] += [r["run_id"] for r in runs if r.get("run_id") and r["status"] != "PASSED"]
        say = f"{_n(len(sids), 'script')} ran: {passed} passed and {failed} failed. Screenshots and logs are saved as evidence."
        if self._reqqa(m):
            self.rt.reqqa.sync_results(self._reqqa_ids(m))
        return {"say": say, "link": "#/history", "result": {"runs": runs, "passed": passed, "failed": failed}}

    def _step_guided(self, m, step, conv, progress):
        scripts = [s for s in self.rt.automation.scripts.list() if (s.get("mode") or "") in ("recorded", "guided", "manual")
                   or not s.get("mode")]
        name = (step["params"].get("scenario") or "").strip()
        if name:
            from .service import _match_score

            scored = sorted(((_match_score(name, s.get("name"), s.get("application")), s) for s in scripts),
                            key=lambda x: -x[0])
            scripts = [s for score, s in scored if score >= 0.6][:1]
        elif conv.base_url:
            host = _host(conv.base_url)
            scripts = [s for s in scripts if host and host == _host(s.get("base_url"))][:1] or scripts[:1]
        else:
            scripts = scripts[:1]
        if not scripts:
            raise _NeedsYou("No guided recording exists yet" + (f" for {name}" if name else "") + ". Record the flow once: "
                            "open Guided Browser Automation (or say start manual recording), do the steps in the browser, "
                            "say stop recording, then press Retry on this step and it runs automatically from then on.")
        s = scripts[0]
        progress(f"Playing back the recorded flow {s['name']}.")
        record = self.rt.automation.run_script(s["id"], background=False)
        ok = isinstance(record, dict) and record.get("status") == "PASSED"
        if isinstance(record, dict) and not ok and record.get("run_id"):
            m["context"].setdefault("failed_runs", []).append(record["run_id"])
        return {"say": f"The recorded flow {s['name']} {'passed' if ok else 'failed'}" + ("" if ok else
                       f": {(record.get('error') or 'see the run for details')[:200]}") + ".",
                "link": f"#/history?run={record.get('run_id')}" if isinstance(record, dict) else "#/history",
                "result": {"script_id": s["id"], "run_id": record.get("run_id") if isinstance(record, dict) else None,
                           "status": record.get("status") if isinstance(record, dict) else None}}

    def _step_defects(self, m, step, conv, progress):
        failed = list(dict.fromkeys(m["context"].get("failed_runs") or []))
        if not failed:
            return {"say": "No test failed, so there are no bugs to prepare.", "result": {"drafts": []}}
        drafts, errors = [], []
        for run_id in failed:
            row = self.db.query_one("SELECT id FROM defect_drafts WHERE occurrences LIKE ? ORDER BY id DESC LIMIT 1",
                                    (f"%{run_id}%",))
            try:
                d = self.rt.defects.get(row["id"]) if row else self.rt.defects.analyze("functional", run_id)
            except QAError as exc:
                errors.append(f"{run_id}: {exc.message}")
                continue
            dup = (d.get("duplicates") or [None])[0]
            drafts.append({"id": d["id"], "title": d.get("title"), "run_id": run_id, "status": d.get("status"),
                           "tfs_id": d.get("tfs_id"), "duplicate_of": dup["id"] if dup and dup.get("score", 0) >= 0.8 else None})
        say = (f"{_n(len(drafts), 'draft bug')} prepared from {_n(len(failed), 'failed run')}, each with its steps, "
               "screenshots, console and network logs. They are waiting for your approval on Defect Review; nothing was "
               "created in TFS.")
        dups = [d for d in drafts if d["duplicate_of"]]
        if dups:
            say += f" {_n(len(dups), 'draft')} look{'s' if len(dups) == 1 else ''} like existing bugs: " + ", ".join(
                str(d["duplicate_of"]) for d in dups) + "."
        if errors:
            say += " Not analysed: " + "; ".join(errors[:3]) + "."
        return {"say": say, "link": "#/defect-review", "result": {"drafts": drafts, "errors": errors}}

    # ---- requirement-driven QA (23.18.0): user stories, change requests and defects --------------------------------

    @staticmethod
    def _reqqa(m: dict[str, Any]) -> bool:
        return any(s["kind"] == "analysis" and s["status"] != "skipped" for s in m["steps"])

    @staticmethod
    def _reqqa_ids(m: dict[str, Any]) -> list[int]:
        return [int(i) for i in m["context"].get("reqqa_ids") or []]

    def _step_work_items(self, m, step, conv, progress):
        p = step["params"]
        ids = [int(i) for i in p.get("ids") or []]
        kinds = list(p.get("kinds") or ["cr", "defect"])
        if ids:
            progress("Reading " + ", ".join(f"#{i}" for i in ids) + " from TFS.")
            res = self.rt.reqqa.find(ids=ids)
        else:
            sp = self._sprint(m, conv, p.get("sprint"))
            progress(f"Reading the change requests and defects of {sp['name']} from TFS.")
            res = self.rt.reqqa.find(sprint=sp["name"], kinds=kinds)
        items = [i for i in res["ready"] if i["kind"] in kinds or ids]
        conv.work_item_ids = list(dict.fromkeys([*getattr(conv, "work_item_ids", []), *[int(i["id"]) for i in items]]))
        m["context"]["work_item_ids"] = conv.work_item_ids
        by = {k: [i for i in items if i["kind"] == k] for k in ("story", "cr", "defect")}
        parts = [_n(len(v), w) for k, w in (("story", "user story"), ("cr", "change request"), ("defect", "defect"))
                 if (v := by[k])]
        say = ("Found " + ", ".join(parts) + " to test: " + ", ".join(f"#{i['id']} {i.get('title') or ''}".strip()
                                                                      for i in items[:6])
               + ("" if len(items) <= 6 else f" and {len(items) - 6} more") + ".") if items else \
            "No change request or defect is ready for testing."
        return {"say": say, "result": {"items": items, "sprint": (res.get("sprint") or {}).get("name")},
                "link": "#/requirement-qa?ids=" + ",".join(str(i["id"]) for i in items)}

    def _step_analysis(self, m, step, conv, progress):
        ids = list(dict.fromkeys([int(i) for i in [*(getattr(conv, "story_ids", None) or []),
                                                   *(m["context"].get("work_item_ids") or [])]]))
        if not ids:
            raise QAError("MISSION_NO_STORIES", "there are no user stories, change requests or defects to analyse")
        scope = "sprint" if m["context"].get("sprint") and len(ids) > 1 else "item"
        analyses = self.rt.reqqa.analyze(ids, scope=scope, progress=progress)
        m["context"]["reqqa_ids"] = ids
        m["context"]["reqqa_scope"] = scope
        crit = sum(len(a["requirement"]["criteria"]) for a in analyses)
        cases = sum(len(a["cases"]) for a in analyses)
        manual = sum(1 for a in analyses for c in a["cases"] if not c.get("automatable"))
        missing = [f"{a['requirement']['ref']}: {', '.join(a['requirement']['missing'])}" for a in analyses
                   if a["requirement"].get("missing")]
        kinds = {}
        for a in analyses:
            kinds[a["requirement"]["kind_label"]] = kinds.get(a["requirement"]["kind_label"], 0) + 1
        say = (f"Analysed {', '.join(f'{n} {k}' for k, n in kinds.items())}: {_n(crit, 'acceptance criterion')} "
               f"and {_n(cases, 'test scenario')} ({manual} need a person)." )
        say = say.replace("criterions", "criteria")
        if missing:
            say += " Missing information: " + "; ".join(missing[:4]) + "."
        return {"say": say, "link": "#/requirement-qa?ids=" + ",".join(map(str, ids)),
                "result": {"ids": ids, "criteria": crit, "scenarios": cases, "manual": manual, "missing": missing,
                           "items": [{"id": a["requirement"]["id"], "ref": a["requirement"]["ref"],
                                      "kind": a["requirement"]["kind"], "types": a.get("testing_types"),
                                      "cases": len(a["cases"])} for a in analyses]}}

    def _step_strategy(self, m, step, conv, progress):
        ids = self._reqqa_ids(m)
        if not ids:
            raise QAError("MISSION_NO_STORIES", "nothing was analysed, so there is no scope for a test strategy")
        sp = m["context"].get("sprint")
        scope = m["context"].get("reqqa_scope") or "item"
        doc = self.rt.reqqa.strategy(ids, scope=scope, scope_label=sp["name"] if sp and scope == "sprint" else None,
                                     progress=progress)
        m["context"]["strategy_id"] = doc["id"]
        types = ", ".join(t["name"] for t in doc["testing_types"])
        return {"say": f"Test strategy ready for {doc['scope_label']}: {types}. {_n(len(doc['risks']), 'risk')} "
                       "identified; it goes into the test plan's description.",
                "link": f"#/requirement-qa?strategy={doc['id']}", "result": {"strategy_id": doc["id"]}}

    def _reqqa_test_plan(self, m, step, conv, progress):
        ids = self._reqqa_ids(m)
        sp = m["context"].get("sprint")
        name = plan_name(self.rt.tfs.profile()["project"], sp["path"]) if sp else None
        res = self.rt.reqqa.plan_and_suites(ids, plan_id=m["context"].get("reqqa_plan_id") or conv.test_plan_id if not sp
                                            else None, plan_name=name, iteration=sp["path"] if sp else None,
                                            strategy_id=m["context"].get("strategy_id"), progress=progress)
        saved = self.voice._plan_by_id(res["plan_id"], fresh=True)
        if not saved:
            raise QAError("PLAN_NOT_VERIFIED", f"TFS did not list test plan {res['plan_id']} after creating it")
        self.voice._focus_plan(conv, saved)
        m["context"]["test_plan"] = {"id": saved["id"], "name": saved["name"]}
        m["context"]["reqqa_plan_id"] = saved["id"]
        new = sum(1 for s in res["suites"] if s.get("created"))
        head = (f"Test plan {saved['name']} ({saved['id']}) was created" if res["created"] else
                f"Test plan {saved['name']} ({saved['id']}) already existed, so it is reused")
        return {"say": f"{head}, with {_n(len(res['suites']), 'suite')} ({new} new) by business functionality and "
                       "objective: " + ", ".join(s["name"] for s in res["suites"]) + ".",
                "link": f"#/test-plans?id={saved['id']}", "result": res}

    def _reqqa_test_cases(self, m, step, conv, progress):
        ids = self._reqqa_ids(m)
        progress("Checking the test cases against every acceptance criterion.")
        rows, uncovered = [], []
        for rid in ids:
            a = self.rt.reqqa.analysis_of(rid)
            cs = self.rt.reqqa.cases(rid)
            traced = {ac for c in cs for ac in c["ac_ids"]}
            uncovered += [f"{a['requirement']['ref']} {c['id']}" for c in a["requirement"]["criteria"] if c["id"] not in traced]
            rows.append((a["requirement"]["ref"], len(cs)))
        total = sum(n for _, n in rows)
        say = (f"{_n(total, 'test case')} written with steps, expected results, test data and priority: "
               + ", ".join(f"{n} for {r}" for r, n in rows) + ". Each is traced to the acceptance criteria it checks.")
        if uncovered:
            say += " Not covered (no testable statement): " + ", ".join(uncovered[:6]) + "."
        return {"say": say, "link": "#/requirement-qa?ids=" + ",".join(map(str, ids)),
                "result": {"total": total, "uncovered": uncovered}}

    def _reqqa_save_cases(self, m, step, conv, progress):
        ids = self._reqqa_ids(m)
        res = self.rt.reqqa.save_cases(ids, plan_id=m["context"].get("reqqa_plan_id"), progress=progress)
        conv.saved_case_ids = self.rt.reqqa.saved_case_ids(ids, automatable_only=True)
        m["context"]["all_case_ids"] = self.rt.reqqa.saved_case_ids(ids)
        if not res["test_case_ids"] and res["failed"]:
            raise QAError("MISSION_NOT_SAVED", "; ".join(f["error"] for f in res["failed"][:3]))
        say = (f"{_n(len(res['created']), 'test case')} created in TFS and {len(res['reused'])} existing reused, each "
               "linked (Tested By) to its work item and added to its suite.")
        if res["failed"]:
            say += f" {len(res['failed'])} could not be saved: " + "; ".join(f["error"] for f in res["failed"][:2]) + "."
        return {"say": say, "result": {"ids": m["context"]["all_case_ids"], "automatable": list(conv.saved_case_ids),
                                       "created": len(res["created"]), "reused": len(res["reused"])}}

    def _step_guided_testing(self, m, step, conv, progress):
        ids = self._reqqa_ids(m)
        todo = self.rt.reqqa.manual_cases(ids)
        if not todo:
            return {"say": "No test case needs guided browser testing: every one can be automated with Playwright.",
                    "result": {"cases": []}}
        done = {g["case_id"] for rid in ids for g in self.rt.guided_testing.list(rid) if g["status"] == "approved"}
        left = [c for c in todo if c["id"] not in done]
        step["link"] = f"#/guided-testing?ids={','.join(map(str, ids))}"
        if left:
            self._save(m)
            raise _NeedsYou(f"{_n(len(left), 'test case')} cannot be automated: " + ", ".join(c["title"] for c in left[:4])
                            + ("" if len(left) <= 4 else f" and {len(left) - 4} more")
                            + ". Open Guided Browser Testing, record each one in the browser and approve it; then press "
                              "Retry on this step.")
        return {"say": f"{_n(len(todo), 'guided test')} recorded and approved, with step screenshots and Playwright "
                       "scripts linked in TFS.", "link": step["link"],
                "result": {"cases": [c["id"] for c in todo]}}

    def _step_traceability(self, m, step, conv, progress):
        ids = self._reqqa_ids(m)
        if not ids:
            raise QAError("MISSION_NO_STORIES", "nothing was analysed, so there is nothing to trace")
        res = self.rt.reqqa.traceability(ids, title=f"SkyGuard requirement run {m['id']}", progress=progress)
        t = res["coverage"]["totals"]
        say = (f"Requirement coverage is {t['coverage']}% ({t['covered_criteria']} of {t['criteria']} acceptance "
               f"criteria have a test case); {t['covered_requirements']} of {t['requirements']} work items are fully "
               f"covered. Automation coverage {t['automation_coverage']}%. Results: {t['passed']} passed, {t['failed']} "
               f"failed, {t['not_run']} not run.")
        runs = res["published"].get("runs") or []
        if runs:
            say += f" {_n(res['results'], 'result')} recorded in TFS test run " + ", ".join(str(r.get("id")) for r in runs) + "."
        if res["published"].get("errors"):
            say += " Not recorded in TFS: " + "; ".join(map(str, res["published"]["errors"][:2])) + "."
        verdicts = self.rt.reqqa.verify_defects(ids)
        if verdicts:
            say += " Defects: " + "; ".join(f"{v['ref']} {v['say']}" for v in verdicts) + \
                   ". Their TFS state is not changed: close them through your workflow."
        return {"say": say, "link": "#/requirement-qa?tab=coverage&ids=" + ",".join(map(str, ids)),
                "result": {"totals": t, "gaps": res["coverage"]["gaps"], "runs": runs, "defects": verdicts}}

    def _step_performance(self, m, step, conv, progress):
        p = {k: step["params"][k] for k in ("kind", "users", "duration_s", "name") if step["params"].get(k)}
        return self._voice(conv, "run_performance", p, progress)

    def _step_security(self, m, step, conv, progress):
        sec = getattr(self.rt, "security", None)
        if sec is None:
            raise QAError("SEC_UNAVAILABLE", "Security Testing is not available in this installation")
        apps = sec.apps()
        target = step["params"].get("target") or conv.base_url
        app = None
        if target:
            app = next((a for a in apps if _host(a["config"].get("base_url")) == _host(target)), None)
        if app is None and len(apps) == 1:
            app = apps[0]
        if app is None:
            raise _NeedsYou("Add the application under Security Testing > AI Security Assessment (with its authorization "
                            "to test)" + (f" for {target}" if target else "") + ", then press Retry.")
        kind = step["params"].get("kind") or "passive"
        progress(f"Starting the {kind} security assessment of {app['name']}.")
        run = sec.start(app["id"], kind)
        end = time.monotonic() + float(self.config()["security_wait_s"])
        while run.get("status") in ("QUEUED", "RUNNING", "PAUSED", "CANCELLING") and time.monotonic() < end:
            time.sleep(1)
            run = sec.store.run(run["id"])
        counts = run.get("counts") or {}
        if run.get("status") in ("QUEUED", "RUNNING", "PAUSED"):
            raise QAError("SEC_TIMEOUT", "the security assessment was still running when the wait ended; it goes on "
                                         "under Security Testing")
        findings = sec.counts(app["id"])
        say = (f"The {kind} security assessment of {app['name']} ended {str(run.get('status')).lower()}: "
               f"{findings.get('open', 0)} open finding{'s' if findings.get('open', 0) != 1 else ''} to review.")
        return {"say": say, "link": "#/sec-findings", "result": {"run_id": run["id"], "status": run.get("status"),
                                                                "counts": counts, "findings": findings}}

    def _step_comparison(self, m, step, conv, progress):
        p = step["params"]
        if p.get("mode") == "ui" and len(p.get("urls") or []) >= 2:
            from ..comparison.ui_compare import compare_apps

            folder = self.rt.paths.evidence / m["id"] / step["key"]
            res = compare_apps(p["urls"][0], p["urls"][1], p.get("pages") or [], folder, headless=True,
                               progress=progress, pw_factory=self.pw_factory)
            m["context"]["comparison"] = {"folder": str(folder)}
            say = (f"{_n(len(res['pages']), 'page')} compared: {_n(res['differences'], 'difference')}, "
                   f"{res['high_impact']} with high impact. Each is listed for you to accept or reject.")
            if res["errors"]:
                say += " Not compared: " + "; ".join(res["errors"][:3]) + "."
            return {"say": say, "result": res, "link": None}
        cmp = getattr(self.rt, "comparison", None)
        if cmp is None:
            raise QAError("CMP_UNAVAILABLE", "Integration Comparison is not available in this installation")
        projects = cmp.projects()
        last = None
        for proj in projects:
            ex = cmp.executions(proj["id"])
            if ex and (last is None or ex[0].get("started_at", "") > last[1].get("started_at", "")):
                last = (proj, ex[0])
        if last is None:
            raise _NeedsYou("No data comparison has been set up yet. Set one up once on Integration Comparison (or give "
                            "two application addresses to compare their screens), then press Retry.")
        proj, ex = last
        spec = ex.get("config") if isinstance(ex.get("config"), dict) else loads(ex.get("config") or "{}")
        progress(f"Running the {proj['name']} data comparison again with its saved settings.")
        out = cmp.run(proj["id"], spec)
        summary = out.get("summary") or {}
        return {"say": f"The {proj['name']} data comparison finished: {summary or out.get('status')}.",
                "result": {"execution": out.get("id"), "summary": summary}, "link": "#/integration-comparison"}

    def _step_report(self, m, step, conv, progress):
        from ..reports.service import print_pdf

        reports = self.voice.reports
        extra = {}
        if reports is not None:
            progress("Building the functional and performance QA report from the recorded runs.")
            r = reports.start({"scope": "both", "days": 1, "title": f"QA report for plan {m['id']}"}, background=False)
            if r.get("status") == "ready":
                extra["qa_report"] = r["id"]
        folder = self.rt.paths.reports / "missions" / m["id"]
        folder.mkdir(parents=True, exist_ok=True)
        html = mission_report_html(m, self._num, self.rt.settings)
        (folder / "report.html").write_text(html, encoding="utf-8")
        pdf_error = None
        try:
            print_pdf(html, folder / "report.pdf")
        except Exception as exc:  # noqa: BLE001 - the HTML report is still delivered
            pdf_error = str(exc)[:200]
        m["context"]["report"] = {"folder": str(folder), "pdf": None if pdf_error else str(folder / "report.pdf"), **extra}
        say = "The consolidated QA report is ready as HTML" + ("" if pdf_error else " and PDF") + (
            " with the detailed functional and performance report" if extra else "") + "."
        return {"say": say, "link": f"/api/voice/missions/{m['id']}/report", "result": {**m["context"]["report"],
                                                                                        "pdf_error": pdf_error}}

    def _step_email(self, m, step, conv, progress):
        to = list(step["params"].get("to") or [])
        if not to:
            raise _NeedsYou("Which email address should the report go to? Type it under this step and press Send; "
                            "no address is invented.")
        mailer = getattr(self.rt, "mailer", None)
        if mailer is None or not mailer.configured():
            raise QAError("EMAIL_NOT_CONFIGURED", "set up the email under Settings > Email / SMTP first, then retry")
        rep = m["context"].get("report") or {}
        files = [Path(rep["pdf"])] if rep.get("pdf") else []
        if rep.get("qa_report") and self.voice.reports is not None:
            try:
                files.append(self.voice.reports.file(rep["qa_report"], "pdf"))
            except QAError:
                pass
        if not files and rep.get("folder"):
            files = [Path(rep["folder"]) / "report.html"]
        html = (Path(rep["folder"]) / "report.html").read_text(encoding="utf-8") if rep.get("folder") else "<p>QA plan finished.</p>"
        subject = f"SkyGuard QA report: {_short(m['english'] or m['instruction'], 80)}"
        progress("Sending the report to " + ", ".join(to) + ".")
        res = mailer.send(to, subject, html, f"The QA report of plan {m['id']} is attached.", cc=step["params"].get("cc"),
                          bcc=step["params"].get("bcc"), attachments=files)
        self._audit(m["id"], "email sent", ", ".join(to) + f"; {len(files)} attachment(s)")
        refused = res.get("refused") or {}
        say = f"The report was emailed to {', '.join(res.get('to') or to)} with {_n(len(files), 'attachment')}."
        if refused:
            say += " Refused by the mail server: " + ", ".join(refused) + "."
        return {"say": say, "result": {**res, "subject": subject, "attachments": [f.name for f in files]}}


def _downstream(steps: list[dict[str, Any]], key: str) -> set[str]:
    out = {key}
    changed = True
    while changed:
        changed = False
        for s in steps:
            if s["key"] not in out and set(s.get("depends") or []) & out:
                out.add(s["key"])
                changed = True
    return out


def _host(url: Any) -> str:
    from urllib.parse import urlsplit

    try:
        return (urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def _short(text: str, n: int = 90) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _hours_ago(h: int) -> str:
    from datetime import timedelta

    return (now() - timedelta(hours=h)).isoformat()


def mission_report_html(m: dict[str, Any], num: Callable[..., int], settings: Any) -> str:
    """The consolidated report of one plan: what was asked, what each agent really did, the stories, the runs, the
    bugs, the performance result and the comparison differences, with their timestamps."""
    from html import escape as e

    brand = (settings.section("branding") or {}).get("product_name") or "SkyGuard QA"
    rows = []
    for s in m["steps"]:
        rows.append(f"<tr><td>{num(m, s)}</td><td>{e(s['title'])}</td><td>{e(_agent_name(s['agent']))}</td>"
                    f"<td class='st {e(s['status'])}'>{e(s['status'].replace('_', ' '))}</td>"
                    f"<td>{e(s.get('output') or '')}</td><td>{e(s.get('started_at') or '')}</td><td>{e(s.get('finished_at') or '')}</td></tr>")
    done = sum(1 for s in m["steps"] if s["status"] == "completed")
    parts = [f"<h1>{e(brand)}: QA plan report</h1>",
             f"<p class='meta'>Plan {e(m['id'])} · requested {e(m.get('created_at') or '')} by {e(m.get('created_by') or 'local user')}"
             f" · approved {e(m.get('approved_at') or '')} by {e(m.get('approved_by') or '')}</p>",
             "<h2>1. Executive summary</h2>",
             f"<p>{done} of {len(m['steps'])} steps completed. {e(m.get('summary') or '')}</p>",
             f"<p><b>Instruction:</b> {e(m.get('instruction') or '')}</p>",
             "<h2>2. Execution</h2><table><tr><th>#</th><th>Step</th><th>Agent</th><th>Status</th><th>Result</th>"
             "<th>Started</th><th>Finished</th></tr>" + "".join(rows) + "</table>"]
    for s in m["steps"]:
        res = s.get("result") or {}
        if s["kind"] == "tfs_ready_stories" and res.get("stories"):
            sp = res.get("sprint") or {}
            parts.append(f"<h2>User stories of {e(sp.get('name') or '')}</h2><p>Readiness rule: {e((res.get('rule') or {}).get('explain') or '')}</p>"
                         "<table><tr><th>ID</th><th>User story</th><th>Status</th><th>Priority</th><th>Assigned to</th>"
                         "<th>Testing readiness</th><th>Existing test cases</th></tr>" + "".join(
                             f"<tr><td>{r['id']}</td><td>{e(r.get('title') or '')}</td><td>{e(r.get('state') or '')}</td>"
                             f"<td>{e(str(r.get('priority') or ''))}</td><td>{e(r.get('assigned_to') or '')}</td>"
                             f"<td>{'Ready' if r.get('ready') else 'Not ready'}: {e(r.get('readiness') or '')}</td>"
                             f"<td>{len(r.get('test_cases') or [])}</td></tr>" for r in res["stories"]) + "</table>")
        if s["kind"] == "run_tests" and res.get("runs"):
            parts.append("<h2>Test execution</h2><table><tr><th>Script</th><th>Run</th><th>Status</th><th>Error</th></tr>" + "".join(
                f"<tr><td>{e(r['script_id'])}</td><td>{e(r.get('run_id') or '')}</td><td>{e(str(r.get('status')))}</td>"
                f"<td>{e(r.get('error') or '')}</td></tr>" for r in res["runs"]) + "</table>")
        if s["kind"] == "defects" and res.get("drafts"):
            parts.append("<h2>Defects (drafts waiting for approval)</h2><table><tr><th>Draft</th><th>Title</th><th>Run</th>"
                         "<th>Possible duplicate of</th></tr>" + "".join(
                             f"<tr><td>{d['id']}</td><td>{e(d.get('title') or '')}</td><td>{e(d['run_id'])}</td>"
                             f"<td>{e(str(d.get('duplicate_of') or ''))}</td></tr>" for d in res["drafts"]) + "</table>")
        if s["kind"] == "comparison" and res.get("pages"):
            parts.append(f"<h2>Application comparison</h2><p>A: {e(res['url_a'])} · B: {e(res['url_b'])} · "
                         f"{res['differences']} differences, {res['high_impact']} with high impact</p>")
            for pg in res["pages"]:
                parts.append(f"<h3>{e(pg['page'])}</h3>" + (f"<p>Error: {e(pg['error'])}</p>" if pg.get("error") else "")
                             + "<table><tr><th>Category</th><th>Item</th><th>A</th><th>B</th><th>Impact</th><th>Note</th></tr>"
                             + "".join(f"<tr><td>{e(d['category'])}</td><td>{e(d['item'])}</td><td>{e(str(d.get('a') or ''))}</td>"
                                       f"<td>{e(str(d.get('b') or ''))}</td><td>{e(d['impact'])}</td><td>{e(d['note'])}</td></tr>"
                                       for d in pg.get("differences") or []) + "</table>")
    parts.append("<h2>Final QA assessment</h2><p>" + e(_assessment(m)) + "</p>")
    parts.append(f"<p class='meta'>Generated {e(now_iso())} from the recorded results of each agent; no result is estimated.</p>")
    css = ("body{font-family:Segoe UI,Arial,sans-serif;margin:28px;color:#1a2233}h1{color:#0b2a4a}h2{color:#0b3d6b;"
           "border-bottom:1px solid #cdd8e6;padding-bottom:4px}table{border-collapse:collapse;width:100%;font-size:12px;"
           "margin:8px 0}th,td{border:1px solid #cdd8e6;padding:5px;text-align:left;vertical-align:top}th{background:#eaf1f9}"
           ".meta{color:#5a6b80;font-size:12px}.st.completed{color:#157347}.st.failed,.st.blocked{color:#b02a37}"
           ".st.needs_you{color:#996b00}")
    return f"<!doctype html><html><head><meta charset='utf-8'><title>QA plan {e(m['id'])}</title><style>{css}</style></head><body>" \
           + "".join(parts) + "</body></html>"


def _assessment(m: dict[str, Any]) -> str:
    failed = [s for s in m["steps"] if s["status"] in ("failed", "blocked")]
    runs = next((s.get("result") for s in m["steps"] if s["kind"] == "run_tests" and s.get("result")), None)
    if failed:
        return (f"Not ready: {len(failed)} step(s) did not complete, so the quality of the release is not fully known. "
                "Resolve them and run the plan again.")
    if runs and runs.get("failed"):
        return f"Not ready: {runs['failed']} automated test(s) failed; review the draft bugs before release."
    return "Every requested step completed and no automated test failed."


def _agent_name(agent_id: str) -> str:
    from ..agents.registry import AGENTS_BY_ID

    a = AGENTS_BY_ID.get(agent_id)
    return a.name if a else agent_id
