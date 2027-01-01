"""Requirement analysis: which testing types apply (with the words that call for them), the CR impact analysis (new
functionality versus regression), the defect analysis (reproduction, fix verification, negative, regression,
boundary), dependencies, and the test scenarios, each traced to criterion ids and marked automatable or not (with
the reason).

Deterministic and explainable: every testing type and every scenario says which words of the work item it comes
from, so the strategy never lists a testing type "just in case".
"""

from __future__ import annotations

import re
from typing import Any

from ..knowledge.requirements import expected_pages

# key, name, suite testing type (design.testing_types), pattern, what the words mean
TYPE_RULES: list[tuple[str, str, str, str]] = [
    ("integration", "Integration", "integration",
     r"\bintegrat\w*|\binterfaces?\b|third[- ]party|external system|\bsync\w*|\bimport\w*|\bexport\w*|\bqueue\b|webhook|\bfeed\b"),
    ("end_to_end", "End-to-End", "end_to_end",
     r"end[- ]to[- ]end|\bworkflow\w*|\bjourney\b|\bapprov\w*|\bprocess\b|\bcheckout\b|\bwizard\b"),
    ("ui", "UI", "ui_usability",
     r"\bpages?\b|\bscreens?\b|\bforms?\b|\bbuttons?\b|\bfields?\b|\bdialog\w*|\bmodal\b|\bmenu\b|\bgrid\b|\btables?\b|\bdropdown\b|\bui\b|\btab\b"),
    ("api", "API", "api",
     r"\bapis?\b|\bendpoints?\b|\brest\b|\bsoap\b|\bweb ?service|\bjson\b|\bxml\b|status code|\bpayload\b"),
    ("database", "Database", "database",
     r"\bdatabase\b|\bdb\b|\btables? (is|are|column)|\bcolumns?\b|stored procedure|\bpersist\w*|\brecords? (is|are) (saved|stored|created|updated)|\bsaved? (in|to) the\b"),
    ("negative", "Negative", "functional",
     r"\binvalid\b|\berror\b|must not|cannot|can't|not allowed|\breject\w*|\bmandatory\b|\brequired\b|\bvalidat\w*|\bwarning\b"),
    ("boundary", "Boundary", "functional",
     r"\b(min|max|minimum|maximum)\b|at least|at most|up to|\blimit\w*|\blength\b|\bbetween\b\s+\d|\brange\b"
     r"|\d+\s*(characters?|chars|digits|days|months|years|items|records|rows|mb|kb|attempts)"),
    ("security", "Security", "security",
     r"\bpasswords?\b|\blog ?in\b|sign[- ]in|authenticat\w*|authori[sz]\w*|\bpermissions?\b|\broles?\b|\baccess\b|\btokens?\b"
     r"|encrypt\w*|\bsecure\b|\botp\b|\bsession\w*|\bprivileg\w*"),
    ("cross_browser", "Cross-browser / Compatibility", "ui_usability",
     r"\bbrowsers?\b|\bchrome\b|\bedge\b|\bfirefox\b|\bsafari\b|compatib\w*"),
    ("responsive", "Responsive", "ui_usability", r"\bmobile\b|\btablet\b|\bresponsive\b|screen sizes?|\bdevices?\b"),
    ("accessibility", "Accessibility", "ui_usability",
     r"accessib\w*|screen reader|\bwcag\b|\bkeyboard\b|\baria\b|\bcontrast\b"),
    ("performance", "Performance", "performance",
     r"\bperformance\b|response time|within \d+\s*(ms|milliseconds|seconds?|s)\b|\bthroughput\b|\bsla\b"),
    ("load", "Load", "performance", r"concurrent users?|\bload\b|\bpeak\b|\d+\s*(simultaneous|concurrent)\s*users"),
    ("uat", "User Acceptance", "functional", r"business users?|end users?|sign[- ]off|\buat\b|user acceptance"),
]
TYPE_NAME = {k: n for k, n, _, _ in TYPE_RULES} | {
    "functional": "Functional", "smoke": "Smoke", "sanity": "Sanity", "regression": "Regression", "system": "System"}
