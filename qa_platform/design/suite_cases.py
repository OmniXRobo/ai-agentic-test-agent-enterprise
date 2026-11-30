"""Suite-aware, acceptance-criterion traceable test case generation.

Flow for each selected user story::

    read story + acceptance criteria (stable AC ids)  ->  change impact on earlier generations
    -> decompose criteria into conditions (AI, deterministic fallback)
    -> generate cases for the suite's testing type (AI)
    -> validate with explicit rules -> refine once with the issues found (AI) -> validate again
    -> coverage matrix per criterion and condition

Publishing creates the TFS test cases (Title, Steps with Action / Expected Result, Tested By link to the
story), adds them to the selected suite and stores the criterion-level links in ``ac_trace``. TFS links a
test case to a user story, not to an individual acceptance criterion, so criterion links are kept by this
application and written into the test case's Summary as text; they are never presented as native TFS links.
"""

from __future__ import annotations

import difflib
import hashlib
import html
import json
import re
import threading
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any

from pydantic import ValidationError

from ..agents.base import new_run_id
from ..ai.gateway import _compact_schema
from ..ai.json_repair import parse_lenient
from ..clock import now_iso
from ..errors import QAError
from ..events import names
from ..logging_setup import get_logger
from ..storage.db import dumps, loads
from . import models, testing_types
from .tfs_test_data import rows_from_lines, tab_values, write_with_fallback
from ..automation.generator import parse_tfs_steps
from .service import DesignService, html_to_text, linked_criteria, steps_xml

log = get_logger("design.suite_cases")
_publish_locks: dict[str, threading.Lock] = {}  # 23.16.1: one "create in TFS" per run at a time

AGENT_VERSION = "suite-aware-test-case-design/1.4"

_EXPLICIT_ID = re.compile(r"^\s*\(?((?:AC|A\.C\.|Criteri(?:on|a))[\s#_-]*\d+(?:\.\d+)?[a-z]?)\)?\s*[:.)\-–]\s*(.+)$", re.I)
_GHERKIN_CONT = re.compile(r"^\s*(and|but|when|then)\b", re.I)
_GHERKIN_START = re.compile(r"^\s*(scenario(?: outline)?\s*:|given\b)", re.I)
_VAGUE = re.compile(r"^\s*(it\s+|the system\s+|system\s+)?(works?|working|functions?|behaves?)"
                    r"(\s+(as expected|correctly|properly|fine|ok))?\.?\s*$|^\s*(as expected|ok|okay|success(ful)?|"
                    r"pass(es|ed)?|correct|done|no issues?)\.?\s*$|\b(works|working) (as expected|correctly|properly)\b",
                    re.I)
_CHANGES_DATA = re.compile(r"\b(create|add|insert|delete|remove|update|edit|save|submit|register|sign up|place|order|"
                           r"purchase|pay|book|upload|import|approve|reject|transfer)\b", re.I)
_CLEANUP = re.compile(r"\b(clean ?up|restore|revert|roll ?back|delete the|remove the|reset|tear ?down|undo)\b", re.I)
_NUMBER = re.compile(r"\d")
_POLICY = re.compile(r"\b(role|permission|authori[sz]|authenticat|password|session|token|encrypt|mask|lock|policy|"
                     r"owasp|access)\w*", re.I)

CASES_PROMPT = (
    "You are a suite-aware test case designer for {type}. Focus of this suite: {focus}\n"
    "Write test cases ONLY of this testing type for the acceptance criteria listed below; do not write generic "
    "functional cases with a new title. Every case lists the criterion ids (ac_ids) and the condition ids it verifies.\n"
    "Steps must be concrete and executable by a tester who has never seen the story:\n"
    "- one action per step, starting with a verb and naming the page, field, button or link it uses (Open, Enter, "
    "Select, Click, Navigate) and the exact input value in quotes;\n"
    "- each expected result states what the tester can see on the screen (page, message text, field value, list "
    "content), never 'works correctly', 'as expected', 'successfully completes' or 'the workflow is completed';\n"
    "- never write a single summary step such as 'Complete the purchase workflow': break it into its screens;\n"
    "- usually 3 to 6 steps; start from the precondition state.\n"
    "Keep every case compact, because each word costs time on a local model: objective in one sentence, "
    "risk_rationale and automation_reason under 15 words, test_data only for values the steps use, and leave optional "
    "fields empty instead of repeating the steps.\n"
    "Example of the required content (an example only; use the story's own pages and rules; write it as JSON in the "
    "format given at the end, each step an object with action and expected):\n"
    "Title: Login with valid credentials shows the product inventory\n"
    "Precondition: The login page is open and the account 'standard_user' exists.\n"
    "1. Enter 'standard_user' in the Username field. => The Username field shows 'standard_user'.\n"
    "2. Enter {{{{SECRET:standard_user_password}}}} in the Password field. => The Password field shows masked characters.\n"
    "3. Click the Login button. => The Products page opens and lists the available products.\n"
    "Use realistic synthetic input values; credentials only as {{{{SECRET:name}}}} references, never real passwords; "
    "when a case changes data add final cleanup or restoration steps; give priority 1-4, risk with a short "
    "rationale, scenario (positive, negative, boundary, ...), automation suitability and the reason when manual "
    "review is needed. Never invent business rules, thresholds or security policies: put missing information in the "
    "case's gaps. Do not repeat existing test cases listed below. List criteria this testing type cannot test in "
    "not_applicable with a reason, and questions that block a valid test in clarifications. "
    "Generate at most {max_cases} cases for these criteria; only applicable cases.")

REVIEW_PROMPT = (
    "You are a test case reviewer for {type}. Fix the test cases so every issue listed is resolved: link each case "
    "to valid criterion ids and condition ids, split summary steps into concrete actions on named pages, fields and "
    "buttons, replace vague expected results with specific observable results, add cleanup steps where data is "
    "changed, and add cases for uncovered conditions when this testing type applies (otherwise list the criterion "
    "in not_applicable with the reason). Keep refs and everything that is already correct. Never invent business "
    "rules or thresholds. Return the complete corrected set.")

# Context-window budgeting (tokens): one generated case with 3 to 8 steps, and the compact JSON schema.
_CASE_TOKENS = 550
_SCHEMA_TOKENS = 720
# description characters, other criteria, existing case titles, characters per listed line
_CONTEXT_LEVELS = [(4000, 30, 60, 300), (1500, 8, 20, 160), (600, 0, 0, 0)]
_SPLIT_ERRORS = {"AI_TIMEOUT", "AI_OUTPUT_INVALID", "AI_OUTPUT_TRUNCATED", "AI_CONTEXT_EXCEEDED"}
_SHRINK_ERRORS = {"AI_OUTPUT_TRUNCATED", "AI_CONTEXT_EXCEEDED"}


def _detail_text(criterion: dict[str, Any], limit: int) -> str:
    """23.3.32: the description and detail of a criterion kept as its own work item, under its title."""
    detail = _cut(criterion.get("detail") or "", limit)
    return ("\n  Detail: " + detail.replace("\n", "\n  ")) if detail else ""


def _cut(text: str, limit: int) -> str:
    text = (text or "").strip()
    if limit <= 0:
        return ""
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " ... (shortened)"


# ---- 23.15.1: the answer format the AI server enforces, and a lenient reading of the answer ------------------------
#
# The AI Test Design page always sent its JSON schema to llama-server, which turns it into a grammar: even a small
# local model can then only write JSON of that shape. The Test Cases page did not, so the same model answered in the
# prompt's plain-text example format (steps as "1. Enter ... => ..."), or with a field of the wrong type, and the whole
# answer was refused ("did not return valid structured output"). Now this page sends the schema too, and an answer is
# read leniently: JSON repair, common shapes mapped onto the model, and each test case checked on its own.

_LIST_CAPS = {"ac_ids": 4, "condition_ids": 8, "dependencies": 3, "test_data": 6, "gaps": 3, "steps": 8}


# Longest text the grammar lets the model write in each field (characters). The prompt already asks for compact
# cases; the limits stop a small model that rambles, which on a CPU costs seconds per sentence. Room is left for
# concrete actions and observable results, so the quality rules (named page/field/button, exact values) still fit.
_TEXT_CAPS = {"title": 140, "objective": 200, "risk_rationale": 120, "automation_reason": 120, "ref": 12}
_STEP_TEXT = 240
_ITEM_TEXT = {"test_data": 100, "gaps": 200, "dependencies": 120}


def case_set_schema(budget: int, ac_ids: list[str] | None = None, condition_ids: list[str] | None = None,
                    min_steps: int = 1) -> dict[str, Any]:
    """The SuiteCaseSet JSON schema for the AI server's grammar, with at most ``budget`` test cases, short lists and
    short texts, so a local model writes a compact answer and stops (the Pydantic model itself is not capped).

    23.15.1 speed: with ``ac_ids`` / ``condition_ids`` the model can only link the criteria and conditions of this
    call, at least one criterion per case, and with ``min_steps`` = 2 no one-step summary case. These were the
    rule errors that made a second (review) call necessary, as slow as the first one on a local model."""
    schema = json.loads(json.dumps(models.SuiteCaseSet.model_json_schema()))

    def strip(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: strip(v) for k, v in obj.items() if not (k in ("title", "description") and isinstance(v, str))}
        if isinstance(obj, list):
            return [strip(v) for v in obj]
        return obj

    schema = strip(schema)
    props = schema["properties"]
    props["test_cases"]["maxItems"] = max(1, int(budget))
    props["not_applicable"]["maxItems"] = 4
    props["clarifications"]["maxItems"] = 4
    schema["required"] = ["test_cases"]
    defs = schema.get("$defs", {})
    case = defs.get("SuiteTestCase", {}).get("properties", {})
    for name, cap in _LIST_CAPS.items():
        prop = case.get(name)
        if isinstance(prop, dict) and prop.get("type") == "array":
            prop["maxItems"] = cap
            if isinstance(prop.get("items"), dict) and prop["items"].get("type") == "string" and name in _ITEM_TEXT:
                prop["items"]["maxLength"] = _ITEM_TEXT[name]
    for name, cap in _TEXT_CAPS.items():
        prop = case.get(name)
        if isinstance(prop, dict) and prop.get("type") == "string":
            prop["maxLength"] = cap
        elif isinstance(prop, dict):
            for alt in prop.get("anyOf", []):
                if alt.get("type") == "string":
                    alt["maxLength"] = cap
    for alt in (case.get("preconditions") or {}).get("anyOf", []):
        if alt.get("type") == "string":
            alt["maxLength"] = 300
    for field in ("action", "expected"):
        prop = defs.get("TestStep", {}).get("properties", {}).get(field)
        if isinstance(prop, dict):
            prop["maxLength"] = _STEP_TEXT
    if ac_ids:
        case["ac_ids"] = {"type": "array", "items": {"enum": list(dict.fromkeys(ac_ids))}, "minItems": 1,
                          "maxItems": _LIST_CAPS["ac_ids"]}
        defs["SuiteTestCase"]["required"] = list(dict.fromkeys([*defs["SuiteTestCase"].get("required", []), "ac_ids"]))
        for key in ("not_applicable",):
            item = defs.get("NotApplicable", {}).get("properties", {})
            if "ac_id" in item:
                item["ac_id"] = {"enum": list(dict.fromkeys(ac_ids))}
    if condition_ids:
        case["condition_ids"] = {"type": "array", "items": {"enum": list(dict.fromkeys(condition_ids))},
                                 "maxItems": _LIST_CAPS["condition_ids"]}
    if min_steps > 1 and isinstance(case.get("steps"), dict):
        case["steps"]["minItems"] = min_steps
    return schema


