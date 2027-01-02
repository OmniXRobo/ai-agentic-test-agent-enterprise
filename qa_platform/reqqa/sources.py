"""Read one TFS work item as a requirement of one of three kinds: a user story, a change request (CR) or a defect.

The kind comes from the project's own process: a type of the Bug category is a defect; a type named like
"Change Request" (CMMI has one), or a requirement tagged CR / Change Request, is a change request; every other
requirement type (User Story, Product Backlog Item, Requirement) is a user story.

What each kind needs is read from the work item's real fields first (Acceptance Criteria, Repro Steps, Severity,
CMMI Justification and Impact fields, System Info, Found In, Resolved Reason, custom fields), then from labelled
sections of the Description ("Business justification:", "Changed modules:", "Expected result:" ...). Nothing is
invented: a part that the work item does not state stays empty and the analysis says so.
"""

from __future__ import annotations

import html
import re
from typing import Any

from ..design.service import html_to_text
from ..design.suite_cases import assign_ids, criteria_lines
from ..errors import QAError

KINDS = ("story", "cr", "defect")
KIND_LABEL = {"story": "User Story", "cr": "Change Request", "defect": "Defect"}
KIND_PREFIX = {"story": "US", "cr": "CR", "defect": "BUG"}
CR_TYPE = re.compile(r"change\s*request|\bcr\b|\bchange\b", re.I)
CR_TAG = re.compile(r"^(cr|change request|change-request)$", re.I)

# labelled sections of a change request's description -> key
CR_SECTIONS: dict[str, str] = {
    "justification": r"business justification|justification|business reason|reason for (the )?change",
    "existing": r"existing (functionality|behaviou?r|process)|current (functionality|behaviou?r|process)|as[- ]is",
    "proposed": r"proposed (functionality|change|changes|behaviou?r|solution)|new (functionality|behaviou?r)|to[- ]be"
                r"|requested change|change description|description of (the )?change",
    "modules": r"changed modules?|affected modules?|impacted modules?|modules?|affected components?|components?",
    "workflows": r"impacted workflows?|affected workflows?|workflows?|business process(es)?|impacted processes",
    "roles": r"affected (user )?roles|impacted (user )?roles|user roles|roles",
    "database": r"database changes?|db changes?|data model changes?|database",
    "api": r"api changes?|service changes?|interface changes?|apis?",
    "ui": r"ui changes?|screen changes?|user interface changes?|ui",
    "integrations": r"integration dependencies|integrations?|external systems?|dependencies",
}
# labelled sections of a defect's repro steps / description
DEFECT_SECTIONS: dict[str, str] = {
    "steps": r"steps to reproduce|repro(duction)? steps|steps",
    "expected": r"expected( result| behaviou?r| outcome)?",
    "actual": r"actual( result| behaviou?r| outcome)?|observed( result| behaviou?r)?|what happens",
    "environment": r"environment|found in environment|test environment|env",
    "browser": r"browsers?",
}
# CMMI and common process fields
CMMI_CR = {"justification": "Microsoft.VSTS.CMMI.Justification",
           "ui": "Microsoft.VSTS.CMMI.ImpactOnUserExperience",
           "integrations": "Microsoft.VSTS.CMMI.ImpactOnArchitecture",
           "modules": "Microsoft.VSTS.CMMI.ImpactOnDevelopment",
           "test_impact": "Microsoft.VSTS.CMMI.ImpactOnTest"}
DEFECT_FIELDS = {"actual": "Microsoft.VSTS.CMMI.Symptom", "environment": "Microsoft.VSTS.CMMI.FoundInEnvironment",
                 "system_info": "Microsoft.VSTS.TCM.SystemInfo", "found_in": "Microsoft.VSTS.Build.FoundIn",
                 "fixed_in": "Microsoft.VSTS.Build.IntegrationBuild",
                 "resolved_reason": "Microsoft.VSTS.Common.ResolvedReason",
                 "proposed_fix": "Microsoft.VSTS.CMMI.ProposedFix"}
TESTER_FIELD = re.compile(r"tester|qa[ _]?(owner|assignee)|tested[ _]?by|test[ _]?owner", re.I)
_SPLIT_ITEMS = re.compile(r"\s*(?:;|,(?![^(]*\))|\band\b)\s*")


def kind_of(tfs: Any, item: dict[str, Any]) -> str:
    t = str(item.get("type") or "")
    try:
        bug_types = set(((tfs.meta().get("categories") or {}).get("bug") or {}).get("types") or [])
    except QAError:
        bug_types = set()
    if t in bug_types or re.search(r"\b(bug|defect|issue)\b", t, re.I):
        return "defect"
    if CR_TYPE.search(t):
        return "cr"
    tags = [x.strip() for x in str(item.get("tags") or "").split(";") if x.strip()]
    if any(CR_TAG.match(x) for x in tags):
        return "cr"
    return "story"


def plain_lines(value: Any) -> list[str]:
    return [ln.strip() for ln in html_to_text(str(value or "")).splitlines() if ln.strip()]