SUITE_TYPE = {k: s for k, _, s, _ in TYPE_RULES} | {
    "functional": "functional", "smoke": "smoke", "sanity": "sanity", "regression": "regression", "system": "end_to_end"}

NOT_AUTOMATABLE = [
    (r"\b(e-?mail|inbox)\b.{0,40}\b(receiv|arriv|sent|check|open)\w*|\b(receiv|check)\w* (an |the )?e-?mail", "needs an email inbox outside the browser"),
    (r"\bsms\b|text message|\botp\b|one[- ]time (pass(word|code)|code)", "needs a one-time code sent to a phone or inbox"),
    (r"\bcaptcha\b", "a CAPTCHA is meant to stop automation"),
    (r"\bprint\w*|\bprinter\b", "needs a printer or a printed result"),
    (r"\bscan\w* (a |the )?(barcode|qr|document)|\bbarcode\b|\bbiometric\w*|\bfingerprint\b|\bhardware\b|\bcard reader\b",
     "needs a physical device"),
    (r"\bphone call\b|\bcall (the|a) (customer|user)\b", "needs a phone call"),
    (r"\blook(s)? (and feel|good|correct)\b|\bvisually\b|\bvisual (check|inspection|review)\b|\baesthetic",
     "needs a person's visual judgement"),
    (r"\bmanual(ly)?\b", "the requirement says it is done manually"),
    (r"\bwet signature\b|\bsign(ed)? (on )?paper\b", "needs a paper signature"),
]

_PERMISSION = re.compile(r"\broles?\b|\bpermissions?\b|\bauthori[sz]ed\b|\bprivileg\w*|\bonly (the )?[a-z]+s? (can|may|is allowed)\b"
                         r"|\b(admin|administrator|manager|supervisor|approver|auditor)s? (can|may|only)\b", re.I)
_ROLE = re.compile(r"\b(admin(istrator)?|manager|supervisor|approver|viewer|hr|finance|auditor|operator|clerk|guest|"
                   r"employee|customer)s?\b", re.I)
_NUMBER = re.compile(r"(\d+(?:\.\d+)?)\s*(characters?|chars|digits|days|months|years|items|records|rows|mb|kb|attempts|"
                     r"minutes?|hours?|%|aed|usd|\$)?", re.I)
_GWT = re.compile(r"^\s*given\b(?P<given>.*?)\bwhen\b(?P<when>.*?)\bthen\b(?P<then>.*)$", re.I | re.S)
_QUOTED = re.compile(r"[\"“'‘]([^\"”'’]{2,60})[\"”'’]")
_ADJ = re.compile(r"^(?:the|a|an|valid|invalid|mandatory|required|optional|new|existing|correct|wrong)\s+", re.I)
_FIELD = re.compile(r"\b(?:enter|enters|type|types|input|fill(?:s)? in|provide|provides|select|selects|choose|chooses|"
                    r"set|sets)\s+(?:the\s+|a\s+|an\s+|his\s+|her\s+|their\s+|valid\s+|invalid\s+)*([a-z][\w -]{1,30}?)"
                    r"(?=\s+(?:field|box|value|and|,|then|in|on|to|from|with)\b|\s*[.,;'\"‘“]|$)", re.I)
_FIELD_NOUN = re.compile(r"\b([A-Za-z][\w-]*(?:\s+[A-Za-z][\w-]*)?)\s+(?:field|textbox|text box|dropdown|drop-down|checkbox)\b", re.I)
_SHOULD = re.compile(r"\b(should|must|shall|will|is|are|gets?|shows?|displays?|appears?)\b", re.I)


def text_of(req: dict[str, Any]) -> str:
    parts = [req.get("title") or "", req.get("description") or "", " ".join(c["text"] for c in req.get("criteria") or [])]
    if req["kind"] == "cr":
        parts += [" ".join(v) for v in req["change"].values() if isinstance(v, list)]
    if req["kind"] == "defect":
        df = req["defect"]
        parts += [" ".join(df["steps_to_reproduce"]), df["expected"], df["actual"], df["environment"], df["browser"]]
    return " ".join(parts)


