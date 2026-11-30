# Final release report: SkyGuard QA 23.16.1

| Item | Status |
|---|---|
| Reported problem | Test Cases page: Select all + "Create selected test cases in this suite" stopped with "Not found on the TFS server."; one case at a time worked |
| Root cause | All selected cases went to TFS in one add-to-suite request, with the pre-selected "Reuse existing #id" picks; TFS refuses the whole request with 404 when it cannot find one id (`ROOT_CAUSE_ANALYSIS.md`) |
| Fix | Refused ids isolated, a stale reused test case replaced by a new one, each created test case recorded at once, one create per run at a time, TFS's reason shown |
| Linked to the user story | Yes, each new test case gets the Tested By link to its story when it is created (unchanged), checked by the new tests |
| Package | Cumulative 23.3.35 to 23.16.1; no database change, no new dependency, extension 1.6.0 unchanged |
| Tests | `TEST_REPORT.md`: 13 new tests passed; full suite 1,294 passed, 2 real failures fixed and re-run; installer 50 passed on every release from 23.3.35 to 23.16.0 |
| Security | `SECURITY_REPORT.md`: no high finding |
| Not verified here | Your TFS server (the fake TFS refuses a request as TFS does); Windows itself (Windows CI) (`KNOWN_LIMITATIONS.md`) |