def sections(lines: list[str], labels: dict[str, str]) -> dict[str, list[str]]:
    """"Changed modules: Employees, Payroll" or a heading line "Changed modules" followed by bullets -> {modules:
    [Employees, Payroll]}. Lines before the first label go to the "" key."""
    out: dict[str, list[str]] = {"": []}
    current = ""
    for raw in lines:
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", raw).strip()
        hit = None
        for key, pattern in labels.items():
            m = re.match(rf"^(?:{pattern})\s*(?::|-|–|—|$)\s*(.*)$", line, re.I)
            if m and (line.rstrip().endswith(":") or ":" in line[:60] or m.group(0).strip() == line.strip()
                      or len(line) <= 40):
                hit = (key, m.groups()[-1].strip())
                break
        if hit:
            current = hit[0]
            out.setdefault(current, [])
            if hit[1]:
                out[current].append(hit[1])
            continue
        out.setdefault(current, []).append(line)
    return out


def items_of(texts: list[str]) -> list[str]:
    """Bullet lines, or one line with "A, B and C", -> [A, B, C]."""
    out: list[str] = []
    for t in texts:
        t = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", t).strip(" .")
        if not t:
            continue
        split = len(t) <= 160 and ("," in t or ";" in t or " and " in t)
        parts = [p.strip(" .") for p in _SPLIT_ITEMS.split(t)] if split else [t]
        out += [p for p in parts if p and p.lower() not in ("none", "n/a", "na", "-", "no")]
    return list(dict.fromkeys(out))


def _custom(detail: dict[str, Any], key: str, pattern: str) -> list[str]:
    """A custom field whose name says what it holds (Custom.ChangedModules, Custom.BusinessJustification)."""
    out = []
    for ref, value in (detail.get("extra_fields") or {}).items():
        name = re.sub(r"([a-z])([A-Z])", r"\1 \2", ref.rsplit(".", 1)[-1]).replace("_", " ")
        if re.fullmatch(rf"(?:{pattern})", name.strip(), re.I) and value not in (None, ""):
            out += plain_lines(value) or [str(value)]
    return out


