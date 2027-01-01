"""Guided Browser Automation: record a person's actions in a real browser."""

from __future__ import annotations

import base64
import queue
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ..agents.base import BaseAgent
from ..clock import now
from ..errors import QAError
from ..events import names
from . import visual
from .browser import js, launch, start_playwright
from .browser import new_context as bm_new_context
from . import date_rules
from .dsl import Step, Target
from .files import safe_name
from .smart_wait import SmartWait, clean_spec, describe_wait


# 23.11.0: actions after which a page commonly loads data; a Smart Wait is recorded after them when it did
LOAD_ACTIONS = ("click", "select", "fill", "check", "uncheck", "press", "choose_option", "pick_date", "dblclick")


class GuidedBrowserAgent(BaseAgent):
    agent_id = "guided_browser"


def merge_step(steps: list[dict[str, Any]], step: dict[str, Any]) -> None:
    """Collapse noise: repeated fills of one field keep the last value; exact repeats are dropped."""
    if steps:
        last = steps[-1]
        same_target = (last.get("target") or {}).get("selector") == (step.get("target") or {}).get("selector")
        if same_target and last["action"] == step["action"] == "fill":
            last["value"] = step.get("value")
            return
        if same_target and last["action"] == step["action"] and last.get("value") == step.get("value") \
                and step["action"] != "click":
            return
    steps.append(step)