def testing_types(req: dict[str, Any], *, scope: str = "item") -> list[dict[str, Any]]:
    """The testing types this requirement needs, each with the reason. Base types by kind, the rest by evidence."""
    text = text_of(req)
    out: list[dict[str, Any]] = []

    def add(key: str, reason: str) -> None:
        if key not in {t["key"] for t in out}:
            out.append({"key": key, "name": TYPE_NAME[key], "suite_type": SUITE_TYPE[key], "reason": reason})

    if req["kind"] == "story":
        add("functional", "every acceptance criterion is verified on its own")
    elif req["kind"] == "cr":
        add("functional", "the proposed (new) functionality is verified")
        add("regression", "existing functionality around the change must keep working"
            + (f" ({', '.join(req['change']['modules'][:4])})" if req["change"].get("modules") else ""))
        add("sanity", "a narrow check of the change on each new build")
    else:
        add("functional", "reproduce the defect and verify the fix")
        add("sanity", "a narrow check that the fix is in the build")
        add("regression", "the area around the fix must keep working")
    if req["kind"] == "story" and (req.get("existing_test_cases") or req.get("related_defects")):
        add("regression", f"{len(req.get('existing_test_cases') or [])} existing test cases and "
                          f"{len(req.get('related_defects') or [])} related defects are linked")
    for key, _name, _suite, pattern in TYPE_RULES:
        m = re.search(pattern, text, re.I)
        if m:
            add(key, f"the work item says \"{m.group(0).strip()}\"")
    if req["kind"] == "cr":
        ch = req["change"]
        for field, key in (("api", "api"), ("database", "database"), ("ui", "ui"), ("integrations", "integration"),
                           ("workflows", "end_to_end"), ("roles", "security")):
            if ch.get(field):
                add(key, f"the change lists {field.replace('_', ' ')}: {', '.join(ch[field][:3])}")
    if scope == "sprint":
        add("smoke", "each sprint build gets a short health check of its critical flows")
        add("system", "the sprint's stories are tested together in the test environment")
    return out


def automatable(text: str) -> tuple[bool, str | None]:
    for pattern, why in NOT_AUTOMATABLE:
        if re.search(pattern, text or "", re.I):
            return False, why
    return True, None


def fields_in(text: str) -> list[str]:
    found: list[str] = []
    for rx in (_FIELD_NOUN, _FIELD):
        for m in rx.finditer(text or ""):
            name = m.group(1).strip()
            while _ADJ.match(name):
                name = _ADJ.sub("", name, count=1)
            if name and name.lower() not in ("it", "them", "this", "that", "value", "values", "data", "details"):
                found.append(name)
    if not found:  # "Click 'Save'" names no field; a quoted name is a field only when nothing else is
        found += [m.group(1).strip() for m in _QUOTED.finditer(text or "")
                  if re.search(r"\b(field|box|dropdown|input)\b", (text or "")[m.end():m.end() + 12], re.I)]
    out: list[str] = []
    for f in found:
        f = f.strip(" .,:;")
        if 1 < len(f) <= 40 and f.lower() not in {x.lower() for x in out}:
            out.append(f)
    return out[:8]


def numbers_in(text: str) -> list[dict[str, Any]]:
    out = []
    for m in _NUMBER.finditer(text or ""):
        if not m.group(2) and not re.search(r"\b(min|max|minimum|maximum|at least|at most|up to|between|limit)\b",
                                            text[max(0, m.start() - 25):m.start()], re.I):
            continue
        try:
            out.append({"value": float(m.group(1)), "unit": (m.group(2) or "").lower(), "text": m.group(0).strip()})
        except ValueError:
            continue
    return out[:4]


def _lc(text: str) -> str:
    return re.sub(r"^(The|A|An|This|These|Each|Every|All)\b", lambda m: m.group(1).lower(), text or "")


