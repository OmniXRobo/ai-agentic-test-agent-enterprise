# Source and architecture audit: 23.16.1

23.16.0 (merge commit `8e822e3`, PR #68) is the latest release on `main`. 23.16.1 is built on it, so the version goes
23.16.0 → 23.16.1.

## What 23.16.1 changes

| Area | File | Change |
|---|---|---|
| TFS client | `qa_platform/tfs/client.py` | 404 message with TFS's reason; remembers the test management API the server answered; suite add and suite read use it |
| TFS service | `qa_platform/tfs/service.py` | `add_to_suite` sends ids once, skips members, batches, isolates refused test cases and returns them; `suite_member_id` |
| Suite test cases | `qa_platform/design/suite_cases.py` | `publish` split into a locked `publish`, `_publish` (each created test case saved at once) and `_add_to_suite` (refused reused test case replaced by a new one, refused new test case marked `in_suite: false`); `publish_ready` re-adds cases not in the suite |
| AI Test Design | `qa_platform/design/service.py` | reports refused test cases (`not_added`) |
| API | `qa_platform/api/design.py` | suite run reads as running while the automatic create works; Create refused with 409 meanwhile |
| Test Cases page | `web/js/pages/test-cases.js` | closest reuse proposal, "not in the suite yet", refused list with TFS's reason |
| Version, installer | `qa_platform/__init__.py`, `packaging/cumulative-patch/*`, `packaging/setup/*`, `.github/workflows/ci.yml` | 23.16.1; accepts 23.16.0; new verify check |
| Tests | `tests/test_bulk_publish_231601.py`, `tests/test_cumulative_patch_231610.py`, `tests/fake_ado.py` | new; the fake TFS refuses a whole add request when one id is missing, and lists suite members |