class RecordingSession:
    """23.3.20: the browser can open without recording ("ready"). Record starts capturing, Pause stops it while the
    person browses freely, Record again resumes. Recording more steps into a script keeps one segment per insert
    position, so one session can add steps at several places and replace broken steps."""

    def __init__(self, agent: GuidedBrowserAgent, run_id: str, start_url: str, *, browser: str = "chromium",
                 headless: bool = False, credential_role: str | None = None,
                 playback: dict[str, Any] | None = None, files_dir: Path | None = None,
                 start_paused: bool = False, script_steps: int | None = None, insert_at: int | None = None,
                 replace: int = 0, replay: Any = None, replay_to: int = 0, evidence_dir: Path | None = None) -> None:
        self.agent = agent
        # 23.18.0 Guided Browser Testing: screenshots per step, URL changes, console errors and failed requests
        self.evidence_dir = evidence_dir
        self.evidence: list[dict[str, Any]] = []
        self.console: list[dict[str, Any]] = []
        self.network: list[dict[str, Any]] = []
        self.navigation: list[dict[str, Any]] = []
        self.validation: list[dict[str, Any]] = []
        self._shots: list[tuple[str, int]] = []  # (reason, raw step index) taken by the recorder loop
        self._seen_messages: set[str] = set()
        self._last_map: list[int] = []
        self.files_dir = files_dir  # 23.3.17: files picked for an upload while recording
        self.converted: list[dict[str, Any]] = []
        self.run_id = run_id
        self.start_url = start_url
        self.browser = browser
        self.headless = headless
        self.credential_role = credential_role
        self.playback = playback or {}
        # 23.3.20: the steps of each Record ... Pause stretch, with the place they go in the script
        self.script_steps = script_steps  # None: a new script (one segment, recorded from the Start URL)
        self.segments: list[dict[str, Any]] = []
        self.next_at = script_steps if insert_at is None else insert_at
        self.next_replace = max(0, int(replace or 0))
        self.replay = replay
        self.replay_to = max(0, int(replay_to or 0))
        self.replay_note: str | None = None
        self.state = "ready" if start_paused else "recording"
        self._after_replay = self.state
        if self.replay and self.replay_to:
            self.state = "replaying"  # until the earlier steps have been played
        self.url: str | None = None
        self.pick: str | None = None  # 23.3.21: "text" / "visible" while the next click picks an element to check
        self.dialog_policy = "accept"  # 23.3.21: pop-ups (alert / confirm / prompt) get OK, or Cancel
        self._pages: list[Any] = []  # 23.3.21: tabs in the order they opened
        self._frame_pending: list[Any] = []  # 23.3.21: steps in iframes whose iframe chain is not worked out yet
        self._state_ver = 0
        self.steps: list[dict[str, Any]] = []  # the segment being recorded into
        if script_steps is not None and self.next_at is not None:
            self._check_position(self.next_at, self.next_replace)
        if not start_paused:
            first = [{"action": "goto", "value": start_url, "description": f"Open {start_url}"}]
            if script_steps:
                first = []  # appending: the script already opens its page
            self._new_segment(first)
        self.error: str | None = None
        self._stop = threading.Event()
        self._done = threading.Event()
        self._commands: queue.Queue[tuple[str, Any, queue.Queue[Any]]] = queue.Queue()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._main, name=f"recorder-{run_id}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    # ---- 23.3.20: Record / Pause / insert position -------------------------------------------------

    @property
    def recording(self) -> bool:
        return self.state == "recording"

    def _new_segment(self, steps: list[dict[str, Any]] | None = None) -> None:
        seg = {"at": self.next_at, "replace": self.next_replace if self.script_steps is not None else 0,
               "steps": steps if steps is not None else [], "url": self.url}
        self.segments.append(seg)
        self.steps = seg["steps"]

    def _check_position(self, at: int, replace: int) -> None:
        n = self.script_steps or 0
        if not 0 <= at <= n:
            raise QAError("RECORDING_POSITION", f"Insert at step must be between 1 and {n + 1}.", status=422)
        if replace and at + replace > n:
            raise QAError("RECORDING_POSITION", f"The script has only {n} steps: steps {at + 1} to {at + replace}"
                                                f" cannot be replaced.", status=422)
        for seg in self.segments:
            if seg is (self.segments[-1] if self.segments else None) and seg["at"] == at and seg["replace"] == replace:
                continue  # resuming the segment of the same position
            a, r = seg["at"], seg["replace"]
            if r and replace and a < at + replace and at < a + r:
                raise QAError("RECORDING_POSITION", f"Steps {a + 1} to {a + r} are already replaced in this "
                                                    f"recording.", status=409)
            if r and not replace and a < at < a + r:
                raise QAError("RECORDING_POSITION", f"Step {at + 1} is replaced in this recording; insert before "
                                                    f"step {a + 1} or after step {a + r}.", status=409)
            if replace and not r and at < a < at + replace:
                raise QAError("RECORDING_POSITION", f"Steps are already inserted at step {a + 1}, inside steps "
                                                    f"{at + 1} to {at + replace}.", status=409)

    def control(self, action: str, insert_at: int | None = None, replace: int | None = None) -> dict[str, Any]:
        """record: start or resume capturing (at the chosen position); pause: stop capturing, the browser stays open
        for free browsing; position: only change where the next recorded steps go."""
        if action in ("pick_text", "pick_visible", "pick_off", "dialog_ok", "dialog_cancel"):
            return self._extra_control(action)
        if action not in ("record", "pause", "position"):
            raise QAError("RECORDING_CONTROL", f"Unknown recording control {action}.", status=422)
        with self._lock:
            if self._done.is_set():
                raise QAError("RECORDING_NOT_ACTIVE", "The recording session has ended.", status=409)
            if self.state == "replaying" and action == "record":
                raise QAError("RECORDING_REPLAYING", "The earlier steps are still being played. Press Record when "
                                                     "they are done.", status=409)
            if insert_at is not None or replace is not None:
                if self.script_steps is None:
                    raise QAError("RECORDING_POSITION", "A new script is recorded in order; the insert position is "
                                                        "for Record more steps.", status=422)
                if self.recording and action != "pause":
                    raise QAError("RECORDING_POSITION", "Pause the recording before changing where steps go.",
                                  status=409)
                at = self.next_at if insert_at is None else int(insert_at)
                rp = self.next_replace if replace is None else max(0, int(replace))
                self._check_position(at, rp)
                self.next_at, self.next_replace = at, rp
            if action == "record" and not self.recording:
                self.replay_note = None
                cur = self.segments[-1] if self.segments else None
                if cur is None or (self.script_steps is not None and (cur["at"], cur["replace"]) != (self.next_at, self.next_replace)):
                    self._new_segment()
                else:
                    self.steps = cur["steps"]
                self.state = "recording"
            elif action == "pause" and self.recording:
                self.state = "paused"
                self.pick = None
            self._state_ver += 1
            info = self.bar_state()
        verb = {"record": "Recording", "pause": "Paused", "position": "Position set"}[action]
        self.agent.emit(names.AGENT_LOG, f"{verb}: {info['where']}", run_id=self.run_id, details=info)
        return info

    def _extra_control(self, action: str) -> dict[str, Any]:
        """23.3.21: click-to-check (the next click picks an element) and how pop-ups are answered."""
        with self._lock:
            if self._done.is_set():
                raise QAError("RECORDING_NOT_ACTIVE", "The recording session has ended.", status=409)
            if action.startswith("pick_") and action != "pick_off" and not self.recording:
                raise QAError("RECORDING_NOT_STARTED", "Press Record (or Resume) first: the check is recorded "
                                                       "where the steps go.", status=409)
            if action == "pick_text":
                self.pick = "text"
            elif action == "pick_visible":
                self.pick = "visible"
            elif action == "pick_off":
                self.pick = None
            elif action == "dialog_ok":
                self.dialog_policy = "accept"
            elif action == "dialog_cancel":
                self.dialog_policy = "dismiss"
            self._state_ver += 1
            return self.bar_state()

    def bar_state(self) -> dict[str, Any]:
        n = sum(len(s["steps"]) for s in self.segments)
        if self.script_steps is None:
            where = "new script"
        elif self.next_replace:
            a, r = self.next_at, self.next_replace
            where = f"replace step {a + 1}" if r == 1 else f"replace steps {a + 1} to {a + r}"
        else:
            where = f"insert at step {self.next_at + 1}"
        return {"state": self.state, "where": where, "steps": n, "at": self.next_at, "replace": self.next_replace,
                "note": self.replay_note, "pick": self.pick, "dialogs": self.dialog_policy}

    def _on_control(self, _source: Any, action: str = "state") -> dict[str, Any]:
        """The Record / Pause bar inside the browser window."""
        try:
            if action in ("record", "pause", "pick_text", "pick_visible", "pick_off", "dialog_ok", "dialog_cancel"):
                return self.control(action)
        except QAError as exc:
            return {**self.bar_state(), "error": exc.message}
        with self._lock:
            return self.bar_state()

    def _on_record(self, _source: Any, step: dict[str, Any]) -> None:
        if not isinstance(step, dict) or "action" not in step:
            return
        if step.pop("_check", False):  # 23.3.21: a click-to-check ends the picking
            with self._lock:
                self.pick = None
                self._state_ver += 1
        if not self.recording:
            return  # 23.3.20: not recording (ready / paused): the person browses freely
        step["_at"] = now().isoformat()  # a recorded time becomes "current time +/- N" from this moment
        step["_t"] = time.monotonic()
        self._place(_source, step)  # 23.3.21: the tab, and the iframes the element is in
        if step["action"] == "dblclick":
            self._on_dblclick(step)
            return
        if step["action"] == "drag_to":
            dest = step.pop("dest", None) or {}
            step["value"] = dest.get("selector")
            t = step.get("target") or {}
            a = t.get("name") or t.get("text") or t.get("label") or t.get("selector") or "the element"
            b = dest.get("name") or dest.get("text") or dest.get("label") or dest.get("selector") or "the drop place"
            step["description"] = f"Drag {str(a)[:60]} to {str(b)[:60]}"
        if step["action"] == "upload_file":
            self._on_upload(step)
            return
        if step["action"] == "picked":
            self._on_picked(step)
            return
        if step["action"] == "pick_date_cell":  # 23.6.0
            self._on_date_cell(step)
            return
        if step["action"] == "choose_option":  # 23.6.0
            self._on_option(step)
            return
        if step["action"] == "set_count":  # 23.6.1: the + / - of a counter
            self._on_count(step)
            return
        step.pop("_typed", None)
        target = step.get("target")
        if isinstance(target, dict) and target.get("input_type") == "password":
            target["text"] = None  # never keep a typed password in the fingerprint
        if step.get("value") == "__PASSWORD__":
            role = self.credential_role or "user"
            step["value"] = "{{CRED:" + role + ".password}}"
            step["description"] = f"Enter the {role} password (from saved credentials)"
        with self._lock:
            before = len(self.steps)
            last = self.steps[-1] if self.steps else None
            if step["action"] == "fill" and last and last.get("action") == "choose_option" and \
                    (last.get("target") or {}).get("selector") == (step.get("target") or {}).get("selector"):
                # 23.6.0: an autocomplete reports the typed text when the field loses focus, after the suggestion
                # click: the typing goes first, then the choice (so playback types, then chooses)
                if step.get("value") and step.get("value") != last.get("value"):
                    self.steps.insert(len(self.steps) - 1, step)
            else:
                merge_step(self.steps, step)
            added = len(self.steps) > before
        if added or (self.evidence_dir is not None and self.steps and self.steps[-1] is not step
                     and step.get("action") == "fill"):
            self._queue_shot("after " + str(step.get("action")))
        if added:
            t = step.get("target") or {}
            what = t.get("name") or t.get("text") or t.get("selector") or ""
            self.agent.emit(names.AGENT_LOG, f"Recorded {step['action']} on {what[:60]}", run_id=self.run_id,
                            details={"steps": len(self.steps)})

    def _place(self, source: Any, step: dict[str, Any]) -> None:
        """23.3.21: which tab the action happened in, and the chain of iframes around the element."""
        if not isinstance(source, dict):
            return
        page, frame = source.get("page"), source.get("frame")
        if page is not None:
            if page not in self._pages:
                self._pages.append(page)
            idx = self._pages.index(page)
            if idx:
                step["tab"] = idx
        try:
            in_frame = frame is not None and frame.parent_frame is not None
        except Exception:
            in_frame = False
        if in_frame:
            # The iframe chain is worked out later, in the recorder loop: Playwright calls made inside this callback,
            # while the page is still busy with the click, would freeze the recording.
            with self._lock:
                self._frame_pending.append((frame, [step.get(k) for k in ("target", "dest") if isinstance(step.get(k), dict)]))

    LOAD_WINDOW_S = 2.5

    def _watch_loading(self) -> None:
        """23.11.0: a recorded action after which the page started AJAX / fetch requests (a dependent dropdown, a
        filter, a table refresh) gets a Smart Wait (AJAX/Data Load) after it, so playback waits for the data instead
        of failing on a slower day. The steps are marked here; the wait steps are added when the steps are converted."""
        sw = getattr(self, "_sw", None)
        if sw is None:
            return
        nowm = time.monotonic()
        with self._lock:
            for st in self.steps[-3:]:
                t = st.get("_t")
                if t is None or st.get("_loads") is not None or st.get("action") not in LOAD_ACTIONS:
                    continue
                if sw.requests_since(t - 0.05, t + self.LOAD_WINDOW_S):
                    st["_loads"] = True
                elif nowm - t > self.LOAD_WINDOW_S:
                    st["_loads"] = False

    def _resolve_frames(self) -> None:
        """23.3.21: give steps done inside iframes their chain of iframe selectors (outermost first)."""
        with self._lock:
            pending, self._frame_pending = self._frame_pending, []
        for frame, targets in pending:
            chain: list[str] = []
            try:
                f = frame
                while f is not None and f.parent_frame is not None:
                    chain.insert(0, frame_selector(f))
                    f = f.parent_frame
            except Exception:
                chain = []
            if chain:
                with self._lock:
                    for tgt in targets:
                        tgt["frames"] = chain
                    self._state_ver += 1

    def _on_dblclick(self, step: dict[str, Any]) -> None:
        """The two clicks of a double-click become one dblclick step."""
        sel = (step.get("target") or {}).get("selector")
        with self._lock:
            for _ in range(2):
                last = self.steps[-1] if self.steps else None
                if last and last.get("action") == "click" and (last.get("target") or {}).get("selector") == sel \
                        and step["_t"] - last.get("_t", 0) < 1.5 and last.get("tab") == step.get("tab"):
                    self.steps.pop()
            self.steps.append(step)
        self.agent.emit(names.AGENT_LOG, "Recorded double-click", run_id=self.run_id, details={"steps": len(self.steps)})

    def _on_dialog(self, dialog: Any) -> None:
        """23.3.21: a pop-up (alert / confirm / prompt). It is answered with OK (or Cancel, from the bar) and, while
        recording, a dialog step goes before the click that opened it, so playback answers it the same way."""
        how = self.dialog_policy
        try:
            message, kind = dialog.message, dialog.type
        except Exception:
            message, kind = "", "alert"
        try:
            if how == "dismiss" and kind != "alert":
                dialog.dismiss()
            else:
                how = "accept"
                dialog.accept()
        except Exception:
            pass
        if not self.recording:
            return
        step = {"action": "dialog", "value": how, "_t": time.monotonic(), "_at": now().isoformat(),
                "description": f"{'Cancel' if how == 'dismiss' else 'OK'} on the pop-up \"{message[:80]}\""}
        with self._lock:
            at = len(self.steps)
            for i in range(len(self.steps) - 1, max(-1, len(self.steps) - 4), -1):
                if self.steps[i].get("action") in ("click", "dblclick", "right_click", "press"):
                    at = i
                    if self.steps[i].get("tab") is not None:
                        step["tab"] = self.steps[i]["tab"]
                    break
            self.steps.insert(at, step)
        self.agent.emit(names.AGENT_LOG, f"Recorded {step['description']}", run_id=self.run_id)

    def _on_upload(self, step: dict[str, Any]) -> None:
        """23.3.17: a file field got files. Keep a copy for playback; the click that opened the chooser is dropped."""
        names_ = []
        for f in step.pop("files", None) or []:
            try:
                name = safe_name(f.get("name") or "file")
                data = base64.b64decode(f.get("data") or "", validate=False)
            except Exception:
                continue
            if self.files_dir is not None:
                self.files_dir.mkdir(parents=True, exist_ok=True)
                (self.files_dir / name).write_bytes(data)
            names_.append(name)
        names_ += [safe_name(n) for n in step.pop("too_large", None) or []]
        if not names_:
            return
        step["value"] = "; ".join(names_)
        t = step.get("target") or {}
        what = t.get("label") or t.get("name") or t.get("placeholder") or "the file field"
        step["description"] = f"Upload {step['value']} in {what}"
        with self._lock:
            last = self.steps[-1] if self.steps else None
            if last and last.get("action") == "click" and step["_t"] - last.get("_t", 0) < 600:
                self.steps.pop()  # it opened the file chooser; playback fills the field directly
            self.steps.append(step)
        self.agent.emit(names.AGENT_LOG, f"Recorded upload of {step['value']}", run_id=self.run_id,
                        details={"steps": len(self.steps)})

    def _on_picked(self, step: dict[str, Any]) -> None:
        """23.3.18: a date / time picker set a field. Its clicks (open, month, year, day, hour) become one step:
        pick_date with Current system date +/- N days for a date, fill with Current system time +/- h/min for a time."""
        target = step.get("target") or {}
        value = str(step.get("value") or "")
        placeholder = step.get("placeholder") or target.get("placeholder") or ""
        at = step.get("_at")
        clock = (lambda a=at: datetime.fromisoformat(a)) if at else now
        found = date_rules.detect(value, clock, placeholder) if value else None
        name = target.get("name") or target.get("label") or placeholder or "the field"
        with self._lock:
            removed = 0
            while self.steps and (self.steps[-1].get("_cal") or (
                    self.steps[-1].get("action") == "fill"
                    and (self.steps[-1].get("target") or {}).get("selector") == target.get("selector"))):
                self.steps.pop()
                removed += 1
            if not value:
                return
            new: dict[str, Any] = {"target": target, "_at": at, "_t": step.get("_t"), "_picked": True}
            own = date_rules.format_from_placeholder(placeholder)
            is_date_only = bool(found) and found["rule"].startswith("{{TODAY")
            if is_date_only:
                iso_rule = found["rule"].split(":", 1)[0] + ":%Y-%m-%d}}"
                new.update(action="pick_date", value=iso_rule, original_value=value,
                           description=f"Pick date {date_rules.label(iso_rule).split(' (')[0]} in {name}")
            elif found:
                new.update(action="fill", value=found["rule"], original_value=value,
                           description=f"Enter {found['label'].split(' (')[0]} in {name}")
            else:
                new.update(action="fill", value=value, description=f"Enter value in {name}")
            if own:
                new["field_format"] = own
            self.steps.append(new)
        self.agent.emit(names.AGENT_LOG, f"Recorded {new['description']} (from the picker, {removed} click(s) merged)",
                        run_id=self.run_id, details={"steps": len(self.steps)})

    def _on_date_cell(self, step: dict[str, Any]) -> None:
        """23.6.0: a click on a calendar day, in a calendar without an input field (hotel check-in / check-out,
        flight departure / return). It becomes pick_date with a date rule (Current date + N days, from the moment
        it was recorded), the date field that opened the calendar as its target, and its meaning (start / end)."""
        iso = str(step.get("date") or "")
        at = step.get("_at")
        try:
            recorded = datetime.fromisoformat(at).date() if at else now().date()
            days = (date.fromisoformat(iso) - recorded).days
        except ValueError:
            return
        rule = "{{TODAY" + (f"+{days}d" if days > 0 else f"{days}d" if days < 0 else "") + ":%Y-%m-%d}}"
        field = step.get("field") if isinstance(step.get("field"), dict) else None
        role = step.get("role") or None
        label = (step.get("field_label") or (field or {}).get("name") or (field or {}).get("label") or "").strip()
        with self._lock:
            # the click that opened the calendar is part of this choice
            if field and self.steps and self.steps[-1].get("action") == "click" and \
                    (self.steps[-1].get("target") or {}).get("selector") == field.get("selector"):
                self.steps.pop()
            what = f"the {role} date" if role else "the date"
            new = {"action": "pick_date", "target": field or step.get("target"), "value": rule, "original_value": iso,
                   "_at": at, "_t": step.get("_t"), "_picked": True,
                   "semantic": {"intent": "pick_date", "component": "calendar", "role": role, "field": label[:80],
                                "recorded_value": iso},
                   "description": f"Choose {what} {date_rules.label(rule).split(' (')[0]}"
                                  + (f" in {label[:60]}" if label else "")}
            self.steps.append(new)
        self.agent.emit(names.AGENT_LOG, f"Recorded {new['description']}", run_id=self.run_id,
                        details={"steps": len(self.steps)})

    def _on_option(self, step: dict[str, Any]) -> None:
        """23.6.0: a suggestion or a custom-list option was clicked: "choose <text> in <field>".

        23.6.1: also rows of lists that have no role or known class (Trip.com's city suggestions), with the text that
        was typed to get them (``typed``) and the clicked row's own locator (``option``, a last resort at playback)."""
        value = str(step.get("value") or "")[:200]
        target = step.get("target") or {}
        name = target.get("name") or target.get("label") or target.get("placeholder") or "the list"
        typed = str(step.get("typed") or "")[:200]
        option = step.get("option") if isinstance(step.get("option"), dict) else {}
        sem: dict[str, Any] = {"intent": "choose_option", "option": value, "field": str(name)[:80],
                               "with_field": bool(step.get("has_field"))}
        if typed and typed != "__PASSWORD__":
            sem["typed"] = typed
        if step.get("list"):
            sem["list"] = str(step["list"])[:20]
        if option.get("selector"):
            sem["option_selector"] = str(option["selector"])[:300]
        with self._lock:
            new = {"action": "choose_option", "target": target, "value": value, "_at": step.get("_at"),
                   "_t": step.get("_t"), "semantic": sem,
                   "description": f"Choose '{value[:60]}' in {str(name)[:60]}"
                                  + (f" (typed '{typed[:40]}')" if sem.get("typed") else "")}
            merge_step(self.steps, new)
        self.agent.emit(names.AGENT_LOG, f"Recorded {new['description']}", run_id=self.run_id,
                        details={"steps": len(self.steps)})

    def _on_count(self, step: dict[str, Any]) -> None:
        """23.6.1: a + / - of a counter (rooms, adults, children, passengers) was pressed: "set <label> to N".

        Played back by reading the counter and pressing + or - until it shows N, so it does not matter what the
        counter showed when playback started, and two presses on the same counter become one step."""
        label = str(step.get("label") or "").strip()[:60]
        try:
            count = int(step.get("value"))
        except (TypeError, ValueError):
            count = None
        target = step.get("target") or {}
        if not label or count is None:  # not readable: keep the plain click
            with self._lock:
                merge_step(self.steps, {"action": "click", "target": target, "_at": step.get("_at"), "_t": step.get("_t")})
            return
        sign = "+" if int(step.get("direction") or 1) > 0 else "-"
        with self._lock:
            last = self.steps[-1] if self.steps else None
            if last and (last.get("semantic") or {}).get("intent") == "set_count" and \
                    last["semantic"].get("label") == label:
                last["semantic"]["count"] = count
                last["description"] = f"Set {label} to {count}"
                new = last
            else:
                new = {"action": "click", "target": target, "_at": step.get("_at"), "_t": step.get("_t"),
                       "semantic": {"intent": "set_count", "label": label, "count": count, "press": sign,
                                    **({"detail": str(step.get("sub"))[:60]} if step.get("sub") else {})},
                       "description": f"Set {label} to {count}"}
                self.steps.append(new)
        self.agent.emit(names.AGENT_LOG, f"Recorded {new['description']}", run_id=self.run_id,
                        details={"steps": len(self.steps)})

    def _on_download(self, download: Any) -> None:
        """23.3.17: the last click started a download: it becomes a download step plus a file type check."""
        if not self.recording:
            return
        try:
            suggested = download.suggested_filename or "download"
        except Exception:
            suggested = "download"
        ext = Path(suggested).suffix.lower()
        with self._lock:
            for i in range(len(self.steps) - 1, -1, -1):
                st = self.steps[i]
                if st.get("action") == "click":
                    t = st.get("target") or {}
                    what = t.get("name") or t.get("text") or t.get("label") or "the link"
                    st["action"] = "download_file"
                    st["description"] = f"Download the file ({suggested}) from {what}"
                    if ext:
                        self.steps.insert(i + 1, {"action": "expect_file_name", "value": ext,
                                                  "description": f"Verify a {ext} file was downloaded"})
                    break
                if st.get("action") in ("download_file", "goto"):
                    break
        self.agent.emit(names.AGENT_LOG, f"Recorded download of {suggested}", run_id=self.run_id)

    def _main(self) -> None:
        try:
            with self.agent.activity(f"Recording browser session from {self.start_url}", run_id=self.run_id) as act:
                act.event(names.RECORDING_STARTED, "Browser recording started. Perform the test steps in the browser window.")
                pw = start_playwright()
                try:
                    browser = launch(pw, self.browser, headless=self.headless)
                    context = bm_new_context(browser, self.headless, ignore_https_errors=True,
                                             accept_downloads=True)  # 23.9.0: one window policy
                    context.expose_binding("__qaRecord", self._on_record)
                    self._sw = SmartWait(context)  # 23.11.0: notices actions that load data (same service as playback)
                    context.on("page", self._on_page)
                    context.add_init_script(js("locator_engine"))  # 23.16.0: the shared element engine
                    context.add_init_script(js("fingerprint"))
                    context.add_init_script(js("recorder"))
                    context.add_init_script(js("calendar"))
                    context.add_init_script(js("components"))  # 23.6.0: semantic steps (dates, options)
                    # The playback cursor shows what voice commands do in the recorded browser.
                    context.add_init_script(visual.overlay_config(self.playback))
                    context.add_init_script(js("overlay"))
                    context.expose_binding("__qaControl", self._on_control)  # 23.3.20: Record / Pause bar
                    context.add_init_script(js("recbar"))
                    page = context.new_page()
                    if page not in self._pages:
                        self._on_page(page)
                    page.goto(self.start_url, wait_until="domcontentloaded", timeout=60000)
                    if self.evidence_dir is not None and self.recording:
                        self._queue_shot("start of the test")
                    if self.replay and self.replay_to:
                        self._run_replay(page, act)
                    pushed, pushed_n = self._state_ver, 0
                    while not self._stop.is_set():
                        try:
                            cmd, arg, reply = self._commands.get(timeout=0.05)
                        except queue.Empty:
                            open_pages = [p for p in context.pages if not p.is_closed()]
                            if not open_pages:
                                break
                            if page.is_closed():
                                page = open_pages[-1]
                            try:
                                # lets Playwright deliver the page's recorded actions and the bar's clicks now
                                page.wait_for_timeout(100)
                            except Exception:
                                pass
                            if self._frame_pending:
                                self._resolve_frames()
                            self._watch_loading()
                            if self._shots:
                                self._take_shots(page)
                            count = sum(len(s["steps"]) for s in self.segments)
                            if pushed != self._state_ver or pushed_n != count:
                                pushed, pushed_n = self._state_ver, count
                                self._push_state(context)
                            try:
                                self.url = page.url
                            except Exception:
                                pass
                            continue
                        try:
                            if cmd == "tab":  # 23.3.21 (tests): a command in another tab, (index, cmd, arg)
                                reply.put(cmd_result(self._pages[arg[0]], arg[1], arg[2]))
                                continue
                            reply.put(self._voice_gated(page, arg) if cmd == "voice" else cmd_result(page, cmd, arg))
                        except Exception as exc:  # command failures are reported to the caller
                            reply.put(exc)
                    try:
                        self._resolve_frames()
                    except Exception:
                        pass
                    if self.evidence_dir is not None:
                        live = [p for p in context.pages if not p.is_closed()]
                        if live:
                            self._shots.append(("end of the test", self._step_index()))
                            self._take_shots(live[-1])
                    context.close()
                    browser.close()
                finally:
                    pw.stop()
                act.event(names.RECORDING_COMPLETED, f"Recording finished: {len(self.steps)} steps captured")
                act.complete(f"Recorded {len(self.steps)} steps")
        except Exception as exc:
            self.error = getattr(exc, "message", None) or str(exc).splitlines()[0][:300]
        finally:
            self._done.set()

    def _run_replay(self, page: Any, act: Any) -> None:
        """23.3.20: play the script's steps before the insert position, so the browser is on the right screen."""
        with self._lock:
            after = self._after_replay if self.state == "replaying" else self.state
            self.state, self._state_ver = "replaying", self._state_ver + 1
        self._push_state(page.context)
        try:
            self.replay(page, act, self.replay_to)
            self.replay_note = f"Steps 1 to {self.replay_to} were played. Press Record to start capturing."
        except Exception as exc:
            msg = getattr(exc, "message", None) or str(exc).splitlines()[0][:300]
            self.replay_note = f"Playing the earlier steps stopped: {msg} Go to the right screen yourself, then press Record."
        finally:
            with self._lock:
                self.state, self._state_ver = after, self._state_ver + 1
            act.event(names.AGENT_LOG, self.replay_note)
            self.url = page.url

    def _on_page(self, page: Any) -> None:
        if page in self._pages:
            return
        self._pages.append(page)
        page.on("download", self._on_download)
        page.on("dialog", self._on_dialog)  # 23.3.21
        if self.evidence_dir is not None:
            self._listen(page)

    # ---- 23.18.0: evidence for Guided Browser Testing ------------------------------------------------------------

    def _step_index(self) -> int:
        """The recorded step the evidence belongs to: the last step of the segment being recorded."""
        n = 0
        for seg in self.segments[:-1]:
            n += len(seg["steps"])
        return max(0, n + len(self.steps) - 1)

    def _queue_shot(self, reason: str) -> None:
        if self.evidence_dir is None:
            return
        self._shots.append((reason, self._step_index()))

    def _listen(self, page: Any) -> None:
        from ..logging_setup import redact_text

        def where() -> dict[str, Any]:
            return {"at": now().isoformat(timespec="seconds"), "step": self._step_index()}

        def on_console(msg: Any) -> None:
            try:
                if msg.type in ("error", "warning") and self.recording:
                    self.console.append({**where(), "type": msg.type, "text": redact_text(str(msg.text))[:500]})
            except Exception:
                pass

        def on_page_error(err: Any) -> None:
            if self.recording:
                self.console.append({**where(), "type": "pageerror", "text": redact_text(str(err))[:500]})

        def on_failed(req: Any) -> None:
            try:
                if self.recording:
                    self.network.append({**where(), "method": req.method, "url": _clean_url(req.url),
                                         "failure": str(req.failure or "failed")[:200]})
            except Exception:
                pass

        def on_response(resp: Any) -> None:
            try:
                if resp.status >= 400 and self.recording:
                    self.network.append({**where(), "method": resp.request.method, "url": _clean_url(resp.url),
                                         "status": resp.status})
            except Exception:
                pass

        def on_nav(frame: Any) -> None:
            try:
                if frame.parent_frame is None and self.recording:
                    url = _clean_url(frame.url)
                    if not self.navigation or self.navigation[-1]["url"] != url:
                        self.navigation.append({**where(), "url": url})
                        if len(self.navigation) > 1:
                            self._queue_shot("navigation to " + url[:120])
            except Exception:
                pass

        page.on("console", on_console)
        page.on("pageerror", on_page_error)
        page.on("requestfailed", on_failed)
        page.on("response", on_response)
        page.on("framenavigated", on_nav)

    def _take_shots(self, page: Any) -> None:
        """Screenshots queued by the recorded actions, taken by the recorder loop (never inside a Playwright
        callback). Password, token, OTP and card fields are masked; visible validation messages are read."""
        shots, self._shots = self._shots, []
        if self.evidence_dir is None or not shots:
            return
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        try:
            page.wait_for_load_state("domcontentloaded", timeout=3000)
        except Exception:
            pass
        messages = _validation_messages(page, any(r.startswith(("after click", "after press")) for r, _ in shots))
        new = [m for m in messages if m not in self._seen_messages]
        self._seen_messages.update(messages)
        taken: set[int] = set()
        for reason, idx in shots:
            if idx in taken and not reason.startswith(("end", "navigation")):
                continue  # one screenshot per step and moment is enough
            taken.add(idx)
            name = f"step-{idx + 1:03d}-{len(self.evidence) + 1:03d}.png"
            try:
                page.screenshot(path=str(self.evidence_dir / name), mask=[page.locator(SENSITIVE_FIELDS)],
                                animations="disabled", timeout=8000)
            except Exception:
                continue
            item = {"file": name, "step": idx, "reason": reason, "url": _clean_url(page.url),
                    "at": now().isoformat(timespec="seconds")}
            if new:
                item["validation"] = new
                self.validation.append({"step": idx, "messages": new})
                new = []
            self.evidence.append(item)

    def _push_state(self, context: Any) -> None:
        with self._lock:
            info = self.bar_state()
        for p in list(context.pages):
            try:
                p.evaluate("s => window.__qaRecBar && window.__qaRecBar.set(s)", info)
            except Exception:
                pass
            for f in list(p.frames):  # 23.3.21: click-to-check works inside iframes too
                try:
                    f.evaluate("v => { window.__qaPick = v; }", info["pick"])
                except Exception:
                    pass

    def _voice_gated(self, page: Any, p: dict[str, Any]) -> str:
        """A spoken action while paused still happens in the browser but is not recorded (23.3.20)."""
        if self.recording:
            return self._voice(page, p)
        steps = self.steps
        before = len(steps)
        try:
            return self._voice(page, p)
        finally:
            with self._lock:
                del steps[before:]

    def command(self, cmd: str, arg: Any = None, timeout: float = 30.0) -> Any:
        """Run a Playwright command on the recording thread (used by tests and 'add assertion')."""
        if self._done.is_set():
            raise QAError("RECORDING_NOT_ACTIVE", "The recording session has ended.", status=409)
        reply: queue.Queue[Any] = queue.Queue()
        self._commands.put((cmd, arg, reply))
        result = reply.get(timeout=timeout)
        if isinstance(result, Exception):
            raise result
        return result

    # ---- voice commands during the recording -------------------------------------------------------

    def _voice(self, page: Any, p: dict[str, Any]) -> str:
        """Do one spoken browser action with the visible cursor. Clicks, entries and choices are recorded by the
        page recorder like the person's own; a date is recorded as a rule (Current Date +/- N days) computed at
        playback, never as the literal date."""
        action = p.get("action")
        delay = min(int(self.playback.get("visual_delay_ms", 350)), 400)
        from . import guided_voice  # 23.3.4: waits for elements, checks each result, credentials, checks, verify
        if action in guided_voice.ACTIONS:
            return guided_voice.run(self, page, p)
        if action == "scroll":
            page.mouse.wheel(0, 500 if p.get("value") != "up" else -500)
            return f"Scrolled {p.get('value') or 'down'}."
        if action == "press":
            page.keyboard.press(str(p.get("value") or "Enter"))
            return f"Pressed {p.get('value') or 'Enter'}."
        if action in ("select_date", "open_calendar"):
            named = p.get("target") if p.get("target") not in ("calendar", "date picker", "datepicker") else None
            field = find_field(page, named, date_like=True)
            name = field_name(field)
            if action == "open_calendar":
                page.evaluate("() => { window.__qaRecordPaused = true; }")
                try:
                    _visual_click(page, field, delay)
                    field.click(timeout=5000)
                finally:
                    page.evaluate("() => { window.__qaRecordPaused = false; }")
                return f"The calendar of {name} is open. Say which date to select, for example select tomorrow."
            days = int(p.get("days") or 0)
            rule = "{{TODAY" + (f"{days:+d}d" if days else "") + ":%Y-%m-%d}}"
            fp = field.evaluate("el => window.__qaFp.fingerprint(el)")
            page.evaluate("() => { window.__qaRecordPaused = true; }")
            try:
                from .dsl import ValueResolver

                how = visual.pick_date(page, field, ValueResolver().resolve(rule) or "", 10000, True, delay)
                page.wait_for_timeout(300)  # let the page's own change events pass while recording is paused
            finally:
                page.evaluate("() => { window.__qaRecordPaused = false; }")
            when = "Current Date" + (f" {'+' if days > 0 else '-'} {abs(days)} day{'s' if abs(days) != 1 else ''}" if days else "")
            with self._lock:
                self.steps.append({"action": "pick_date", "target": fp, "value": rule,
                                   "description": f"Pick date {when} in {name}"})
            self.agent.emit(names.AGENT_LOG, f"Recorded date rule {when} for {name} ({how})", run_id=self.run_id,
                            details={"steps": len(self.steps)})
            return f"{when} selected in {name}. Recorded as a rule, so playback uses the date of the day it runs."
        if action == "fill":
            field = find_field(page, p.get("target"))
            _visual_click(page, field, delay)
            field.fill(str(p.get("value") or ""))
            field.dispatch_event("change")
            return f"Entered {p.get('value')} in {field_name(field)}."
        if action == "select":
            field = find_field(page, p.get("target"), select=True)
            box = field.bounding_box()
            if box:
                visual.point(page, box, "type", field_name(field))
                visual.choose(page, field, box, str(p.get("value") or ""))
            try:
                field.select_option(label=str(p.get("value") or ""), timeout=3000)
            except Exception:
                field.select_option(value=str(p.get("value") or ""), timeout=3000)
            return f"Selected {p.get('value')} in {field_name(field)}."
        if action in ("click", "next_page"):
            target = "next" if action == "next_page" else str(p.get("target") or "")
            if target in ("dropdown",):
                el = find_field(page, None, select=True)
            else:
                el = find_clickable(page, target)
            _visual_click(page, el, delay)
            el.click(timeout=5000)
            return f"Clicked {target if action == 'click' else 'next page'}."
        raise QAError("VOICE_BROWSER_ACTION", "That browser action is not supported.")

    def add_assertion(self, selector: str, text: str | None) -> None:
        if not self.segments:
            raise QAError("RECORDING_NOT_STARTED", "Press Record first: the check is added where the steps go.",
                          status=409)
        fp = self.command("fingerprint", selector)
        step = {"action": "expect_text" if text else "expect_visible", "target": fp, "value": text}
        with self._lock:
            self.steps.append(step)

    def stop(self, timeout: float = 20.0) -> list[Step]:
        self._stop.set()
        self._done.wait(timeout)
        if self.error and sum(len(s["steps"]) for s in self.segments) <= 1:
            raise QAError("RECORDING_FAILED", f"Recording failed: {self.error}", status=502)
        return self.to_steps()

    def to_steps(self) -> list[Step]:
        """All recorded steps in recording order (a new script; the live preview)."""
        out: list[Step] = []
        for seg in self.segment_steps():
            out += seg["steps"]
        return out

    def segment_steps(self) -> list[dict[str, Any]]:
        """23.3.20: each Record ... Pause stretch with where it goes: at (0-based script position), replace (count)."""
        with self._lock:
            segs = [{"at": s["at"], "replace": s["replace"], "url": s.get("url"), "raw": [dict(x) for x in s["steps"]]}
                    for s in self.segments]
        self.converted = []
        out = []
        for seg in segs:
            if not seg["raw"] and not seg["replace"]:
                continue
            out.append({"at": seg["at"], "replace": seg["replace"], "url": seg["url"],
                        "steps": self._convert(seg["raw"]), "map": list(self._last_map)})
        return out

    def _convert(self, raw: list[dict[str, Any]]) -> list[Step]:
        out = []
        self._last_map = []  # 23.18.0: raw step index -> converted step index (wait steps are added)
        # 23.3.17: a typed date or time becomes a rule (Current system date +/- N days, current time +/- N h/min),
        # measured from the moment it was typed, so the script still works on another day.
        for i, s in enumerate(raw):
            if s.get("action") in date_rules.VALUE_ACTIONS and not s.get("original_value"):
                at = s.get("_at")
                clock = (lambda a=at: datetime.fromisoformat(a)) if at else now
                found = date_rules.detect(s.get("value"), clock,
                                          s.get("placeholder") or (s.get("target") or {}).get("placeholder"))
                if found:
                    s["original_value"], s["value"] = s.get("value"), found["rule"]
                    self.converted.append({"index": i, **found})
        for s in raw:
            target = Target.model_validate(s["target"]) if s.get("target") else None
            desc = s.get("description")
            if not desc and target:
                name = target.name or target.text or target.label or target.placeholder or target.selector
                desc = {"click": f"Click {name}", "fill": f"Enter value in {name}", "select": f"Select {s.get('value')} in {name}",
                        "check": f"Check {name}", "uncheck": f"Uncheck {name}", "press": f"Press {s.get('value')} in {name}",
                        "expect_text": f"Verify {name} shows {s.get('value')}", "expect_visible": f"Verify {name} is visible"
                        }.get(s["action"], s["action"])
            if target:
                target.description = target.description or (target.name or target.text or target.label or None)
            if s.get("original_value") and desc and not s.get("_picked"):
                rule_label = date_rules.label(s.get("value"))
                if rule_label and rule_label not in desc:
                    desc = f"{desc} ({rule_label})"
            self._last_map.append(len(out))
            out.append(Step(action=s["action"], target=target, value=s.get("value"), description=desc,
                            original_value=s.get("original_value"), tab=s.get("tab"), semantic=s.get("semantic")))
            if s.get("_loads"):  # 23.11.0: the page loaded data after this action while recording
                spec = clean_spec({"kind": "ajax", "timeout_ms": 30000, "auto": True})
                out.append(Step(action="wait_until", wait=spec, timeout_ms=30000, tab=s.get("tab"),
                                description=describe_wait(spec) + " (seen while recording)"))
        return out

    @property
    def active(self) -> bool:
        return not self._done.is_set()