def _short(text: str, n: int = 70) -> str:
    t = re.sub(r"\s+", " ", text or "").strip().rstrip(".")
    t = re.sub(r"^(fix verification|no longer reproducible):\s*", "", t, flags=re.I)
    return t if len(t) <= n else t[:n - 1].rsplit(" ", 1)[0] + "…"


def _steps_from(criterion: str, req: dict[str, Any]) -> tuple[str, list[dict[str, str]], str]:
    """(preconditions, steps, expected source) from one criterion's own words."""
    m = _GWT.match(criterion or "")
    pages = expected_pages(criterion, req.get("title") or "")
    if m:
        pre = m.group("given").strip(" ,.")
        whens = [w.strip(" ,.") for w in re.split(r"\band\b|,", m.group("when")) if w.strip(" ,.")]
        thens = [t.strip(" ,.") for t in re.split(r"\band\b(?![^(]*\))", m.group("then")) if t.strip(" ,.")]
        steps = [{"action": w[0].upper() + w[1:], "expected": ""} for w in whens] or \
                [{"action": "Perform the action described in the criterion", "expected": ""}]
        steps[-1]["expected"] = "; ".join(t[0].upper() + t[1:] for t in thens)
        return pre[0].upper() + pre[1:] if pre else "", steps, "acceptance criterion"
    steps = []
    if pages:
        steps.append({"action": f"Open the {pages[0]} page", "expected": f"The {pages[0]} page is displayed"})
    for f in fields_in(criterion)[:4]:
        steps.append({"action": f"Enter a valid value in {f} (see test data)", "expected": f"{f} accepts the value"})
    parts = _SHOULD.split(criterion, maxsplit=1)
    expected = criterion.strip().rstrip(".") if len(parts) < 3 else (parts[0].strip() + " " + parts[1] + parts[2]).strip().rstrip(".")
    steps.append({"action": f"Perform: {_short(criterion, 160)}", "expected": expected[0].upper() + expected[1:] if expected else ""})
    return "", steps, "acceptance criterion"


