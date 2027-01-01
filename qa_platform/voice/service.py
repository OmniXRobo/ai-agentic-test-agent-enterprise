"""Voice Command Agent.

USER SPEAKS -> speech recognition -> intent analysis -> command validation ->
voice acknowledgement -> execute a supported dashboard action -> monitor it ->
voice completion or failure response.

* Speech recognition runs on the bundled offline recognizer (offline_stt.py),
  in the browser, on the Faster-Whisper server this application starts itself
  (fw_service.py, 23.3.7), or on another local Whisper server (whisper.cpp
  ``/inference`` or an OpenAI-compatible ``/audio/transcriptions`` endpoint) configured by URL.
  Nothing is downloaded and no other host is called.
* Replies can be rendered with the PC's Windows voices (tts.py) so the
  dashboard can play them as radio transmissions.
* Every action calls the same services the dashboard pages use; there is no
  separate automation path.
* Conversations keep context (the user story, test case, run and performance
  plan last referred to) so follow-ups like "generate automation for the smoke
  test" or "run it again" resolve to the current item.
* Commands that change or delete saved data ask "Confirm this operation?" first
  (``destructive`` in registry.py); only the registered commands can run.
* Replies follow the configured phrase style: "OK, I will do your task now." /
  "Please clarify the instruction." / "Unable to complete the command." (standard)
  or "Command received." / "Mission complete." / "Command unsuccessful." (tactical).
  Success is only announced from the result the service returned.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Callable, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ..auth import carry_user
from ..agents.base import BaseAgent, new_run_id
from ..agents.registry import AGENTS_BY_ID
from ..ai.gateway import AIGateway
from ..automation.service import AutomationService
from ..clock import now, now_iso
from ..config import Settings
from ..defects.service import LIKELY_DUPLICATE, DefectService
from ..design.service import DesignService
from ..errors import QAError
from ..events import names
from ..events.bus import EventBus
from ..events.state import AgentStateManager
from ..logging_setup import get_logger
from ..performance.service import PerformanceService
from ..performance.tools import find_java, find_jmeter
from ..runs import RunStore
from ..storage.db import Database, dumps, loads
from ..tfs.service import TfsService
from . import intents, registry
from .intents_guided import guided_action
from .commands_automation import AutomationCommands
from .commands_design import DesignCommands
from .commands_guided import GuidedCommands
from .commands_safety import SafetyCommands
from . import privacy
from .commands_more import MoreCommands
from .commands_plans import PlanCommands, original_case
from .model import Conversation, Outcome
from .intents import Intent
from .offline_stt import OfflineRecognizer
from . import fw_service
from .fw_service import FasterWhisperService
from .tts import SystemVoice
from . import fast_router

log = get_logger("voice")


class _Meter:
    """23.16.0: how many local AI calls a voice command made, and how long they took (per request thread)."""

    def __init__(self) -> None:
        self._local = threading.local()

    def start(self) -> "_Meter":
        self._local.calls, self._local.ms = 0, 0.0
        return self

    @property
    def calls(self) -> int:
        return int(getattr(self._local, "calls", 0))

    @property
    def ms(self) -> float:
        return float(getattr(self._local, "ms", 0.0))

    def call(self) -> Any:
        meter = self

        class _Ctx:
            def __enter__(self) -> None:
                self.t = time.perf_counter()

            def __exit__(self, *exc: Any) -> None:
                meter._local.calls = meter.calls + 1
                meter._local.ms = meter.ms + (time.perf_counter() - self.t) * 1000

        return _Ctx()


class _PerfLog:
    """The last voice commands' timings, for Voice settings > Advanced diagnostics (kept in memory only)."""

    def __init__(self, size: int = 100) -> None:
        self.size = size
        self.rows: list[dict[str, Any]] = []
        self.lock = threading.Lock()

    def add(self, row: dict[str, Any]) -> None:
        with self.lock:
            self.rows.append(row)
            del self.rows[:-self.size]

    def snapshot(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.rows)


_LLM_METER = _Meter()
_PERF = _PerfLog()


def _silence_wav(seconds: float = 0.5) -> bytes:
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))
    return buf.getvalue()

UNSUPPORTED = "That operation is not supported."

PHRASES = {
    "standard": {"ack": "OK, I will do your task now.", "done": "Task complete.", "fail": "Unable to complete the command.",
                 "clarify": "Please clarify the instruction.", "confirm": "Confirm this operation?"},
    "tactical": {"ack": "Command received.", "done": "Mission complete.", "fail": "Command unsuccessful.",
                 "clarify": "Say again. Please clarify the instruction.", "confirm": "Confirm this operation?"},
    # {a} is the configured form of address ("Boss"); with none set, ", {a}" is left out.
    "conversational": {"ack": "On it, {a}.", "understood": "Understood, {a}.", "done": "Done, {a}.",
                       "fail": "Sorry, {a}.", "clarify": "One question, {a}.", "confirm": "Please confirm, {a}."},
}
NEXT_QUESTION = "What would you like to do next?"


def _address(phrase: str, address: str) -> str:
    address = " ".join((address or "").split())
    return phrase.replace("{a}", address) if address else phrase.replace(", {a}", "").replace("{a}", "")


def compose(status: str, say: str, style: str = "standard", background: bool = False, address: str = "") -> str:
    """The full spoken line for a reply: the fixed opening of its kind, then what actually happened."""
    p = PHRASES.get(style) or PHRASES["standard"]
    head = {"accepted": p["ack"], "completed": p["done"] if background else p.get("understood", p["ack"]),
            "failed": p["fail"], "unsupported": p["fail"], "needs_input": p["clarify"], "unclear": p["clarify"],
            "needs_confirmation": p["confirm"]}.get(status, "")
    line = f"{_address(head, address)} {say}".strip()
    if style == "conversational" and background and status == "completed":
        line = f"{line} {NEXT_QUESTION}"
    return line


PENDING_SECONDS = 120
DUPLICATE_SECONDS = 5  # the same sentence again within this time is not executed twice
# Commands that only look or move around may be repeated on purpose ("go back", "go back").
REPEATABLE = {"open_page", "go_back", "help", "status", "show_details", "list_suites", "find_test_plan", "open_current",
              "select_item", "open_work_item", "search_work_items", "read_notifications", "show_failed", "show_result",
              "show_report", "show_performance_report", "confirm", "cancel", "interrupt", "repeat", "continue_work",
              "explain_activity", "where", "automation_settings", "show_failure", "validate_script", None}
DESIGN_AGENTS = {"requirements", "test_planning", "test_case_design", "test_data", "test_suite_design"}
FAILURE_PHRASES = {
    "locator": "a locator failure on {element}",
    "assertion": "an unexpected result at {step}",
    "navigation": "a page that did not load or respond in time",
    "interaction": "an action that could not be completed on {element}",
    "test_setup": "a test setup problem: {error}",
}



# 23.13.0: spoken when an Arabic command's reply cannot be translated (the local AI is not running).
ARABIC_STATUS = {
    "completed": "تم. التفاصيل على الشاشة.", "accepted": "حاضر، جاري التنفيذ.",
    "needs_input": "أحتاج معلومة إضافية. شوف السؤال على الشاشة.", "needs_confirmation": "أكد الأمر لو سمحت.",
    "unclear": "ما فهمت الأمر. ممكن تعيده؟", "failed": "ما قدرت أنفذ الأمر. السبب على الشاشة.",
    "unsupported": "هذا الأمر غير مدعوم. التفاصيل على الشاشة.",
}

class VoiceCommandAgent(BaseAgent):
    agent_id = "voice_command"


class AIVoiceIntent(BaseModel):
    """What the On-Premise AI may return: one registered command (or unsupported / unclear) and its parameters.

    Small local models sometimes put the parameters next to "command" instead of inside "params";
    both shapes are accepted, and every parameter is validated against the registry afterwards.
    """
    model_config = ConfigDict(extra="allow")
    command: str = Field(max_length=40)
    params: dict[str, Any] = Field(default_factory=dict)
    question: str | None = Field(default=None, max_length=200)

    def all_params(self) -> dict[str, Any]:
        return {**(self.model_extra or {}), **(self.params or {})}


AI_SYSTEM = (
    "You map a QA engineer's spoken request to exactly one command of a QA dashboard. Commands:\n"
    + registry.ai_catalog() + "\n"
    "Use only numbers and names that appear in the request; never invent IDs, pages, selectors or commands. "
    "If the request is about QA work but too vague to pick one command, answer command 'unclear' with a short "
    "specific question in 'question'. If it asks for something none of the commands do, answer 'unsupported'. "
    'Reply with JSON only: {"command": "...", "params": {...}, "question": null}.'
)


def _sec(ms: float | None) -> str:
    if ms is None:
        return "unknown"
    return f"{int(round(ms))} milliseconds" if ms < 1000 else f"{ms / 1000:.1f} seconds"


def _duration_words(s: int) -> str:
    if s % 3600 == 0:
        return f"{s // 3600}-hour"
    if s % 60 == 0:
        return f"{s // 60}-minute"
    return f"{s}-second"


def _match_score(query: str, *candidates: str | None) -> float:
    q = query.lower().strip()
    best = 0.0
    for c in candidates:
        c = (c or "").lower()
        if not c:
            continue
        if q in c:
            best = max(best, 0.9 + 0.1 * len(q) / max(len(c), 1))
        q_tokens, c_tokens = set(re.findall(r"\w+", q)), set(re.findall(r"\w+", c))
        if q_tokens and q_tokens <= c_tokens:
            best = max(best, 0.85)
        best = max(best, SequenceMatcher(None, q, c).ratio() * 0.8)
    return best


