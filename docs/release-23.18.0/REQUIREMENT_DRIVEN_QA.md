# Requirement-Driven QA and Guided Browser Testing & Playwright Recorder

SkyGuard reads user stories, change requests and defects from TFS, works out what has to be tested, and keeps every
artifact it makes (strategy, plan, suites, test cases, data, scripts, results, evidence, draft bugs) linked back to the
work item in TFS. Tests that cannot be automated are done by a tester in a real browser with Guided Browser Testing,
which records every step with screenshots and turns it into a reusable Playwright script.

Nothing here is a new, separate agent or a separate test store. The work is done by the agents that already exist
(Requirements Intelligence, Test Planning & Strategy, Test Suite Design, Test Case Design, Test Data Intelligence,
Automation Engineering, Guided Browser Automation, Test Execution, Defect Intelligence), and their status on the
pages comes from their own events.

## Where to find it

* **Test Design > Requirement-Driven QA** (`#/requirement-qa`): find work items, analyse them, create the test
  strategy, the test plan and suites, review and save the test cases, and see the coverage matrix.
* **Automation Studio > Guided Browser Testing & Playwright Recorder** (`#/guided-testing`): record, review,
  validate and approve guided tests.
* **Voice Radar** (AI Voice Command Center): one instruction runs the whole workflow after you approve the plan.

## One instruction

> Check TFS for the user stories ready for testing in Sprint 12. Analyse each story, review the acceptance criteria,
> create the test strategy, test plan, test suites and test cases, generate test data, create Playwright scripts for
> the test cases that can be automated, run them, identify the test cases that cannot be automated for guided browser
> testing, link all results to the original user stories in TFS and prepare draft bugs for my approval.

becomes a plan of: ready user stories, analysis, test strategy, test plan and suites, test cases, save in TFS, test
data, Playwright scripts, run, guided browser testing, draft bugs, traceability. Change requests and defects work the
same way: "Analyse change request 512 and test the new functionality and the regression areas", "Verify defect 778
and retest the fix". Follow-up instructions reuse the sprint, work items and test plan of the conversation.

The plan waits at **guided browser testing** when some test cases need a person: the step says which ones and links
to the recorder. Press Retry on the step when they are approved.

## What is produced

| Work item | Analysis | Test cases |
|---|---|---|
| User story | acceptance criteria (each with an id), business rules, roles, fields, limits, linked items, attachments | positive, negative, boundary, permission, integration, UI, API and database cases, only where the story calls for them |
| Change request | justification, existing and proposed functionality, changed modules, workflows, roles, database, API, UI and integration changes | new functionality, regression of the impacted areas, negative and boundary cases |
| Defect | steps to reproduce, expected and actual result, environment, browser, severity, developer comments, related requirements | reproduction, fix verification, negative, boundary and regression cases |

* **Test strategy**: objectives, scope, out of scope, approach, levels, the testing types with the reason each is
  needed (and only those), environments, browsers, test data, automation, regression, risks, entry and exit
  criteria, defect management, roles and execution. It is written into the test plan's description in TFS and can
  be opened as a document.
* **Test plan and suites**: suites by business functionality (the Feature / Epic, else the area) and by objective
  (Negative Testing, Boundary and Validation, Security and Permissions, Integration, API, Database, UI Changes,
  Regression, CRxxx New Functionality, BUGxxx Reproduction / Fix Verification / Regression). Existing plans and suites
  are reused.
* **Test cases**: title, requirement reference, objective, type, preconditions, steps with expected results, test
  data, priority, automation and execution status, and the acceptance criteria they trace to. Saved as TFS Test Cases
  linked *Tested By* to the work item and added to their suite. A case whose title matches an existing test case of
  the work item is reused, so running twice creates nothing twice.
* **Test data**: synthetic only (valid, invalid, missing, boundary, duplicate, special characters, dates, numbers,
  API payloads, database checks). Credentials are referenced by role (`{{CRED:role.field}}`) and resolved from
  Application Credentials at run time; production customer data is never used.