def scenarios(req: dict[str, Any], types: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Test scenarios traced to criterion ids. Each: category, title, objective, testing type, preconditions,
    steps (action, expected), the criterion ids, priority, automatable (with the reason when not), and where the
    expected result comes from (the work item's words, or derived and to be confirmed by the tester)."""
    keys = {t["key"] for t in types}
    prio = int(req.get("priority") or 2)
    out: list[dict[str, Any]] = []
    base_pre = "Signed in to the application under test with a test account of the required role"
    roles = list(dict.fromkeys(r.group(0).lower().rstrip("s") for r in _ROLE.finditer(text_of(req))))[:3]
    if req["kind"] == "cr":
        roles = list(dict.fromkeys(roles + [r.lower() for r in req["change"].get("roles") or []]))[:3]

    def add(category: str, title: str, objective: str, ttype: str, ac_ids: list[str], steps: list[dict[str, str]],
            pre: str = "", priority: int | None = None, expected_source: str = "acceptance criterion",
            source_text: str = "") -> None:
        ok, why = automatable(" ".join([title, objective, source_text] + [s["action"] for s in steps]))
        out.append({"category": category, "title": title[:240], "objective": objective, "testing_type": ttype,
                    "suite_type": SUITE_TYPE.get(ttype, "functional"), "ac_ids": ac_ids,
                    "preconditions": pre or base_pre, "steps": steps, "priority": max(1, min(4, priority or prio)),
                    "automatable": ok, "not_automatable_reason": why, "expected_source": expected_source})

    if req["kind"] in ("story", "cr"):
        for c in req["criteria"]:
            pre, steps, src = _steps_from(c["text"], req)
            cat = "new_functionality" if req["kind"] == "cr" else "positive"
            add(cat, f"{c['id']}: Verify {_lc(_short(c['text']))}", f"Verify that {_lc(c['text'].rstrip('.'))}", "functional",
                [c["id"]], steps, pre, source_text=c["text"])
            fields = fields_in(c["text"])
            if re.search(TYPE_RULES[5][3], c["text"], re.I) or ("negative" in keys and fields):
                f = fields[0] if fields else "input"
                add("negative", f"{c['id']}: Reject invalid or missing {f}", f"Verify that invalid or missing {f} is "
                    f"rejected with a validation message and nothing is saved", "negative", [c["id"]],
                    [*steps[:-1], {"action": f"Enter an invalid value in {f} (see test data), then submit",
                                   "expected": "A validation message is shown and the data is not saved"},
                     {"action": f"Leave {f} empty, then submit",
                      "expected": "A required-field message is shown and the data is not saved"}],
                    pre, prio + 1, "derived - confirm the exact message", c["text"])
            nums = numbers_in(c["text"])
            if nums:
                n = nums[0]
                v = int(n["value"]) if n["value"].is_integer() else n["value"]
                f = fields[0] if fields else "the value"
                add("boundary", f"{c['id']}: Boundary values of {f} around {n['text']}",
                    f"Verify the limit {n['text']} exactly at, just below and just above the boundary", "boundary",
                    [c["id"]], [*steps[:-1],
                                {"action": f"Enter {f} exactly at the limit ({v} {n['unit']})".strip(),
                                 "expected": "The value is accepted"},
                                {"action": f"Enter {f} just past the limit", "expected": "The value is rejected with a message"}],
                    pre, prio + 1, "derived - confirm the limit's inclusive/exclusive rule", c["text"])
            if _PERMISSION.search(c["text"]) and roles:
                add("permission", f"{c['id']}: Users without the {roles[0]} role cannot do this",
                    f"Verify that only the permitted role can {_short(c['text'], 80)}", "security", [c["id"]],
                    [{"action": f"Sign in as a user who is not {roles[0]}", "expected": "Signed in"},
                     {"action": f"Try to {_short(c['text'], 100)}", "expected": "The action is not available or is refused"}],
                    "A test account without the permitted role", prio + 1, "derived - confirm the access rule", c["text"])
        if "integration" in keys and req["criteria"]:
            ids = [c["id"] for c in req["criteria"]]
            add("integration", "Data reaches the connected system correctly",
                "Verify the data exchanged with the connected system is complete and consistent", "integration", ids,
                [{"action": "Complete the flow that sends data to the connected system", "expected": "The flow completes"},
                 {"action": "Check the record in the connected system", "expected": "The record matches what was entered"}],
                priority=prio, expected_source="derived - confirm the integration contract")
    if req["kind"] == "cr":
        ch = req["change"]
        ids = [c["id"] for c in req["criteria"]]
        areas = list(dict.fromkeys((ch.get("workflows") or []) + (ch.get("modules") or [])))
        for area in areas[:8]:
            add("regression", f"Regression: {area} still works as before the change",
                f"Verify the existing {area} functionality is not broken by {req['ref']}", "regression", ids,
                [{"action": f"Run the main existing flow of {area}", "expected": "It works as it did before the change"
                  + (f" ({_short(' '.join(ch['existing']), 120)})" if ch.get("existing") else "")}],
                priority=prio, expected_source="existing functionality" if ch.get("existing") else "derived - confirm")
        for field, label in (("api", "API"), ("database", "Database"), ("ui", "UI")):
            for item in (ch.get(field) or [])[:3]:
                add(field if field != "ui" else "ui", f"{label} change: {_short(item)}",
                    f"Verify the {label} change: {item}", {"api": "api", "database": "database", "ui": "ui"}[field], ids,
                    [{"action": f"Exercise the changed {label.lower()} element: {item}",
                      "expected": "It behaves as the change request describes"}],
                    priority=prio, expected_source="change request", source_text=item)
        for e in (req.get("existing_test_cases") or [])[:10]:
            add("regression", f"Re-run existing test case #{e['id']}: {e.get('title') or ''}",
                f"Regression: existing test case #{e['id']} still passes", "regression", ids,
                [{"action": f"Execute existing test case #{e['id']}", "expected": "It passes as before"}],
                priority=prio, expected_source="existing test case")
    if req["kind"] == "defect":
        df = req["defect"]
        ids = [c["id"] for c in req["criteria"]]
        fix = next((c["id"] for c in req["criteria"] if c["text"].lower().startswith("fix verification")), ids[0])
        gone = next((c["id"] for c in req["criteria"] if c["text"].lower().startswith("no longer")), fix)
        repro = [{"action": s, "expected": ""} for s in df["steps_to_reproduce"]] or \
                [{"action": f"Follow the steps to reproduce {req['ref']} (not written in the defect; ask the reporter)",
                  "expected": ""}]
        env = f"Environment: {df['environment']}" if df["environment"] else "The environment named in the defect"
        r1 = [dict(s) for s in repro]
        r1[-1]["expected"] = (f"{df['actual']} no longer happens" if df["actual"] else "The defect does not occur")
        add("reproduction", f"Reproduce {req['ref']}: {_short(req['title'])}",
            f"Follow the reported steps and confirm the defect no longer reproduces", "functional", [gone], r1,
            env, expected_source="defect (actual result)" if df["actual"] else "derived - confirm")
        r2 = [dict(s) for s in repro]
        r2[-1]["expected"] = df["expected"] or "The application behaves as the requirement says"
        add("fix_verification", f"Verify the fix of {req['ref']}: {_short(df['expected'] or req['title'])}",
            "Verify the expected result now happens", "sanity", [fix], r2, env,
            expected_source="defect (expected result)" if df["expected"] else "derived - confirm")
        fields = fields_in(" ".join(df["steps_to_reproduce"]))
        if fields or re.search(TYPE_RULES[5][3], text_of(req), re.I):
            f = fields[0] if fields else "the input"
            add("negative", f"{req['ref']}: invalid and missing {f} are still rejected",
                f"Verify the fix did not weaken validation of {f}", "negative", [fix],
                [*[dict(s) for s in repro[:-1]], {"action": f"Enter an invalid value in {f}, then continue",
                                                   "expected": "A validation message is shown"}],
                env, prio + 1, "derived - confirm the exact message")
        nums = numbers_in(text_of(req))
        if nums:
            add("boundary", f"{req['ref']}: boundary values around {nums[0]['text']}",
                "Verify the values at and around the limit that the defect involves", "boundary", [fix],
                [{"action": f"Repeat the steps with a value exactly at {nums[0]['text']} and just past it",
                  "expected": "At the limit: accepted; past it: rejected with a message"}],
                env, prio + 1, "derived - confirm the limit")
        for r in df["related_requirements"][:3]:
            add("regression", f"Regression: {r['type'] or 'requirement'} #{r['id']} {r.get('title') or ''}".strip(),
                f"Verify the fix did not break #{r['id']}", "regression", ids,
                [{"action": f"Run the main flow of #{r['id']} {r.get('title') or ''}".strip(),
                  "expected": "It works as its acceptance criteria say"}],
                expected_source="related requirement")
        if not df["related_requirements"]:
            add("regression", f"Regression around {req['ref']}: {_short(req['title'], 50)}",
                "Verify the neighbouring functionality of the fixed area still works", "regression", ids,
                [{"action": "Run the flows next to the fixed screen or service", "expected": "They work as before"}],
                expected_source="derived - confirm the area")
    return dedupe(out)


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", (t or "").lower()).strip()


def dedupe(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """No two cases with the same title, or the same category, criteria and steps."""
    seen_t: set[str] = set()
    seen_s: set[tuple[Any, ...]] = set()
    out = []
    for c in cases:
        t = _norm(c["title"])
        s = (c["category"], tuple(c["ac_ids"]), tuple(_norm(x["action"]) for x in c["steps"]))
        if t in seen_t or s in seen_s:
            continue
        seen_t.add(t)
        seen_s.add(s)
        out.append(c)
    return out


def impact(req: dict[str, Any]) -> dict[str, Any]:
    """CR impact analysis: new functionality versus regression, affected roles and technical layers."""
    if req["kind"] != "cr":
        return {}
    ch = req["change"]
    return {
        "new_functionality": ch.get("proposed") or [c["text"] for c in req["criteria"]],
        "regression_areas": list(dict.fromkeys((ch.get("workflows") or []) + (ch.get("modules") or []))),
        "existing_functionality": ch.get("existing") or [],
        "roles": ch.get("roles") or [],
        "layers": {k: ch.get(k) or [] for k in ("ui", "api", "database", "integrations")},
        "existing_test_cases_to_rerun": [e["id"] for e in req.get("existing_test_cases") or []],
        "note": "New functionality is tested against the proposed change; regression checks that the existing "
                "functionality of the listed modules and workflows still works.",
    }


def dependencies(req: dict[str, Any]) -> list[dict[str, Any]]:
    out = [{"id": d["id"], "title": d.get("title"), "relation": d.get("relation"), "type": d.get("type")}
           for d in (req.get("dependencies") or []) + (req.get("parents") or [])]
    if req["kind"] == "cr":
        out += [{"id": None, "title": x, "relation": "Integration", "type": "external"} for x in req["change"]["integrations"]]
    if req["kind"] == "defect":
        out += [{"id": r["id"], "title": r.get("title"), "relation": r.get("relation"), "type": r.get("type")}
                for r in req["defect"]["related_requirements"]]
    return out


def functional_area(req: dict[str, Any]) -> str:
    """The business functionality a requirement belongs to: its Feature / Epic, else its area, else its title."""
    if req.get("parents"):
        return (req["parents"][0].get("title") or "").strip() or req["title"]
    area = (req.get("area_path") or "").split("\\")
    if len(area) > 1 and area[-1]:
        return area[-1]
    title = re.sub(r"^(as an? .*?, i want to|verify|fix|bug:?)\s+", "", req["title"], flags=re.I)
    return " ".join(title.split()[:4]).strip(" .:-") or req["title"]


def suite_plan(reqs: list[dict[str, Any]], cases: dict[int, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Test suites by business functionality and testing objective: [{name, testing_type, why, case keys}]."""
    suites: dict[str, dict[str, Any]] = {}

    def put(name: str, ttype: str, why: str, key: tuple[int, int]) -> None:
        s = suites.setdefault(name, {"name": name, "testing_type": ttype, "why": why, "cases": []})
        s["cases"].append(key)

    objective = {"negative": ("Negative Testing Suite", "functional", "invalid and missing input"),
                 "boundary": ("Boundary and Validation Suite", "functional", "limits and validation rules"),
                 "permission": ("Security and Permissions Suite", "security", "roles and access"),
                 "integration": ("Integration Testing Suite", "integration", "connected systems"),
                 "api": ("API Testing Suite", "api", "API changes"), "database": ("Database Validation Suite", "database",
                                                                                  "database changes"),
                 "ui": ("UI Changes Suite", "ui_usability", "screen changes")}
    for r in reqs:
        area = functional_area(r)
        for i, c in enumerate(cases.get(r["id"]) or []):
            key = (r["id"], i)
            if r["kind"] == "defect":
                label = {"reproduction": "Reproduction", "fix_verification": "Fix Verification"}.get(c["category"],
                                                                                                   "Regression")
                if c["category"] in ("negative", "boundary"):
                    label = "Fix Verification"
                put(f"{r['ref']} - {label}", "regression" if label == "Regression" else "sanity",
                    f"defect {label.lower()}", key)
            elif c["category"] in ("regression",):
                put(f"{r['ref']} Regression Suite" if r["kind"] == "cr" else "Regression Suite", "regression",
                    "existing functionality the change could break", key)
            elif c["category"] in objective:
                n, t, why = objective[c["category"]]
                put(n, t, why, key)
            else:
                name = f"{r['ref']} New Functionality - {area}" if r["kind"] == "cr" else f"{area} Suite"
                put(name, "functional", "business functionality", key)
    return list(suites.values())
