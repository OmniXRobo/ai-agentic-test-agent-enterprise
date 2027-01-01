"""Synthetic test data for one generated test case, linked to it by the case's key.

Values are made up here, never copied from the application or from production: names on example.test, numbers
from the requirement's own limits, credentials only as references to Application Credentials ({{CRED:role.field}}).
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any

from .analysis import fields_in, numbers_in

SPECIAL = "Zoë O'Brien-Ångström <b>&amp;</b> 测试"


def _kind(field: str) -> str:
    f = field.lower()
    for k, rx in (("password", r"pass(word|code)|pin\b"), ("email", r"e-?mail"), ("phone", r"phone|mobile|tel"),
                  ("date", r"date|\bdob\b|birth|from|to\b|start|end|expiry"), ("amount", r"amount|price|salary|cost|fee|total"),
                  ("number", r"number|qty|quantity|count|age|\bno\b|id\b"), ("name", r"name"), ("username", r"user ?name|login"),
                  ("code", r"code|reference")):
        if re.search(rx, f):
            return k
    return "text"


def _values(field: str, kind: str, n: int, limits: list[dict[str, Any]]) -> dict[str, Any]:
    today = date.today()
    lim = next((x for x in limits if x["unit"] in ("characters", "character", "chars", "digits")), None)
    num = next((x for x in limits if x["unit"] not in ("characters", "character", "chars", "digits")), None)
    if kind == "password":
        return {"valid": "{{CRED:user.password}}", "invalid": "{{CRED:user.password}}-wrong", "missing": ""}
    if kind == "email":
        return {"valid": f"qa.user{n}@example.test", "invalid": "qa.user@", "missing": "",
                "special": f"o'brien+{n}@example.test", "duplicate": "qa.user1@example.test"}
    if kind == "phone":
        return {"valid": "+971500000" + f"{n:03d}"[-3:], "invalid": "12ab", "missing": ""}
    if kind == "date":
        return {"valid": today.isoformat(), "past": (today - timedelta(days=1)).isoformat(),
                "future": (today + timedelta(days=30)).isoformat(), "invalid": "31/02/2020", "missing": "",
                "leap_day": "2028-02-29"}
    if kind in ("amount", "number"):
        top = int(num["value"]) if num else 100
        return {"valid": str(max(1, top // 2)), "boundary_min": "0" if not num else str(top if "least" in num["text"] else 0),
                "boundary_max": str(top), "just_above": str(top + 1), "negative": "-1", "invalid": "abc", "missing": ""}
    length = int(lim["value"]) if lim else None
    base = {"name": f"Test User {n}", "username": f"qa_user_{n}", "code": f"QA-{n:04d}"}.get(kind, f"Sample {field} {n}")
    out = {"valid": base, "missing": "", "whitespace": "   ", "special": SPECIAL, "duplicate": base}
    if length:
        out.update({"boundary_max": "x" * length, "just_above": "x" * (length + 1)})
    return out


def for_case(case: dict[str, Any], criteria_text: str, roles: list[str], n: int) -> dict[str, Any]:
    text = " ".join([criteria_text, case["title"], *(s["action"] for s in case["steps"])])
    fields = fields_in(text) or ["Input"]
    limits = numbers_in(criteria_text)
    wanted = {"positive": ["valid"], "new_functionality": ["valid"], "negative": ["invalid", "missing", "whitespace"],
              "boundary": ["boundary_min", "boundary_max", "just_above"], "permission": ["valid"],
              "regression": ["valid"], "reproduction": ["valid"], "fix_verification": ["valid", "special"],
              "integration": ["valid"], "api": ["valid", "invalid"], "database": ["valid", "duplicate"],
              "ui": ["valid", "special"]}.get(case["category"], ["valid"])
    rows = []
    per_field = {f: _values(f, _kind(f), n, limits) for f in fields[:6]}
    for scenario in wanted:
        row = {"scenario": scenario, "values": {}}
        for f, vals in per_field.items():
            row["values"][f] = vals.get(scenario, vals["valid"])
        row["expected"] = "accepted" if scenario in ("valid", "special", "boundary_min", "boundary_max", "past",
                                                     "future", "duplicate") else "rejected with a message"
        if scenario == "duplicate":
            row["expected"] = "duplicate is refused or handled as the requirement says (confirm)"
        rows.append(row)
    data: dict[str, Any] = {"fields": list(per_field), "rows": rows, "synthetic": True,
                            "roles": [{"role": r, "username": "{{CRED:" + r + ".username}}",
                                       "password": "{{CRED:" + r + ".password}}"} for r in roles] or
                                     [{"role": "user", "username": "{{CRED:user.username}}",
                                       "password": "{{CRED:user.password}}"}]}
    if case["category"] in ("api", "integration") or case["testing_type"] == "api":
        data["api_payload"] = json.dumps({re.sub(r"\W+", "_", f.lower()).strip("_"): v["valid"] for f, v in per_field.items()})
    if case["category"] == "database" or case["testing_type"] == "database":
        data["database_check"] = [f"The saved record has {f} = {v['valid']!r}" for f, v in per_field.items()]
    return data


def lines(data: dict[str, Any]) -> list[str]:
    """One line per row, for the test case description in TFS."""
    out = []
    for r in data.get("rows") or []:
        vals = ", ".join(f"{k} = {v!r}" for k, v in r["values"].items())
        out.append(f"{r['scenario']}: {vals} -> {r['expected']}")
    if data.get("api_payload"):
        out.append(f"API payload: {data['api_payload']}")
    for x in data.get("database_check") or []:
        out.append(f"Database: {x}")
    return out
