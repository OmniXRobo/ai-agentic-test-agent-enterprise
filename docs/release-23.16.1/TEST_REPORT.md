# Test report: SkyGuard QA 23.16.1

Run on Linux, Python 3.13, in the build environment on 30 November 2026. The Windows wrappers and the Setup wizard on
Windows run in the repository's Windows CI.

| Suite | Result |
|---|---|
| New: `tests/test_bulk_publish_231601.py` (bulk create with a deleted reused test case: every case created, linked to its story and in the suite, criterion links moved; one refused test case does not stop the others and a retry adds it without a duplicate; everything refused: TFS's reason shown and nothing created twice; a reused test case chosen twice sent once; 404 message with TFS's reason; no legacy-API detour on a Test Plans API server; Create waits while the automatic create works), Test Plans API and legacy Test API | 13 passed |
| Full existing suite on 23.16.1 | 1,294 passed, 529 skipped, 49 failed |
| The 49 failures | 47 are `tests/test_cumulative_patch_231600.py`: the suite was collected while the tree was still 23.16.0 and the version became 23.16.1 during the run, so the 23.16.0 installer test built a 23.16.1 patch. On the 23.16.1 tree these tests skip by design (their successor is `test_cumulative_patch_231610.py`, below). The other 2 (`test_tfs_test_data_tab_2313.py`) were real: their stand-in TFS answers "add to suite" with nothing, and the new code expected the result list. Fixed (an empty answer means all were added). |
| After the fix: the affected files (`test_tfs_test_data_tab_2313.py`, `test_bulk_publish_231601.py`, `test_suite_cases.py`, `test_design.py`, `test_case_data_fixes.py`, `test_cumulative_patch_231600.py`) | 91 passed, 48 skipped (the 23.16.0 installer test), 0 failed |
| Installer: `tests/test_cumulative_patch_231610.py` (build, apply, verify, rollback, apply again on every release tree 23.3.35 to 23.16.0; wrong version and changed file refused; automatic rollback; OCR runtime kept when identical; manual folder without wheels; Setup detect and repair) | 50 passed (run before the 2-line fix above, which does not touch the installer or its checks) |
| Security: bandit on the changed Python files (`evidence/bandit-231610.json`, 4,952 lines) | 0 high; 6 medium (B608) on unchanged lines (WIQL with quoted values, SQLite with `?` parameters) |

The full suite was not run a second time after the fix (it takes 44 minutes here); the files the fix touches were.