# 23.18.0: fields never visible in a guided-testing screenshot
SENSITIVE_FIELDS = ('input[type=password], input[autocomplete*="cc-"], input[autocomplete="one-time-code"], '
                    'input[name*="token" i], input[name*="secret" i], input[name*="otp" i], input[name*="cvv" i], '
                    'input[id*="password" i], input[name*="password" i]')
_VALIDATION_JS = r"""(submitted) => {
  const out = [];
  const seen = new Set();
  const vis = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const add = (t) => { t = (t || '').replace(/\s+/g, ' ').trim(); if (t && t.length < 300 && !seen.has(t)) { seen.add(t); out.push(t); } };
  document.querySelectorAll('[role=alert], [aria-live=assertive], [aria-live=polite], .error, .errors, .invalid-feedback, '
    + '.validation-message, .field-error, .error-message, .alert, .toast, .notification, .help-block.error, '
    + '[data-testid*=error i], [class*=error-text i]').forEach((e) => { if (vis(e)) add(e.innerText); });
  const f = document.activeElement;  // a form submitted with an invalid field focuses it and shows its message
  if (submitted && f && f.validationMessage && f.matches && f.matches(':invalid')) add(f.validationMessage);
  return out.slice(0, 10);
}"""


def _validation_messages(page: Any, submitted: bool = False) -> list[str]:
    try:
        return [str(x) for x in page.evaluate(_VALIDATION_JS, submitted) or []]
    except Exception:
        return []


