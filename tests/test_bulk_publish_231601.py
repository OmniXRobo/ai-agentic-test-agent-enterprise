"""23.16.1: creating many generated test cases in a suite at once ("Select all" + Create).

Before: every created and reused test case went to TFS in one "add to suite" request, and the "Reuse existing #id"
picks were part of it. When TFS could not find one of them (a reused test case that was deleted, or is in another
project) it refused the whole request with 404, the page said only "Not found on the TFS server.", the test cases
already created were not recorded (a retry created them again), and none reached the suite. One selected case
without a reuse pick worked, which is why single creates succeeded."""

from __future__ import annotations

import threading

import httpx
import pytest

from qa_platform.design import suite_cases
from qa_platform.errors import QAError
from qa_platform.tfs.client import AzureDevOpsClient
from qa_platform.tfs.service import suite_member_id
from tests.test_suite_cases import _generate, _suite, env  # noqa: F401  (fixture)


def _all(result):
    return {str(st["story"]["id"]): [tc["ref"] for tc in st["test_cases"]] for st in result["stories"]}


def _dup(result):
    s201 = next(st for st in result["stories"] if st["story"]["id"] == 201)
    return next(d for d in s201["validation"]["duplicates"] if d["kind"] == "existing")


def test_bulk_create_with_a_deleted_reused_test_case_creates_all_and_fills_the_suite(env):  # noqa: F811
    c, ado, _ = env
    run_id, result = _generate(c, _suite(c, "functional"), [201, 204])
    dup = _dup(result)
    assert dup["duplicate_of"] == 1268
    ado.items.pop(1268)  # deleted in TFS after the generation proposed reusing it
    selection = _all(result)
    total = sum(len(v) for v in selection.values())
    assert total > 2

    r = c.post(f"/api/design/suite-runs/{run_id}/publish",
               json={"selection": selection, "reuse": {f"201:{dup['ref']}": 1268}})
    assert r.status_code == 200, r.json()
    body = r.json()
    assert body["not_added"] == []
    assert all(x["action"] == "created" for x in body["created"])  # the stale reuse became a new test case
    replaced = next(x for x in body["created"] if x["ref"] == dup["ref"] and x["story_id"] == "201")
    assert replaced["replaced"] == 1268 and replaced["id"] in ado.items
    ids = {x["id"] for x in body["created"]}
    assert len(ids) == total and set(ado.suite_members[body["suite_id"]]) == ids
    # each one linked to its user story
    for x in body["created"]:
        assert ("Microsoft.VSTS.Common.TestedBy-Reverse", int(x["story_id"])) in ado.relations[x["id"]]
    # the criterion links point at the new test case, not at the deleted one
    trace = c.get("/api/design/traceability/201").json()
    linked = [t["id"] for row in trace["matrix"] for ts in row["by_testing_type"].values() for t in ts]
    assert replaced["id"] in linked
    # nothing is created twice when Create is clicked again
    again = c.post(f"/api/design/suite-runs/{run_id}/publish", json={"selection": selection}).json()
    assert {x["action"] for x in again["created"]} == {"already published"}
    assert len(ado.items) == len(set(ado.items))


def test_one_refused_test_case_does_not_stop_the_others_and_a_retry_adds_it(env):  # noqa: F811
    c, ado, _ = env
    run_id, result = _generate(c, _suite(c, "functional"), [201, 204])
    selection = _all(result)
    first_new = ado.next_id  # the id the first created test case gets
    ado.refuse_suite_ids.add(first_new)

    body = c.post(f"/api/design/suite-runs/{run_id}/publish", json={"selection": selection}).json()
    assert [f["id"] for f in body["not_added"]] == [first_new]
    assert "Test case with id" in body["not_added"][0]["message"]  # TFS's own reason reaches the person
    in_suite = set(ado.suite_members[body["suite_id"]])
    created = {x["id"] for x in body["created"]}
    assert in_suite == created - {first_new}

    run = c.get(f"/api/design/suite-runs/{run_id}").json()["result"]
    case = next(tc for st in run["stories"] for tc in st["test_cases"] if tc["published_id"] == first_new)
    assert case["in_suite"] is False and "does not exist" in case["suite_error"]

    ado.refuse_suite_ids.clear()
    count = len(ado.items)
    again = c.post(f"/api/design/suite-runs/{run_id}/publish", json={"selection": selection}).json()
    assert again["not_added"] == [] and len(ado.items) == count  # added, not created again
    assert set(ado.suite_members[body["suite_id"]]) == created


