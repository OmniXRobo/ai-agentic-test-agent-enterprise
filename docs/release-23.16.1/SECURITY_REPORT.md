# Security report: SkyGuard QA 23.16.1

Everything in `previous-23.16.0/SECURITY_REPORT.md` still applies.

| Check | Result |
|---|---|
| Changed code | TFS requests only go to the configured server with the person's PAT, as before. No new endpoint, permission or dependency. TFS's error text shown to the person is passed through the existing JSON error body (redacted as before) and escaped on the page. |
| Concurrency | One create per generation run at a time (a lock per run, and 409 while the automatic create works), so two requests cannot create the same test cases twice. |
| bandit | see `TEST_REPORT.md` |