def _clean_url(url: str | None) -> str:
    """A URL without the values of secret-looking query parameters (token=..., code=..., password=...)."""
    import re as _re

    return _re.sub(r"(?i)([?&](?:access_token|id_token|token|code|password|pwd|secret|key|sig|signature|session)=)[^&#]*",
                   r"\1***", str(url or ""))[:500]


def _generated(el: Any, value: str) -> bool:
    """23.16.0: the shared element engine's test for ids and names generated by frameworks."""
    try:
        return bool(el.evaluate("(e, v) => !!(window.__sgLocator && window.__sgLocator.looksGenerated(v))", value))
    except Exception:
        return False


def frame_selector(frame: Any) -> str:
    """23.3.21: a selector for an iframe element in its parent document: id, name, title, then src."""
    el = frame.frame_element()
    for attr, fmt in (("id", '#{}'), ("name", 'iframe[name="{}"]'), ("title", 'iframe[title="{}"]')):
        v = el.get_attribute(attr)
        if v and '"' not in v and (attr != "id" or v.replace("-", "").replace("_", "").isalnum()):
            if attr in ("id", "name") and _generated(el, v):
                continue  # 23.16.0: an id made new on every page load ("x-ivdi2ws") would not find the iframe again
            return fmt.format(v)
    src = el.get_attribute("src") or ""
    if src and '"' not in src:
        tail = src.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        if tail:
            return f'iframe[src*="{tail}"]'
    try:
        return el.evaluate("el => window.__qaFp ? window.__qaFp.fingerprint(el).selector : 'iframe'") or "iframe"
    except Exception:
        return "iframe"


