"""23.17.0: which user stories are ready for testing, decided by the project's own process in TFS.

No state name is assumed. The rule comes from, in this order:

1. Preferences (``orchestrator.ready_states`` and ``orchestrator.ready_tags``), when the team has set them;
2. the process configuration read from TFS: the requirement types' states in the *Resolved* state category (Agile:
   Resolved), plus states whose own name says test, QA or ready (a custom "Ready for Test" state);
3. when the process has neither (Scrum: New, Approved, Committed, Done), the *In Progress* states, and the answer says
   so, because then "ready" is a guess the team should confirm in Preferences.

The current sprint is the iteration whose TFS start and finish dates contain today's date (the Windows clock).
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from ..clock import now
from ..errors import QAError

READY_NAME = re.compile(r"\b(test|testing|qa|ready|verify|verification|uat)\b", re.I)
MAX_DETAILS = 60  # stories whose links (existing test cases, bugs) are read


def _day(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def sprints(tfs: Any) -> list[dict[str, Any]]:
    """Iterations with their TFS dates (name, path as WIQL wants it, start, finish)."""
    return list(tfs.iteration_dates())


def current_sprint(tfs: Any, today: date | None = None) -> dict[str, Any] | None:
    today = today or now().date()
    dated = [s for s in sprints(tfs) if _day(s.get("start")) and _day(s.get("finish"))]
    inside = [s for s in dated if _day(s["start"]) <= today <= _day(s["finish"])]
    if inside:
        return min(inside, key=lambda s: (_day(s["finish"]) - _day(s["start"])).days)  # the innermost sprint
    started = [s for s in dated if _day(s["start"]) <= today]
    return max(started, key=lambda s: _day(s["start"])) if started else None


def resolve_sprint(tfs: Any, said: str | None) -> dict[str, Any]:
    """The iteration for "the current sprint" or "Sprint 25". Raises a QAError that says what was looked for."""
    if not said or said == "@current":
        cur = current_sprint(tfs)
        if not cur:
            raise QAError("SPRINT_NOT_FOUND", "TFS has no sprint whose dates include today, so I can't tell which is the "
                                              "current sprint. Say the sprint name, for example Sprint 25.", status=404)
        return {**cur, "how": "its TFS dates include today"}
    wanted = " ".join(said.lower().split())
    its = sprints(tfs)
    exact = [s for s in its if s["name"].lower() == wanted]
    if not exact:
        pat = re.compile(rf"\b{re.escape(wanted)}\b")
        exact = [s for s in its if pat.search(s["path"].lower())]
    if not exact:
        raise QAError("SPRINT_NOT_FOUND", f"I can't find {said} in TFS.", status=404)
    if len(exact) > 1:
        raise QAError("SPRINT_AMBIGUOUS", f"{said} matches {len(exact)} sprints: "
                      + ", ".join(s["path"] for s in exact[:6]) + ". Say the full sprint name.", status=409)
    return {**exact[0], "how": "named in the instruction"}


def rules(tfs: Any, settings: Any) -> dict[str, Any]:
    cfg = settings.section("orchestrator") if settings is not None else {}
    tags = [t.strip().lower() for t in cfg.get("ready_tags") or [] if str(t).strip()]
    configured = [s for s in cfg.get("ready_states") or [] if str(s).strip()]
    if configured:
        return {"states": configured, "tags": tags, "source": "settings",
                "explain": "the ready-for-testing states set in Preferences: " + ", ".join(configured)}
    req_types = set(tfs.types_for("requirement"))
    cats = tfs.state_categories()  # {type: {state: category}}
    resolved, named, progress = [], [], []
    for t, states in cats.items():
        if t not in req_types:
            continue
        for state, category in states.items():
            if category in ("Completed", "Removed", "Proposed"):
                continue
            if category == "Resolved":
                resolved.append(state)
            elif READY_NAME.search(state):
                named.append(state)
            elif category == "InProgress":
                progress.append(state)
    states = list(dict.fromkeys(resolved + named))
    if states:
        return {"states": states, "tags": tags, "source": "process",
                "explain": "the project's process: " + ", ".join(states) + " (the Resolved / ready-for-test states of "
                           + ", ".join(sorted(req_types)) + ")"}
    progress = list(dict.fromkeys(progress))
    return {"states": progress, "tags": tags, "source": "in_progress",
            "explain": "the process has no Resolved or ready-for-test state, so the in-progress states ("
                       + (", ".join(progress) or "none") + ") are used. Set the ready states in Preferences to change this."}


def ready_stories(tfs: Any, settings: Any, sprint: dict[str, Any], story_ids: list[int] | None = None) -> dict[str, Any]:
    """Every user story of the sprint, each marked ready or not with the reason, and existing test cases and bugs."""
    rule = rules(tfs, settings)
    found = tfs.query(category="requirement", iteration=sprint["path"], top=500)
    items = found.get("items") or []
    if story_ids:
        items = [i for i in items if int(i["id"]) in set(story_ids)] or items
    ready_states = {s.lower() for s in rule["states"]}
    out = []
    for it in items:
        state = (it.get("state") or "")
        tags = [t.strip().lower() for t in (it.get("tags") or "").split(";") if t.strip()]
        by_tag = next((t for t in tags if t in rule["tags"]), None)
        ready = state.lower() in ready_states or bool(by_tag)
        reason = (f"state {state}" if state.lower() in ready_states else f"tag {by_tag}" if by_tag
                  else f"state {state or 'unknown'} is not a ready-for-testing state")
        out.append({"id": int(it["id"]), "title": it.get("title"), "type": it.get("type"), "state": state,
                    "priority": it.get("priority"), "assigned_to": it.get("assigned_to"), "ready": ready,
                    "readiness": reason, "tags": it.get("tags")})
    for row in [r for r in out if r["ready"]][:MAX_DETAILS]:
        try:
            d = tfs.detail(row["id"])
        except QAError:
            continue
        tr = d.get("traceability") or {}
        row["description"] = _plain(d.get("description"))[:300]
        row["acceptance_criteria"] = bool(d.get("acceptance_criteria")) or bool(tr.get("acceptance_criteria"))
        row["test_cases"] = [int(x["id"]) for x in tr.get("test_cases") or []]
        row["bugs"] = [int(x["id"]) for x in tr.get("defects") or []]
        row["url"] = d.get("web_url")
    for row in out:
        row.setdefault("url", _web_url(tfs, row["id"]))
    ready = [r for r in out if r["ready"]]
    return {"sprint": sprint, "rule": rule, "stories": out, "ready": ready, "total": len(out), "truncated": found.get("truncated")}


def _web_url(tfs: Any, item_id: int) -> str | None:
    from urllib.parse import quote

    try:
        p = tfs.profile()
        return f"{p['url'].rstrip('/')}/{quote(p['project'])}/_workitems/edit/{int(item_id)}"
    except Exception:  # noqa: BLE001 - a link is a convenience
        return None


def _plain(html: Any) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", str(html or "")).split())
