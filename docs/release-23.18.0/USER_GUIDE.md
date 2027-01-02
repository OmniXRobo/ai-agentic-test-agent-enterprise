# User guide: SkyGuard QA 23.18.0

Everything in `previous-23.16.1/USER_GUIDE.md` and `previous-23.16.0/USER_GUIDE.md` still applies. Press Ctrl+F5 once
after the upgrade. Full descriptions: `REQUIREMENT_DRIVEN_QA.md` and `VOICE_QA_ORCHESTRATOR.md`.

## Requirement-Driven QA

1. **Test Design > Requirement-Driven QA**: choose the sprint and the kinds (user stories, change requests, defects),
   or type work item ids, and press **Find**. Ready items show why they count as ready.
2. Select the items and press **Analyse**. Review the criteria, the testing types and the generated cases; edit a case
   if needed.
3. **Create strategy**, then **Create plan and suites**, then **Save test cases in TFS**. Existing plans, suites and
   matching test cases are reused.
4. **Coverage** shows each acceptance criterion and its tests. Cases that cannot be automated are listed for guided
   testing.

## Guided Browser Testing & Playwright Recorder

1. **Automation Studio > Guided Browser Testing & Playwright Recorder**: choose the work item, the start page, the
   browser and (if needed) the credential role; press **Start recording**.
2. Perform the test in the browser window, then press **Stop recording**.
3. Fill in each expected result, press **Validate** to play the generated Playwright script back, then **Approve and
   link to TFS**. Mark a step failed to prepare a draft bug with its evidence.

## Voice Radar: AI QA Orchestrator

1. Press the mic and speak: the text goes into the box. Press the mic again, correct the text, press **Send**.
2. A multi-task instruction shows a **QA plan**: check the steps and approvals, then **Approve & start** (or say
   "yes").
3. Follow the steps in COMMAND HANDOFF; use Pause, Resume, Cancel or Retry. Open **QA report** or **PDF** at the end.
4. **New session** forgets the stories and plan of the last conversation.