_STEP_SPLIT = re.compile(r"\s*(?:=>|->|→|\|\s*expected(?:\s+result)?\s*[:=-]|;\s*expected(?:\s+result)?\s*[:=-]|"
                         r"\bexpected(?:\s+result)?\s*:)\s*", re.I)
_STEP_NUMBER = re.compile(r"^\s*(?:step\s*)?\d+\s*[.):-]\s*", re.I)
_ACTION_KEYS = ("action", "step", "description", "instruction", "do", "act", "action_text", "test_step", "name")
_EXPECTED_KEYS = ("expected", "expected_result", "expectedresult", "expected_outcome", "result", "outcome",
                  "verification", "then")
_CASE_KEYS = ("test_cases", "testcases", "cases", "tests", "test_case_list", "items")
_ALIASES = {"name": "title", "test_case": "title", "testcase": "title", "summary": "title", "case_title": "title",
            "id": "ref", "case_id": "ref", "test_id": "ref", "acceptance_criteria": "ac_ids", "ac_id": "ac_ids",
            "ac": "ac_ids", "criteria": "ac_ids", "criterion_ids": "ac_ids", "condition_id": "condition_ids",
            "conditions": "condition_ids", "precondition": "preconditions", "pre_conditions": "preconditions",
            "data": "test_data", "testdata": "test_data", "test_steps": "steps", "type": "scenario",
            "scenario_type": "scenario", "automation_suitability": "automation", "rationale": "risk_rationale",
            "risk_reason": "risk_rationale"}