class VoiceService(SafetyCommands, AutomationCommands, GuidedCommands, DesignCommands, MoreCommands, PlanCommands):
    def __init__(self, settings: Settings, bus: EventBus, db: Database, runs: RunStore, state: AgentStateManager,
                 tfs: TfsService, ai: AIGateway, design: DesignService, automation: AutomationService,
                 performance: PerformanceService, defects: DefectService,
                 transport: httpx.BaseTransport | None = None) -> None:
        self.settings = settings
        self.bus = bus
        self.db = db
        self.runs = runs
        self.state = state
        self.tfs = tfs
        self.ai = ai
        self.design = design
        self.automation = automation
        self.performance = performance
        self.defects = defects
        self.transport = transport
        self.agent = VoiceCommandAgent(bus)
        self.offline = OfflineRecognizer(settings)
        self.fw = FasterWhisperService(settings)
        self.system_voice = SystemVoice(settings.path.parent / "voice-cache")
        self._conversations: dict[str, Conversation] = {}
        self._lock = threading.Lock()
        # Wired by the runtime after the other services exist (see runtime.build_runtime).
        self.studio: Any = None
        self.reports: Any = None
        self.notifications: Any = None
        self.health: Any = None

    def attach(self, **services: Any) -> None:
        for key, value in services.items():
            setattr(self, key, value)

    def style(self) -> str:
        return self.config().get("phrase_style") or "standard"

    def address(self) -> str:
        """How the agent addresses the user ("Boss"); a setting, never code."""
        return str(self.config().get("address_as") or "")

    def agent_name(self) -> str:
        return self.config().get("agent_display_name") or "HAMI"

    def strip_wake_name(self, text: str) -> str:
        """'Saqr, generate test cases' -> 'generate test cases' (the configured command name, never hard-coded)."""
        cfg = self.config()
        names_ = {n.strip().lower() for n in (cfg.get("agent_command_name"), cfg.get("agent_display_name")) if n}
        t = text.strip()
        for n in sorted(names_, key=len, reverse=True):
            m = re.match(rf"^\s*(?:hey|ok|okay|hi)?[\s,]*{re.escape(n)}\b[\s,.:!-]*", t, re.I)
            if m:
                return t[m.end():].strip()
        from skyguard_agent.translate import has_arabic, strip_arabic_wake

        if has_arabic(t):
            # 23.13.0: the name spoken in Arabic, in any spelling the recognizer writes (كابتن, كابدان, كبتن ...)
            rest = strip_arabic_wake(t, sorted(names_))
            if rest is not None:
                return rest
        return t

    # ---- settings and speech recognition ------------------------------------------------------

    def config(self) -> dict[str, Any]:
        cfg = self.settings.section("voice")
        # A local speech server without a URL cannot work; earlier versions saved exactly that as the default.
        if cfg.get("stt_engine") == "local" and not (cfg.get("stt_url") or "").strip():
            cfg = {**cfg, "stt_engine": "builtin"}
        return cfg

    def transcribe(self, audio: bytes, content_type: str = "audio/wav") -> str:
        return self.transcribe_full(audio, content_type)["text"]

    def _stt_client(self, timeout: float) -> httpx.Client:
        """23.16.0: one kept-alive connection to the local speech server instead of a new one per command."""
        client = getattr(self, "_stt_http", None)
        if client is None or client.is_closed:
            client = httpx.Client(timeout=timeout, trust_env=False, transport=self.transport)
            self._stt_http = client
        return client

    def transcribe_full(self, audio: bytes, content_type: str = "audio/wav") -> dict[str, Any]:
        """Text of a recording, with the timing breakdown of the speech server (23.16.0)."""
        cfg = self.config()
        started = time.perf_counter()
        if not audio:
            raise QAError("VOICE_NO_AUDIO", "No audio was received.", status=422)
        if cfg.get("stt_engine") == "builtin":
            text = self.offline.transcribe(audio)
            if not text:
                raise QAError("VOICE_NOTHING_HEARD", "No speech was recognized. Try again a little closer to the "
                                                     "microphone.", status=422)
            return {"text": text, "timings": {"stt_ms": round((time.perf_counter() - started) * 1000)},
                    "engine": "builtin"}
        if cfg.get("stt_engine") != "local":
            raise QAError("VOICE_STT_NOT_LOCAL", "Speech recognition is not set to the local speech server.", status=409)
        fw = cfg.get("stt_api") == fw_service.API
        if fw:
            url = self.fw.ensure_ready(timeout=float(cfg.get("stt_timeout_seconds") or 90))
        else:
            url = (cfg.get("stt_url") or "").rstrip("/")
        if not url:
            raise QAError("VOICE_STT_NOT_CONFIGURED", "No local speech recognition server URL is set in Voice settings.",
                          status=409)
        ready_ms = (time.perf_counter() - started) * 1000
        path, data = self._stt_request(cfg)
        timeout = float(cfg.get("stt_timeout_seconds") or 60)
        try:
            resp = self._stt_client(timeout).post(url + path, data=data, files={"file": ("speech.wav", audio, content_type)},
                                                  timeout=timeout)
        except httpx.HTTPError as exc:
            if fw:
                self.fw.forget_ready()
            raise QAError("VOICE_STT_UNREACHABLE", f"The speech recognition server at {url} is not reachable.",
                          status=502, details=type(exc).__name__) from exc
        if resp.status_code != 200:
            if fw:
                self.fw.forget_ready()
            raise QAError("VOICE_STT_FAILED", f"The speech recognition server returned HTTP {resp.status_code}.",
                          status=502, details=resp.text[:300])
        try:
            body = resp.json()
            text = str(body.get("text") or "").strip()
        except (ValueError, AttributeError) as exc:
            raise QAError("VOICE_STT_INVALID", "The speech recognition server did not return JSON.", status=502) from exc
        text = re.sub(r"\[(BLANK_AUDIO|MUSIC|NOISE)\]|\((?:silence|music)\)", "", text, flags=re.I).strip()
        if not text:
            raise QAError("VOICE_NOTHING_HEARD", "No speech was recognized. Try again a little closer to the microphone.",
                          status=422)
        timings = {"ready_check_ms": round(ready_ms, 1), "stt_ms": round((time.perf_counter() - started) * 1000)}
        if isinstance(body.get("timings"), dict):
            timings.update({f"whisper_{k}": v for k, v in body["timings"].items() if isinstance(v, (int, float))})
        return {"text": text, "timings": timings, "language": body.get("language"),
                "language_probability": body.get("language_probability"), "engine": body.get("engine") or "local"}

    def vocabulary_prompt(self, cfg: dict[str, Any]) -> str:
        """A short hint so Whisper spells the wake name and the application's words the way the commands expect."""
        names = [n for n in dict.fromkeys((cfg.get("agent_command_name") or "", cfg.get("agent_display_name") or ""))
                 if n and re.fullmatch(r"[A-Za-z][A-Za-z' -]*", n)]
        lead = f"{names[0]}, open Test Plans." if names else "Open Test Plans."
        return (f"{lead} Test Suites, Test Cases, Test Data, user story, acceptance criteria, TFS, Playwright, "
                "regression, smoke test, Sprint 25.")

    def _stt_request(self, cfg: dict[str, Any]) -> tuple[str, dict[str, str]]:
        language = (cfg.get("language") or "en").split("-")[0]
        # 23.13.0: "auto" = English and Arabic (the model detects which); the English vocabulary hint is only given
        # for English, because it would push Arabic speech towards English words
        prompt = self.vocabulary_prompt(cfg) if language == "en" else ""
        if cfg.get("stt_api") == "openai":
            data = {"model": cfg.get("stt_model") or "whisper-1", "response_format": "json", "prompt": prompt}
            if language != "auto":
                data["language"] = language
            return "/audio/transcriptions", data
        return "/inference", {"response_format": "json", "language": language, "temperature": "0", "prompt": prompt}

    def _try_recording(self, url: str, cfg: dict[str, Any], timeout: float) -> tuple[str, str]:
        """Send half a second of silence to the real recognition endpoint: PASS only if it answers with text JSON.

        Before 23.3.7 the check only fetched the server's address and counted any answer below HTTP 500 as working,
        so "HTTP 404" (nothing that recognises speech at that address) was shown as PASS.
        """
        path, data = self._stt_request(cfg)
        started = time.monotonic()
        try:
            with httpx.Client(timeout=timeout, trust_env=False, transport=self.transport) as c:
                r = c.post(url + path, data=data, files={"file": ("check.wav", _silence_wav(), "audio/wav")})
        except httpx.HTTPError as exc:
            return "FAIL", f"{url} is not reachable ({type(exc).__name__}). Is the speech server running?"
        ms = int((time.monotonic() - started) * 1000)
        if r.status_code == 404:
            return "FAIL", (f"{url}{path} answered HTTP 404: there is no speech recognition at this address. "
                            "Choose the server type \"Faster-Whisper on this PC\" (installed by patch 23.3.7), "
                            "or the URL and type of your own speech server.")
        if r.status_code != 200:
            return "FAIL", f"{url}{path} answered HTTP {r.status_code}: {r.text[:160]}"
        try:
            body = r.json()
        except ValueError:
            return "FAIL", f"{url}{path} answered, but not with JSON, so it is not a speech server."
        if not isinstance(body, dict) or "text" not in body:
            return "FAIL", f"{url}{path} answered JSON without a \"text\" field, so it is not a speech server."
        return "PASS", f"{url}{path} recognised a test recording in {ms} ms."

    def speech_probe(self) -> tuple[str, str, str]:
        """(status, short label, detail) of the local speech server, for the header badges (cached by health)."""
        cfg = self.config()
        if cfg.get("stt_api") == fw_service.API:
            st = self.fw.status()
            if not st["installed"]:
                return "FAIL", "Not installed", "Faster-Whisper is not installed. Run the 23.3.7 patch."
            if not st["model"]:
                return "FAIL", "No model", "No Faster-Whisper model installed. Run the 23.3.7 patch with -ModelZip."
            if st["state"] == "RUNNING":
                return "PASS", "Faster-Whisper", f"{st['model']} on {st['url']}"
            if st["state"] in ("LOADING", "STARTING"):
                return "WARN", "Loading", f"Faster-Whisper is loading {st['model']}."
            return "FAIL", "Stopped", st["error"] or "The Faster-Whisper server is not running. Click Check Voice Setup."
        url = (cfg.get("stt_url") or "").rstrip("/")
        if not url:
            return "NOT_CONFIGURED", "Not set up", "Set the speech server URL."
        status, detail = self._try_recording(url, cfg, 5)
        return status, "Local server" if status == "PASS" else "Check", detail

    def performance(self) -> dict[str, Any]:
        """23.16.0: the last commands' timings (newest last), medians per level, and CPU / memory of this application
        and of the speech server. Advanced diagnostics only; nothing here is shown in the normal voice screens."""
        import statistics

        rows = _PERF.snapshot()
        summary: dict[str, Any] = {}
        for level in (1, 2, 3):
            r = [x for x in rows if x.get("level") == level]
            if r:
                summary[f"level_{level}"] = {"commands": len(r), "median_server_ms": round(statistics.median(x["server_ms"] for x in r), 1),
                                             "ai_calls": sum(int(x.get("llm_calls") or 0) for x in r)}
        resources: dict[str, Any] = {}
        try:
            import psutil

            me = psutil.Process()
            resources["app"] = {"cpu_percent": me.cpu_percent(interval=0.1), "memory_mb": round(me.memory_info().rss / 2**20)}
            health = (self.fw.status().get("health") or {}) if self.config().get("stt_api") == fw_service.API else {}
            if health.get("pid"):
                w = psutil.Process(int(health["pid"]))
                resources["speech_server"] = {"cpu_percent": w.cpu_percent(interval=0.1),
                                              "memory_mb": round(w.memory_info().rss / 2**20)}
            resources["system"] = {"cpu_percent": psutil.cpu_percent(interval=None), "cpus": psutil.cpu_count(),
                                   "memory_percent": psutil.virtual_memory().percent}
        except Exception as exc:  # noqa: BLE001 - diagnostics never fail the page
            resources["error"] = type(exc).__name__
        cfg = self.config()
        return {"commands": rows, "summary": summary, "resources": resources,
                "speech": {"engine": cfg.get("stt_engine"), "api": cfg.get("stt_api"), "language": cfg.get("language"),
                           "model": cfg.get("fw_model"), "beam_size": cfg.get("fw_beam_size"),
                           "threads": cfg.get("fw_threads"), "device": cfg.get("fw_device"),
                           "end_silence_ms": cfg.get("end_silence_ms"), "fast_commands": cfg.get("fast_commands", True)}}

    def diagnostics(self) -> dict[str, Any]:
        cfg = self.config()
        checks: list[dict[str, str]] = []
        engine = cfg.get("stt_engine")
        if engine == "builtin":
            status, detail = self.offline.status()
            checks.append({"name": "Built-in offline speech recognition", "status": status, "detail": detail})
        elif engine == "local" and cfg.get("stt_api") == fw_service.API:
            name = "Faster-Whisper speech recognition"
            try:
                url = self.fw.ensure_ready(timeout=120)
                st = self.fw.status()
                status, detail = self._try_recording(url, cfg, 30)
                h = st.get("health") or {}
                if status == "PASS":
                    detail = (f"Model {st['model']} ({h.get('compute_type', '')}, {h.get('device', 'cpu')}) on {url}, "
                              f"started with the application: {detail}")
                checks.append({"name": name, "status": status, "detail": detail})
            except QAError as exc:
                checks.append({"name": name, "status": "FAIL", "detail": exc.message})
        elif engine == "local":
            url = (cfg.get("stt_url") or "").rstrip("/")
            if not url:
                checks.append({"name": "Local speech server", "status": "NOT_CONFIGURED",
                               "detail": "Set the URL of your whisper.cpp or OpenAI-compatible speech server."})
            else:
                status, detail = self._try_recording(url, cfg, 30)
                checks.append({"name": "Local speech server", "status": status, "detail": detail})
        elif engine == "browser":
            checks.append({"name": "Browser speech recognition", "status": "WARN",
                           "detail": "Recognition is done by the browser. Chrome and Edge send audio to their online "
                                     "service, so this needs Internet. Use a local speech server for offline PCs."})
        else:
            checks.append({"name": "Speech recognition", "status": "NOT_CONFIGURED",
                           "detail": "Voice input is off. Typed commands still work."})
        if cfg.get("speak_replies") and cfg.get("reply_style") == "radio":
            n = len(self.system_voice.voices())
            checks.append({"name": "Radio voice (Windows voices)", "status": "PASS" if n else "WARN",
                           "detail": f"{n} Windows voices found; replies are played as radio transmissions." if n else
                           "No Windows voices here; the browser's voice is used with radio static instead."})
        lang = str(cfg.get("language") or "en").split("-")[0].lower()
        if cfg.get("speak_replies") and lang != "en":
            ar = self.system_voice.arabic_status(cfg.get("radio_voice") or "", str(cfg.get("arabic_voice_gender") or ""))
            checks.append({"name": "Arabic spoken replies", "status": "PASS" if ar["available"] else "WARN",
                           "detail": f"Arabic replies ({ar['gender'].lower()}) are spoken by {ar['voice']} ({'Windows' if ar['engine'] == 'windows' else 'offline Piper'} voice)."
                           if ar["available"] else ar["hint"] + " Until then Arabic replies are shown, not spoken."})
        name = "On-Premise AI for free-form requests"
        if not self.ai.config()["base_url"]:
            checks.append({"name": name, "status": "NOT_CONFIGURED", "detail": "Only the fixed command phrases are understood."})
        else:
            try:
                self.ai.models(timeout=3)
                checks.append({"name": name, "status": "PASS",
                               "detail": "Requests outside the fixed command phrases are mapped by the On-Premise AI."})
            except QAError as exc:
                checks.append({"name": name, "status": "WARN",
                               "detail": f"{exc.message} Only the fixed command phrases are understood until it is reachable."})
        return {"checks": checks}

    def radio_voices(self) -> dict[str, Any]:
        return {"available": self.system_voice.available(), "voices": self.system_voice.voices(),
                "arabic": self.system_voice.arabic_status(self.config().get("radio_voice") or "",
                                                          str(self.config().get("arabic_voice_gender") or ""))}

    def speak(self, text: str) -> bytes:
        cfg = self.config()
        return self.system_voice.render(text, cfg.get("radio_voice") or "", float(cfg.get("tts_rate") or 1),
                                        str(cfg.get("arabic_voice_gender") or ""))

    # ---- conversations -------------------------------------------------------------------------

    def _conv(self, conversation_id: str) -> Conversation:
        with self._lock:
            conv = self._conversations.get(conversation_id)
            if conv is None:
                conv = self._conversations[conversation_id] = Conversation(conversation_id)
            return conv

    def context(self, conversation_id: str) -> dict[str, Any]:
        c = self._conv(conversation_id)
        pending = None
        if c.pending and time.monotonic() - c.pending["at"] < PENDING_SECONDS:
            pending = {"kind": c.pending["kind"], "command": c.pending["intent"].command}
        return {"user_story_id": c.user_story_id, "test_case_id": c.test_case_id, "run_id": c.run_id,
                "perf_plan_id": c.perf_plan_id, "base_url": c.base_url, "pending": pending,
                "test_plan_id": c.test_plan_id, "test_plan_name": c.test_plan_name, "sprint": c.sprint,
                "suite_selection": dict(c.suite_selection), "focus": c.focus, "last_action": c.last_action,
                "case_runs": list(c.case_runs), "saved_case_ids": list(c.saved_case_ids), "data_case_ids": list(c.data_case_ids),
                "script_id": c.script_id, "script_ids": list(c.script_ids), "story_ids": list(c.story_ids),
                "mission": self._mission_state(conversation_id)}

    def _mission_state(self, conversation_id: str) -> dict[str, Any] | None:
        ms = getattr(self, "missions", None)
        if ms is None:
            return None
        row = self.db.query_one("SELECT id, status FROM missions WHERE conversation_id = ? ORDER BY created_at DESC LIMIT 1",
                                (conversation_id,))
        return dict(row) if row else None

    @staticmethod
    def _apply_page(conv: Conversation, page: dict[str, Any] | None) -> None:
        """The page the user is looking at is context too ("generate automation for this test case")."""
        if not page:
            return
        route, params = page.get("route") or "", page.get("params") or {}
        try:
            if route == "user-stories" and params.get("id"):
                conv.user_story_id, conv.focus = int(params["id"]), "user_story"
            elif route == "test-cases" and params.get("id"):
                conv.test_case_id, conv.focus = int(params["id"]), "test_case"
            elif route == "test-plans" and params.get("id"):
                if conv.test_plan_id != int(params["id"]):
                    conv.test_plan_name, conv.suite_selection = None, {}
                conv.test_plan_id, conv.focus = int(params["id"]), "test_plan"
            elif route in ("test-suites", "test-cases") and params.get("plan"):
                if conv.test_plan_id != int(params["plan"]):
                    conv.test_plan_name, conv.suite_selection = None, {}
                conv.test_plan_id = int(params["plan"])
                if route == "test-suites":
                    conv.focus = "test_plan"
            elif route == "test-design" and params.get("story"):
                conv.user_story_id = int(params["story"])
            elif route == "history" and params.get("run"):
                conv.run_id, conv.run_kind = params["run"], None
            elif route == "perf-results" and params.get("run"):
                conv.run_id, conv.run_kind = params["run"], "performance"
            elif route.startswith("perf-") and params.get("plan"):
                conv.perf_plan_id = params["plan"]
        except (TypeError, ValueError):
            return

    def history(self, conversation_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if conversation_id:
            rows = self.db.query("SELECT * FROM voice_commands WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
                                 (conversation_id, limit))
        else:
            rows = self.db.query("SELECT * FROM voice_commands ORDER BY id DESC LIMIT ?", (limit,))
        for r in rows:
            r["params"] = loads(r["params"]) if r["params"] else {}
        return rows[::-1]

    # ---- entry point ---------------------------------------------------------------------------

    # 23.13.0: Arabic. A command spoken or typed in Arabic (or UAE Arabic) is translated to English by the local AI
    # (built-in word list when the model is not running), runs as the English command, and the reply is given in
    # Arabic again. Nothing leaves the PC.
    def _ai_chat(self) -> Any:
        ai = self.ai

        class _Gateway:
            def chat(self, messages: list[dict[str, str]], *, max_tokens: int = 200, json_mode: bool = False) -> str:
                if not ai.config().get("base_url"):
                    raise RuntimeError("no local AI configured")
                with _LLM_METER.call():
                    return ai.chat(messages, max_tokens=max_tokens, timeout=60)

        return _Gateway()

    def to_arabic(self, text: str) -> str | None:
        """The reply in Arabic (local AI), or None when it cannot be translated now."""
        from skyguard_agent.translate import has_arabic

        if not text:
            return None
        try:
            out = self._ai_chat().chat([
                {"role": "system", "content": "Translate this short reply of a software testing assistant into clear "
                 "Arabic as spoken in the UAE. Keep names, numbers, test case IDs and page names unchanged. Reply "
                 "with the Arabic text only."}, {"role": "user", "content": text[:800]}], max_tokens=300)
        except Exception:  # noqa: BLE001 - the English reply is kept
            return None
        out = (out or "").strip()
        return out if out and has_arabic(out) and len(out) < 1200 else None

    def wake_names(self) -> tuple[str, ...]:
        cfg = self.config()
        return tuple(n for n in dict.fromkeys((cfg.get("agent_command_name") or "", cfg.get("agent_display_name") or "",
                                               "Captain")) if n)

    def handle(self, text: str, *, conversation_id: str, source: str = "typed",
               page: dict[str, Any] | None = None, client_timings: dict[str, Any] | None = None) -> dict[str, Any]:
        """23.16.0 Hybrid Fast Voice Command Engine. Level 1/2 (fast_router.py): navigation in English, Arabic or both,
        matched locally in milliseconds; the local AI is never called for it. Level 3: everything else, as before
        (rules first, then the local AI). Every reply carries a timing breakdown (shown under advanced diagnostics)."""
        from skyguard_agent.translate import has_arabic

        started = time.perf_counter()
        meter = _LLM_METER.start()
        arabic = has_arabic(text or "")
        spoken = self.strip_wake_name(text or "") or (text or "")
        # 23.17.0: a multi-step QA instruction becomes a plan for approval; "yes" / "cancel" answer a waiting plan
        planned = self._mission_entry(text, spoken, conversation_id=conversation_id, source=source, arabic=arabic)
        if planned is not None:
            planned["timings"] = {"llm_calls": meter.calls, "llm_ms": round(meter.ms), "level": 3,
                                  "server_ms": round((time.perf_counter() - started) * 1000, 1)}
            return planned
        t = time.perf_counter()
        fast = self._fast_route(spoken) if self._fast_allowed(conversation_id) else None
        match_ms = (time.perf_counter() - t) * 1000
        if fast is not None:
            reply = self._fast_reply(fast, spoken, text, conversation_id=conversation_id, source=source, page=page,
                                     arabic=arabic)
            level = fast.level
        elif not arabic:
            reply = self._handle(text, conversation_id=conversation_id, source=source, page=page)
            level = 1 if reply.get("via") == "rules" else 3
        else:
            reply = self._handle_arabic(text, spoken, conversation_id=conversation_id, source=source, page=page)
            level = 1 if reply.get("via") == "rules" else 3
        total_ms = (time.perf_counter() - started) * 1000
        timings = {"match_ms": round(match_ms, 2), "llm_calls": meter.calls, "llm_ms": round(meter.ms),
                   "level": level, "server_ms": round(total_ms, 1), "fast": fast.as_dict() if fast else None}
        for k, v in (client_timings or {}).items():  # measured in the browser: capture, end of speech, transcription
            if isinstance(v, (int, float)) and re.fullmatch(r"[a-z_]{2,30}", str(k)):
                timings[f"client_{k}"] = round(float(v), 1)
        reply["timings"] = timings
        _PERF.add({"at": now_iso(), "text": privacy.redact(text or "")[:120], "command": reply.get("command"),
                   "status": reply.get("status"), "language": "ar" if arabic else "en", **timings})
        log.info(f"voice command level {level}: {round(total_ms)} ms, {meter.calls} AI call(s) "
                 f"({round(meter.ms)} ms), match {match_ms:.1f} ms")
        return reply

    # ---- 23.17.0 AI QA Orchestrator ------------------------------------------------------------------------------

    def _mission_entry(self, text: str, spoken: str, *, conversation_id: str, source: str,
                       arabic: bool) -> dict[str, Any] | None:
        """The orchestrator's part of a command: answer a plan that waits (yes / cancel), or turn a multi-step
        instruction into a plan. None: an ordinary voice command, handled as before."""
        from . import mission as mission_mod, mission_plan

        ms = getattr(self, "missions", None)
        if ms is None or not (spoken or "").strip():
            return None
        conv = self._conv(conversation_id)
        waiting = ms.awaiting(conversation_id)
        denied = self._mission_denied()
        if waiting is not None:
            if mission_mod.YES.match(spoken):
                if denied:
                    return self._mission_reply(conversation_id, text, source, waiting, "failed", denied, arabic,
                                               "حسابك للعرض فقط، فلا يمكنه الموافقة على الخطة.")
                m = ms.approve(waiting["id"])
                say = (f"Approved. I'm starting the plan: {len(m['steps'])} steps. I'll report each one as it finishes."
                       if waiting["status"] == "awaiting_approval" else "Approved. I'm continuing with the stories you chose.")
                return self._mission_reply(conversation_id, text, source, m, "accepted", say, arabic,
                                           "حاضر، بدأت تنفيذ الخطة. سأبلغك بكل خطوة.")
            if mission_mod.NO.match(spoken):
                m = ms.reject(waiting["id"], "said: " + privacy.redact(spoken)[:80])
                return self._mission_reply(conversation_id, text, source, m, "completed",
                                           "Cancelled. The plan was not started.", arabic, "تم إلغاء الخطة ولم يبدأ التنفيذ.")
        pending = conv.pending if conv.pending and time.monotonic() - conv.pending["at"] < PENDING_SECONDS else None
        if pending and pending.get("kind") == "input":
            return None
        try:
            if self._active_recording(conv):
                return None  # spoken browser actions while recording stay with the recorder
        except Exception:  # noqa: BLE001 - no recording service attached
            pass
        english = spoken
        kinds_ar = mission_plan.detect_kinds(spoken) if arabic else []
        if arabic:
            if len(kinds_ar) < 2 and not (kinds_ar and kinds_ar[0] in ("tfs_ready_stories", "email")):
                return None
            from skyguard_agent.translate import to_english

            english = to_english(spoken, self._ai_chat())[0] or spoken
        try:
            rule = intents.parse(english)
        except Exception:  # noqa: BLE001
            rule = None
        single = rule is not None and rule.command not in ("unclear",)
        kinds = None
        if arabic:
            merged = list(dict.fromkeys(mission_plan.detect_kinds(english) + kinds_ar))
            kinds = [k for k in mission_plan.ORDER if k in merged]
        elif not mission_plan.is_mission(english, single, ms.in_session(conversation_id)):
            if single or len(english.split()) < 12 or mission_plan.detect_kinds(english):
                return None
            kinds = self._ai_mission_kinds(english)
            if not kinds:
                return None
        if denied:
            return {"command_id": None, "status": "failed", "say": denied, "speak": denied, "navigate": None, "verify": None,
                    "owner": "orchestration", "agent_name": self.agent_name(), "command": "mission", "via": "orchestrator",
                    "context": self.context(conversation_id)}
        m = ms.plan(spoken, conversation_id=conversation_id, english=english if arabic else None,
                    language="ar" if arabic else "en", source=source, kinds=kinds)
        if m["status"] == "running":  # no approval gate, and Preferences let such plans start at once
            return self._mission_reply(conversation_id, text, source, m, "accepted",
                                       "This plan only reads and reports, so it starts now. " +
                                       mission_plan.summary_line(m["plan"]).split(" Shall I start?")[0], arabic,
                                       "الخطة للقراءة فقط، وبدأت التنفيذ.")
        return self._mission_reply(conversation_id, text, source, m, "needs_confirmation",
                                   mission_plan.summary_line(m["plan"]), arabic,
                                   f"فهمت الخطة: {len(m['steps'])} خطوات، والتفاصيل على الشاشة. هل أبدأ؟ قل نعم للموافقة أو إلغاء.")

    def _mission_denied(self) -> str | None:
        """A QA plan creates TFS items and runs tests: view-only accounts and the Viewer voice permission may not."""
        from ..auth import FULL_ROLES, current_user

        u = current_user()
        if u is not None and getattr(u, "role", None) not in FULL_ROLES:
            return "Your account is view only, so it can't approve QA plans. A Tester or Admin can."
        if (self.config().get("voice_role") or "full") == "viewer":
            return "Voice permissions are set to Viewer, so QA plans can't be started by voice. Change it in Voice settings."
        return None

    def _ai_mission_kinds(self, text: str) -> list[str] | None:
        """Only when the rules find no step in a long instruction: the local AI may name step kinds, from the list."""
        from . import mission_plan

        if not self.ai.config().get("base_url"):
            return None

        class _Steps(BaseModel):
            steps: list[str] = Field(default_factory=list, max_length=20)

        try:
            with _LLM_METER.call():
                r = self.ai.complete_json(mission_plan.AI_PLAN_SYSTEM, f"Instruction: {text[:2000]}", _Steps, max_tokens=200)
        except QAError:
            return None
        kinds = [k for k in mission_plan.ORDER if k in set(r.steps) and k != "save_cases"]
        return kinds or None

    def _mission_reply(self, conversation_id: str, text: str, source: str, m: dict[str, Any], status: str, say: str,
                       arabic: bool, arabic_line: str) -> dict[str, Any]:
        stored = privacy.redact(text) if self.config().get("keep_transcripts", True) else "(transcript not kept)"
        command_id = self.db.execute(
            "INSERT INTO voice_commands (conversation_id, text, source, status, command, reply, created_at, finished_at)"
            " VALUES (?,?,?,?,?,?,?,?)", (conversation_id, stored, source, status, "mission", say, now_iso(), now_iso())).lastrowid
        speak = compose(status, say, self.style(), address=self.address()) if status != "needs_confirmation" else say
        reply = {"command_id": command_id, "status": status, "say": say, "speak": arabic_line if arabic else speak,
                 "navigate": None, "verify": None, "owner": "orchestration", "agent_name": self.agent_name(),
                 "command": "mission", "via": "orchestrator", "mission": public_mission(m),
                 "context": self.context(conversation_id)}
        if arabic:
            reply.update(language="ar", say_en=say)
        return reply

    def _fast_route(self, spoken: str) -> Any:
        """Level 1/2 match, unless the fixed English rules already know the sentence as something more specific than
        opening a page ("show failed tests", "show inactive test plans", "show failed broker tests" opens a page on a
        tab): the rules answer those in milliseconds too, and as in earlier releases."""
        from skyguard_agent.translate import has_arabic

        fast = fast_router.route(spoken, self.wake_names())
        if fast is None or fast.kind == "go_back" or has_arabic(spoken):
            return fast
        try:
            rule = intents.parse(spoken)
        except Exception:  # noqa: BLE001 - the fast match stands
            return fast
        if rule is None or rule.command == "unclear":
            return fast
        if rule.command == "open_page" and not rule.params.get("query") and fast.kind == "open_page":
            return fast  # the page from the menu (also pages the rules did not list, such as "Scheduled Runs")
        return None

    def _fast_allowed(self, conversation_id: str) -> bool:
        """Level 1/2 navigation is skipped while the agent waits for an answer (a page name may be that answer) and
        while a browser recording runs ("open the calendar" then acts in the recorded browser)."""
        if self.config().get("fast_commands", True) is False:
            return False
        conv = self._conv(conversation_id)
        pending = conv.pending if conv.pending and time.monotonic() - conv.pending["at"] < PENDING_SECONDS else None
        if pending and pending.get("kind") == "input":
            return False
        try:
            return not self._active_recording(conv)
        except Exception:  # noqa: BLE001 - no recording service attached (tests)
            return True

    def _fast_reply(self, fast: Any, spoken: str, heard: str, *, conversation_id: str, source: str,
                    page: dict[str, Any] | None, arabic: bool) -> dict[str, Any]:
        """Run a level 1/2 match through the normal checks (permissions, history, duplicate protection)."""
        if fast.kind == "ask":
            labels_ = [lb for _r, lb, _s in fast.choices]
            question = ("Did you mean " + (", ".join(labels_[:-1]) + " or " + labels_[-1] if len(labels_) > 1 else labels_[0])
                        + "? Say the page name, or press one.")
            intent = Intent("unclear", {"question": question}, via="fast")
        elif fast.kind == "go_back":
            intent = Intent("go_back", {}, via="fast")
        else:
            intent = Intent("open_page", {"route": fast.route}, via="fast")
        reply = self._handle(spoken, conversation_id=conversation_id, source=source, page=page, intent=intent)
        if fast.kind == "ask":
            reply["choices"] = [{"route": r, "label": lb, "say": f"open {lb}"} for r, lb, _s in fast.choices]
        if arabic:
            reply["heard"] = heard
            reply["understood"] = spoken
            reply["language"] = "ar"
            say = self._arabic_line(fast, reply)
            reply["say_en"] = reply.get("say")
            reply["say"] = say
            reply["speak"] = say
        return reply

    @staticmethod
    def _arabic_line(fast: Any, reply: dict[str, Any]) -> str:
        """A fixed Arabic sentence for a navigation reply (no translation by the local AI, so no wait)."""
        status = str(reply.get("status"))
        if fast.kind == "ask":
            names = [fast_router.arabic_label(r) or lb for r, lb, _s in fast.choices]
            return "تقصد " + " أو ".join(names) + "؟ قل اسم الصفحة أو اضغط عليها."
        if status not in ("completed", "accepted"):
            return ARABIC_STATUS.get(status, ARABIC_STATUS["failed"])
        if fast.kind == "go_back":
            return "حاضر، رجعت للصفحة السابقة."
        name = fast_router.arabic_label(fast.route or "") or intents.PAGE_LABELS.get(fast.route or "", "")
        return f"حاضر، فتحت {name}."

    def _handle_arabic(self, text: str, spoken: str, *, conversation_id: str, source: str,
                       page: dict[str, Any] | None) -> dict[str, Any]:
        """Level 3 for Arabic: not navigation, so the sentence is translated (word list first, the local AI only
        when the word list cannot), run as the English command, and the reply is said in Arabic."""
        from skyguard_agent.translate import by_words, to_english

        english, _ = to_english(spoken, self._ai_chat())
        reply = self._handle(english, conversation_id=conversation_id, source=source, page=page)
        # 23.15.0: the local AI's English sometimes misses the page the person named; the built-in word list is tried
        # before the command is called unsupported. 23.16.0: without asking the local AI a second time.
        if reply.get("status") in ("unsupported", "unclear"):
            words = by_words(spoken)
            if words and words.lower() != (english or "").lower():
                second = self._handle(words, conversation_id=conversation_id, source=source, page=page, allow_ai=False)
                if second.get("status") not in ("unsupported", "unclear"):
                    reply, english = second, words
        reply["heard"] = text
        reply["understood"] = english
        reply["language"] = "ar"
        # 23.16.0: a short status reply (page opened, done, failed, needs confirmation ...) is said with a fixed Arabic
        # line; only a reply that carries real content (an analysis, a list, a question) is translated by the AI.
        say = str(reply.get("say") or "")
        simple = reply.get("command") in REPEATABLE or reply.get("status") in ("unsupported", "failed") or len(say) < 60
        arabic = None if simple else self.to_arabic(say)
        if arabic:
            reply["say_en"] = reply.get("say")
            reply["say"] = arabic
            reply["speak"] = arabic
        else:
            # The details stay on screen in English, and a short Arabic line is spoken.
            reply["speak"] = ARABIC_STATUS.get(str(reply.get("status")), ARABIC_STATUS["completed"])
        return reply

    def interpret(self, text: str) -> dict[str, Any]:
        """23.14.0: what a command would do, without doing it (Voice page > Test command interpretation). Rules and the
        built-in Arabic word list only: deterministic, nothing is executed, stored or sent to the AI."""
        from skyguard_agent.translate import has_arabic, to_english

        heard = (text or "").strip()[:500]
        if not heard:
            raise QAError("VALIDATION_FAILED", "Say or type a command.", status=422)
        arabic = has_arabic(heard)
        spoken = self.strip_wake_name(heard) or heard
        fast = self._fast_route(spoken)  # 23.16.0: the same levels as a spoken command
        english = to_english(spoken)[0] if arabic else spoken
        if fast is not None and fast.kind in ("open_page", "go_back"):
            intent = Intent(fast.kind, {"route": fast.route} if fast.route else {}, via="fast")
        else:
            intent = intents.parse(english)
        out: dict[str, Any] = {"heard": privacy.redact(heard), "arabic": arabic, "english": privacy.redact(english),
                               "executed": False, "understood": intent is not None and intent.command != "unclear",
                               "level": (fast.level if fast is not None and fast.kind != "ask" else 1 if intent else 3),
                               "uses_local_ai": intent is None, "fast": fast.as_dict() if fast else None}
        if fast is not None and fast.kind == "ask":
            out["result"] = "Would ask which page you mean: " + ", ".join(lb for _r, lb, _s in fast.choices) + "."
            out["understood"] = False
            return out
        if intent is None:
            out["result"] = ("The fixed rules do not cover this sentence. When you say it, the agent asks the local AI to "
                             "choose one of the registered commands, or asks you to say it again.")
            return out
        spec = registry.BY_ID.get(intent.command)
        out.update(command=intent.command, params=privacy.redact_params(dict(intent.params)), summary=spec.summary if spec else "",
                   needs_confirmation=bool(spec and spec.destructive))
        if intent.command == "open_page":
            route = intent.params.get("route")
            query = intent.params.get("query")
            out["result"] = f"Would open {intents.PAGE_LABELS.get(route, route)}" + (f" ({query})" if query else "") + "."
            out["navigate"] = f"#/{route}{'?' + query if query else ''}"
        else:
            out["result"] = f"Would run the command '{intent.command}'" + (" after you confirm it" if out["needs_confirmation"]
                                                                           else "") + "."
        return out

    def _handle(self, text: str, *, conversation_id: str, source: str = "typed",
                page: dict[str, Any] | None = None, intent: Intent | None = None,
                allow_ai: bool = True) -> dict[str, Any]:
        given = intent
        text = self.strip_wake_name(text or "")
        if not text:
            raise QAError("VALIDATION_FAILED", "Say or type a command.", status=422)
        conv = self._conv(conversation_id)
        norm = intents.normalize(text)
        with conv.lock:
            last = conv.last_command
            if last and last[0] == norm and time.monotonic() - last[1] < DUPLICATE_SECONDS and last[2].get("command") not in REPEATABLE \
                    and last[2].get("status") in ("accepted", "completed"):
                # A repeated recognition result or a double click: answer, but never execute twice.
                prev = last[2]
                return {**prev, "duplicate": True, "navigate": None, "verify": None, "status": "completed",
                        "say": "I already have that instruction, so I'm not doing it twice.",
                        "speak": compose("completed", "I already have that instruction, so I'm not doing it twice.",
                                         self.style(), address=self.address())}
            conv.raw_text = text
            self._apply_page(conv, page)
            # 23.3.6: spoken secrets are masked before the transcript is stored, logged or sent to the event feed
            stored = privacy.redact(text) if self.config().get("keep_transcripts", True) else "(transcript not kept)"
            command_id = self.db.execute(
                "INSERT INTO voice_commands (conversation_id, text, source, status, created_at) VALUES (?,?,?,?,?)",
                (conversation_id, stored, source, "received", now_iso())).lastrowid
            self._purge_transcripts()
            base = {"conversation_id": conversation_id, "command_id": command_id}
            self.agent.emit(names.VOICE_COMMAND_RECEIVED, f'Voice command received: "{privacy.redact(text)}"', details=base)
            intent = given if given is not None else self._understand(text, conv, allow_ai=allow_ai)
            if intent and isinstance(intent.params.get("name"), str):
                intent.params["name"] = original_case(text, intent.params["name"])  # "Checkout Regression", as said
            outcome = self._dispatch(conv, intent, text)
            self.db.execute("UPDATE voice_commands SET command = ?, params = ?, via = ?, status = ?, reply = ?,"
                            " finished_at = ? WHERE id = ?",
                            (intent.command if intent else None, dumps(privacy.redact_params(intent.params)) if intent else None,
                             intent.via if intent else None, "running" if outcome.job else outcome.status,
                             outcome.say, None if outcome.job else now_iso(), command_id))
        speak = compose(outcome.status, outcome.say, self.style(), address=self.address())
        details = {**base, "command": intent.command if intent else None, "say": outcome.say, "speak_line": speak,
                   "navigate": outcome.navigate, "owner": outcome.owner}
        if outcome.status in ("failed", "unsupported"):
            self.agent.emit(names.VOICE_COMMAND_FAILED, outcome.say, details=details)
        elif outcome.job:
            self.agent.emit(names.VOICE_COMMAND_ACCEPTED, outcome.say, details=details)
            self._start_job(conv, command_id, text, outcome)
        else:
            self.agent.emit(names.VOICE_COMMAND_COMPLETED, outcome.say, details=details)
        reply = {"command_id": command_id, "status": outcome.status, "say": outcome.say, "speak": speak,
                 "navigate": outcome.navigate, "verify": outcome.verify, "owner": outcome.owner, "agent_name": self.agent_name(),
                 "command": intent.command if intent else None, "via": intent.via if intent else None,
                 "context": self.context(conversation_id)}
        conv.last_command = (norm, time.monotonic(), reply)
        if outcome.status in ("completed", "accepted") and intent:
            conv.last_action = intent.command
        return reply

    def _start_job(self, conv: Conversation, command_id: int, text: str, outcome: Outcome) -> None:
        assert outcome.job is not None
        base = {"conversation_id": conv.id, "command_id": command_id, "background": True}

        def work() -> None:
            status, say, navigate = "completed", "", None
            try:
                with self.agent.activity(outcome.job_title or f'Voice command: "{text}"') as act:
                    def progress(message: str) -> None:
                        act.progress(None, message, **base, speak=message)
                    act.event(names.VOICE_HANDOFF, f"Command handed to {outcome.owner or 'the runtime'}",
                              **base, to=outcome.owner, phase="executing")
                    say, navigate = outcome.job(progress)  # type: ignore[misc]
                    act.complete(say)
            except QAError as exc:
                status, say = "failed", f"{outcome.failure}: {exc.message}"
            except Exception as exc:  # reported, never silent
                log.exception("Voice command job failed")
                status, say = "failed", f"{outcome.failure} because of an unexpected error: {type(exc).__name__}."
            line = compose(status, say, self.style(), background=True, address=self.address())
            self.db.execute("UPDATE voice_commands SET status = ?, final_reply = ?, finished_at = ? WHERE id = ?",
                            (status, say, now_iso(), command_id))
            self.agent.emit(names.VOICE_COMMAND_COMPLETED if status == "completed" else names.VOICE_COMMAND_FAILED,
                            say, details={**base, "speak": line, "say": say, "navigate": navigate, "owner": outcome.owner,
                                          "result": status})

        threading.Thread(target=carry_user(work), name=f"voice-{command_id}", daemon=True).start()  # 23.14.1

    def _purge_transcripts(self) -> None:
        """Delete voice history older than the retention set in Voice Settings (0 = keep). At most once a minute."""
        days = int(self.config().get("transcript_days") or 0)
        if days <= 0 or time.monotonic() - getattr(self, "_purged_at", -1e9) < 60:
            return
        self._purged_at = time.monotonic()
        from datetime import timedelta
        cutoff = (now() - timedelta(days=days)).isoformat()
        self.db.execute("DELETE FROM voice_commands WHERE created_at < ?", (cutoff,))

    # ---- intent analysis -----------------------------------------------------------------------

    def _understand(self, text: str, conv: Conversation, allow_ai: bool = True) -> Intent | None:
        intent = intents.parse(text)
        pending = conv.pending if conv.pending and time.monotonic() - conv.pending["at"] < PENDING_SECONDS else None
        if pending and pending["kind"] == "input" and (intent is None or intent.command in ("open_page",)):
            value = intents.normalize(text)
            follow = Intent(pending["intent"].command, dict(pending["intent"].params), via="follow_up")
            if pending["param"].endswith("_id"):
                m = re.search(r"\d+", value)
                if m:
                    follow.params[pending["param"]] = int(m.group())
                    return follow
            else:
                follow.params[pending["param"]] = value
                return follow
        # While a browser recording runs, "click search", "select tomorrow" and the like act in that browser
        # ("select security" is only a suite when the sentence says suite or testing).
        if intent is not None and intent.command == "select_suites" and not re.search(r"\b(suites?|testing)\b", intents.normalize(text)) \
                and self._active_recording(conv):
            intent = None
        if intent is None and self._active_recording(conv):  # 23.3.4: credentials, checks, links, values to ask for
            spoken = guided_action(intents.normalize(text))
            if spoken:
                return spoken
        if (intent is None or intent.command == "open_page") and self._active_recording(conv):
            spoken = intents.browser_action(intents.normalize(text))
            if spoken:
                return spoken
        if intent is None and allow_ai:
            intent = self._ai_intent(text)
        return intent

    def _ai_intent(self, text: str) -> Intent | None:
        if not self.ai.config()["base_url"]:
            return None
        try:
            with _LLM_METER.call():
                r = self.ai.complete_json(AI_SYSTEM, f"Request: {text}", AIVoiceIntent, max_tokens=300)
        except QAError as exc:
            log.info(f"AI intent analysis unavailable: {exc.message}")
            return None
        if r.command == "unclear" and r.question:
            return Intent("unclear", {"question": r.question.strip()}, via="ai")
        params = registry.validate(r.command, r.all_params(), text)
        if params is None:
            return None  # unsupported, or a command the registry does not offer to the AI
        if r.command == "open_page":
            if "page" not in params:
                return None
            params = {"route": params["page"]}
        if r.command == "open_work_item":
            if "id" not in params:
                return None
            params.setdefault("kind", "work item")
        return Intent(r.command, params, via="ai")

    # ---- command validation and dispatch -------------------------------------------------------

    def _dispatch(self, conv: Conversation, intent: Intent | None, text: str = "") -> Outcome:
        if intent is None:
            question = intents.clarify_question(text)
            if question:
                return Outcome("unclear", question)
            return Outcome("unsupported", UNSUPPORTED)
        if intent.command == "unclear":
            return Outcome("unclear", intent.params.get("question") or "What should I do?")
        pending = conv.pending if conv.pending and time.monotonic() - conv.pending["at"] < PENDING_SECONDS else None
        if intent.command == "confirm":
            if not pending or pending["kind"] != "confirm":
                conv.pending = None
                return Outcome("completed", "There is nothing waiting for your confirmation.")
            conv.pending = None
            intent = Intent(pending["intent"].command, {**pending["intent"].params, "confirmed": True},
                            via=pending["intent"].via)
        elif intent.command == "cancel":
            conv.pending = None
            return Outcome("completed", "Cancelled." if pending else "There is nothing to cancel.")
        elif intent.command not in ("interrupt", "continue_work", "repeat", "explain_activity"):
            conv.pending = None  # these four look at, or drop, the waiting question themselves
        spec = registry.BY_ID.get(intent.command)
        handler = getattr(self, f"_cmd_{intent.command}", None)
        if spec is None or handler is None:
            return Outcome("unsupported", UNSUPPORTED)
        denied = self._permission_denied(intent)  # 23.3.6: voice permissions, also for a confirmed command
        if denied:
            return denied
        try:
            outcome = handler(conv, intent)
        except QAError as exc:
            return Outcome("failed", exc.message)
        if spec.destructive and outcome.status == "accepted" and not intent.params.get("confirmed"):
            conv.pending = {"kind": "confirm", "intent": intent, "at": time.monotonic()}
            return Outcome("needs_confirmation", f"{outcome.confirm_text or outcome.say} Say confirm to continue, or cancel.")
        return outcome

    def _ask(self, conv: Conversation, intent: Intent, param: str, question: str) -> Outcome:
        conv.pending = {"kind": "input", "intent": intent, "param": param, "at": time.monotonic()}
        return Outcome("needs_input", question)

    # ---- commands ------------------------------------------------------------------------------

    def _cmd_help(self, conv: Conversation, intent: Intent) -> Outcome:
        name = self.config().get("agent_command_name") or "Hami"
        return Outcome("completed", f"You can say, for example: {name}, load user story 118; generate test cases; "
                                    "create the test plan; generate automation for test case 1280; play test case 1280; "
                                    "run it again; show failed tests; select the second one; show me the report; "
                                    "test the TFS connection; or stop the current test. During a recording: open the "
                                    "calendar, select tomorrow, click search.",
                       navigate="#/command-center")

    def _cmd_status(self, conv: Conversation, intent: Intent) -> Outcome:
        # the state snapshot has no agent names: they come from the registry
        running = [AGENTS_BY_ID[s["agent_id"]].name if s["agent_id"] in AGENTS_BY_ID else s["agent_id"]
                   for s in self.state.snapshot() if s["status"] == "RUNNING" and s["agent_id"] != "voice_command"]
        today = now().date().isoformat()
        rows = [r for r in self.runs.list(limit=500) if (r.get("started_at") or "").startswith(today)]
        passed = sum(r["status"] == "PASSED" for r in rows)
        failed = sum(r["status"] == "FAILED" for r in rows)
        parts = [("Right now " + ", ".join(running) + (" is" if len(running) == 1 else " are") + " running.")
                 if running else "No agent is running right now."]
        parts.append(f"Today there were {len(rows)} runs: {passed} passed and {failed} failed." if rows
                     else "There have been no runs today.")
        return Outcome("completed", " ".join(parts))

    def _cmd_open_page(self, conv: Conversation, intent: Intent) -> Outcome:
        route = intent.params["route"]
        label = intents.PAGE_LABELS[route]
        if route == "test-suites" and conv.test_plan_id:
            # "Now go to Test Suites": open them for the test plan being worked on.
            plan = self._current_plan(conv)
            if plan:
                return Outcome("completed", f"I'm opening Test Suites for {plan['name']}.", navigate=f"#/test-suites?plan={plan['id']}",
                               verify={"route": "test-suites", "label": "Test Suites"})
        # The dashboard opens the page and checks it really loaded before anything says it is done.
        say = f"I'm opening {label} now." if self.style() == "conversational" else f"{label} opened."
        # 23.14.0: a fixed filter or tab from the rules in intents_itest.py (never from the AI)
        query = intent.params.get("query") if intent.via == "rules" else None
        if query and not re.fullmatch(r"[a-z_]+=[a-z0-9_,]+", str(query)):
            query = None
        if intent.via == "rules" and intent.params.get("note"):
            say = str(intent.params["note"])
        return Outcome("completed", say, navigate=f"#/{route}{'?' + query if query else ''}",
                       verify={"route": route, "label": label})

    def _cmd_open_work_item(self, conv: Conversation, intent: Intent) -> Outcome:
        item_id = int(intent.params["id"])
        item = self.tfs.detail(item_id)
        wtype = item.get("type") or "Work item"
        cats = (self.tfs.meta().get("categories") or {})

        def is_type(category: str) -> bool:
            return wtype in ((cats.get(category) or {}).get("types") or [])

        if is_type("requirement"):
            route = "user-stories"
            conv.user_story_id = item_id
        elif is_type("testcase"):
            route = "test-cases"
            conv.test_case_id = item_id
        elif is_type("bug"):
            route = "defects"
        else:
            route = "tfs-explorer"
        return Outcome("completed", f"{wtype} {item_id} opened: {item.get('title') or 'untitled'}.",
                       navigate=f"#/{route}?id={item_id}")

    def _cmd_generate_test_cases(self, conv: Conversation, intent: Intent) -> Outcome:
        sid = intent.params.get("user_story_id") or conv.user_story_id
        if not sid:
            return self._ask(conv, intent, "user_story_id", "Which user story? Say its number.")
        if any(s["status"] == "RUNNING" for s in self.state.snapshot() if s["agent_id"] in DESIGN_AGENTS):
            return Outcome("failed", "A test design run is already in progress. I'll be able to start another one when it finishes.")
        if not self.ai.config()["base_url"]:
            return Outcome("failed", "Test case generation needs the On-Premise AI, and no AI server is configured.",
                           navigate="#/ai-settings")
        sid = int(sid)
        conv.user_story_id = sid
        run_id = new_run_id("DESIGN")

        conv.design_run_id = run_id

        def job(progress: Callable[[str], None]) -> tuple[str, str | None]:
            result = self.design.run(sid, run_id)
            n = len(result.get("test_cases") or [])
            return (f"Test case generation completed successfully. {n} test case{'s were' if n != 1 else ' was'} "
                    f"generated for user story {sid}. Review them on AI Test Design before saving them to TFS.",
                    f"#/test-design?story={sid}&run={run_id}")

        return Outcome("accepted", f"User story {sid} located. Generating test cases now.",
                       navigate=f"#/test-design?story={sid}", job=job, owner="test_case_design",
                       job_title=f"Voice: generating test cases for User Story #{sid}", failure="Test case generation failed")

    def _resolve_test_case(self, conv: Conversation, intent: Intent) -> int | None:
        if intent.params.get("test_case_id"):
            return int(intent.params["test_case_id"])
        name = intent.params.get("name")
        if name:
            candidates: list[tuple[float, int]] = []
            if conv.user_story_id:  # the test cases of the user story in context
                story = self.tfs.detail(conv.user_story_id)
                candidates += [(_match_score(name, tc.get("title")), tc["id"]) for tc in story["traceability"]["test_cases"]]
            candidates += [(_match_score(name, s["name"]), int(s["test_case_id"])) for s in self.automation.scripts.list()
                           if s.get("test_case_id") and str(s["test_case_id"]).isdigit()]
            candidates = [c for c in candidates if c[0] >= 0.6]
            if not candidates:
                where = f" in user story {conv.user_story_id}" if conv.user_story_id else ""
                raise QAError("VOICE_NOT_FOUND", f"I could not find a test case called {name}{where}.", status=404)
            return max(candidates)[1]
        return conv.test_case_id

    def _known_base_url(self, conv: Conversation, test_case_id: int) -> tuple[str | None, str]:
        if conv.base_url:
            return conv.base_url, "the address used earlier in this conversation"
        scripts = self.automation.scripts.list()
        for key, value, why in (("test_case_id", str(test_case_id), "the existing script for this test case"),
                                ("user_story_id", str(conv.user_story_id or ""), "a script of the same user story")):
            for s in scripts:
                if value and str(s.get(key) or "") == value and s.get("base_url"):
                    return s["base_url"], why
        disc = self.automation.discovery.list(limit=1)
        if disc:
            return disc[0]["base_url"], "your latest application discovery"
        return None, ""

    def _cmd_generate_automation(self, conv: Conversation, intent: Intent) -> Outcome:
        tc = self._resolve_test_case(conv, intent)
        if not tc:
            return self._ask(conv, intent, "test_case_id", "Which test case? Say its number.")
        conv.test_case_id = tc
        base_url, why = self._known_base_url(conv, tc)
        if not base_url:
            return Outcome("completed", f"Test case {tc} is selected on AI-Driven Automation. Enter the application "
                                        "address there, because I don't know which application to test yet.",
                           navigate=f"#/ai-automation?tc={tc}")
        if not self.ai.config()["base_url"]:
            return Outcome("failed", "Automation generation needs the On-Premise AI, and no AI server is configured.",
                           navigate="#/ai-settings")
        conv.base_url = base_url
        if self.studio is not None:  # agentic: requirement -> application discovery -> Page Object script
            return Outcome("accepted", f"Reading the requirement of test case {tc}, using the application at {base_url} "
                                       f"({why}) and creating its automation script.",
                           job=self._studio_job([{"test_case_ids": [int(tc)]}], base_url, f"test case {tc}", conv),
                           owner="requirements", job_title=f"Voice: generating automation for Test Case #{tc}",
                           failure="Automation generation failed")
        run_id = new_run_id("GEN")

        def job(progress: Callable[[str], None]) -> tuple[str, str | None]:
            script = self.automation.generate(run_id, tc, base_url)
            conv.script_id = script.id
            return (f"Automation generated for test case {tc}: {len(script.steps)} steps in the script "
                    f"{script.name}. Say play test case {tc} to run it.", f"#/guided-automation?script={script.id}")

        return Outcome("accepted", f"Generating automation for test case {tc} on {base_url}, taken from {why}.",
                       job=job, owner="automation_engineering", job_title=f"Voice: generating automation for Test Case #{tc}",
                       failure="Automation generation failed")

    def _find_script(self, conv: Conversation, intent: Intent) -> dict[str, Any] | None:
        scripts = self.automation.scripts.list()
        if intent.params.get("test_case_id"):
            tc = str(intent.params["test_case_id"])
            return next((s for s in scripts if str(s.get("test_case_id") or "") == tc), None)
        if intent.params.get("name"):
            scored = [(_match_score(intent.params["name"], s["name"]), i) for i, s in enumerate(scripts)]
            scored = [x for x in scored if x[0] >= 0.6]
            return scripts[max(scored)[1]] if scored else None
        if conv.script_id:
            return next((s for s in scripts if s["id"] == conv.script_id), None)
        if conv.test_case_id:
            return next((s for s in scripts if str(s.get("test_case_id") or "") == str(conv.test_case_id)), None)
        return None

    def _run_recorded_test_case(self, conv: Conversation, intent: Intent) -> Outcome:
        """Recorded (classic) scripts; generated framework scripts run through AutomationCommands._cmd_run_test_case."""
        script = self._find_script(conv, intent)
        if script is None:
            tc = intent.params.get("test_case_id") or (None if intent.params.get("name") else conv.test_case_id)
            if tc:
                return Outcome("failed", f"There is no automated script for test case {tc} yet. Say generate automation "
                                         f"for test case {tc} to create one.")
            if intent.params.get("name"):
                return Outcome("failed", f"I could not find an automated test called {intent.params['name']}.")
            return self._ask(conv, intent, "test_case_id", "Which test case should I run? Say its number.")
        play = bool(intent.params.get("play"))
        tc = script.get("test_case_id")
        label = f"test case {tc}" if tc else f"the {script['name']} test"
        conv.script_id = script["id"]
        if tc and str(tc).isdigit():
            conv.test_case_id = int(tc)
        conv.base_url = script.get("base_url") or conv.base_url

        def job(progress: Callable[[str], None]) -> tuple[str, str | None]:
            record = self.automation.run_script(script["id"], headless=False if play else None, background=False)
            assert isinstance(record, dict)
            conv.run_id, conv.run_kind = record["run_id"], "functional"
            return self._functional_result(record, label, progress), f"#/history?run={record['run_id']}"

        return Outcome("accepted", f"{'Playing' if play else 'Running'} {label} now.", navigate="#/workflow",
                       job=job, owner="test_execution", job_title=f"Voice: running {label}", failure="The test could not run")

    def _functional_result(self, record: dict[str, Any], label: str, progress: Callable[[str], None]) -> str:
        script = self.automation.scripts.get(record["script_id"]) if record.get("script_id") else None
        healing = [h for h in self.automation.runner.healing_events(record.get("script_id"), limit=50)
                   if h.get("run_id") == record["run_id"]]

        def element(index: int | None) -> str:
            if script is None or index is None or index >= len(script.steps):
                return "the element"
            target = script.steps[index].target
            return (target.description or target.selector) if target else "the element"

        if record["status"] == "PASSED":
            healed = [h for h in healing if h["result"] == "healed"]
            if healed:
                return (f"The original locator failed, but the self-healing agent recovered {element(healed[0]['step_index'])} "
                        f"and {label} completed successfully.")
            return f"{label[0].upper()}{label[1:]} passed. All {len(record.get('steps') or [])} steps completed."
        index = record.get("failed_step")
        step = next((s for s in record.get("steps") or [] if s.get("index") == index), {})
        desc = step.get("description") or (f"step {index + 1}" if index is not None else "an unknown step")
        from ..defects.analysis import classify_step_failure
        heal_failed = any(h["result"] == "failed" and h["step_index"] == index for h in healing)
        category = classify_step_failure(script.steps[index].model_dump() if script and index is not None and
                                         index < len(script.steps) else None, record.get("error") or "", heal_failed)
        phrase = FAILURE_PHRASES.get(category, "an action that could not be completed on {element}").format(
            element=element(index), step=desc, error=record.get("error") or "")
        where = f" at step {index + 1}, {desc}" if index is not None else ""
        say = f"The test execution failed{where}{' after self-healing attempts' if heal_failed else ''}. I found {phrase}."
        progress(say)
        return self._defect_followup("functional", record["run_id"], progress) or say

    def _defect_followup(self, kind: str, run_id: str, progress: Callable[[str], None]) -> str:
        mode = self.defects.mode
        if mode == "disabled":
            return ""
        if mode == "automatic":
            progress(f"I am checking for an existing {kind} defect.")
        self.defects.wait_for_automatic(run_id, 60)
        row = self.db.query_one("SELECT id FROM defect_drafts WHERE occurrences LIKE ? ORDER BY id DESC LIMIT 1",
                                (f"%{run_id}%",))
        draft = self.defects.get(row["id"]) if row else None
        if draft is None:
            return "No defect draft was made for this failure."
        dup = (draft.get("duplicates") or [None])[0]
        if draft.get("tfs_id") and len(draft.get("occurrences") or []) > 1:
            return f"Existing defect {draft['tfs_id']} was found and the new execution evidence was linked."
        if draft["status"] == "created":
            return f"I found no duplicate defect. A new {kind} defect {draft['tfs_id']} has been created in TFS."
        if dup and dup["score"] >= LIKELY_DUPLICATE:
            return (f"It looks like existing defect {dup['id']}, so I did not create a new one. "
                    "The draft is waiting for your review.")
        if mode == "automatic":
            return (f"I found no duplicate defect. A new {kind} defect draft is waiting for your approval on Defect "
                    "Review; nothing is sent to TFS without it.")
        return "A defect draft is waiting for your review on Defect Review."

    def _cmd_run_all_tests(self, conv: Conversation, intent: Intent) -> Outcome:
        scripts = self.automation.scripts.list()
        if not scripts:
            return Outcome("failed", "There are no automated tests yet.", navigate="#/ai-automation")

        def job(progress: Callable[[str], None]) -> tuple[str, str | None]:
            passed = failed = 0
            for s in scripts:
                try:
                    record = self.automation.run_script(s["id"], background=False)
                    ok = isinstance(record, dict) and record["status"] == "PASSED"
                except QAError:
                    ok = False
                passed, failed = passed + ok, failed + (not ok)
            say = f"All automated tests finished: {passed} passed and {failed} failed."
            return (say + (" Say show failed tests to see them." if failed else ""),
                    "#/history?status=FAILED" if failed else "#/history")

        n = len(scripts)
        return Outcome("accepted", f"Running all {n} automated test{'s' if n != 1 else ''}.",
                       navigate="#/workflow", job=job, owner="test_execution", job_title=f"Voice: running {n} automated tests")

    def _cmd_run_performance(self, conv: Conversation, intent: Intent) -> Outcome:
        plans = self.performance.list_plans()
        if not plans:
            return Outcome("failed", "There are no performance test plans yet. Create one on Performance Test Plans.",
                           navigate="#/perf-plans")
        p = intent.params
        plan_row = None
        if p.get("name"):
            scored = []
            for row in plans:
                plan = self.performance.get_plan(row["id"])
                scored.append((_match_score(p["name"], plan.name, *[r.name for r in plan.requests],
                                            *[r.url for r in plan.requests]), row["id"]))
            scored = [x for x in scored if x[0] >= 0.6]
            if not scored:
                return Outcome("failed", f"I couldn't find a performance test plan for {p['name']}. Your plans are: "
                                         + ", ".join(r["name"] for r in plans[:6]) + ".")
            plan_row = next(r for r in plans if r["id"] == max(scored)[1])
        elif conv.perf_plan_id and any(r["id"] == conv.perf_plan_id for r in plans):
            plan_row = next(r for r in plans if r["id"] == conv.perf_plan_id)
        elif len(plans) == 1:
            plan_row = plans[0]
        else:
            return self._ask(conv, intent, "name", "Which performance test plan? You have: "
                             + ", ".join(r["name"] for r in plans[:6]) + ".")
        if self.performance.running():
            return Outcome("failed", "A performance test is already running. Say stop the running test to stop it.")
        if not find_java(self.settings) or not find_jmeter(self.settings):
            return Outcome("failed", "Java or JMeter was not found. Set them under Performance tool settings.",
                           navigate="#/perf-plans")
        overrides = {k: p[k] for k in ("kind", "users", "duration_s") if p.get(k)}
        plan = self.performance.with_overrides(self.performance.get_plan(plan_row["id"]), overrides)
        conv.perf_plan_id = plan.id
        kind = plan.kind
        users = plan.peak_users()
        run_id = new_run_id("PERF")

        def job(progress: Callable[[str], None]) -> tuple[str, str | None]:
            out: dict[str, Any] = {}

            def run() -> None:
                try:
                    out["result"] = self.performance.run(plan.id, run_id, overrides)
                except QAError as exc:
                    out["error"] = exc

            t = threading.Thread(target=carry_user(run), name=f"voice-perf-{run_id}", daemon=True)  # 23.14.1
            t.start()
            deadline = time.monotonic() + 60
            while t.is_alive() and run_id not in self.performance.running() and time.monotonic() < deadline:
                time.sleep(0.2)
            if run_id in self.performance.running():
                progress(f"The {kind} test has started.")
            t.join()
            conv.run_id, conv.run_kind = run_id, "performance"
            if "error" in out:
                raise out["error"]
            return self._performance_result(out["result"], progress), f"#/perf-results?run={run_id}"

        total = plan.total_duration_s()
        length = _duration_words(total) if total is not None else "loop-based"
        return Outcome("accepted", f"Preparing and running a {length} "
                                   f"{plan.name} {kind} test with {users} virtual users.",
                       navigate="#/workflow", job=job, owner="jmeter_load",
                       job_title=f"Voice: {users}-user {plan.name} {kind} test",
                       failure="The performance test could not run")

    def _performance_result(self, run: dict[str, Any], progress: Callable[[str], None]) -> str:
        if run.get("error"):
            return f"The performance test could not complete: {run['error']}"
        o = (run.get("metrics") or {}).get("overall") or {}
        sla = run.get("sla") or {}
        if sla.get("status") != "FAIL":
            return (f"The performance test completed successfully. P95 response time was {_sec(o.get('p95_ms'))} and "
                    f"the error rate was {o.get('error_pct')} percent.")
        failed = sla.get("failed") or []
        worst = max(failed, key=lambda c: (c["actual"] / c["limit"]) if c["name"] != "Throughput" and c["limit"] else 0)
        scope = "" if worst["scope"] == "ALL REQUESTS" else f" for {worst['scope']}"
        if worst["unit"] == "ms":
            detail = f"{worst['name']}{scope} was {_sec(worst['actual'])} against the configured {_sec(worst['limit'])} SLA"
        elif worst["name"] == "Throughput":
            detail = f"throughput{scope} was {worst['actual']} requests per second against the required {worst['limit']}"
        else:
            detail = f"the error rate{scope} was {worst['actual']} percent against the allowed {worst['limit']} percent"
        requests = (run.get("metrics") or {}).get("requests") or []
        slowest = max(requests, key=lambda r: r.get("p95_ms") or 0) if len(requests) > 1 else None
        say = f"The performance test failed. {detail[0].upper()}{detail[1:]}."
        if slowest:
            say += f" The slowest transaction was {slowest['label']}, with a P95 of {_sec(slowest['p95_ms'])}."
        progress(say)
        return self._defect_followup("performance", run["run_id"], progress) or say

    def _cmd_stop_run(self, conv: Conversation, intent: Intent) -> Outcome:
        stopped = []
        for run_id in self.performance.running():
            if self.performance.stop(run_id):
                stopped.append("the performance test")
        for run_id in self.automation.runner.running():
            if self.automation.runner.stop(run_id):
                stopped.append("the automated test")
        if not stopped:
            return Outcome("completed", "Nothing is running right now.")
        return Outcome("completed", "Stopping " + " and ".join(dict.fromkeys(stopped)) + ". Results so far are kept.")

    def _cmd_show_failed(self, conv: Conversation, intent: Intent) -> Outcome:
        failed = [r for r in self.runs.list(limit=200) if r["status"] == "FAILED" and r["kind"] in ("functional", "performance")]
        if not failed:
            return Outcome("completed", "There are no failed tests.", navigate="#/history")
        return Outcome("completed", f"Showing {len(failed)} failed test run{'s' if len(failed) != 1 else ''}. The latest is "
                                    f"{failed[0].get('title') or failed[0]['run_id']}.", navigate="#/history?status=FAILED")

    def _cmd_show_performance_report(self, conv: Conversation, intent: Intent) -> Outcome:
        runs = self.performance.list_runs(limit=1)
        if not runs:
            return Outcome("completed", "There are no performance results yet.", navigate="#/perf-results")
        r = runs[0]
        conv.run_id, conv.run_kind = r["run_id"], "performance"
        return Outcome("completed", f"Showing the latest performance results: the {r['kind']} test {r['name']}, "
                                    f"which {'passed' if r['status'] == 'PASSED' else 'failed'}.",
                       navigate=f"#/perf-results?run={r['run_id']}")

    def _latest_failure(self, conv: Conversation) -> tuple[str, str] | None:
        if conv.run_id:
            run = self.runs.get(conv.run_id)
            if run and run["status"] == "FAILED" and run["kind"] in ("functional", "performance"):
                return run["kind"], run["run_id"]
        for run in self.runs.list(limit=200):
            if run["status"] != "FAILED":
                continue
            if run["kind"] == "functional" or (run["kind"] == "performance" and
                                               ((self.runs.get(run["run_id"]) or {}).get("summary") or {}).get("sla") == "FAIL"):
                return run["kind"], run["run_id"]
        return None

    def _cmd_analyze_failure(self, conv: Conversation, intent: Intent) -> Outcome:
        found = self._latest_failure(conv)
        if not found:
            return Outcome("completed", "There is no failed run to analyze.")
        kind, run_id = found
        draft = self.defects.analyze(kind, run_id)
        conv.run_id, conv.run_kind = run_id, kind
        finding = (draft.get("facts") or {}).get("finding") or "The failure was recorded."
        route = "perf-defects" if kind == "performance" else "defect-review"
        return Outcome("completed", f"{finding} The root cause is not determined from the evidence. Defect draft "
                                    f"{draft['id']} is ready for review.", navigate=f"#/{route}?id={draft['id']}")

    def _cmd_create_defects(self, conv: Conversation, intent: Intent) -> Outcome:
        source = intent.params.get("source") or "functional"
        drafts = self.defects.list(source=source, status="open")
        if not drafts:
            return Outcome("completed", f"There are no open {source} defect drafts to create.",
                           navigate="#/perf-defects" if source == "performance" else "#/defect-review")
        n = len(drafts)
        if not intent.params.get("confirmed"):
            conv.pending = {"kind": "confirm", "intent": intent, "at": time.monotonic()}
            return Outcome("needs_confirmation", f"I will create {n} defect{'s' if n != 1 else ''} in TFS from the "
                                                 f"{source} failure drafts, skipping likely duplicates. Say confirm to "
                                                 "continue, or cancel.")
        ids = [d["id"] for d in drafts]

        def job(progress: Callable[[str], None]) -> tuple[str, str | None]:
            created, skipped, failed = [], [], []
            for draft_id in ids:
                d = self.defects.get(draft_id)
                dup = (d.get("duplicates") or [None])[0]
                if dup and dup["score"] >= LIKELY_DUPLICATE:
                    skipped.append(dup["id"])
                    continue
                try:
                    created.append(self.defects.create(draft_id)["tfs_id"])
                except QAError:
                    failed.append(draft_id)
            parts = []
            if created:
                parts.append(f"Created defect{'s' if len(created) != 1 else ''} {', '.join(map(str, created))} in TFS.")
            if skipped:
                parts.append(f"Skipped {len(skipped)} likely duplicate{'s' if len(skipped) != 1 else ''} of "
                             f"{', '.join(map(str, skipped))}.")
            if failed:
                parts.append(f"{len(failed)} could not be created; see Defect Review.")
            return " ".join(parts) or "Nothing was created.", "#/defect-review?status=all"

        return Outcome("accepted", f"Creating {n} defect{'s' if n != 1 else ''} in TFS now.", job=job, owner="defect_intelligence",
                       job_title=f"Voice: creating {n} defects in TFS")

    # confirm/cancel are resolved in _dispatch
    def _cmd_confirm(self, conv: Conversation, intent: Intent) -> Outcome:  # pragma: no cover
        return Outcome("completed", "There is nothing waiting for your confirmation.")

    _cmd_cancel = _cmd_confirm


def public_mission(m: dict[str, Any]) -> dict[str, Any]:
    """A plan as the Command Center shows it (no audit rows, step logs trimmed)."""
    steps = [{**{k: v for k, v in st.items() if k != "log"}, "log": (st.get("log") or [])[-5:]} for st in m.get("steps") or []]
    plan = m.get("plan") or {}
    return {"id": m["id"], "status": m["status"], "instruction": m.get("instruction"), "english": m.get("english"),
            "language": m.get("language"), "created_at": m.get("created_at"), "approved_by": m.get("approved_by"),
            "approved_at": m.get("approved_at"), "finished_at": m.get("finished_at"), "summary": m.get("summary"),
            "steps": steps, "gates": plan.get("gates") or [], "gate_labels": plan.get("gate_labels") or [],
            "questions": plan.get("questions") or [], "structured_prompt": plan.get("structured_prompt"),
            "context": plan.get("context") or {}}