def cmd_result(page: Any, cmd: str, arg: Any) -> Any:
    if cmd == "fingerprint":
        return page.locator(arg).first.evaluate("el => window.__qaFp.fingerprint(el)")
    if cmd == "click":
        page.locator(arg).first.click()
        return True
    if cmd == "upload":  # 23.3.17 (tests): choose files in a file field, as a person does in the file dialog
        selector, paths = arg
        page.locator(selector).first.set_input_files(paths)
        return True
    if cmd == "fill":
        selector, value = arg
        page.locator(selector).first.fill(value)
        page.locator(selector).first.dispatch_event("change")
        return True
    if cmd == "select":
        selector, value = arg
        page.locator(selector).first.select_option(value)
        return True
    if cmd == "type":  # 23.6.1 (tests): key by key, as a person types (suggestion lists react to each key)
        selector, value = arg
        page.locator(selector).first.click()
        page.locator(selector).first.press_sequentially(value, delay=40)
        return True
    if cmd == "url":
        return page.url
    if cmd == "eval":  # tests
        return page.evaluate(arg)
    if cmd == "text":  # 23.3.20 (tests)
        return page.locator(arg).first.inner_text()
    if cmd in ("dblclick", "rightclick", "hover"):  # 23.3.21 (tests): as a person does it
        loc = page.locator(arg).first
        if cmd == "dblclick":
            loc.dblclick()
        elif cmd == "rightclick":
            loc.click(button="right")
        else:
            loc.hover()
        return True
    if cmd == "drag":  # 23.3.21 (tests)
        page.locator(arg[0]).first.drag_to(page.locator(arg[1]).first)
        return True
    if cmd == "frame_click":  # 23.3.21 (tests); 23.16.0: a list of iframe selectors reaches nested iframes
        chain = [arg[0]] if isinstance(arg[0], str) else list(arg[0])
        root = page
        for sel in chain:
            root = root.frame_locator(sel)
        root.locator(arg[1]).first.click()
        return True
    if cmd == "screenshot":  # 23.3.20 (tests)
        page.screenshot(path=str(arg))
        return True
    raise ValueError(f"Unknown recorder command {cmd}")


