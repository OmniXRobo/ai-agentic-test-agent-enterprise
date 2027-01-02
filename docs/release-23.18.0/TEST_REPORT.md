# Test report: SkyGuard QA 23.18.0

Run on Linux, Python 3.13, in the build environment on 2 January 2027. The Windows wrappers and the Setup wizard on
Windows run in the repository's Windows CI (`setup-exe-windows`, now with 23.16.1 as a baseline too).

| Suite | Result |
|---|---|
| Feature tests: `tests/test_orchestrator_231700.py` (AI QA Orchestrator: plan, approvals, run, retries, audit, report) and `tests/test_reqqa_231800.py` (Requirement-Driven QA and Guided Browser Testing against the fake TFS and a real Chromium) | 16 passed |
| Full existing suite on 23.18.0 (every test file except the installer test below) | **1,314 passed, 627 skipped, 0 failed** (43 min). Skipped: the installer tests of earlier releases (they run only on their own version), Windows-only tests and tests that need a TFS server or network this environment does not have. |
| Installer: `tests/test_cumulative_patch_231800.py` (build, apply, verify, rollback, apply again on every release tree 23.3.35 to 23.16.1; wrong version and changed file refused; automatic rollback; OCR runtime kept when identical; manual folder without wheels; side-by-side install; Setup detect and repair; 25 migrations and the six new tables after the upgrade) | **52 passed** (18 min) |
| After the bandit fix (`usedforsecurity=False` on the SHA-1 that makes a test case's de-duplication key; same value): `tests/test_reqqa_231800.py` again | 6 passed |
| Security: bandit on the Python files changed since 23.16.1 and the installer (`evidence/bandit-231800.json`) | 0 high (the one high, B324 SHA-1 for a de-duplication key, not a security use, is fixed as above); 11 medium B608: SQL built from `?` placeholders, internal column names or a clamped number, and WIQL with quoted values (`wiql_quote`); user values are never pasted into SQL unquoted |

JUnit results of these runs are in `test-results/`.