def test_every_test_case_refused_reports_the_tfs_reason(env):  # noqa: F811
    c, ado, _ = env
    run_id, result = _generate(c, _suite(c, "functional"), [201])
    ado.refuse_suite_ids.update(range(ado.next_id, ado.next_id + 50))
    r = c.post(f"/api/design/suite-runs/{run_id}/publish", json={"selection": _all(result)})
    assert r.status_code == 502
    assert "Test case with id" in r.json()["message"]
    # the created test cases are recorded, so the retry does not create them again
    run = c.get(f"/api/design/suite-runs/{run_id}").json()["result"]
    assert all(tc["published_id"] and tc["in_suite"] is False for tc in run["stories"][0]["test_cases"])


def test_add_to_suite_sends_each_id_once_and_skips_members(env):  # noqa: F811
    c, ado, _ = env
    run_id, result = _generate(c, _suite(c, "functional"), [201])
    dup = _dup(result)
    refs = _all(result)["201"]
    other = next(r for r in refs if r != dup["ref"])
    # two generated cases both reuse #1268: it is added once
    body = c.post(f"/api/design/suite-runs/{run_id}/publish", json={
        "selection": {"201": [dup["ref"], other]},
        "reuse": {f"201:{dup['ref']}": 1268, f"201:{other}": 1268}}).json()
    assert body["not_added"] == []
    assert ado.suite_add_requests[-1] == [1268]
    assert ado.suite_members[body["suite_id"]] == [1268]


def test_404_message_names_the_tfs_reason():
    def handler(request):
        return httpx.Response(404, json={"message": "VS402323: Work item type Test Case does not exist."})
    client = AzureDevOpsClient("https://tfs.local/tfs/Coll", "Shop", "pat", "6.0", transport=httpx.MockTransport(handler))
    with pytest.raises(QAError) as exc:
        client.work_item(1)
    assert exc.value.error_code == "TFS_NOT_FOUND"
    assert exc.value.message == "Not found on the TFS server: VS402323: Work item type Test Case does not exist."


def test_modern_api_reason_is_kept_on_a_server_with_the_test_plans_api():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.method == "GET":
            return httpx.Response(200, json={"value": []})
        if "/_apis/testplan/" in request.url.path:
            return httpx.Response(404, json={"message": "Test case with id 9 does not exist."})
        return httpx.Response(404, json={"message": "API not available on this server"})
    client = AzureDevOpsClient("https://tfs.local/tfs/Coll", "Shop", "pat", "6.0", transport=httpx.MockTransport(handler))
    client.suite_test_cases(1, 2)  # the server answers the Test Plans API
    with pytest.raises(QAError) as exc:
        client.add_test_cases_to_suite(1, 2, [9])
    assert "Test case with id 9" in exc.value.message
    assert not any("/_apis/test/" in p for p in calls)  # no detour through the legacy API


def test_suite_member_id_reads_both_apis():
    assert suite_member_id({"workItem": {"id": 5}}) == 5
    assert suite_member_id({"testCase": {"id": "6"}}) == 6
    assert suite_member_id({"x": 1}) is None


def test_suite_run_shows_running_while_auto_create_works_and_publish_waits(env):  # noqa: F811
    c, ado, _ = env
    from qa_platform.api import design as design_api
    run_id, result = _generate(c, _suite(c, "functional"), [201])
    design_api._publishing.add(run_id)
    try:
        assert c.get(f"/api/design/suite-runs/{run_id}").json()["status"] == "RUNNING"
        r = c.post(f"/api/design/suite-runs/{run_id}/publish", json={"selection": _all(result)})
        assert r.status_code == 409 and r.json()["error_code"] == "PUBLISH_IN_PROGRESS"
    finally:
        design_api._publishing.discard(run_id)
    lock = suite_cases._publish_locks.setdefault(run_id, threading.Lock())
    with lock:
        r = c.post(f"/api/design/suite-runs/{run_id}/publish", json={"selection": _all(result)})
        assert r.status_code == 409
    assert c.post(f"/api/design/suite-runs/{run_id}/publish", json={"selection": _all(result)}).status_code == 200
