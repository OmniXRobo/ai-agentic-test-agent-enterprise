# Security report: SkyGuard QA 23.18.0

Everything in `previous-23.16.1/SECURITY_REPORT.md` and `previous-23.16.0/SECURITY_REPORT.md` still applies.

| Check | Result |
|---|---|
| Approvals | Nothing in a plan runs before a person approves it; approval words inside the instruction itself are ignored. Only Admin and Tester accounts start plans or write through `/api/reqqa`; view-only accounts can read. |
| TFS writes | Only to the configured server with the person's PAT. Bugs stay drafts until approved on Defect Review; a defect's state is never changed. |
| Secrets | Credentials never enter a plan, its audit, a report or a recorded script (`{{CRED:role.field}}` references, resolved at run time). Password, one-time code, token, card and secret fields are masked in guided-test screenshots and their values are not stored. |
| Email | Only to addresses the person named, their own account address or the configured default; never an invented one. |
| Load and scans | High load (at or above `orchestrator.high_load_users`), stress / spike / soak, production targets and active security scans are approval gates. |
| Comparison | The application comparison only reads pages (no form is submitted). |
| Dependencies | No new application dependency; filelock 4.3.0 in the extension package's faster-whisper set (audit fix). |
| bandit | see `TEST_REPORT.md` |
