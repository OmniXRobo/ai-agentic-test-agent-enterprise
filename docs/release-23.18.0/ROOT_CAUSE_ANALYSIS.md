# Root cause analysis: SkyGuard QA 23.18.0

23.18.0 is a feature release (Requirement-Driven QA, Guided Browser Testing, the AI QA Orchestrator). These are the
defects found and fixed on the way, after 23.16.1.

## 1. The Windows upgrade failed and rolled back after the orchestrator merge (PR #71)

* **Seen:** every `setup-exe-windows` CI upgrade ended with "The upgrade did not complete" and the automatic rollback.
* **Cause:** the orchestrator added migration 24 (`missions`, `mission_audit`), but the installer's verification
  still expected schema version 23, so the check "Database migrations" failed after a correct upgrade.
* **Fix:** `install_patch.py` expects the real number of migrations (now 25, with Requirement-Driven QA), and checks
  that the six new tables exist ("Orchestrator and Requirement-Driven QA tables").

## 2. "What is running" crashed while an agent ran (PR #73)

* **Seen:** the voice status command answered with an error (`KeyError: 'name'`) whenever any agent was RUNNING.
* **Cause:** the agent state snapshot carries agent ids, not names.
* **Fix:** the registry's display name is used.

## 3. A time recorded near midnight was replayed 22 hours off (PR #73)

* **Seen:** a time-only field recorded as 12:06 AM at 10:06 PM was stored as `{{NOW-22h}}`.
* **Cause:** a time field has no day, but the offset was computed as if it had one.
* **Fix:** time-only offsets wrap to the nearest ±12 hours.

## 4. filelock audit finding (PR #71)

* filelock 4.2.5 in the extension package's faster-whisper requirements had known vulnerabilities fixed in 4.3.0;
  the pin is now 4.3.0.

(A test of the hard-components site also stopped working in 2027 because its calendar only shows December 2026; the
test now runs on a frozen date. Only the test changed.)
