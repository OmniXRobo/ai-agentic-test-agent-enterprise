# Changelog: SkyGuard QA 23.16.1

Cumulative on 23.16.0 (merge commit `8e822e3`, PR #68). One upgrade for every release from 23.3.35 to 23.16.0.
Everything works offline. No database change (main database still **23 migrations**, knowledge database still
**schema 3**), no new Python dependency, browser extension still **1.6.0**. Earlier changes: `previous-23.16.0/`,
`previous-23.15.1/` ...

## Test Cases page: many test cases created in a suite at once

Cause: `ROOT_CAUSE_ANALYSIS.md`.

* **Select all + "Create selected test cases in this suite" works.** It stopped with "Not found on the TFS server."
  while one case at a time worked: all cases went to TFS in one request, with the "Reuse existing #..." picks, and TFS
  refused the whole request when it could not find one of those test cases.
* **A reused test case TFS cannot find becomes a new test case**, made from the generated case and linked to the
  user story and its criteria.
* **One refused test case no longer stops the others.** It is listed with TFS's own reason and marked "not in the
  suite yet"; Create adds it later without creating it again.
* **No duplicates on retry**: each test case is recorded the moment TFS creates it.
* **No double create**: while "Create in TFS when done" is still working the run shows as running and Create waits.
* The closest existing test case is proposed for reuse (it was the last one listed), and a test case is sent once
  even when two generated cases reuse it.
* AI Test Design publishing uses the same suite add.

## TFS messages

* Every "Not found on the TFS server" message says what TFS could not find (its own text), for every page.
