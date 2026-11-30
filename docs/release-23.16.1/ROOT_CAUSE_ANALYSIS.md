# Root cause analysis: SkyGuard QA 23.16.1

## What was reported

Test Cases page, plan #1558, sprint "online store python\Sprint 1", suite "Functional Testing", US118 (21 generated
test cases). With **Select all** and **Create selected test cases in this suite**, a red message said
**"Not found on the TFS server."** and nothing was added to the suite. Selecting **one** test case and pressing
Create worked.

## Cause

`SuiteCaseService.publish` (`qa_platform/design/suite_cases.py`) created each selected test case, then sent **every**
created test case **and every reused one** to TFS in **one** "add test cases to suite" request
(`POST _apis/testplan/Plans/{plan}/Suites/{suite}/TestCase`, legacy `POST _apis/test/Plans/{plan}/suites/{suite}/testcases/{ids}`).

A generated case that looks like a test case already linked to the user story gets an **"On publish: Reuse existing
#id"** choice, pre-selected. US118 had 13 linked test cases, so several of the 21 new cases came with a reuse pick.
TFS refuses the whole add request with **HTTP 404** when it cannot find **one** of the ids in it (a test case that was
deleted after the generation read the story, or a linked test case that belongs to another project; the Test Plans
API answers `TestObjectNotFoundException`). One case without a reuse pick is a request with only a new id, so it
succeeded: that is why single creates worked and bulk creates did not.

Four things made it worse:

1. **The reason was dropped.** `AzureDevOpsClient._parse` turned every 404 into "Not found on the TFS server." and put
   TFS's own message only in `details`, which the page does not show. After the Test Plans API's 404 the client also
   retried the legacy Test API, whose own 404 replaced the first answer.
2. **Created test cases were not recorded.** The run was saved only after the add request succeeded. The test cases
   already created in TFS were therefore forgotten, and the next Create made them again (duplicates in TFS).
3. **A double create was possible.** With "Create in TFS when done" checked, the generation endpoint showed the run
   as finished while the automatic create was still working (only the AI Test Design endpoint waited for it), so the
   Create button could start a second create of the same cases.
4. **The reuse proposal took the last match**, not the closest: every matching option was marked `selected`, and
   the browser keeps the last one. The same existing test case could also be sent twice in one request.

## Fix (complete, no workaround)

| Where | Change |
|---|---|
| `qa_platform/tfs/service.py` `add_to_suite` | Ids sent once; test cases already in the suite left out (read first); batches of 50; when TFS refuses a batch, each test case is added on its own, so the others still reach the suite. Returns `added`, `already`, `failed` (with TFS's reason) instead of raising for the whole set. |
| `qa_platform/tfs/client.py` | A 404 message now includes TFS's reason ("Not found on the TFS server: Test case with id 4711 does not exist."). The client remembers which test management API the server answered; on a server with the Test Plans API a 404 is reported as it is, not hidden behind a legacy-API retry. |
| `qa_platform/design/suite_cases.py` `publish` | Each created test case is saved to the run as soon as TFS creates it. A reused test case TFS cannot add is replaced by a new test case made from the generated case (its criterion links move to the new one). A test case TFS still refuses is marked `in_suite: false` with the reason; Create adds it later without creating it again. One create per run at a time (409 otherwise). |
| `qa_platform/api/design.py` | The run reads as running while "Create in TFS when done" works, and Create waits for it. |
| `web/js/pages/test-cases.js` | The closest existing test case is proposed for reuse; refused test cases are listed with TFS's reason and marked "not in the suite yet" (and can be selected again). |
| `qa_platform/design/service.py` | AI Test Design publishing uses the same suite add and reports refused test cases instead of failing all. |

Each test case is still linked to its user story (Tested By) when it is created, as before.

## How it was verified

`tests/test_bulk_publish_231601.py` on the fake TFS, which now refuses a whole add request with 404 when one id is
missing (as TFS does), for both the Test Plans API and the legacy Test API: a bulk create with a deleted reused test
case creates every case, fills the suite and links each to its story; one refused test case does not stop the others
and a retry adds it without a duplicate; when TFS refuses everything the person sees TFS's reason and nothing is
created twice; a reused test case chosen twice is sent once; the 404 message carries TFS's reason; Create waits while
the automatic create works.

The real TFS server was not available here; the exact id TFS refused on your server is now shown in the message if
it ever happens again.
