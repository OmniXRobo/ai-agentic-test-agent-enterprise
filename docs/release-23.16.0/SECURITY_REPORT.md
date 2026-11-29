# Security report: SkyGuard QA 23.16.0

Everything in `previous-23.15.1/SECURITY_REPORT.md` still applies.

| Check | Result |
|---|---|
| bandit 1.9.4 on every Python module changed in 23.16.0 (`evidence/bandit-231600.json`: speech server and its control, fast router, page registry, voice service and API, element engine, runner, recorder, pytest export, guided comparison, installer, release builder; 8,004 lines) | **No high finding.** 3 medium B608 are on unchanged lines that build a `WHERE` clause from fixed column names with `?` parameters (runner) or quote table names read from `sqlite_master` (installer row counts). Low findings are deliberate best-effort `try/except` blocks (B110/B112), subprocess calls with fixed argument lists (B603/B607) and asserts. |
| Element engine | Reads the DOM and accessibility attributes only. It never changes the page, never clicks, and never reads field values: a fingerprint has no value of an input (only the label of a button-type input). It is injected only into pages the person automates, through Playwright or the extension's existing `scripting` permission. No new extension permission. |
| Secrets in recordings | Unchanged rule, re-verified on the hard-components site: a typed password is stored as the `{{CRED:role.password}}` placeholder; the test checks the typed value appears nowhere in the saved script (`test_element_engine_231600.py`). |
| Ambiguous elements | An element is used only when it matches exactly one visible element, or clearly wins the fingerprint score; otherwise nothing is clicked. |
| Voice | Navigation is matched on the PC; nothing new is sent anywhere. The performance log keeps the last 100 commands in memory with the text passed through the existing privacy redaction. |
| Speech server | Still bound to 127.0.0.1; the new device setting only accepts `cpu` and `auto`. |
| Installer | The manual installer refuses, before any change, when the OCR runtime it needs is neither in the folder nor already installed. User data, evidence and backups are never deleted. |