* **Coverage**: measured on acceptance criteria, not on the number of test cases: a criterion is covered when at least
  one test case traces to it. The matrix shows per work item the criteria covered, the test cases, automated /
  manual, passed / failed / blocked / not run, and lists the gaps.
* **Defect verification**: from the reproduction and fix verification results (fixed, not fixed, not verified).
  The defect's state in TFS is never changed: close or reopen it through your workflow.
* **Draft bugs**: a failed automated or guided test becomes a draft on Defect Review with the steps, expected and
  actual result, screenshots, console and network evidence, linked to the work item. It is created in TFS only
  after you approve it, with the bug id TFS returns, and a likely duplicate is shown first.

## Guided Browser Testing & Playwright Recorder

1. Choose the work item (and the test case, when it has one), the start page, the browser and, if the application
   needs a sign-in, the credential role. Press **Start recording**; a real browser window opens.
2. Perform the test. Each action is recorded with a screenshot before and after it, the validation messages shown,
   console errors and failed requests. Password, one-time code, token, card and secret fields are masked in the
   screenshots and their values are never stored (the script uses the saved credential).
3. Press **Stop recording**. The steps appear in a table: action, value, the expected result, what was observed,
   the screenshots and a status. The Playwright (Python) script is generated from the recording and can be played
   back (**Validate**) to prove it runs.
4. Fill in or confirm each expected result. SkyGuard does not take the application's behaviour as the expected
   result: approval is refused while an expected result is empty. Mark a step failed to prepare a draft bug with
   that step's evidence.
5. **Approve and link to TFS**: the TFS Test Case is created or updated (steps and expected results), linked to the
   work item, added to its suite, and the step screenshots, the script and the browser log are attached to it. A
   validated script counts as automated in the coverage; an unvalidated one counts as manual.

If the script cannot be generated or does not play back, the recorded steps, screenshots and logs are kept and can
still be approved as a manual test case.

## API

All under `/api/reqqa` (view-only accounts can read; writes need a Tester or Admin):

| Method | Path | |
|---|---|---|
| GET | `/work-items?sprint=&kinds=story,cr,defect&ids=&all=` | work items ready for testing (by the project's process rules) |
| POST | `/analyze` `{ids, scope}` | analyse; returns analyses with cases |
| GET | `/requirements/{id}` | one work item's analysis, cases and guided tests |
| PUT | `/cases/{id}` | edit a generated case before saving |
| POST | `/cases/{id}/draft-bug` `{actual}` | draft bug for a failed case |
| POST | `/strategy` `{ids, scope, label}` · GET `/strategy/{id}?format=html` | test strategy |
| POST | `/plan` `{ids, plan_id?, plan_name?, iteration?, strategy_id?}` | test plan and suites |
| POST | `/save-cases` `{ids, plan_id?}` | save the cases in TFS |
| GET | `/coverage?ids=` | coverage matrix |
| POST | `/verify-defects` `{ids}` | defect verification verdicts |
| POST | `/guided` `{requirement_id, case_id?, start_url, browser, credential_role?}` | start recording |
| GET | `/guided`, `/guided/{sid}` | sessions, one session (with live status while recording) |
| POST | `/guided/{sid}/stop` `{validate}`, `/guided/{sid}/validate` | stop, play back |
| PUT | `/guided/{sid}/steps` | edit expected results and statuses |
| POST | `/guided/{sid}/approve`, `/guided/{sid}/steps/{index}/fail` | approve into TFS, draft bug for a step |
| GET | `/guided/{sid}/screenshots/{name}`, `/guided/{sid}/script` | evidence |

## Limits

* The analysis and the test cases are built by rules from the work item's own text (no AI server is needed for
  them). A criterion with no testable statement is reported as a gap instead of getting an invented test.
* The AI test case generator of AI Test Design and the AI script generator are unchanged and still used for
  Playwright generation when the On-Premise AI is configured.
* TFS relations that a server does not support are not forced: the evidence stays in SkyGuard and is attached to the
  test case instead.
* Verified against the Azure DevOps REST double of the test suite and a real Chromium; check your own TFS process
  (work item types, custom fields such as Assigned Tester) on a test project first.