# ---- finding what a spoken command names ---------------------------------------------------------

def _visible(locator: Any) -> Any | None:
    try:
        n = min(locator.count(), 10)
    except Exception:
        return None
    for i in range(n):
        el = locator.nth(i)
        try:
            if el.is_visible():
                return el
        except Exception:
            continue
    return None


def _visual_click(page: Any, el: Any, delay: int) -> None:
    try:
        box = el.bounding_box(timeout=3000)
        if box:
            visual.point(page, box, "click", field_name(el))
            page.wait_for_timeout(delay)
            visual.click(page, box)
    except Exception:
        pass  # the cursor is a convenience; the action itself still runs


def field_name(el: Any) -> str:
    try:
        return el.evaluate("""el => (el.labels && el.labels[0] && el.labels[0].innerText.trim()) || el.getAttribute('aria-label')
            || el.getAttribute('placeholder') || el.getAttribute('name') || el.id || (el.innerText || '').trim().slice(0, 40)
            || el.tagName.toLowerCase()""") or "the field"
    except Exception:
        return "the field"


def find_field(page: Any, name: str | None, *, date_like: bool = False, select: bool = False) -> Any:
    """The field a spoken command means: by its label, placeholder or name; else the last one used; else the only
    date field (for dates) or the first visible dropdown."""
    if name:
        n = str(name)
        candidates = [page.get_by_label(n, exact=False), page.get_by_placeholder(n, exact=False)]
        css = "select" if select else "input, textarea, select"
        safe = n.replace('"', "")
        candidates += [page.locator(f'{css}[name*="{safe}" i]'), page.locator(f'{css}[id*="{safe}" i]')]
        for c in candidates:
            el = _visible(c)
            if el:
                return el
        raise QAError("VOICE_FIELD_NOT_FOUND", f"I could not find a field called {n} on this page.", status=404)
    kind = "SELECT" if select else ""
    path = page.evaluate(f"""() => {{
        const f = window.__qaLastField;
        if (!f || !f.isConnected || !f.getClientRects().length || ('{kind}' && f.tagName !== '{kind}')) return null;
        const parts = [];
        for (let el = f; el && el.nodeType === 1 && el !== document.documentElement; el = el.parentElement) {{
            const same = el.parentElement ? [...el.parentElement.children].filter((c) => c.tagName === el.tagName) : [el];
            parts.unshift(el.tagName.toLowerCase() + (same.length > 1 ? `:nth-of-type(${{same.indexOf(el) + 1}})` : ""));
        }}
        return "html > " + parts.join(" > ");
    }}""")
    if path:
        return page.locator(path).first
    if date_like:
        el = _visible(page.locator('input[type=date], input[name*="date" i], input[id*="date" i], '
                                   'input[placeholder*="dd" i], input[placeholder*="date" i], input[class*="date" i]'))
        if el:
            return el
        raise QAError("VOICE_FIELD_NOT_FOUND", "Which date field? Click it first, or say the field name, "
                                               "for example select tomorrow in departure date.", status=404)
    el = _visible(page.locator("select")) if select else None
    if el:
        return el
    raise QAError("VOICE_FIELD_NOT_FOUND", "Which field? Click it first, or say its name.", status=404)


def find_clickable(page: Any, name: str) -> Any:
    if name == "next":
        for c in (page.get_by_role("link", name="Next"), page.get_by_role("button", name="Next"),
                  page.locator('a[rel=next], [aria-label*="next page" i], [aria-label="Next" i]'), page.get_by_text("Next", exact=True)):
            el = _visible(c)
            if el:
                return el
        raise QAError("VOICE_TARGET_NOT_FOUND", "There is no next page control on this page.", status=404)
    for c in (page.get_by_role("button", name=name), page.get_by_role("link", name=name), page.get_by_role("tab", name=name),
              page.get_by_role("menuitem", name=name), page.get_by_label(name, exact=False), page.get_by_text(name, exact=True),
              page.get_by_text(name)):
        el = _visible(c)
        if el:
            return el
    raise QAError("VOICE_TARGET_NOT_FOUND", f"I could not find {name} on this page.", status=404)