def _linked(detail: dict[str, Any], relation: str | None = None, types: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    out = []
    for link in detail.get("links") or []:
        if relation and link.get("relation") != relation:
            continue
        if types and not any(t.lower() in str(link.get("type") or "").lower() for t in types):
            continue
        out.append({"id": int(link["id"]), "title": link.get("title"), "type": link.get("type"),
                    "state": link.get("state"), "relation": link.get("relation")})
    return out


def read(rt: Any, item_id: int) -> dict[str, Any]:
    """The work item as a requirement: common fields, criteria with stable ids, and the kind's own parts."""
    tfs = rt.tfs
    d = tfs.detail(int(item_id))
    kind = kind_of(tfs, d)
    pf = d.get("process_fields") or {}
    trace = d.get("traceability") or {}
    desc_lines = plain_lines(d.get("description"))
    tester = next((str(v) for k, v in (d.get("extra_fields") or {}).items()
                   if TESTER_FIELD.search(k.rsplit(".", 1)[-1]) and v), None)
    if isinstance(tester, str) and tester.startswith("{"):
        tester = None
    parents = _linked(d, "Parent")
    req: dict[str, Any] = {
        "id": int(d["id"]), "kind": kind, "kind_label": KIND_LABEL[kind], "ref": f"{KIND_PREFIX[kind]}{int(d['id'])}",
        "type": d.get("type"), "title": d.get("title") or "", "state": d.get("state"), "priority": d.get("priority"),
        "severity": d.get("severity"), "sprint": d.get("iteration_path"), "area_path": d.get("area_path"),
        "tags": d.get("tags"), "assigned_developer": d.get("assigned_to"), "assigned_tester": tester,
        "description": "\n".join(desc_lines), "url": d.get("web_url"), "rev": d.get("rev"),
        "parents": parents,  # Feature / Epic
        "attachments": d.get("attachments") or [],
        "existing_test_cases": [{"id": int(t["id"]), "title": t.get("title"), "state": t.get("state")}
                                for t in trace.get("test_cases") or []],
        "related_defects": [{"id": int(t["id"]), "title": t.get("title"), "state": t.get("state")}
                            for t in trace.get("defects") or []],
        "dependencies": _linked(d, "Predecessor") + _linked(d, "Successor"),
        "related": [x for x in _linked(d, "Related") if x["id"] not in
                    {int(t["id"]) for t in (trace.get("test_cases") or []) + (trace.get("defects") or [])}],
        "missing": [],
    }
    previous = rt.design.cases._previous_criteria(req["id"])
    if kind == "story":
        story = rt.design.cases.read_story(req["id"])  # the same criteria and ids the AI test case generator uses
        req["criteria"] = story["criteria"]
        req["business_requirements"] = req["description"]
        if not req["criteria"]:
            req["missing"].append("acceptance criteria")
    elif kind == "cr":
        req.update(_change_request(d, desc_lines, pf))
        lines = criteria_lines(d.get("acceptance_criteria")) or list(req["change"]["proposed"])
        req["criteria"] = assign_ids(lines, previous)
        for key, label in (("proposed", "proposed functionality"), ("justification", "business justification"),
                           ("modules", "changed modules"), ("workflows", "impacted workflows")):
            if not req["change"].get(key):
                req["missing"].append(label)
    else:
        req.update(_defect(rt, d, desc_lines, pf))
        req["criteria"] = assign_ids(_defect_conditions(req), previous)
        for key, label in (("steps_to_reproduce", "steps to reproduce"), ("expected", "expected result"),
                           ("actual", "actual result")):
            if not req["defect"].get(key):
                req["missing"].append(label)
    return req


def _change_request(d: dict[str, Any], desc_lines: list[str], pf: dict[str, Any]) -> dict[str, Any]:
    sec = sections(desc_lines, CR_SECTIONS)
    change: dict[str, Any] = {}
    for key, pattern in CR_SECTIONS.items():
        values = items_of(sec.get(key) or []) if key not in ("justification", "existing", "proposed") else \
            [x for x in sec.get(key) or [] if x]
        values += _custom(d, key, pattern)
        cmmi = CMMI_CR.get(key)
        if cmmi and pf.get(cmmi):
            values += plain_lines(pf[cmmi])
        change[key] = list(dict.fromkeys(values))
    if not change["proposed"] and sec.get(""):
        change["proposed"] = [x for x in sec[""] if len(x) > 12]  # an unlabelled description is the change itself
    change["test_impact"] = plain_lines(pf.get(CMMI_CR["test_impact"]))
    return {"change": change, "business_requirements": "\n".join(change["justification"] + change["proposed"])}


def _defect(rt: Any, d: dict[str, Any], desc_lines: list[str], pf: dict[str, Any]) -> dict[str, Any]:
    repro = plain_lines(d.get("repro_steps"))
    sec = sections(repro, DEFECT_SECTIONS)
    extra = sections(desc_lines, DEFECT_SECTIONS)
    for key in DEFECT_SECTIONS:  # a section the repro steps do not have may be in the description
        if not sec.get(key) and extra.get(key):
            sec[key] = extra[key]
    # repro steps without a "Steps" heading: the lines before the first heading are the steps
    steps = sec.get("steps") or sec.get("") or []
    expected = " ".join(sec.get("expected") or [])
    actual = " ".join(sec.get("actual") or []) or " ".join(plain_lines(pf.get(DEFECT_FIELDS["actual"])))
    env = " ".join(sec.get("environment") or []) or " ".join(plain_lines(pf.get(DEFECT_FIELDS["environment"])))
    try:
        comments = rt.tfs.comments(int(d["id"]))
    except QAError:
        comments = []
    related = [x for x in _linked(d) if x["relation"] in ("Related", "Parent", "Successor", "Predecessor")
               and not re.search(r"bug|defect|test case|task", str(x.get("type") or ""), re.I)]
    return {
        "defect": {
            "steps_to_reproduce": [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", s).strip() for s in steps if s.strip()],
            "expected": expected.strip(), "actual": actual.strip(), "environment": env.strip(),
            "browser": " ".join(sec.get("browser") or []).strip(),
            "system_info": " ".join(plain_lines(pf.get(DEFECT_FIELDS["system_info"]))),
            "found_in": pf.get(DEFECT_FIELDS["found_in"]), "fixed_in": pf.get(DEFECT_FIELDS["fixed_in"]),
            "resolved_reason": pf.get(DEFECT_FIELDS["resolved_reason"]),
            "proposed_fix": " ".join(plain_lines(pf.get(DEFECT_FIELDS["proposed_fix"]))),
            "related_requirements": related,
            "developer_comments": [c for c in comments if c.get("text")][:10],
        },
        "business_requirements": "",
    }


def _defect_conditions(req: dict[str, Any]) -> list[str]:
    """What a fixed defect must satisfy, in the defect's own words (the expected result, and the actual result no
    longer happening). These are the "criteria" the reproduction and fix verification test cases trace to."""
    df = req["defect"]
    out = []
    if df["expected"]:
        out.append(f"Fix verification: {df['expected'].rstrip('.')}")
    if df["actual"]:
        out.append(f"No longer reproducible: {df['actual'].rstrip('.')} does not happen")
    if not out:
        out.append(f"Fix verification: '{req['title']}' no longer occurs when the steps to reproduce are followed")
    return out


def summary_html(req: dict[str, Any]) -> str:
    """A short description of the requirement for test case and strategy descriptions."""
    link = f'<a href="{html.escape(req["url"])}">{html.escape(req["ref"])}</a>' if req.get("url") else html.escape(req["ref"])
    return f"<p><strong>{html.escape(req['kind_label'])} {link}:</strong> {html.escape(req['title'])}</p>"
