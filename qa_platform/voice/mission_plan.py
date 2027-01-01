"""23.17.0 AI QA Orchestrator: turn one long spoken or typed instruction into an ordered execution plan.

"Check TFS for the user stories ready for testing in the current sprint, create the test plan, test suites, test
cases and test data, generate the Playwright scripts and run them, run a load test with 300 users for 10 minutes,
then generate the report and email it to me" becomes a list of steps. Each step is one capability of an agent that
already exists (TFS / Requirements, Test Planning, Test Case Design, Test Data, Automation Engineering, Test
Execution, Manual Playback, Defect Intelligence, JMeter Load, Security, Comparison, Reporting, Email), with the
parameters taken from the instruction or from the conversation, the steps it depends on, and the approval gates it
passes (TFS writes, high load, production, external email).

The plan is deterministic and auditable: the words of the instruction decide the steps (English, and Arabic key
words so a plan works without the local AI). The local AI is only asked when no step is recognised, and it may only
answer with step kinds from STEP_KINDS. Nothing here executes anything; mission.py does, after the person approves.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from ..design import testing_types

# kind -> (title, agent id that does the work, gates, hard dependencies, soft "runs after")
STEP_KINDS: dict[str, dict[str, Any]] = {
    "tfs_ready_stories": {"title": "Find the user stories ready for testing", "agent": "requirements", "gates": ()},
    # 23.18.0 Requirement-Driven QA: change requests and defects as sources, analysis, strategy, guided testing, links
    "work_items": {"title": "Retrieve the change requests and defects from TFS", "agent": "requirements", "gates": ()},
    "analysis": {"title": "Analyse the requirements, acceptance criteria, impact and dependencies",
                 "agent": "requirements", "gates": ()},
    "strategy": {"title": "Create the test strategy", "agent": "test_planning", "gates": ()},
    "test_plan": {"title": "Create the sprint test plan and its test suites in TFS", "agent": "test_planning",
                  "gates": ("tfs_write",)},
    "test_cases": {"title": "Generate test cases from the acceptance criteria", "agent": "test_case_design", "gates": ()},
    "save_cases": {"title": "Validate and save the test cases in TFS (existing ones are reused)",
                   "agent": "test_suite_design", "gates": ("tfs_write",)},
    "test_data": {"title": "Generate and link test data for the saved test cases", "agent": "test_data", "gates": ()},
    "automation": {"title": "Generate Playwright automation scripts from the test cases",
                   "agent": "automation_engineering", "gates": ()},
    "run_tests": {"title": "Run the automation scripts and capture evidence", "agent": "test_execution", "gates": ()},
    "guided": {"title": "Play back the guided (recorded) browser test", "agent": "manual_playback", "gates": ()},
    "guided_testing": {"title": "Open guided browser testing for the test cases that cannot be automated",
                       "agent": "guided_browser", "gates": ()},
    "defects": {"title": "Prepare draft bugs from the failures for your approval", "agent": "defect_intelligence",
                "gates": ()},
    "traceability": {"title": "Link the results to the work items in TFS and measure requirement coverage",
                     "agent": "reporting", "gates": ("tfs_write",)},
    "performance": {"title": "Run the JMeter performance test", "agent": "jmeter_load", "gates": ()},
    "security": {"title": "Run the security assessment", "agent": "vulnerability_assessment", "gates": ()},
    "comparison": {"title": "Compare the two applications", "agent": "integration_comparison", "gates": ()},
    "report": {"title": "Generate the consolidated QA report (HTML and PDF)", "agent": "reporting", "gates": ()},
    "email": {"title": "Email the report", "agent": "email_developer", "gates": ("external_email",)},
}
ORDER = list(STEP_KINDS)
# A step whose hard dependency failed is blocked; soft ones only wait for it to finish.
HARD: dict[str, tuple[str, ...]] = {
    "test_cases": ("test_plan",), "save_cases": ("test_cases",), "test_data": ("save_cases",),
    "automation": ("save_cases",), "run_tests": ("automation",), "email": ("report",),
    "strategy": ("analysis",), "guided_testing": ("save_cases",),
}
SOFT_AFTER_ALL = {"report", "defects", "traceability"}  # run after every earlier step has finished, whatever its result
GATE_TEXT = {
    "tfs_write": "writes to TFS",
    "external_email": "sends an email",
    "high_load": "high load",
    "production": "production environment",
    "active_scan": "active security scan",
}

# English and Arabic words for each kind. Arabic lets a plan be made on a PC whose local AI is not running.
_W = {
    "tfs_ready_stories": (r"\b(ready\s+(for\s+)?(test|testing|qa)|testing[- ]ready|ready to test|check (in )?(the )?(tfs|azure devops)"
                          r"|(new|find|list|show|identify|which|get|retrieve)\b.{0,40}\buser stor(y|ies)|user stor(y|ies)\b.{0,40}\bready)",
                          r"(جاهز|جاهزة)\S*\s+(لل)?(اختبار|فحص)|قصص المستخدم|القصص"),
    "test_plan": (r"\b(create|prepare|make|build|set up|setup|generate|new|draft)\b[^.;]{0,25}\b(test ?plans?|sprint plan)\b"
                  r"|\btest ?plans?\b[^.;]{0,20}\bfor (this|the current|the|current) sprint\b", r"خط(ة|ه) (ال)?اختبار"),
    "suites": (r"\btest ?suites?\b", r"مجموع(ات|ة) (ال)?اختبار"),
    "test_cases": (r"\btest ?cases?\b|\bscenarios\b", r"حالات (ال)?اختبار|حالة (ال)?اختبار"),
    "test_data": (r"\btest ?data\b|\bdata sets?\b", r"بيانات (ال)?اختبار"),
    "automation": (r"\bautomat(e|ion|ed)\b|\bplaywright\b|\b(test |automation )?scripts?\b", r"أتمتة|اتمتة|سكربت|سكريبت|نصوص"),
    "run_tests": (r"\b(run|execute|play)\b.{0,40}\b(scripts?|tests\b|them|automation|automated|it)\b|\bexecute\b|\brun and play\b",
                  r"شغل|تشغيل|نفذ|تنفيذ"),
    "guided": (r"\bguided\b(?!\s+browser\s+automation)|\brecord(ed|ing)?\b.{0,30}\b(manual|browser|flow)|\bmanual(ly)?\b.{0,30}\b(first|record)",
               r"موجه|يدوي|تسجيل"),
    "defects": (r"\b(bugs?|defects?)\b", r"أخطاء|اخطاء|عيوب|\bبق\b|\bبقات\b"),
    "performance": (r"\b(performance|load|stress|spike|soak|endurance|jmeter)\s+(tests?|testing|runs?)\b"
                    r"|\b\d[\d,]*\s*(concurrent|virtual|parallel|simultaneous)\s+users?\b|\bjmeter\b",
                    r"أداء|اداء|تحميل|اختبار (ال)?ضغط|\bحمل\b"),
    "security": (r"\bsecurity\b|\bvulnerabilit(y|ies)\b|\bpenetration\b|\bowasp\b", r"\b(ال)?(أمن|امن)\w*|ثغرات"),
    "comparison": (r"\bcompar(e|ison|ing)\b|\bdifferences?\b.{0,30}\bbetween\b", r"مقارن"),
    # 23.18.0
    "work_items": (r"\bchange requests?\b|\bCRs?\s*#?\d+|\bCRs\b|\b(defect|bug)s?\s*#?\d{2,9}\b"
                   r"|\b(resolved|fixed)\s+(defects|bugs)\b|\b(defects|bugs)\s+(that are\s+)?(ready|resolved|fixed)"
                   r"|\b(re-?test|verify)\b.{0,20}\b(defects|bugs|fix|fixes)\b",
                   r"طلب(ات)? (ال)?تغيير|(ال)?عيوب (ال)?محلولة"),
    "analysis": (r"\banaly[sz](e|is|ing)\b.{0,40}\b(stor|requirement|acceptance|criteri|change|CRs?\b|work items?)"
                 r"|\breview (each|the|all|every)\b.{0,40}\b(stor|requirement|acceptance|criteri|change|defect)"
                 r"|\bimpact analysis\b|\b(analy[sz]e|identify|check) (the |its |their )?(impact|dependenc(y|ies))\b",
                 r"تحليل (ال)?(متطلبات|قصص|معايير)"),
    "strategy": (r"\btest(ing)? strateg(y|ies)\b", r"استراتيجي(ة|ه) (ال)?اختبار"),
    "guided_testing": (r"\b(cannot|can't|can not|could not|couldn't)\s+be\s+automated\b|\bnot automatable\b"
                       r"|\bguided browser testing\b|\bperform (the )?(test(s|ing)?|it) manually\b|\btest (it |them )?manually\b"
                       r"|\brecord my (browser )?actions\b|\bmanual(ly)? guided\b",
                       r"لا يمكن أتمتت|اختبار يدوي موجه"),
    "traceability": (r"\blink (all|every|the|them|each)\b.{0,80}\b(to|with)\s+(the\s+)?(original\s+)?(user stor|requirement|work item|tfs|change|defect|cr\b)"
                     r"|\btraceab\w*|\b(requirement )?coverage (matrix|report|dashboard)\b|\brequirement coverage\b",
                     r"تتبع|ربط .{0,40}(القصص|المتطلبات)"),
    "report": (r"\b(generate|create|prepare|build|make|produce|compile|consolidate|write)\b[^.;]{0,30}\breports?\b"
               r"|\b(final|complete|full|consolidated|qa|test|summary)\s+reports?\b", r"تقرير|التقرير"),
    "email": (r"\be-?mail\b|\bmail (it|the report|me)\b|\bsend (it|the report)? ?to\b", r"بريد|ايميل|إيميل|أرسل|ارسل"),
}
_NEG = re.compile(r"\b(don't|do not|dont|without|skip|no need|except|not)\b[^.;,]{0,25}$")
_SPLIT = re.compile(r"(?:[.;!?\n]+|\bthen\b|\bafter that\b|\bafterwards\b|\bfinally\b|\band also\b|\balso\b|\bnext\b|ثم|وبعدين|بعد ذلك|وأخيرا|واخيرا)",
                    re.I)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
URL_RE = re.compile(r"https?://[^\s,;<>\"')]+", re.I)
NAVIGATE_RE = re.compile(r"^\s*(please\s+)?(open|go to|go back|show( me)?|navigate to|take me to|display|read|explain|"
                         r"what|which suites|select|choose|find the test plan)\b", re.I)
REVIEW_RE = re.compile(r"\b(show me the list|(after|once|when) i (approve|confirm|check|select)|let me (choose|select|review)"
                       r"|wait for my (approval|selection))\b", re.I)
PROD_RE = re.compile(r"\b(prod|production|live)\b", re.I)


@dataclass
class PlanStep:
    key: str
    kind: str
    title: str
    agent: str
    params: dict[str, Any] = field(default_factory=dict)
    depends: list[str] = field(default_factory=list)  # step keys that must succeed first
    after: list[str] = field(default_factory=list)  # step keys that must have finished (any result)
    gates: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["gate_labels"] = [GATE_TEXT.get(g, g) for g in self.gates]
        return d


_REFERENCE = re.compile(r"\b(from|for|of|on|in|with|to)\s+(the\s+|these\s+|those\s+|its\s+|all\s+)?$", re.I)


def _find(kind: str, clause: str) -> bool:
    en, ar = _W[kind]
    for pattern in (en, ar):
        for m in re.finditer(pattern, clause, re.I):
            before = clause[:m.start()]
            if _NEG.search(before):
                continue
            if kind == "test_cases" and pattern == en and (re.match(r"\s*#?\d", clause[m.end():]) or _REFERENCE.search(before)):
                continue  # "test case 310", "scripts from the test cases": the input of another step, not a request
            return True
    return False


def clauses(text: str) -> list[str]:
    return [c.strip(" ,") for c in _SPLIT.split(text or "") if c and c.strip(" ,")]


def _sprint(text: str) -> str | None:
    t = text.lower()
    if re.search(r"\b(current|this|active|ongoing|present)\s+(sprint|iteration)\b|السبرنت الحالي|الحالي", t):
        return "@current"
    m = re.search(r"\b(sprint|iteration)\s*#?\s*(\d+[\w.-]*)", text, re.I)
    if m:
        return f"Sprint {m.group(2)}" if m.group(1).lower() == "sprint" else f"Iteration {m.group(2)}"
    m = re.search(r"سبرنت\s*(\d+)", text)
    return f"Sprint {m.group(1)}" if m else None


def _duration_s(clause: str) -> int | None:
    m = re.search(r"\b(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)\b", clause, re.I)
    if not m:
        m2 = re.search(r"(\d+)\s*(دقيقة|دقائق|ساعة|ساعات|ثانية|ثواني)", clause)
        if not m2:
            return None
        n, unit = float(m2.group(1)), m2.group(2)
        return int(n * (3600 if unit.startswith("ساع") else 60 if unit.startswith("دق") else 1))
    n, unit = float(m.group(1)), m.group(2).lower()
    return int(n * (3600 if unit.startswith(("hour", "hr")) else 60 if unit.startswith("min") else 1))


def _users(clause: str) -> int | None:
    m = re.search(r"\b(\d[\d,]*)\s*(?:concurrent\s+|virtual\s+|parallel\s+|simultaneous\s+)?(?:users?|vus?)\b", clause, re.I) \
        or re.search(r"(\d[\d,]*)\s*مستخدم", clause)
    return int(m.group(1).replace(",", "")) if m else None


def _ramp_s(clause: str) -> int | None:
    m = re.search(r"ramp[- ]?up\s*(?:of|over|in)?\s*(\d+)\s*(seconds?|secs?|minutes?|mins?)", clause, re.I)
    if not m:
        return None
    return int(m.group(1)) * (60 if m.group(2).lower().startswith("min") else 1)


def _perf_segments(clause: str) -> list[str]:
    """ "a load test with 500 users for 15 minutes and a stress test with 800 users" -> one part per test kind."""
    starts = [m.start() for m in re.finditer(r"\b(load|stress|spike|soak|endurance)\b|تحميل|ضغط", clause, re.I)]
    if len(starts) < 2:
        return [clause]
    cuts = [0] + starts[1:] + [len(clause)]
    return [clause[a:b] for a, b in zip(cuts, cuts[1:]) if clause[a:b].strip()]


def _perf_kinds(clause: str) -> list[str]:
    t = clause.lower()
    kinds = [k for k, words in (("load", r"\bload\b|تحميل|حمل"), ("stress", r"\bstress\b|ضغط"), ("spike", r"\bspike\b"),
                                ("soak", r"\b(soak|endurance)\b")) if re.search(words, t)]
    return kinds or ["load"]


def _testing_types(text: str) -> list[str]:
    t = text.lower()
    found = []
    for key, words in (("functional", r"\bfunctional\b"), ("smoke", r"\bsmoke\b"), ("sanity", r"\bsanity\b"),
                       ("regression", r"\bregression\b"), ("integration", r"\bintegration\b"),
                       ("end_to_end", r"\bend[- ]to[- ]end\b|\be2e\b"), ("api", r"\bapi\b"), ("database", r"\bdatabase\b"),
                       ("ui_usability", r"\b(ui|usability|user interface)\b"), ("performance", r"\b(performance|load|stress)\b"),
                       ("security", r"\bsecurity\b")):
        if re.search(words, t) and key in testing_types.BY_KEY:
            found.append(key)
    return found


def _story_ids(text: str) -> list[int]:
    m = re.search(r"\buser stor(?:y|ies)\s+((?:#?\d{1,9}(?:\s*(?:,|and|&)\s*)?)+)", text, re.I)
    return [int(x) for x in re.findall(r"\d{1,9}", m.group(1))] if m else []


def _compare_pages(clause: str) -> list[str]:
    m = re.search(r"\b(?:compare|navigate to|go to|open|on|for)\s+(?:the\s+)?([a-z ,&-]+?)\s+pages?\b", clause, re.I)
    if not m:
        return []
    names = re.split(r"\s*(?:,|\band\b|&)\s*", m.group(1))
    return [n.strip() for n in names if n.strip() and n.strip().lower() not in ("the", "all", "these", "those")][:10]


def _emails(text: str, self_email: str | None) -> tuple[list[str], bool]:
    found = list(dict.fromkeys(EMAIL_RE.findall(text)))
    wants_me = bool(re.search(r"\b(to me|my e-?mail|my inbox|email me|mail me|send me)\b|بريدي|ايميلي|إيميلي|(?:^|\s)لي(?:$|\s)", text, re.I))
    if wants_me and self_email and self_email not in found:
        found.insert(0, self_email)
    return found, wants_me


def detect_kinds(text: str) -> list[str]:
    """The step kinds an instruction asks for, in execution order (implicit steps not added yet)."""
    found: set[str] = set()
    for c in clauses(text) or [text]:
        for kind in _W:
            if _find(kind, c):
                found.add(kind)
    # "run them" alone in a sentence that also says performance/security/report is not a functional run
    if "run_tests" in found and not re.search(r"\b(scripts?|automation|automated|tests?|test cases|them|it)\b|شغل|تشغيل",
                                              _without(text, r"(load|stress|spike|soak|performance|security|jmeter) tests?"), re.I):
        found.discard("run_tests")
    if "suites" in found:
        found.discard("suites")
        found.add("test_plan")
    if "guided_testing" in found:
        found.discard("guided")  # "guided browser testing ... record my actions": the tester records, not a playback
        if "automation" in found and not _find("automation", _without(text, _GUIDED_ONLY)):
            found.discard("automation")  # "the cases that cannot be automated" asks for no Playwright generation
    if "work_items" in found and "defects" in found and not _find("defects", _without(text, _DEFECT_SOURCE)):
        found.discard("defects")  # "defect 601", "resolved defects": work items to verify, not bugs to draft
    return [k for k in ORDER if k in found]


_GUIDED_ONLY = (r"\b(cannot|can't|can not|could not|couldn't)\s+be\s+automated\b|\bnot automatable\b"
                r"|\bguided browser (testing|automation)\b")
_DEFECT_SOURCE = (r"\b(defects?|bugs?)\s*#?\d{2,9}\b|\b(resolved|fixed)\s+(defects|bugs)\b"
                  r"|\b(defects|bugs)\s+(that are\s+)?(ready|resolved|fixed)\b|\b(re-?test|verify)\b.{0,20}\b(defects|bugs)\b"
                  r"|\bchange requests?( and| or|,)? (defects|bugs)\b")


def _without(text: str, pattern: str) -> str:
    return re.sub(pattern, " ", text, flags=re.I)


def is_mission(text: str, single_command: bool, in_session: bool = False) -> bool:
    """A multi-step instruction for the orchestrator, or a single step only it can do. ``single_command``: the fixed
    rules already map the sentence to one registered voice command (kept as before for short sentences)."""
    kinds = detect_kinds(text)
    if NAVIGATE_RE.match(text or "") and len(kinds) < 3:
        return False  # "go to guided browser automation", "show me the performance report": a page, not a plan
    only_orchestrator = {"tfs_ready_stories", "email", "work_items", "strategy", "traceability", "guided_testing"} | ({"comparison"} if len(URL_RE.findall(text or "")) >= 2 else set())
    if in_session and kinds and not single_command:
        return True  # "now create the test cases for those": a follow-up of the plan just run
    if single_command and len(kinds) < 2:
        return False
    if len(kinds) >= 2:
        return True
    return bool(kinds) and kinds[0] in only_orchestrator


def build_plan(text: str, context: dict[str, Any] | None = None, *, self_email: str | None = None,
               high_load_users: int = 100, kinds: list[str] | None = None) -> dict[str, Any]:
    """The execution plan for ``text``. ``context``: what the conversation already knows (sprint, stories, plan,
    saved test cases, scripts, application address), so "create the test cases for those" needs no repetition."""
    ctx = dict(context or {})
    kinds = list(kinds) if kinds is not None else detect_kinds(text)
    parts = clauses(text) or [text]
    urls = list(dict.fromkeys(u.rstrip(".") for u in URL_RE.findall(text)))
    sprint = _sprint(text) or ctx.get("sprint")
    stories = _story_ids(text)
    types_said = _testing_types(text)
    emails, wants_me = _emails(text, self_email)
    questions: list[str] = []
    steps: list[PlanStep] = []

    def add(step_kind: str, **params: Any) -> PlanStep:
        kind = step_kind
        spec = STEP_KINDS[kind]
        n = sum(1 for s in steps if s.kind == kind) + 1
        step = PlanStep(key=f"{kind}{'' if n == 1 else n}", kind=kind, title=spec["title"], agent=spec["agent"],
                        params={k: v for k, v in params.items() if v not in (None, "", [])}, gates=list(spec["gates"]))
        steps.append(step)
        return step

    # implicit steps: test cases are saved before data or scripts use them; failures become drafts
    wanted = set(kinds)
    if wanted & {"test_data", "automation"} and "test_cases" in wanted:
        wanted.add("save_cases")
    if "test_cases" in wanted and not ({"test_data", "automation", "run_tests"} & wanted):
        wanted.add("save_cases")  # "create the test cases" means in TFS, after validation
    if wanted & {"run_tests", "guided"}:
        wanted.add("defects")
    if "automation" in wanted and "run_tests" not in wanted and re.search(r"\b(and )?(run|execute|play)\b", text, re.I):
        wanted.add("run_tests")
    if "test_cases" in wanted and "test_plan" not in wanted and not ctx.get("test_plan_id"):
        wanted.add("test_plan")  # the generated cases live in the suites of a sprint test plan
    if "email" in wanted and "report" not in wanted:
        wanted.add("report")
    # 23.18.0 requirement-driven mode: the work items are analysed first, the cases come from that analysis
    if wanted & {"work_items", "strategy", "guided_testing", "traceability"}:
        wanted.add("analysis")
    if "guided_testing" in wanted and not ctx.get("saved_case_ids") and "test_cases" not in wanted:
        wanted |= {"test_cases", "save_cases"}
        if not ctx.get("test_plan_id"):
            wanted.add("test_plan")
    if "analysis" in wanted and not (wanted & {"tfs_ready_stories", "work_items"}) and not stories \
            and not (ctx.get("work_item_ids") or ctx.get("story_ids")):
        wanted.add("tfs_ready_stories")
    if "analysis" in wanted and "test_cases" in wanted:
        wanted.add("save_cases")
    cr_ids, defect_ids = _work_item_ids(text)

    for kind in ORDER:
        if kind not in wanted:
            continue
        if kind == "tfs_ready_stories":
            st = add(kind, sprint=sprint or "@current", story_ids=stories,
                     review=bool(REVIEW_RE.search(text)) and len(wanted) > 1)
            if st.params.get("review"):
                st.notes.append("The plan stops after this step so you can choose the stories; it goes on when you approve.")
        elif kind == "work_items":
            kinds_said = ([k for k, rx in (("cr", r"\bchange requests?\b|\bCRs?\b"), ("defect", r"\b(defects?|bugs?|fix(es)?)\b"))
                           if re.search(rx, text, re.I)]) or ["cr", "defect"]
            st = add(kind, sprint=None if (cr_ids or defect_ids) else (sprint or "@current"), kinds=kinds_said,
                     ids=cr_ids + defect_ids)
            st.title = ("Retrieve " + " and ".join({"cr": "the change requests", "defect": "the defects ready for verification"}[k]
                                                   for k in kinds_said) + " from TFS"
                        + (f" ({', '.join(('#' + str(i)) for i in cr_ids + defect_ids)})" if cr_ids or defect_ids else ""))
        elif kind == "analysis":
            st = add(kind)
            st.notes.append("User stories: acceptance criteria. Change requests: new functionality and the regression "
                            "areas. Defects: steps to reproduce, expected and actual result, related requirements.")
        elif kind == "strategy":
            add(kind, scope="item" if (cr_ids or defect_ids or stories) else "sprint")
        elif kind == "guided_testing":
            st = add(kind)
            st.notes.append("You perform these tests in the SkyGuard browser; your actions, screenshots and the "
                            "Playwright script are recorded and linked to the work item. The plan waits for you here.")
        elif kind == "traceability":
            add(kind)
        elif kind == "test_plan":
            st = add(kind, sprint=sprint or ("@current" if "tfs_ready_stories" in wanted else None), testing_types=types_said)
            if not st.params.get("sprint") and not ctx.get("test_plan_id"):
                st.params["sprint"] = "@current"
                st.notes.append("No sprint was named, so the current sprint (by its TFS dates) is used.")
            st.notes.append("Suites: the default testing types, plus API, Database, UI, Security or Performance when "
                            "the instruction or the stories' acceptance criteria call for them.")
        elif kind == "test_cases":
            st = add(kind, story_ids=stories)
            if "tfs_ready_stories" not in wanted and not stories:
                st.notes.append(f"Uses the {len(ctx['story_ids'])} user stories found earlier in this session."
                                if ctx.get("story_ids") else "Uses every user story of the plan's sprint.")
        elif kind == "save_cases":
            add(kind)
        elif kind == "test_data":
            add(kind, rows=_rows(text))
        elif kind == "automation":
            st = add(kind, base_url=urls[0] if urls and "comparison" not in wanted else ctx.get("base_url"))
            if not st.params.get("base_url"):
                st.notes.append("The application address comes from the application's existing scripts or discovery.")
        elif kind == "run_tests":
            st = add(kind, play=bool(re.search(r"\b(play|show (the )?browser|visible)\b", text, re.I)))
            if PROD_RE.search(text):
                st.gates.append("production")
        elif kind == "guided":
            m = re.search(r"\bguided\b\s+(?:test\s+|flow\s+|scenario\s+)?(?:for\s+|of\s+)?(?:the\s+)?([\w -]{3,40}?)(?:\s+(?:test|flow|scenario))?\b(?:$|[,.;]| and | then )",
                          text, re.I)
            st = add(kind, scenario=(m.group(1).strip() if m and m.group(1).strip().lower() not in ("browser", "test", "testing") else None))
            st.notes.append("The first time, you record the flow once by hand on Guided Browser Automation; after that "
                            "it is played back automatically.")
        elif kind == "defects":
            st = add(kind, create_in_tfs=False)
            st.notes.append("Drafts only: nothing is created in TFS until you approve each bug on Defect Review.")
        elif kind == "performance":
            perf_parts = [seg for c in parts if _find("performance", c) for seg in _perf_segments(c)] or [text]
            for c in perf_parts:
                for pk in _perf_kinds(c):
                    st = add(kind, kind=pk, users=_users(c), duration_s=_duration_s(c), ramp_up_s=_ramp_s(c),
                             name=_perf_name(c))
                    st.title = f"Run the JMeter {pk} test" + (f" with {st.params['users']} virtual users" if st.params.get("users") else "")
                    if (st.params.get("users") or 0) >= high_load_users or pk in ("stress", "spike", "soak"):
                        st.gates.append("high_load")
                    if PROD_RE.search(c):
                        st.gates.append("production")
                    st.notes.append("Uses the existing JMeter performance plan of the application, with a stop "
                                    "condition; it never targets production without your approval.")
        elif kind == "security":
            active = bool(re.search(r"\b(active|vulnerabilit|penetration|owasp|zap|full)\b", text, re.I))
            st = add(kind, kind="vulnerability" if active else "passive", target=urls[0] if urls else ctx.get("base_url"))
            if active:
                st.gates.append("active_scan")
        elif kind == "comparison":
            c = next((c for c in parts if _find("comparison", c)), text)
            st = add(kind, urls=urls[:2], pages=_compare_pages(c) or _compare_pages(text),
                     mode="ui" if len(urls) >= 2 else "data")
            if len(urls) >= 2:
                st.title = f"Compare {urls[0]} with {urls[1]} (UI, content and behaviour)"
            else:
                st.title = "Run the saved data comparison"
                st.notes.append("Without two addresses, the latest saved data comparison of Integration Comparison is run again.")
            st.notes.append("Differences are listed with their impact for you to accept or reject; none is called a defect automatically.")
        elif kind == "report":
            add(kind)
        elif kind == "email":
            st = add(kind, to=emails)
            if not emails:
                questions.append("Which email address should the report go to?" if not wants_me else
                                 "Your account has no email address, so which address should the report go to?")
                st.notes.append("No recipient yet: say or type the address; none is invented.")

    keys = {s.kind: s.key for s in steps}
    for s in steps:
        s.depends = [keys[d] for d in HARD.get(s.kind, ()) if d in keys]
        if s.kind in ("test_plan", "test_cases") and "tfs_ready_stories" in keys and "analysis" not in keys:
            s.depends.append(keys["tfs_ready_stories"])
        if s.kind in ("test_plan", "test_cases") and "analysis" in keys:
            s.depends.append(keys["analysis"])
        if s.kind == "analysis":
            s.after = [keys[k] for k in ("tfs_ready_stories", "work_items") if k in keys]
        if s.kind == "guided_testing":
            s.after = [x.key for x in steps[:steps.index(s)] if x.kind in ("automation", "run_tests", "guided")]
        if s.kind == "defects":
            s.after = [x.key for x in steps if x.kind in ("run_tests", "guided", "guided_testing")]
        elif s.kind in SOFT_AFTER_ALL or s.kind == "email":
            s.after = [x.key for x in steps[:steps.index(s)] if x.key not in s.depends]
        elif s.kind in ("performance", "security", "comparison"):
            # "after functional testing": heavy tests wait for the functional run to finish
            s.after = [x.key for x in steps[:steps.index(s)] if x.kind in ("run_tests", "guided", "defects")]
        if s.kind == "test_data" and "automation" in keys:
            pass  # independent of the scripts; both only need the saved test cases
    gates = sorted({g for s in steps for g in s.gates})
    prompt = structured_prompt(text, steps, sprint, gates, ctx)
    return {
        "structured_prompt": prompt,
        "instruction": text,
        "steps": [s.to_dict() for s in steps],
        "gates": gates,
        "gate_labels": [GATE_TEXT.get(g, g) for g in gates],
        "questions": questions,
        "context": {k: ctx.get(k) for k in ("sprint", "story_ids", "test_plan_id", "test_plan_name", "base_url",
                                            "work_item_ids") if ctx.get(k)},
        "sprint": sprint,
    }


DELIVERABLE = {"tfs_ready_stories": "ready-for-testing user story list with TFS links",
               "work_items": "change requests and defects with TFS links",
               "analysis": "requirement analysis (criteria, impact, dependencies, scenarios)",
               "strategy": "test strategy (in the TFS test plan)", "guided_testing": "guided test cases with screenshots "
               "and Playwright scripts", "traceability": "requirement coverage matrix and TFS test run results", "test_plan": "TFS test plan and suites",
               "test_cases": "test cases traced to acceptance criteria", "save_cases": "test cases in TFS",
               "test_data": "test data linked to test cases", "automation": "Playwright scripts linked to test cases",
               "run_tests": "execution results with screenshots and logs", "guided": "guided playback result",
               "defects": "draft bugs for approval", "performance": "JMeter results and analysis",
               "security": "security findings", "comparison": "comparison differences with evidence",
               "report": "consolidated QA report (HTML, PDF)", "email": "report email"}


def structured_prompt(text: str, steps: list[PlanStep], sprint: str | None, gates: list[str], ctx: dict[str, Any]) -> str:
    """The instruction rewritten as a structured execution prompt (shown before approval). Built from the plan,
    so it never says more than the plan will do."""
    from ..agents.registry import AGENTS_BY_ID

    keys = {s.key: i + 1 for i, s in enumerate(steps)}
    lines = [f"OBJECTIVE: {' '.join(text.split())[:600]}",
             f"SPRINT: {'the current sprint (by its TFS dates)' if sprint == '@current' else sprint or 'not needed'}"]
    if ctx.get("story_ids"):
        lines.append(f"CONTEXT: {len(ctx['story_ids'])} user stories from this session")
    lines.append("EXECUTION PLAN:")
    for i, s in enumerate(steps, 1):
        agent = AGENTS_BY_ID[s.agent].name if s.agent in AGENTS_BY_ID else s.agent
        extra = ", ".join(f"{k}={v}" for k, v in s.params.items() if k not in ("create_in_tfs",) and v not in (False,))
        dep = [str(keys[d]) for d in s.depends if d in keys]
        lines.append(f"  {i}. {s.title} [{agent}]" + (f" ({extra})" if extra else "")
                     + (f" after step {', '.join(dep)}" if dep else "")
                     + (f" - approval: {', '.join(GATE_TEXT.get(g, g) for g in s.gates)}" if s.gates else ""))
    lines.append("APPROVAL: " + ("one approval of this plan covers: " + ", ".join(GATE_TEXT.get(g, g) for g in gates)
                                 if gates else "read-only plan") + "; bugs stay drafts until you approve each one.")
    lines.append("DELIVERABLES: " + "; ".join(dict.fromkeys(DELIVERABLE[s.kind] for s in steps)))
    return "\n".join(lines)


def _work_item_ids(text: str) -> tuple[list[int], list[int]]:
    """ "CR 512", "change requests 512 and 513", "defect 778", "bugs #778, #779" -> ([512, 513], [778, 779])."""
    def grab(pattern: str) -> list[int]:
        out: list[int] = []
        for m in re.finditer(pattern + r"\s*((?:#?\d{2,9}(?:\s*(?:,|and|&)\s*)?)+)", text or "", re.I):
            out += [int(x) for x in re.findall(r"\d{2,9}", m.group(m.lastindex or 1))]
        return list(dict.fromkeys(out))

    return grab(r"\b(?:change requests?|CRs?)"), grab(r"\b(?:defects?|bugs?)")


def _rows(text: str) -> int | None:
    m = re.search(r"\b(\d{1,2})\s+rows?\b", text, re.I)
    return int(m.group(1)) if m else None


def _perf_name(clause: str) -> str | None:
    m = re.search(r"\b(?:for|on|against)\s+(?:the\s+)?([a-z][\w -]{2,30}?)\s+(?:page|flow|api|application|app|module)\b", clause, re.I)
    return m.group(1).strip() if m else None


def summary_line(plan: dict[str, Any]) -> str:
    """The short spoken confirmation: how many steps, in what order, which gates, and the question to approve."""
    steps = plan["steps"]
    if not steps:
        return "I couldn't find a QA task in that instruction."
    names = [s["title"][0].lower() + s["title"][1:] for s in steps]
    head = f"I understood {len(steps)} step{'s' if len(steps) != 1 else ''}: " + "; ".join(
        f"{i + 1}, {n}" for i, n in enumerate(names)) + "."
    if plan["gate_labels"]:
        head += " This plan " + ", ".join(plan["gate_labels"]) + "."
    if plan["questions"]:
        return head + " " + " ".join(plan["questions"])
    return head + " Shall I start? Say yes to approve, or cancel."


AI_PLAN_SYSTEM = (
    "You split a QA manager's instruction into the QA steps it asks for. Allowed step kinds: "
    + ", ".join(k for k in ORDER if k not in ("save_cases", "analysis"))
    + ". Use only kinds the instruction asks for, in any order. Reply with JSON only: {\"steps\": [\"kind\", ...]}."
)
