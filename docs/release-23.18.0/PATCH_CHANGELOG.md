# Changelog: SkyGuard QA 23.18.0

Cumulative on 23.16.1 (merge commit `4776a20`, PR #69). One upgrade for every release from 23.3.35 to 23.16.1.
Everything works offline. Two new main-database migrations (**25** in all: 24 for the AI QA Orchestrator, 25 for
Requirement-Driven QA), knowledge database still **schema 3**, no new Python dependency, browser extension still
**1.6.0**. 23.17.0 (the AI QA Orchestrator, PR #70 and #71) was merged on `main` but never released on its own; it is
part of this release. Earlier changes: `previous-23.16.1/`, `previous-23.16.0/` ...

## Requirement-Driven QA (23.18.0, PR #73)

Details: `REQUIREMENT_DRIVEN_QA.md`.

* **Test Design > Requirement-Driven QA**: user stories, change requests and defects read from TFS are analysed
  (acceptance criteria with ids, business rules, roles, fields, limits, linked items), then turned into a **test
  strategy** (written into the test plan's description), a **test plan with suites** by functionality and objective,
  **test cases** (positive, negative, boundary, permission, integration, UI, API and database, only where the work
  item calls for them) and **synthetic test data**. Everything is saved in TFS linked *Tested By* to the work item.
  Running it twice creates nothing twice.
* **Coverage** is measured on acceptance criteria: the matrix shows each criterion, its test cases, automated or
  manual, and passed / failed / blocked / not run, and lists the gaps.
* **Defect verification** from the reproduction and fix-verification results; the defect's state in TFS is never
  changed by SkyGuard.
* A failed test becomes a **draft bug** on Defect Review with its evidence; it reaches TFS only after you approve it.

## Guided Browser Testing & Playwright Recorder (23.18.0, PR #73)

* **Automation Studio > Guided Browser Testing & Playwright Recorder**: a tester performs a test in a real browser;
  every step is recorded with screenshots before and after, validation messages, console errors and failed
  requests. Password, one-time code, token and card fields are masked and their values are never stored.
* A **Playwright (Python) script** is generated from the recording and can be played back (**Validate**).
* Expected results must be filled in before approval; **Approve and link to TFS** creates or updates the TFS test
  case with its steps, links it to the work item, adds it to its suite and attaches the screenshots, script and log.

## AI QA Orchestrator in Voice Radar (23.17.0, PR #70)

Details: `VOICE_QA_ORCHESTRATOR.md`.

* The mic **writes into the instruction box** sentence by sentence; nothing is sent while you speak. **Send** (or
  saying "send" / "أرسل") sends it.
* A QA instruction with two or more tasks becomes a **QA plan card**: numbered steps, the existing agent for each, the
  approvals it needs (TFS writes, email, high load, production, active security scan) and any question.
* **Approve & start** (or "yes" / "نعم") runs the steps one after the other with live status in COMMAND HANDOFF,
  with Pause, Resume, Cancel and Retry; steps that depend on a failed step are blocked. A plan interrupted by a
  restart can be resumed. A QA report (HTML and PDF) and an email to the addresses you named finish it.
* "Ready for testing" user stories are found from the project's own TFS process (state categories, QA / test states,
  ready tags), each with its reason.
* The **application comparison** step compares two URLs read-only with Playwright (texts, fields, buttons, tables,
  colours, fonts, console errors, pixel difference); differences are listed for review.
* **New session** starts a fresh conversation. Every action is in the plan's audit trail.

## Fixes

* Windows upgrade check after the orchestrator merge: the installer expects 25 migrations (PR #71).
* "What is running" no longer fails while an agent runs; time-only values recorded near midnight get the nearest
  offset (PR #73).
* The faster-whisper requirements of the extension package pin filelock 4.3.0 (audit fix, PR #71).

## Installer

* Accepts 23.3.35 to 23.16.1; 23.18.0 again repairs.
* New verify checks: **AI QA Orchestrator and Requirement-Driven QA (23.17.0, 23.18.0)** and **Orchestrator and
  Requirement-Driven QA tables** (`missions`, `mission_audit`, `reqqa_requirements`, `reqqa_strategies`,
  `reqqa_cases`, `reqqa_guided`); migrations expected: 25.
