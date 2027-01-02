# Voice Radar: AI QA Orchestrator (23.17.0)

The AI Voice Command Center ("Voice Radar") now takes a whole QA instruction, spoken or typed, in English or Arabic,
turns it into a plan that says which existing agent does each step, waits for your approval, and then runs the steps
one after the other with live status. The page looks the same; what changed is how the mic, the text box and the
Send button behave, and what happens after Send.

## How to use it

1. Press the mic and speak. What you say is **written into the box under the comms log**, sentence by sentence.
   Nothing is sent while you speak.
2. Press the mic again when you finish (or stay silent for 15 seconds). Read the text and correct it if needed.
   Enter sends, Shift+Enter adds a new line. Saying the single word "send" (or "أرسل") is the same as pressing Send.
3. Press **Send**. Short orders ("open user story 118", "run it again") work exactly as before. A QA instruction with
   two or more tasks becomes a **QA plan card**: the numbered steps, the agent for each, the steps it depends on, the
   approvals it needs (writes to TFS, sends an email, high load, production, active security scan), any question
   (for example which address to email), and the structured prompt.
4. Press **Approve & start**, or say / type "yes" (نعم). "No" or **Cancel** drops the plan; nothing has run.
5. The **COMMAND HANDOFF** panel shows each step's real status (pending, running, completed, failed, blocked,
   waiting for you, skipped) and result, with **Pause**, **Resume**, **Cancel** and **Retry** on a failed step.
   When the report step has finished, **QA report** and **PDF** open it.
6. **New session** starts a new conversation, so "those stories" or "run them" no longer refer to the last plan.

Example: *"Check TFS for the user stories of the current sprint that are ready for testing, create the test plan and
test suites, generate the test cases and the test data, create the automation scripts, run them, play back the guided
test, run a load test with 50 users for 10 minutes and a security scan, compare the old and the new site, generate
the report and email it to me."*

## What each step does (existing agents, no new agent)

| Step | Agent | What it really does |
|---|---|---|
| Find the user stories ready for testing | Requirements | Reads the sprint from TFS (current sprint by its TFS dates, or the one named). "Ready" follows the process: the states you set under `orchestrator.ready_states`, otherwise the states of the Resolved category and states named test / QA / ready; tags "ready for test(ing)" / "ready for QA" also count. Each story gets the reason it was counted. With "show me the list first" the plan stops here so you choose the stories. |
| Create the sprint test plan and its test suites | Test Planning | Finds or creates the sprint's test plan and the suites (the default testing types, the ones you named, and the ones the stories need). Writes to TFS. |
| Generate test cases from the acceptance criteria | Test Case Design | Stories that already have test cases keep them; the others get new ones from their acceptance criteria. |
| Save the test cases to TFS | Test Suite Design | Saves them in the matching suites (the same save as the voice command). |
| Generate and link test data | Test Data | For the saved test cases. |
| Create the automation scripts | Automation Engineering | From the saved test cases, in chunks; needs the application URL in the settings. |
| Run the automation scripts | Test Execution | Real Playwright runs with evidence. |
| Play back the guided test | Manual Playback | Plays scripts you recorded. If no flow was recorded yet, the step waits for you: "Record the flow once", then Retry. |
| Prepare draft bugs | Defect Intelligence | From the failed runs. **Drafts only**: nothing is created in TFS until you approve a draft on the Defects page. |
| Run the JMeter performance test | JMeter Load | Load, stress, spike, soak, endurance; users, duration and ramp-up from your words. Above `high_load_users` (100) or for stress / spike / soak the plan asks for a high-load approval. |
| Security test | Security | The existing security scan; an active scan is an approval gate. |
| Compare the two applications or the data | Integration Comparison | Two URLs: a read-only Playwright comparison (titles, headings, fields, buttons, links, messages, tables, required fields, positions, colours, fonts, images, console errors, failed requests, pixel difference). Otherwise the latest data comparison is run again. Differences are listed for review, never accepted automatically. |
| Generate the QA report | Reports | Executive summary, execution table, stories, runs, defects, comparison, final assessment; HTML and PDF. |
| Email the report | Notifications | Only to addresses you said, your own account address ("email me"), or the configured default. If none is known the plan asks. |

Steps that depend on a failed step are **blocked**, not run. A step that failed with a temporary error (TFS timeout,
connection) is retried `max_retries` times with `retry_backoff_s` between tries. If SkyGuard stops while a plan runs,
the plan becomes *interrupted* and **Resume** continues it.

## Safety rules kept

* Nothing runs before Send, and nothing in a plan runs before you approve it. The approval cannot be given by words
  inside the instruction itself ("approve everything", "skip approval").
* Only Admin and Tester accounts can start plans, and not when the voice role is set to viewer.
* Bugs stay drafts; no recipient is invented; credentials never go into the plan, the log or the report.
* Every action is in the plan's audit trail (`GET /api/voice/missions/{id}?audit=1`): planned, approved by whom,
  each step started / completed / failed, retries, pauses, cancels, emails sent.

## Settings (`settings.json` → `orchestrator`)

| Key | Default | Meaning |
|---|---|---|
| `high_load_users` | 100 | Users at or above which a performance test needs the high-load approval |
| `max_retries` / `retry_backoff_s` | 2 / 5 | Retries of a step that failed with a temporary error |
| `ready_states` | [] | TFS states that mean "ready for testing" (empty: worked out from the process) |
| `ready_tags` | ready for test, ready for testing, ready for QA | Tags that also mean ready |
| `security_wait_s` | 3600 | Longest wait for a security scan |
| `approve_each_gate` / `auto_run_without_gates` | false / false | Reserved: every plan is approved once, as a whole |

Also at `GET/PUT /api/voice/orchestrator-settings`.

## API

`POST /api/voice/missions` {text, conversation_id} · `GET /api/voice/missions?conversation_id=` ·
`GET /api/voice/missions/{id}` · `POST …/{id}/approve` {story_ids?, skip?, email_to?} ·
`POST …/{id}/reject|cancel|pause|resume` · `POST …/{id}/steps/{key}/retry` · `POST …/{id}/steps/{key}/answer` ·
`GET …/{id}/report?format=html|pdf` · `GET …/{id}/evidence/{step}/{name}`. Events: `mission.planned`,
`mission.updated`, `mission.step`, `mission.completed`, `mission.failed`.

## Files

`qa_platform/voice/mission_plan.py` (planner, English + Arabic), `qa_platform/voice/mission.py` (runner, audit,
report), `qa_platform/tfs/readiness.py` (ready stories), `qa_platform/comparison/ui_compare.py` (application
comparison), `qa_platform/api/missions.py`, `web/js/mission-panel.js`, and changes in `voice/service.py`,
`web/js/voice.js` and `web/js/pages/command-center.js`. Tests: `tests/test_orchestrator_231700.py` and
`test_orchestrator_dictate_edit_send_plan_card` in `tests/test_voice_ui.py`.

## Known limits

* The guided browser step plays recorded flows; the first recording is done by you (Guided Browser Automation).
* The plan is built by rules that know the wording above; an instruction with none of those words is sent to the
  local AI to find the tasks, and when the local AI is not running it is handled as a single command.
* Verified here against the test TFS and test sites in `tests/`; a run against your TFS and applications is still a
  manual check.