def _key(name: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        return "; ".join(t for t in (_text(v) for v in value) if t)
    if isinstance(value, dict):
        return "; ".join(f"{k}: {_text(v)}" for k, v in value.items() if _text(v))
    return str(value)


def _str_list(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        parts = re.split(r"\s*[,;\n]\s*", value) if re.search(r"[,;\n]", value) else [value]
        return [p.strip() for p in parts if p.strip()]
    if isinstance(value, dict):
        return [f"{k} = {_text(v)}" for k, v in value.items()]
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for v in value:
            if isinstance(v, dict) and len(v) == 2 and {"name", "value"} <= set(map(_key, v)):
                d = {_key(k): x for k, x in v.items()}
                out.append(f"{_text(d['name'])} = {_text(d['value'])}")
            elif _text(v):
                out.append(_text(v))
        return out
    return [str(value)]


def _step_from_text(text: str) -> dict[str, str] | None:
    text = _STEP_NUMBER.sub("", text or "").strip()
    if not text:
        return None
    parts = _STEP_SPLIT.split(text, maxsplit=1)
    action = parts[0].strip(" .;|")
    expected = parts[1].strip() if len(parts) > 1 else ""
    if not action:
        return None
    return {"action": action + ("" if action.endswith((".", "!", "?")) else "."),
            "expected": expected or "The page shows the result of this action without an error."}


def _steps(value: Any) -> list[dict[str, str]]:
    if isinstance(value, str):
        value = [line for line in re.split(r"\n+|(?<=\.)\s+(?=\d+[.)]\s)", value) if line.strip()]
    if isinstance(value, dict):
        value = list(value.values()) if all(_STEP_NUMBER.match(str(k) + ".") for k in value) else [value]
    out: list[dict[str, str]] = []
    for item in value or []:
        if isinstance(item, str):
            step = _step_from_text(item)
        elif isinstance(item, dict):
            d = {_key(k): v for k, v in item.items()}
            action = next((_text(d[k]) for k in _ACTION_KEYS if _text(d.get(k))), "")
            expected = next((_text(d[k]) for k in _EXPECTED_KEYS if _text(d.get(k))), "")
            step = (_step_from_text(action) if action and not expected else
                    {"action": action, "expected": expected} if action else None)
            if step and not step["expected"]:
                step["expected"] = "The page shows the result of this action without an error."
        else:
            step = _step_from_text(_text(item))
        if step:
            out.append(step)
    return out


def _case(raw: Any, n: int) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    case: dict[str, Any] = {}
    for k, v in raw.items():
        k = _key(k)
        k = _ALIASES.get(k, k)
        if k not in case or case[k] in (None, "", []):
            case[k] = v
    case["steps"] = _steps(case.get("steps"))
    case["title"] = _text(case.get("title")) or _text(case.get("objective"))[:120]
    case["ref"] = _text(case.get("ref")) or f"TC{n}"
    for name in ("ac_ids", "condition_ids", "dependencies", "test_data", "gaps"):
        if name in case:
            case[name] = _str_list(case[name])
    for name in ("objective", "risk_rationale"):
        if name in case:
            case[name] = _text(case[name])
    for name in ("preconditions", "automation_reason"):
        if name in case and case[name] is not None and not isinstance(case[name], str):
            case[name] = _text(case[name]) or None
    if isinstance(case.get("priority"), float):
        case["priority"] = int(case["priority"])
    for name in ("scenario", "risk", "automation"):
        if name in case and case[name] is not None and not isinstance(case[name], str):
            case[name] = _text(case[name])
        if case.get(name) in (None, ""):
            case.pop(name, None)
    return case


def case_set_from_answer(data: Any) -> tuple[models.SuiteCaseSet, list[str]]:
    """A SuiteCaseSet from one parsed answer. Each test case is checked on its own: a case the model got wrong is
    left out (and named in the returned problems) and the others are kept, instead of refusing the whole answer."""
    problems: list[str] = []
    if isinstance(data, list):
        data = {"test_cases": data}
    if not isinstance(data, dict):
        return models.SuiteCaseSet(), ["the answer is not a JSON object"]
    top = {_key(k): v for k, v in data.items()}
    raw_cases = next((top[k] for k in _CASE_KEYS if isinstance(top.get(k), list)), None)
    if raw_cases is None:
        if isinstance(top.get("test_case"), dict):
            raw_cases = [top["test_case"]]
        elif "steps" in top and ("title" in top or "name" in top):
            raw_cases = [data]  # one test case without the wrapping object
        else:
            raw_cases = []
    result = models.SuiteCaseSet()
    for n, raw in enumerate(raw_cases, 1):
        case = _case(raw, n)
        if case is None:
            problems.append(f"test case {n} is not an object")
            continue
        try:
            result.test_cases.append(models.SuiteTestCase.model_validate(case))
        except ValidationError as exc:
            problems.append(f"test case {n}: {exc.errors()[0].get('loc')} {exc.errors()[0].get('msg')}")
    for raw in top.get("not_applicable") or []:
        if isinstance(raw, str):
            m = re.match(r"\s*([A-Za-z][\w.-]*\d[\w.-]*)\s*[:\-–]\s*(.+)", raw)
            raw = {"ac_id": m.group(1), "reason": m.group(2)} if m else {"ac_id": "", "reason": raw}
        if isinstance(raw, dict):
            d = {_key(k): v for k, v in raw.items()}
            ac = _text(d.get("ac_id") or d.get("ac") or d.get("criterion") or d.get("id"))
            reason = _text(d.get("reason") or d.get("why") or d.get("note"))
            if ac or reason:
                result.not_applicable.append(models.NotApplicable(ac_id=ac, reason=reason or "Not applicable"))
    for raw in top.get("clarifications") or top.get("questions") or []:
        if isinstance(raw, str) and raw.strip():
            result.clarifications.append(models.Clarification(question=raw.strip()))
        elif isinstance(raw, dict):
            d = {_key(k): v for k, v in raw.items()}
            q = _text(d.get("question") or d.get("text") or d.get("clarification"))
            if q:
                result.clarifications.append(models.Clarification(ac_id=_text(d.get("ac_id")) or None, question=q))
    return result, problems


PROMPT_VERSION = hashlib.sha256((AGENT_VERSION + CASES_PROMPT + REVIEW_PROMPT).encode()).hexdigest()[:12]

# Words that make a criterion untestable until someone states what they mean.
_UNCLEAR = re.compile(r"\b(appropriate(ly)?|reasonabl[ey]|quick(ly)?|fast|slow|user[- ]friendly|intuitive|easy|easily|"
                      r"simple|efficient(ly)?|robust|seamless(ly)?|timely|soon|adequate(ly)?|sufficient(ly)?|"
                      r"acceptable|as needed|etc\.?|and so on|normal(ly)?|good|nice)\b", re.I)
_CLAUSE = re.compile(r"\s*;\s*|\s*,?\s+and\s+(?:then\s+)?|\s*,\s*then\s+", re.I)
# warnings worth a second (slow) AI pass without a thorough review: summary steps and vague expected results
_REVIEW_RULES = {"STEP_ACTION", "EXPECTED_RESULT"}
_SUMMARY_ACTION = re.compile(r"^\s*(complete|perform|execute|carry out|do|run through|go through|test|verify|validate|"
                             r"check)\b.{0,60}\b(workflow|process|flow|functionality|feature|scenario|journey|steps?)\b",
                             re.I)
_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"the", "a", "an", "to", "of", "and", "or", "in", "on", "for", "with", "is", "are", "be", "can", "should",
         "must", "will", "after", "before", "user", "customer", "system", "that", "this", "it", "as", "by", "from",
         "testing", "test", "verify", "functional", "smoke", "sanity", "regression", "integration", "end", "api",
         "database", "ui", "usability", "performance", "security", "case", "successfully", "successful", "their",
         "his", "her", "when", "then", "given", "able", "page", "displays", "displayed", "shown"}


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def keywords(text: str) -> set[str]:
    return {_stem(w) for w in _WORD.findall((text or "").lower()) if w not in _STOP and len(w) > 2}


def overlap(a: str | set[str], b: str | set[str]) -> float:
    ka = a if isinstance(a, set) else keywords(a)
    kb = b if isinstance(b, set) else keywords(b)
    if not ka or not kb:
        return 0.0
    return len(ka & kb) / min(len(ka), len(kb))


def ac_key(ac_id: str) -> str:
    """AC3, AC03, AC-03 and Criterion 3 name the same criterion."""
    m = re.search(r"\d+", ac_id or "")
    return str(int(m.group(0))) if m else (ac_id or "").upper()


_AC_REF = re.compile(r"\b(?:AC|A\.C\.|Criterion)[\s#_-]*\d+\b(?!\.\d)", re.I)


def decompose(criteria: list[dict[str, Any]]) -> models.SuiteAnalysis:
    """Deterministic condition breakdown (no AI call): a criterion is split into its clauses ('A and B', 'A; B') when
    each clause is a statement of its own; unclear wording becomes a clarification question."""
    out = []
    for c in criteria:
        text = c["text"].strip().rstrip(".")
        parts = [p.strip(" ,.") for p in _CLAUSE.split(text) if p and p.strip(" ,.")]
        if len(parts) < 2 or len(parts) > 4 or any(len(p.split()) < 3 for p in parts):
            parts = [text]
        word = _UNCLEAR.search(text)
        out.append(models.CriterionAnalysis(
            ac_id=c["id"], conditions=[models.Condition(id=f"{c['id']}.{n}", text=p) for n, p in enumerate(parts, 1)],
            clarification=f"What does '{word.group(0)}' mean? State a measurable value." if word else None))
    return models.SuiteAnalysis(criteria=out)


def chunks(items: list[Any], size: int) -> list[list[Any]]:
    size = max(1, size)
    return [items[i:i + size] for i in range(0, len(items), size)]


def _hash(text: str) -> str:
    return hashlib.sha256(re.sub(r"\s+", " ", text.strip().lower()).encode()).hexdigest()[:16]


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", re.sub(r"^[\w /&-]*testing\s*-\s*", "", (text or "").lower())).strip()


def criteria_lines(acceptance_html: str | None) -> list[str]:
    """Acceptance Criteria field -> one entry per criterion; a Given/When/Then scenario stays one criterion."""
    out: list[str] = []
    for raw in html_to_text(acceptance_html).splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", raw).strip()
        if not line:
            continue
        if out and _GHERKIN_CONT.match(line) and not _GHERKIN_START.match(line):
            out[-1] = f"{out[-1]} {line}"
        else:
            out.append(line)
    return out


def assign_ids(lines: list[str], previous: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stable criterion ids: explicit ids (AC1, AC-02) are kept; otherwise ids from earlier generations are reused
    for unchanged text, changed criteria take the id of the criterion they replaced, new ones get the next AC-NN."""
    crit: list[dict[str, Any]] = []
    for line in lines:
        m = _EXPLICIT_ID.match(line)
        if m:
            crit.append({"id": re.sub(r"\s+", "", m.group(1)).upper(), "text": m.group(2).strip(), "explicit": True})
        else:
            crit.append({"id": None, "text": line, "explicit": False})
    by_hash = {p["ac_hash"]: p["ac_id"] for p in previous}
    taken = {c["id"] for c in crit if c["id"]}
    for c in crit:
        if not c["id"] and by_hash.get(_hash(c["text"])) and by_hash[_hash(c["text"])] not in taken:
            c["id"] = by_hash[_hash(c["text"])]
            taken.add(c["id"])
    # An edited criterion keeps the id of the previous criterion whose text it most resembles.
    freed = {p["ac_id"]: p.get("ac_text") or "" for p in previous if p["ac_id"] not in taken}
    for c in crit:
        if c["id"] or not freed:
            continue
        best = max(freed, key=lambda k: difflib.SequenceMatcher(None, freed[k].lower(), c["text"].lower()).ratio())
        if difflib.SequenceMatcher(None, freed[best].lower(), c["text"].lower()).ratio() >= 0.6:
            c["id"] = best
            taken.add(best)
            freed.pop(best)
    n = 1
    for c in crit:
        while not c["id"]:
            cand = f"AC-{n:02d}"
            n += 1
            if cand not in taken:
                c["id"] = cand
                taken.add(cand)
    for c in crit:
        c["hash"] = _hash(c["text"])
    return crit


def similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def titled(case_title: str, type_name: str) -> str:
    t = re.sub(rf"^\s*{re.escape(type_name)}\s*[-:–]\s*", "", case_title.strip(), flags=re.I)
    return f"{type_name} - {t}"


def validate(case_set: models.SuiteCaseSet, criteria: list[dict[str, Any]], analysis: models.SuiteAnalysis,
             ttype: dict[str, Any], existing: list[dict[str, Any]]) -> dict[str, Any]:
    """Explicit validation rules; returns issues per case and for the whole set. Fixes only what is safe to fix
    (title prefix, unknown ids dropped); everything else is reported."""
    known = {c["id"] for c in criteria}
    conditions = {cond.id: a.ac_id for a in analysis.criteria for cond in a.conditions}
    per_case: dict[str, list[dict[str, str]]] = {}
    for case in case_set.test_cases:
        issues: list[dict[str, str]] = []
        case.title = titled(case.title, ttype["name"])
        bad = [a for a in case.ac_ids if a not in known]
        case.ac_ids = [a for a in dict.fromkeys(case.ac_ids) if a in known]
        if bad:
            issues.append({"rule": "SOURCE_LINK", "level": "warning",
                           "message": f"Unknown criterion ids removed: {', '.join(bad)}"})
        for cid in list(case.condition_ids):
            if cid in conditions and conditions[cid] not in case.ac_ids:
                case.ac_ids.append(conditions[cid])
        case.condition_ids = [c for c in dict.fromkeys(case.condition_ids) if c in conditions]
        if not case.ac_ids:
            issues.append({"rule": "SOURCE_LINK", "level": "error",
                           "message": "Not linked to any acceptance criterion of this user story"})
        if len(case.steps) < 2 and ttype["key"] not in ("performance",):
            issues.append({"rule": "STEP_COUNT", "level": "warning",
                           "message": "Only one step: break the case into the actions a tester performs"})
        for n, step in enumerate(case.steps, start=1):
            if not step.action.strip():
                issues.append({"rule": "STEP_ACTION", "level": "error", "message": f"Step {n} has no action"})
            elif _SUMMARY_ACTION.search(step.action):
                issues.append({"rule": "STEP_ACTION", "level": "warning",
                               "message": f"Step {n} summarises a whole flow ('{step.action}'): name the page, field "
                                          "or button and the value used"})
            if not step.expected.strip():
                issues.append({"rule": "EXPECTED_RESULT", "level": "error", "message": f"Step {n} has no expected result"})
            elif _VAGUE.search(step.expected):
                issues.append({"rule": "EXPECTED_RESULT", "level": "warning",
                               "message": f"Step {n} expected result is vague: '{step.expected}'"})
        text = " ".join(s.action for s in case.steps)
        if case.scenario != "negative" and _CHANGES_DATA.search(text) and not _CLEANUP.search(text) \
                and ttype["key"] not in ("smoke", "performance"):
            issues.append({"rule": "CLEANUP", "level": "warning",
                           "message": "Changes data but has no cleanup or restoration step"})
        if ttype.get("needs_thresholds"):
            source = " ".join(c["text"] for c in criteria if c["id"] in case.ac_ids)
            missing = (ttype["key"] == "performance" and not _NUMBER.search(source)) or \
                      (ttype["key"] == "security" and not _POLICY.search(source))
            if missing:
                gap = ("No performance target is stated in the linked criteria; pass/fail cannot be decided until a "
                       "target is agreed." if ttype["key"] == "performance" else
                       "No security policy is stated in the linked criteria; pass/fail depends on the policy to be "
                       "confirmed.")
                if gap not in case.gaps:
                    case.gaps.append(gap)
                issues.append({"rule": "THRESHOLD", "level": "info", "message": gap})
        per_case[case.ref] = issues
    duplicates = []
    cases = case_set.test_cases
    for i, a in enumerate(cases):
        for b in cases[i + 1:]:
            if similar(a.title, b.title) >= 0.88 or (
                    set(a.ac_ids) == set(b.ac_ids) and [s.action.lower() for s in a.steps] == [s.action.lower() for s in b.steps]):
                duplicates.append({"ref": b.ref, "duplicate_of": a.ref, "kind": "generated"})
                per_case[b.ref].append({"rule": "DUPLICATE", "level": "warning",
                                        "message": f"Substantially overlaps {a.ref}"})
        for e in existing:
            score = similar(a.title, e.get("title") or "")
            if score >= 0.8:
                duplicates.append({"ref": a.ref, "duplicate_of": e["id"], "kind": "existing", "similarity": round(score, 2)})
                per_case[a.ref].append({"rule": "DUPLICATE", "level": "warning",
                                        "message": f"Overlaps existing test case #{e['id']} ({e.get('title')}); "
                                                   "reuse it instead of creating a duplicate"})
    return {"per_case": per_case, "duplicates": duplicates,
            "errors": sum(1 for v in per_case.values() for i in v if i["level"] == "error"),
            "warnings": sum(1 for v in per_case.values() for i in v if i["level"] == "warning")}


def coverage(criteria: list[dict[str, Any]], analysis: models.SuiteAnalysis, case_set: models.SuiteCaseSet,
             ttype: dict[str, Any]) -> list[dict[str, Any]]:
    """Requirement coverage per criterion, judged on its individual conditions (not on execution results)."""
    by_ac = {a.ac_id: a for a in analysis.criteria}
    na = {n.ac_id: n.reason for n in case_set.not_applicable}
    questions: dict[str, list[str]] = {}
    for q in case_set.clarifications:
        if q.ac_id:
            questions.setdefault(q.ac_id, []).append(q.question)
    rows = []
    for c in criteria:
        a = by_ac.get(c["id"])
        conds = [{"id": x.id, "text": x.text} for x in (a.conditions if a else [])] or \
                [{"id": f"{c['id']}.1", "text": c["text"]}]
        linked = [t for t in case_set.test_cases if c["id"] in t.ac_ids]
        covered: set[str] = set()
        for t in linked:
            ids = [x for x in t.condition_ids if x.startswith(c["id"] + ".")]
            covered.update(ids)
            if not ids and len(conds) == 1:
                covered.add(conds[0]["id"])
            elif not ids:  # no condition ids given: a condition counts when the case's steps clearly exercise it
                text = keywords(" ".join([t.title, *(f"{s.action} {s.expected}" for s in t.steps)]))
                covered.update(x["id"] for x in conds if overlap(text, x["text"]) >= 0.6)
        missing = [x for x in conds if x["id"] not in covered]
        clar = ([a.clarification] if a and a.clarification else []) + questions.get(c["id"], [])
        reason = None
        if not linked and (c["id"] in na or (a and not a.applicable)):
            status, reason = "Not Applicable", na.get(c["id"]) or (a.not_applicable_reason if a else None)
        elif clar:  # linked cases cannot be judged complete while the criterion itself is unclear
            status = "Needs Clarification"
        elif not linked:
            status = "Not Covered"
        elif missing:
            status = "Partially Covered"
        else:
            status = "Covered"
        rows.append({
            "ac_id": c["id"], "text": c["text"], "testing_type": ttype["name"],
            "conditions": conds, "covered_conditions": sorted(covered),
            "test_cases": [t.ref for t in linked], "status": status,
            "missing": [f"{x['id']}: {x['text']}" for x in missing] if status != "Not Applicable" else [],
            "reason": reason, "clarifications": clar,
        })
    return rows


def case_tags(type_name: str, story_id: Any, ac_ids: list[str]) -> str:
    """TFS tags: the testing type (e.g. 'Functional Testing') and the user story (e.g. 'US118') as in the
    project's existing test cases, then the criterion ids."""
    return "; ".join(dict.fromkeys(["AI Generated", type_name, f"US{story_id}", *ac_ids]))


def case_summary_html(case: dict[str, Any], story: dict[str, Any], criteria: list[dict[str, Any]],
                      suite: dict[str, Any], meta: dict[str, Any]) -> str:
    texts = {c["id"]: c["text"] for c in criteria}
    e = html.escape
    li = lambda items: "<ul>" + "".join(f"<li>{e(str(x))}</li>" for x in items) + "</ul>"  # noqa: E731
    parts = [
        f"<p><strong>User Story:</strong> US{e(str(story['id']))} {e(story['title'])}</p>",
        f"<p><strong>Testing type / suite:</strong> {e(suite['testing_type_name'])} / {e(suite.get('name') or '')}</p>",
        "<p><strong>Acceptance criteria:</strong></p>"
        + li(f"{a}: {texts.get(a, '')}" for a in case["ac_ids"]),
    ]
    if case.get("objective"):
        parts.append(f"<p><strong>Objective:</strong> {e(case['objective'])}</p>")
    if case.get("preconditions"):
        parts.append(f"<p><strong>Precondition:</strong> {e(case['preconditions'])}</p>")
    if case.get("dependencies"):
        parts.append("<p><strong>Dependencies:</strong></p>" + li(case["dependencies"]))
    if case.get("test_data"):
        parts.append("<p><strong>Test data:</strong></p>" + li(case["test_data"]))
    parts.append(f"<p><strong>Priority / risk:</strong> P{case['priority']} / {e(case['risk'])}"
                 f"{(' - ' + e(case['risk_rationale'])) if case.get('risk_rationale') else ''}</p>")
    parts.append(f"<p><strong>Scenario:</strong> {e(case['scenario'])} · <strong>Automation:</strong> "
                 f"{e(case['automation'])}{(' - ' + e(case['automation_reason'])) if case.get('automation_reason') else ''}</p>")
    if case.get("gaps"):
        parts.append("<p><strong>Gaps / assumptions to review:</strong></p>" + li(case["gaps"]))
    parts.append(f"<p><em>Generated by AI Agentic Test Agent Enterprise ({e(meta['agent_version'])}, prompt "
                 f"{e(meta['prompt_version'])}, model {e(meta['model'].get('model') or 'unknown')}) from User Story "
                 f"#{e(str(story['id']))} rev {e(str(meta['requirement_revision'].get(str(story['id']), {}).get('rev')))}."
                 " Acceptance-criterion links are kept by the application; TFS links this test case to the user story."
                 "</em></p>")
    return "".join(parts)


class SuiteCaseService:
    def __init__(self, design: DesignService) -> None:
        self.design = design
        self.db = design.db
        self.tfs = design.tfs
        self.ai = design.ai
        self.runs = design.runs

    def project(self) -> str:
        return self.tfs.profile()["project"]

    # ---- suites and their testing type ---------------------------------------------------------------

    def set_suite_type(self, plan_id: int, suite_id: int, key: str) -> None:
        testing_types.get(key)
        self.db.execute("INSERT OR REPLACE INTO suite_types (project, plan_id, suite_id, testing_type, updated_at) "
                        "VALUES (?,?,?,?,?)", (self.project(), int(plan_id), int(suite_id), key, now_iso()))

    def forget_suite(self, suite_id: int) -> None:
        self.db.execute("DELETE FROM suite_types WHERE project = ? AND suite_id = ?", (self.project(), int(suite_id)))

    def forget_plan(self, plan_id: int) -> None:
        self.db.execute("DELETE FROM suite_types WHERE project = ? AND plan_id = ?", (self.project(), int(plan_id)))

    def suites(self, plan_id: int) -> list[dict[str, Any]]:
        stored = {r["suite_id"]: r["testing_type"] for r in self.db.query(
            "SELECT suite_id, testing_type FROM suite_types WHERE project = ? AND plan_id = ?",
            (self.project(), int(plan_id)))}
        out = []
        for s in self.tfs.test_suites(plan_id):
            key = stored.get(s["id"])
            t = testing_types.BY_KEY.get(key) if key else testing_types.from_suite_name(s.get("name"))
            out.append({**s, "testing_type": t["key"] if t else None, "testing_type_name": t["name"] if t else None,
                        "testing_type_source": "saved" if key else ("name" if t else None)})
        return out

    def create_suites(self, plan_id: int, keys: list[str], parent_suite_id: int | None = None,
                      prefix: str | None = None) -> list[dict[str, Any]]:
        if not keys:
            raise QAError("TESTING_TYPE_REQUIRED", "Check at least one testing type.")
        types = [testing_types.get(k) for k in dict.fromkeys(keys)]
        names_ = [f"{prefix.strip()} - {t['name']}" if prefix and prefix.strip() else t["name"] for t in types]
        if parent_suite_id is None:
            made = self.tfs.ensure_suites(plan_id, names_)
        else:
            existing = {(s.get("name") or "").strip().lower(): s for s in self.tfs.test_suites(plan_id)
                        if s.get("parent_id") == parent_suite_id}
            made = []
            for n in names_:
                if n.lower() in existing:
                    made.append({"id": existing[n.lower()]["id"], "name": n, "created": False})
                else:
                    c = self.tfs._with_client(lambda cl, n=n: cl.create_test_suite(plan_id, parent_suite_id, n))
                    made.append({"id": c["id"], "name": c.get("name") or n, "created": True})
            self.tfs.invalidate()
        for t, s in zip(types, made):
            self.set_suite_type(plan_id, s["id"], t["key"])
            s["testing_type"], s["testing_type_name"] = t["key"], t["name"]
        return made

    def suite_info(self, plan_id: int, suite_id: int, override: str | None = None) -> dict[str, Any]:
        suite = next((s for s in self.suites(plan_id) if int(s["id"]) == int(suite_id)), None)
        if suite is None:
            raise QAError("SUITE_NOT_FOUND", f"Test suite {suite_id} is not in test plan {plan_id}.", status=404)
        key = override or suite["testing_type"]
        if not key:
            raise QAError("TESTING_TYPE_REQUIRED", f"Suite '{suite['name']}' has no testing type. Set it on the Test "
                                                   "Suites page or choose one here.")
        t = testing_types.get(key)
        return {**suite, "plan_id": plan_id, "testing_type": t["key"], "testing_type_name": t["name"]}

    # ---- sprint -> user stories ------------------------------------------------------------------------

    def sprint_stories(self, iteration: str) -> list[dict[str, Any]]:
        if not (iteration or "").strip():
            raise QAError("SPRINT_REQUIRED", "Choose a sprint.")
        items = self.tfs.query(category="requirement", iteration=iteration, top=500)["items"]
        counts: dict[str, int] = {}
        for r in self.db.query("SELECT user_story_id, COUNT(DISTINCT tfs_test_case_id) AS n FROM ac_trace "
                               "WHERE project = ? GROUP BY user_story_id", (self.project(),)):
            counts[r["user_story_id"]] = r["n"]
        return [{**i, "traced_test_cases": counts.get(str(i["id"]), 0)} for i in items]

    # ---- traceability and change impact --------------------------------------------------------------

    def _trace(self, story_id: Any) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM ac_trace WHERE project = ? AND user_story_id = ? ORDER BY id",
                             (self.project(), str(story_id)))

    def _previous_criteria(self, story_id: Any) -> list[dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        for r in self._trace(story_id):
            seen.setdefault(r["ac_id"], {"ac_id": r["ac_id"], "ac_hash": r["ac_hash"], "ac_text": r["ac_text"]})
        for g in self.db.query("SELECT result FROM case_generations WHERE project = ? ORDER BY created_at",
                               (self.project(),)):
            for s in loads(g["result"]).get("stories", []):
                if str(s.get("story", {}).get("id")) == str(story_id):
                    for c in s.get("criteria", []):
                        seen.setdefault(c["id"], {"ac_id": c["id"], "ac_hash": c["hash"], "ac_text": c["text"]})
        return list(seen.values())

    def read_story(self, story_id: int) -> dict[str, Any]:
        item = self.tfs.detail(story_id)
        lines = criteria_lines(item.get("acceptance_criteria"))
        details: dict[str, str] = {}
        for title, detail in linked_criteria(item):
            if title not in lines:
                lines.append(title)
            if detail:
                details[title] = detail
        criteria = assign_ids(lines, self._previous_criteria(story_id))
        # 23.3.32: a criterion kept as its own work item brings its description and detail. The id and change
        # tracking stay on the title, so test cases made before this version are not reported as out of date.
        for c in criteria:
            if details.get(c["text"]):
                c["detail"] = details[c["text"]]
        return {
            "story": {"id": item["id"], "title": item["title"], "state": item["state"], "rev": item.get("rev"),
                      "iteration": item.get("iteration_path"), "area_path": item.get("area_path"),
                      "description": html_to_text(item.get("description")) or ""},
            "criteria": criteria,
            "existing": [{"id": t["id"], "title": t["title"], "state": t.get("state")}
                         for t in item["traceability"]["test_cases"]],
        }

    def impact(self, story_id: Any, criteria: list[dict[str, Any]], *, mark: bool = True) -> list[dict[str, Any]]:
        """Test cases whose source criterion changed or was removed since they were linked."""
        current = {c["id"]: c for c in criteria}
        out = []
        for r in self._trace(story_id):
            now_c = current.get(r["ac_id"])
            if now_c and now_c["hash"] == r["ac_hash"]:
                continue
            reason = (f"{r['ac_id']} changed: was '{r['ac_text']}', now '{now_c['text']}'" if now_c
                      else f"{r['ac_id']} was removed from the user story (was '{r['ac_text']}')")
            out.append({"tfs_test_case_id": r["tfs_test_case_id"], "title": r["test_case_title"], "ac_id": r["ac_id"],
                        "testing_type": r["testing_type"], "reason": reason})
            if mark and (r["status"] != "review" or r["review_reason"] != reason):
                self.db.execute("UPDATE ac_trace SET status = 'review', review_reason = ?, updated_at = ? WHERE id = ?",
                                (reason, now_iso(), r["id"]))
        return out

    def case_links(self, story_id: Any, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Criterion links of every test case of the story. Links stored when this application published the case
        come first. For test cases made elsewhere (by hand, or by an earlier version) the criterion ids written in
        the case's tags, title or Summary are used; otherwise the criterion whose wording the case's title and steps
        match best, marked 'inferred'. Cases that match no criterion are returned as unmapped."""
        data = data or self.read_story(int(story_id))
        criteria = data["criteria"]
        by_key = {ac_key(c["id"]): c["id"] for c in criteria}
        links = [{"ac_id": r["ac_id"], "tfs_test_case_id": int(r["tfs_test_case_id"]), "title": r["test_case_title"],
                  "testing_type": r["testing_type"], "status": r["status"], "review_reason": r["review_reason"],
                  "conditions": loads(r["condition_ids"]) if r["condition_ids"] else [], "source": "stored"}
                 for r in self._trace(story_id)]
        traced = {x["tfs_test_case_id"] for x in links}
        unmapped = []
        for e in data["existing"]:
            if int(e["id"]) in traced:
                continue
            try:
                item = self.tfs.detail(int(e["id"]))
            except QAError:
                continue
            tags = item.get("tags") or ""
            ttype = next((t for t in (testing_types.from_suite_name(x) for x in [*tags.split(";"), item["title"]]) if t),
                         None)
            text = f"{tags} {item['title']} {html_to_text(item.get('description'))}"
            ids = list(dict.fromkeys(by_key[ac_key(m)] for m in _AC_REF.findall(text) if ac_key(m) in by_key))
            source = "tagged"
            if not ids:
                steps = parse_tfs_steps(item.get("steps"))
                words = keywords(" ".join([item["title"], *(f"{x['action']} {x['expected']}" for x in steps)]))
                scored = sorted(((overlap(words, c["text"]), len(words & keywords(c["text"])), c["id"]) for c in criteria),
                                reverse=True)
                if scored and scored[0][0] >= 0.5:
                    ids = [cid for score, _, cid in scored[:2] if score >= max(0.5, scored[0][0] - 0.05)]
                source = "inferred"
            if not ids:
                unmapped.append({"tfs_test_case_id": int(e["id"]), "title": item["title"]})
                continue
            for ac in ids:
                links.append({"ac_id": ac, "tfs_test_case_id": int(e["id"]), "title": item["title"],
                              "testing_type": ttype["key"] if ttype else None, "status": "current", "review_reason": None,
                              "conditions": [], "source": source})
        return {"links": links, "unmapped": unmapped}

    def traceability(self, story_id: int) -> dict[str, Any]:
        data = self.read_story(story_id)
        impact = self.impact(story_id, data["criteria"])
        found = self.case_links(story_id, data)
        matrix = []
        for c in data["criteria"]:
            links = [r for r in found["links"] if r["ac_id"] == c["id"]]
            by_type: dict[str, list[dict[str, Any]]] = {}
            for r in links:
                name = testing_types.BY_KEY.get(r["testing_type"] or "", {}).get("name", r["testing_type"] or "Not set")
                by_type.setdefault(name, []).append(
                    {"id": r["tfs_test_case_id"], "title": r["title"], "status": r["status"], "source": r["source"],
                     "conditions": r["conditions"], "review_reason": r["review_reason"]})
            matrix.append({"ac_id": c["id"], "text": c["text"], "by_testing_type": by_type,
                           "status": "Linked" if links else "No linked test cases"})
        return {"story": data["story"], "criteria": data["criteria"], "matrix": matrix, "impact": impact,
                "unmapped": found["unmapped"],
                "note": "Coverage shows which test cases are linked to each criterion; it is not an execution result. "
                        "Criterion-level links are kept by this application (TFS links test cases to the user story). "
                        "For test cases created elsewhere the criterion is read from the case's tags or Summary, or "
                        "inferred from its title and steps (marked 'inferred')."}

    def forget_case(self, tfs_test_case_id: int) -> None:
        self.db.execute("DELETE FROM ac_trace WHERE project = ? AND tfs_test_case_id = ?",
                        (self.project(), int(tfs_test_case_id)))

    # ---- generation ----------------------------------------------------------------------------------

    def _meta(self, stories: list[dict[str, Any]]) -> dict[str, Any]:
        cfg = self.ai.config()
        return {
            "agent": self.design.case_design.name, "agent_version": AGENT_VERSION, "prompt_version": PROMPT_VERSION,
            "model": {"mode": cfg["mode"], "label": cfg["label"], "model": cfg["model"], "base_url": cfg["base_url"],
                      "temperature": cfg["temperature"], "max_tokens": cfg["max_tokens"]},
            "requirement_revision": {str(s["story"]["id"]): {"rev": s["story"].get("rev"),
                                                              "criteria_hash": _hash("|".join(c["hash"] for c in s["criteria"]))}
                                     for s in stories},
            "generated_at": now_iso(),
        }

    def _call_timeout(self) -> float:
        cfg = self.ai.config()
        return max(cfg["timeout_seconds"], cfg.get("generation_timeout_seconds") or 600)

    def _context_window(self) -> int:
        try:
            return int(self.ai.context_window() or 0)
        except Exception:  # noqa: BLE001 - a missing value only means "unknown"
            return 0

    def _per_call(self) -> int:
        configured = (self.ai.settings.section("design") or {}).get("criteria_per_call")
        if configured:
            return int(configured)
        n_ctx = self._context_window()
        # A small context (llama-server's default -c 4096, or -c split between -np slots) holds one criterion's cases.
        return 1 if n_ctx and n_ctx < 8192 else 2

    def _story_context(self, data: dict[str, Any], crit: list[dict[str, Any]], analysis: models.SuiteAnalysis,
                       ttype: dict[str, Any], level: int) -> str:
        """The user prompt for a few criteria. Level 0 is the full context with long parts capped, 1 is compact and
        2 is minimal (the criteria and their conditions only), for a model with a small context window."""
        desc_max, others_max, existing_max, line_max = _CONTEXT_LEVELS[level]
        s = data["story"]
        ids = {c["id"] for c in crit}
        conds = "\n".join(f"{x.id} ({a.ac_id}): {x.text}" for a in analysis.criteria if a.ac_id in ids for x in a.conditions)
        existing = data["existing"][:existing_max]
        existing_txt = "\n".join(f"#{e['id']} {_cut(e['title'], line_max)}" for e in existing) or "(none)"
        if len(data["existing"]) > len(existing):
            existing_txt += f"\n(and {len(data['existing']) - len(existing)} more)"
        every = data["criteria"][:others_max]
        # 23.3.11: everything that is the same for every call of this story comes first, the criteria of this call
        # last. llama-server keeps what it has read of the previous request, so on a slow CPU it reads only the
        # changed end of the prompt (seconds) instead of the whole prompt again (minutes).
        return (f"User story US{s['id']}: {s['title']}\nState: {s['state']}; Iteration: {s['iteration']}\n\n"
                f"Description:\n{_cut(s['description'] or '(none)', desc_max)}\n\n"
                + ("All acceptance criteria of the story (context):\n"
                   + "\n".join(f"- {c['id']}: {_cut(c['text'], line_max)}" for c in every) + "\n\n" if every else "")
                + f"Selected suite testing type: {ttype['name']}\n\n"
                + (f"Existing test cases linked to this story:\n{existing_txt}" if existing_max else
                   f"Existing test cases linked to this story: {len(data['existing'])} (titles left out to fit the "
                   "model's context)")
                + "\n\nWrite test cases now only for these acceptance criteria:\n"
                + "\n".join(f"{c['id']}: {c['text']}" + _detail_text(c, desc_max) for c in crit)
                + f"\n\nConditions:\n{conds}")

    def _design_chunk(self, data: dict[str, Any], crit: list[dict[str, Any]], analysis: models.SuiteAnalysis,
                      ttype: dict[str, Any], budget: int, level: int = 0) -> tuple[models.SuiteCaseSet, str]:
        """One AI call for a few criteria: a small prompt and a short answer, so a local model answers in time and
        prompt + answer fit the model's context window (otherwise the server answers HTTP 400)."""
        n_ctx = self._context_window()
        system_tokens = self.ai.estimate_tokens(CASES_PROMPT) + _SCHEMA_TOKENS
        while True:
            ctx = self._story_context(data, crit, analysis, ttype, level)
            room = n_ctx - system_tokens - self.ai.estimate_tokens(ctx) - 64 if n_ctx else 0
            if not n_ctx or room >= _CASE_TOKENS * budget or level >= 2:
                break
            level += 1
        if n_ctx:
            budget = max(1, min(budget, room // _CASE_TOKENS))
        # The number of cases goes at the end of the request, so the instructions stay the same in every call.
        ctx += f"\n\nGenerate at most {budget} test cases."
        return self._ask(CASES_PROMPT.format(type=ttype["name"], focus=ttype["focus"],
                                             max_cases="the number given at the end of the request"),
                         ctx, budget, max_tokens=min(max(1400 * len(crit), 600 + _CASE_TOKENS * budget), 4096),
                         grammar=self._grammar(crit, analysis, ttype, budget)), ctx

    @staticmethod
    def _grammar(crit: list[dict[str, Any]], analysis: models.SuiteAnalysis, ttype: dict[str, Any],
                 budget: int) -> dict[str, Any]:
        """The answer schema of one call: only the criterion and condition ids of these criteria."""
        ids = [c["id"] for c in crit]
        conds = [x.id for a in analysis.criteria if a.ac_id in ids for x in a.conditions]
        return case_set_schema(budget, ids, conds, min_steps=1 if ttype["key"] == "performance" else 2)

    def _ask(self, system: str, user: str, budget: int, *, max_tokens: int, grammar: dict[str, Any] | None = None
             ) -> models.SuiteCaseSet:
        """23.15.1: one test case call the way the AI Test Design page makes it: the JSON schema is sent to the AI
        server as a grammar (llama-server), and the answer is read leniently (JSON repair, common shapes, each case
        on its own, the complete cases of an answer that was cut off). One more call, from the start, when nothing
        usable came back; only then the call fails."""
        schema = json.dumps(_compact_schema(models.SuiteCaseSet.model_json_schema()), separators=(",", ":"))
        grammar = grammar or case_set_schema(budget)
        messages = [{"role": "system", "content": f"{system}\n\nReply with one JSON object only (no prose, no "
                     f"markdown), matching this JSON schema; each step is an object with action and expected:\n{schema}"},
                    {"role": "user", "content": user}]
        problems: list[str] = []
        finish = ""
        reply = ""
        for attempt in (1, 2):
            reply, finish = self.ai.chat_result(messages, json_mode=True, max_tokens=max_tokens,
                                                timeout=self._call_timeout(), schema=grammar)
            try:
                case_set, problems = case_set_from_answer(parse_lenient(reply))
            except ValueError as exc:
                case_set, problems = models.SuiteCaseSet(), [str(exc)]
            if finish == "length" and case_set.test_cases:
                # Cut off: the last case may be missing steps or fields, so only the cases before it are kept.
                case_set.test_cases.pop()
                problems.append("the last test case was cut off at the answer limit")
            if case_set.test_cases or case_set.not_applicable or case_set.clarifications:
                if problems:
                    log.info(f"Test case answer used with {len(problems)} part(s) left out: {'; '.join(problems)[:300]}",
                             extra={"operation": "design.suite_cases"})
                return case_set
            if finish == "length":
                # Cut off before even one complete case: a shorter request is the caller's next step.
                raise QAError("AI_OUTPUT_TRUNCATED", f"The {self.ai.label()} answer was cut off before it was "
                              "complete (answer limit or context window reached).", status=502,
                              details=reply[:300])
            if attempt == 1:
                log.info(f"Test case answer not usable ({'; '.join(problems)[:300]}); asking once more",
                         extra={"operation": "design.suite_cases"})
                note = ("Your previous reply could not be used (" + "; ".join(problems)[:300] + "). Reply again with "
                        "only the JSON object: {\"test_cases\":[{\"ref\":\"TC1\",\"title\":\"...\",\"ac_ids\":"
                        "[\"...\"],\"steps\":[{\"action\":\"...\",\"expected\":\"...\"}]}]}")
                messages = [messages[0], {"role": "user", "content": f"{user}\n\nImportant: {note}"}]
        raise QAError("AI_OUTPUT_INVALID", f"The {self.ai.label()} did not return valid structured output.",
                      status=502, details=("; ".join(problems) + " | answer: " + reply[:300])[:500])

    def _review_chunk(self, ctx: str, case_set: models.SuiteCaseSet, issues: list[str],
                      ttype: dict[str, Any], grammar: dict[str, Any] | None = None, budget: int | None = None
                      ) -> models.SuiteCaseSet:
        n = budget or max(1, len(case_set.test_cases))
        return self._ask(
            REVIEW_PROMPT.format(type=ttype["name"]),
            ctx + "\n\nTest cases:\n" + case_set.model_dump_json(exclude_none=True) + "\n\nIssues:\n"
            + "\n".join(issues), n, max_tokens=min(1400 * n, 4096), grammar=grammar)

    def _chunk(self, story_id: Any, data: dict[str, Any], crit: list[dict[str, Any]], analysis: models.SuiteAnalysis,
               ttype: dict[str, Any], per_ac: int, act: Any, label: str,
               thorough: bool = False, level: int = 0) -> tuple[models.SuiteCaseSet, bool]:
        """Generate, validate and refine the cases of a few criteria. The review call (as slow as the first one on a
        local model) runs for errors and uncovered criteria; warnings alone only trigger it in a thorough review."""
        budget = per_ac * len(crit)
        act.progress(None, f"US{story_id}: writing {ttype['name']} test cases for {label}")
        case_set, ctx = self._design_chunk(data, crit, analysis, ttype, budget, level)
        case_set.test_cases = case_set.test_cases[:budget]
        sub = analysis.model_copy(update={"criteria": [a for a in analysis.criteria if a.ac_id in {c["id"] for c in crit}]})
        check = validate(case_set, crit, sub, ttype, data["existing"])
        matrix = coverage(crit, sub, case_set, ttype)
        found = [i for lst in check["per_case"].values() for i in lst if i["level"] in ("error", "warning")]
        issues = [f"{ref}: {i['message']}" for ref, lst in check["per_case"].items() for i in lst
                  if i["level"] in ("error", "warning")]
        gaps = [f"{r['ac_id']} is {r['status']}: missing {', '.join(r['missing']) or 'all conditions'}"
                for r in matrix if r["status"] in ("Not Covered", "Partially Covered")]
        issues += gaps
        if not issues or not (thorough or gaps or any(i["level"] == "error" or i["rule"] in _REVIEW_RULES for i in found)):
            return case_set, False
        # 23.15.1 speed: only the cases the rules flagged go to the reviewer (plus room for cases that cover what is
        # missing); the cases that passed every rule are kept as written. The answer, and so the wait on a local
        # model, is as long as the flagged part only, and correct cases are never rewritten for the worse.
        reviewed = thorough or bool(gaps) or any(i["level"] == "error" or i["rule"] in _REVIEW_RULES for i in found)
        flagged = {ref for ref, lst in check["per_case"].items()
                   if any(i["level"] == "error" or i["rule"] in _REVIEW_RULES or (thorough and i["level"] == "warning")
                          for i in lst)}
        keep = [c for c in case_set.test_cases if c.ref not in flagged]
        send = [c for c in case_set.test_cases if c.ref in flagged]
        room = budget - len(keep)
        if not reviewed or room <= 0 or (not send and not gaps):
            keep, send, room = [], list(case_set.test_cases), budget
        part = case_set.model_copy(update={"test_cases": send})
        part_issues = [i for i in issues if not any(i.startswith(f"{c.ref}: ") for c in keep)]
        act.progress(None, f"US{story_id}: reviewing {label} ({len(part_issues)} issues found by the rules"
                     + (f"; {len(keep)} correct cases kept as written" if keep else "") + ")")
        try:
            refined = self._review_chunk(ctx, part, part_issues, ttype,
                                         grammar=self._grammar(crit, analysis, ttype, room), budget=room)
        except QAError as exc:
            log.info(f"Refinement skipped: {exc.message}", extra={"operation": "design.suite_cases"})
            return case_set, False
        if not refined.test_cases and send:
            return case_set, False
        # The reviewed cases take the places of the cases they replace, in the original order; new cases follow.
        fixed = iter(refined.test_cases[:room])
        merged = [c if c.ref not in flagged or not keep else next(fixed, None) for c in case_set.test_cases] if keep \
            else []
        refined.test_cases = ([c for c in merged if c is not None] + list(fixed))[:budget]
        refined.not_applicable = refined.not_applicable or case_set.not_applicable
        refined.clarifications = refined.clarifications or case_set.clarifications
        if validate(refined.model_copy(deep=True), crit, sub, ttype, data["existing"])["errors"] > check["errors"]:
            return case_set, False
        return refined, True

    def generate_story(self, story_id: int, suite: dict[str, Any], *, max_cases: int | None = None, run_id: str,
                       act: Any, cases_per_criterion: int = 2, thorough_review: bool = False) -> dict[str, Any]:
        ttype = testing_types.get(suite["testing_type"])
        data = self.read_story(story_id)
        impact = self.impact(story_id, data["criteria"])
        if not data["criteria"]:
            return {**data, "testing_type": ttype["key"], "analysis": models.SuiteAnalysis().model_dump(),
                    "test_cases": [], "not_applicable": [], "clarifications": [
                        {"ac_id": None, "question": "This user story has no acceptance criteria; add them before "
                                                     "generating test cases."}],
                    "coverage": [], "validation": {"per_case": {}, "duplicates": [], "errors": 0, "warnings": 0},
                    "impact": impact, "limitations": [], "refined": False, "notes": []}
        analysis = decompose(data["criteria"])
        notes: list[str] = []
        merged = models.SuiteCaseSet()
        refined_any = False
        failed: list[dict[str, Any]] = []
        groups = chunks(data["criteria"], self._per_call())

        # 23.3.9: as many AI calls at a time as the AI server has slots (a CPU writes two answers almost as fast as
        # one). Results are put together in criterion order, whatever order the calls finish in.
        workers = max(1, int(self.ai.parallel_requests() if hasattr(self.ai, "parallel_requests") else 1))
        n_ctx = self._context_window()
        act.progress(None, f"US{story_id}: {len(data['criteria'])} acceptance criteria, {len(groups)} AI calls"
                     + (f", {workers} at a time" if workers > 1 else "")
                     + (f" (AI context {n_ctx} tokens per call)" if n_ctx else ""))
        shared_retry: set[tuple[int, ...]] = set()
        pending: deque[tuple[tuple[int, ...], list[dict[str, Any]], str, int, int]] = deque(
            ((n,), g, f"{g[0]['id']}" + (f" to {g[-1]['id']}" if len(g) > 1 else ""), cases_per_criterion, 0)
            for n, g in enumerate(groups))
        parts: dict[tuple[int, ...], models.SuiteCaseSet] = {}
        last_error: QAError | None = None
        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="tcgen")
        running: dict[Future[Any], tuple[tuple[int, ...], list[dict[str, Any]], str, int, int]] = {}
        try:
            while pending or running:
                workers = max(1, int(self.ai.parallel_requests() if hasattr(self.ai, "parallel_requests") else 1))
                while pending and len(running) < workers:
                    item = pending.popleft()
                    key, crit, label, per_ac, level = item
                    running[pool.submit(self._chunk, story_id, data, crit, analysis, ttype, per_ac, act, label,
                                        thorough_review, level)] = item
                done, _ = wait(list(running), return_when=FIRST_COMPLETED)
                for fut in sorted(done, key=lambda f: running[f][0]):
                    key, crit, label, per_ac, level = running.pop(fut)
                    try:
                        part, refined = fut.result()
                    except QAError as exc:
                        last_error = exc
                        log.info(f"US{story_id} {label}: {exc.error_code} {exc.message} {exc.details or ''}",
                                 extra={"operation": "design.suite_cases"})
                        if len(crit) > 1 and exc.error_code in _SPLIT_ERRORS:
                            # Too much for one answer or for the context window: retry these criteria one by one.
                            act.progress(None, f"US{story_id}: {label} was too large for one AI call ({exc.message}); "
                                         "retrying one criterion at a time")
                            pending.extendleft(reversed([(key + (j,), [c], c["id"], per_ac, level)
                                                         for j, c in enumerate(crit)]))
                            continue
                        if (exc.error_code == "AI_OUTPUT_TRUNCATED" and key not in shared_retry
                                and getattr(self.ai, "_shared_ctx_overflow", False)):
                            # Parallel slots shared one context and ran out: the same request, now one at a time.
                            shared_retry.add(key)
                            act.progress(None, f"US{story_id}: the AI server ran out of context with 2 calls at a "
                                         f"time; writing {label} again, one call at a time")
                            pending.appendleft((key, crit, label, per_ac, level))
                            continue
                        if exc.error_code in _SHRINK_ERRORS and level >= 2 and not parts:
                            # Even the shortest prompt for one criterion and one case does not fit: every other call
                            # would fail the same way, so stop now with what to change.
                            n_ctx = self._context_window()
                            raise QAError("AI_CONTEXT_EXCEEDED", f"US{story_id}: even one test case for {label} does not "
                                          f"fit the {self.ai.label()} model's context window"
                                          + (f" ({n_ctx} tokens)" if n_ctx else "") + ". Start the AI server with a "
                                          "larger context, e.g. llama-server -c 16384 (with -np N the context is shared "
                                          "between N slots), then generate again.", status=502,
                                          details=exc.message) from exc
                        if exc.error_code in _SHRINK_ERRORS and level < 2:
                            # One criterion still does not fit: retry it with a shorter prompt and fewer cases.
                            act.progress(None, f"US{story_id}: retrying {label} with a shorter prompt ({exc.message})")
                            pending.appendleft((key, crit, label, 1, level + 1))
                            continue
                        if exc.error_code in ("AI_UNREACHABLE", "AI_NOT_CONFIGURED", "AI_REQUEST_FAILED") and not parts:
                            raise
                        failed += crit
                        notes.append(f"{label}: no test cases were written ({exc.message}). Generate again for this "
                                     "story" + (", or raise the generation timeout under AI settings."
                                                if exc.error_code == "AI_TIMEOUT" else "."))
                        continue
                    refined_any = refined_any or refined
                    parts[key] = part
                    act.progress(None, f"US{story_id}: {label} done, {len(part.test_cases)} test cases")
        finally:
            # On an error the calls still running finish in the background; their answers are not used.
            pool.shutdown(wait=False, cancel_futures=True)
        for key in sorted(parts):
            part = parts[key]
            merged.not_applicable += part.not_applicable
            merged.clarifications += part.clarifications
            for case in part.test_cases:
                case.ref = f"TC{len(merged.test_cases) + 1}"
                merged.test_cases.append(case)
        if failed and len(failed) == len(data["criteria"]):
            code = last_error.error_code if last_error else "AI_TIMEOUT"
            raise QAError(code, f"No test cases could be generated for US{story_id}: " + " ".join(notes[-1:]),
                          status=504 if code == "AI_TIMEOUT" else 502, details=" ".join(notes)[:2000])
        if max_cases:
            merged.test_cases = merged.test_cases[:max_cases]
        check = validate(merged, data["criteria"], analysis, ttype, data["existing"])
        matrix = coverage(data["criteria"], analysis, merged, ttype)
        failed_ids = {c["id"] for c in failed}
        for row in matrix:
            if row["ac_id"] in failed_ids and not row["test_cases"]:
                row["reason"] = "Generation did not finish for this criterion; generate again."
        limitations = [ttype["needs_context"]] if ttype.get("needs_context") else []
        return {**data, "testing_type": ttype["key"], "analysis": analysis.model_dump(),
                "test_cases": [c.model_dump() for c in merged.test_cases],
                "not_applicable": [n.model_dump() for n in merged.not_applicable],
                "clarifications": [q.model_dump() for q in merged.clarifications],
                "coverage": matrix, "validation": check, "impact": impact, "limitations": limitations,
                "refined": refined_any, "notes": notes, "failed_criteria": sorted(failed_ids)}

    def run(self, plan_id: int, suite_id: int, story_ids: list[int], *, testing_type: str | None = None,
            max_cases: int | None = None, cases_per_criterion: int = 2, run_id: str | None = None,
            thorough_review: bool = False) -> dict[str, Any]:
        if not story_ids:
            raise QAError("STORY_REQUIRED", "Select at least one user story.")
        run_id = run_id or new_run_id("TCGEN")
        suite = self.suite_info(plan_id, suite_id, testing_type)
        if self.runs.get(run_id) is None:  # the API registers the run before it starts in the background
            self.runs.start(run_id, "design", f"{suite['testing_type_name']} test cases for {len(story_ids)} user "
                            "stories", user_story_id=str(story_ids[0]))
        result: dict[str, Any] = {"run_id": run_id, "plan_id": plan_id, "suite": suite, "stories": []}
        try:
            with self.design.case_design.activity(
                    f"Generating {suite['testing_type_name']} test cases for {len(story_ids)} user stories",
                    run_id=run_id) as act:
                act.event(names.TESTCASE_STARTED, "Suite-aware test case generation started")
                for n, sid in enumerate(story_ids):
                    act.progress(int(n * 100 / len(story_ids)), f"Reading User Story #{sid}")
                    result["stories"].append(self.generate_story(sid, suite, max_cases=max_cases, run_id=run_id,
                                                                 act=act, cases_per_criterion=cases_per_criterion,
                                                                 thorough_review=thorough_review))
                    self._save(result)  # finished stories survive a later failure
                total = sum(len(s["test_cases"]) for s in result["stories"])
                act.event(names.TESTCASE_COMPLETED, f"Test cases generated: {total}")
                act.complete(f"{suite['testing_type_name']}: {total} test cases for {len(story_ids)} user stories")
            result["meta"] = self._meta(result["stories"])
        except Exception as exc:
            result["error"] = exc.message if isinstance(exc, QAError) else str(exc)
            if result["stories"]:
                result["meta"] = self._meta(result["stories"])
            self._save(result)
            self.runs.finish(run_id, "FAILED", {"error": result["error"]})
            raise
        self._save(result)
        self.runs.finish(run_id, "PASSED", {"test_cases": sum(len(s["test_cases"]) for s in result["stories"])})
        return result

    def _save(self, result: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO case_generations (run_id, project, plan_id, suite_id, testing_type, story_ids,"
            " created_at, result) VALUES (?,?,?,?,?,?,?,?)",
            (result["run_id"], self.project(), result.get("plan_id"), (result.get("suite") or {}).get("id"),
             (result.get("suite") or {}).get("testing_type") or "", dumps([s["story"]["id"] for s in result["stories"]]),
             now_iso(), dumps(result)))

    def get(self, run_id: str) -> dict[str, Any]:
        row = self.db.query_one("SELECT result FROM case_generations WHERE run_id = ?", (run_id,))
        if not row:
            raise QAError("GENERATION_NOT_FOUND", f"No test case generation {run_id}.", status=404)
        return loads(row["result"])

    def history(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT run_id, plan_id, suite_id, testing_type, story_ids, created_at FROM case_generations "
                             "WHERE project = ? ORDER BY created_at DESC LIMIT ?", (self.project(), limit))
        for r in rows:
            r["story_ids"] = loads(r["story_ids"])
        return rows

    def edit_case(self, run_id: str, story_id: int, ref: str, case: dict[str, Any]) -> dict[str, Any]:
        """Save a reviewer's edit of one generated case before it is published (validated again)."""
        result = self.get(run_id)
        story = next((s for s in result["stories"] if int(s["story"]["id"]) == int(story_id)), None)
        if story is None:
            raise QAError("STORY_NOT_IN_RUN", f"User Story #{story_id} is not part of {run_id}.", status=404)
        idx = next((i for i, c in enumerate(story["test_cases"]) if c["ref"] == ref), None)
        if idx is None:
            raise QAError("CASE_NOT_FOUND", f"Test case {ref} is not in this generation.", status=404)
        edited = models.SuiteTestCase.model_validate({**story["test_cases"][idx], **case, "ref": ref})
        story["test_cases"][idx] = {**edited.model_dump(), "edited": True}
        ttype = testing_types.get(story["testing_type"])
        analysis = models.SuiteAnalysis.model_validate(story["analysis"])
        case_set = models.SuiteCaseSet(test_cases=[models.SuiteTestCase.model_validate(c) for c in story["test_cases"]],
                                       not_applicable=story["not_applicable"], clarifications=story["clarifications"])
        story["validation"] = validate(case_set, story["criteria"], analysis, ttype, story["existing"])
        story["coverage"] = coverage(story["criteria"], analysis, case_set, ttype)
        story["test_cases"] = [{**c.model_dump(), **({"edited": True} if story["test_cases"][i].get("edited") else {})}
                               for i, c in enumerate(case_set.test_cases)]
        self._save(result)
        return story

    # ---- publish to TFS ------------------------------------------------------------------------------

    def publish_ready(self, run_id: str) -> dict[str, Any]:
        """Create every generated case without an error-level issue in the suite (run automatically after generation).
        A case the rules found to duplicate an existing TFS test case reuses that test case instead of a new one."""
        result = self.get(run_id)
        selection: dict[str, list[str]] = {}
        reuse: dict[str, int] = {}
        held = 0
        for story in result.get("stories", []):
            sid = str(story["story"]["id"])
            per_case = (story.get("validation") or {}).get("per_case") or {}
            existing = {d["ref"]: d["duplicate_of"] for d in (story.get("validation") or {}).get("duplicates", [])
                        if d.get("kind") == "existing"}
            for case in story["test_cases"]:
                if case.get("published_id"):
                    if case.get("in_suite") is False:  # 23.16.1: created earlier but not in the suite yet
                        selection.setdefault(sid, []).append(case["ref"])
                    continue
                if any(i["level"] == "error" for i in per_case.get(case["ref"], [])):
                    held += 1
                    continue
                selection.setdefault(sid, []).append(case["ref"])
                if case["ref"] in existing:
                    reuse[f"{sid}:{case['ref']}"] = int(existing[case["ref"]])
        if not selection:
            out = {"created": [], "held": held, "suite": result["suite"]["name"]}
        else:
            try:
                out = {**self.publish(run_id, selection, reuse), "held": held}
            except Exception as exc:
                result["auto_publish"] = {"at": now_iso(), "error": exc.message if isinstance(exc, QAError) else str(exc)}
                self._save(result)
                raise
            result = self.get(run_id)
        result["auto_publish"] = {"at": now_iso(), "created": sum(1 for c in out["created"] if c["action"] == "created"),
                                  "reused": sum(1 for c in out["created"] if c["action"] == "reused"), "held": held,
                                  "not_added": out.get("not_added") or []}
        self._save(result)
        return out

    def publish(self, run_id: str, selection: dict[str, list[str]], reuse: dict[str, int] | None = None) -> dict[str, Any]:
        """selection: {story_id: [refs]}; reuse: {"<story_id>:<ref>": existing TFS test case id} links an existing
        test case to the suite and criteria instead of creating a duplicate.

        23.16.1: one request per run at a time; each created test case is saved to the run as soon as TFS answers (a
        later failure can no longer make a retry create it again); a reused test case TFS cannot add to the suite (it
        was deleted, or belongs to another project) is replaced by a new test case; and a test case TFS refuses no
        longer stops the others from reaching the suite."""
        lock = _publish_locks.setdefault(run_id, threading.Lock())
        if not lock.acquire(blocking=False):
            raise QAError("PUBLISH_IN_PROGRESS", "These test cases are being created in TFS already. "
                          "Wait for it to finish, then refresh.", status=409)
        try:
            return self._publish(run_id, selection, reuse or {})
        finally:
            lock.release()

    def _publish(self, run_id: str, selection: dict[str, list[str]], reuse: dict[str, int]) -> dict[str, Any]:
        result = self.get(run_id)
        if result.get("error") and not any(st["test_cases"] for st in result.get("stories", [])):
            raise QAError("GENERATION_INCOMPLETE", "This generation failed; nothing to publish.", status=409)
        suite = result["suite"]
        plan_id = int(result["plan_id"])
        suite_id = int(suite["id"])
        tc_type = self.tfs.default_type("testcase")
        meta = result.get("meta") or {}
        created: list[dict[str, Any]] = []
        entry: dict[tuple[str, str], dict[str, Any]] = {}
        stories = {str(st["story"]["id"]): st for st in result["stories"]}

        def create_case(story: dict[str, Any], case: dict[str, Any]) -> int:
            sid = str(story["story"]["id"])
            values = {
                "title": case["title"], "priority": case["priority"],
                "iteration_path": story["story"].get("iteration"), "area_path": story["story"].get("area_path"),
                "tags": case_tags(suite["testing_type_name"], sid, case["ac_ids"]),
                "Microsoft.VSTS.TCM.Steps": steps_xml([models.TestStep(**s) for s in case["steps"]]),
                "description": case_summary_html(case, story["story"], story["criteria"], suite, meta),
            }
            # 23.3.13: the test data also on the Test Data tab when the test case type has one.
            tab = tab_values(self.tfs, tc_type, rows_from_lines(case.get("test_data") or [], case["title"]),
                             f"US{sid}-{case['ref']}")
            story_url = self.tfs.work_item_url(int(sid))

            def create(v: dict[str, Any]) -> dict[str, Any]:
                patch, _skipped = self.tfs.build_patch(tc_type, v)
                patch.append({"op": "add", "path": "/relations/-",
                              "value": {"rel": "Microsoft.VSTS.Common.TestedBy-Reverse", "url": story_url}})
                return self.tfs.create_raw(tc_type, patch)
            made, _left_out = write_with_fallback(create, {**values, **tab}, list(tab))
            return int(made["id"])

        with self.design.suite.activity(f"Publishing test cases to suite '{suite['name']}'", run_id=run_id) as act:
            try:
                for sid, story in stories.items():
                    refs = set(selection.get(sid) or [])
                    for case in story["test_cases"]:
                        if case["ref"] not in refs:
                            continue
                        if case.get("published_id"):
                            item = {"story_id": sid, "ref": case["ref"], "id": case["published_id"],
                                    "title": case["title"], "action": "already published"}
                            created.append(item)
                            if case.get("in_suite") is False:  # created by an earlier try that did not reach the suite
                                entry[(sid, case["ref"])] = item
                            continue
                        reuse_id = reuse.get(f"{sid}:{case['ref']}")
                        if reuse_id:
                            tc_id, action = int(reuse_id), "reused"
                        else:
                            act.progress(None, f"Creating {case['ref']}: {case['title']}")
                            tc_id, action = create_case(story, case), "created"
                        case["published_id"] = tc_id
                        case["in_suite"] = False
                        case.pop("suite_error", None)
                        self._trace_case(sid, story["criteria"], case, suite, plan_id, tc_id, run_id)
                        item = {"story_id": sid, "ref": case["ref"], "id": tc_id, "title": case["title"],
                                "action": action, "ac_ids": case["ac_ids"]}
                        created.append(item)
                        entry[(sid, case["ref"])] = item
                        if action == "created":
                            self._save(result)  # created in TFS: never created a second time by a retry
                added = self._add_to_suite(plan_id, suite, run_id, created, stories, entry, create_case, act)
            finally:
                self._save(result)
            not_added = added["failed"]
            new = sum(1 for c in created if c["action"] == "created")
            reused = sum(1 for c in created if c["action"] == "reused")
            act.complete(f"Published {new} new and {reused} reused test cases to suite '{suite['name']}'"
                         + (f"; {len(not_added)} could not be added to the suite" if not_added else ""))
        result.setdefault("published", []).append({"at": now_iso(), "items": created, "not_added": not_added})
        self._save(result)
        if not_added and not any(c["action"] in ("created", "reused") and c["id"] not in {f["id"] for f in not_added}
                                 for c in created):
            first = not_added[0]
            raise QAError("SUITE_ADD_FAILED", f"TFS did not add the test cases to suite '{suite['name']}': "
                          f"{first['message']}", status=502, details={"not_added": not_added})
        return {"created": created, "not_added": not_added, "plan_id": plan_id, "suite_id": suite["id"],
                "suite": suite["name"]}

    def _add_to_suite(self, plan_id: int, suite: dict[str, Any], run_id: str, created: list[dict[str, Any]],
                      stories: dict[str, dict[str, Any]], entry: dict[tuple[str, str], dict[str, Any]],
                      create_case: Any, act: Any) -> dict[str, Any]:
        """Add the created and reused test cases to the suite. A reused test case TFS refuses is replaced by a new
        test case made from the generated case (it was deleted, or is not in this project); a refused new test case
        is reported with TFS's reason and marked on the case."""
        suite_id = int(suite["id"])
        ids = [i["id"] for i in entry.values()]
        if not ids:
            return {"added": [], "already": [], "failed": []}
        act.progress(None, f"Adding {len(set(ids))} test cases to the suite")
        out = self.tfs.add_to_suite(plan_id, suite_id, ids) or {"added": list(ids), "already": [], "failed": []}

        def mark(result: dict[str, Any]) -> None:
            ok = set(result["added"]) | set(result["already"])
            for (sid, ref), item in entry.items():
                if item["id"] in ok:
                    case = next(c for c in stories[sid]["test_cases"] if c["ref"] == ref)
                    case["in_suite"] = True
                    case.pop("suite_error", None)
        mark(out)
        failed = {f["id"]: f for f in out["failed"]}
        if not failed:
            return out
        replacements: list[int] = []
        still: list[dict[str, Any]] = []
        for (sid, ref), item in entry.items():
            if item["id"] not in failed:
                continue
            story = stories[sid]
            case = next(c for c in story["test_cases"] if c["ref"] == ref)
            reason = failed[item["id"]]
            if item["action"] == "reused":
                log.warning(f"Existing test case #{item['id']} could not be added to suite {suite_id} "
                            f"({reason['message']}); creating a new test case for {ref}")
                self.db.execute("DELETE FROM ac_trace WHERE project = ? AND user_story_id = ? AND tfs_test_case_id = ?"
                                " AND run_id = ?", (self.project(), sid, int(item["id"]), run_id))
                act.progress(None, f"#{item['id']} cannot be reused ({reason['message']}); creating {ref}")
                tc_id = create_case(story, case)
                item.update({"id": tc_id, "action": "created", "replaced": item["id"]})
                case["published_id"] = tc_id
                self._trace_case(sid, story["criteria"], case, suite, plan_id, tc_id, run_id)
                replacements.append(tc_id)
            else:
                case["suite_error"] = reason["message"]
                still.append({**reason, "story_id": sid, "ref": ref})
        if replacements:
            again = self.tfs.add_to_suite(plan_id, suite_id, replacements) or {"added": replacements, "already": [],
                                                                                "failed": []}
            mark(again)
            out["added"].extend(again["added"])
            out["already"].extend(again["already"])
            for f in again["failed"]:
                item = next(i for i in entry.values() if i["id"] == f["id"])
                case = next(c for c in stories[item["story_id"]]["test_cases"] if c["ref"] == item["ref"])
                case["suite_error"] = f["message"]
                still.append({**f, "story_id": item["story_id"], "ref": item["ref"]})
        out["failed"] = still
        return out

    def _trace_case(self, story_id: str, criteria: list[dict[str, Any]], case: dict[str, Any], suite: dict[str, Any],
                    plan_id: int, tc_id: int, run_id: str) -> None:
        texts = {c["id"]: c for c in criteria}
        ts = now_iso()
        for ac in case["ac_ids"]:
            c = texts.get(ac)
            if not c:
                continue
            self.db.execute("DELETE FROM ac_trace WHERE project = ? AND user_story_id = ? AND ac_id = ? AND "
                            "tfs_test_case_id = ?", (self.project(), story_id, ac, tc_id))
            self.db.execute(
                "INSERT INTO ac_trace (project, user_story_id, ac_id, ac_text, ac_hash, condition_ids, plan_id, suite_id,"
                " testing_type, tfs_test_case_id, test_case_title, run_id, status, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.project(), story_id, ac, c["text"], c["hash"],
                 dumps([x for x in case.get("condition_ids", []) if x.startswith(ac + ".")]), plan_id, int(suite["id"]),
                 suite["testing_type"], tc_id, case["title"], run_id, "current", ts, ts))

    def trace_for_case(self, tfs_test_case_id: int) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM ac_trace WHERE tfs_test_case_id = ? ORDER BY id", (int(tfs_test_case_id),))
