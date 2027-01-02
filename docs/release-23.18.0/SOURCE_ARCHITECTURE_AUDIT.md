# Source and architecture audit: 23.18.0

23.16.1 (merge commit `4776a20`, PR #69) is the latest release. On `main` after it: PR #70 (`7a7a056`, AI QA
Orchestrator, labelled 23.17.0 in the code), PR #71 (`849af33`, Windows upgrade check and filelock audit) and PR #73
(`dd7c9fc`, Requirement-Driven QA and Guided Browser Testing, labelled 23.18.0 in the code). None of them changed
`__version__` (it stayed 23.16.1) and 23.17.0 was never packaged, so this release is numbered **23.18.0** after the
newest feature in it, and 23.16.1 is its newest baseline.

## What 23.17.0 and 23.18.0 change

| Area | Files | Change |
|---|---|---|
| Orchestrator | `qa_platform/voice/mission_plan.py`, `qa_platform/voice/mission.py`, `qa_platform/api/missions.py` | planner (English, Arabic), runner with approvals, retries, audit, report; `/api/voice/missions` |
| Ready stories | `qa_platform/tfs/readiness.py`, `qa_platform/tfs/service.py` | sprint dates, state categories, ready rule with reasons; work item details and comments |
| Application comparison | `qa_platform/comparison/ui_compare.py` | read-only Playwright comparison of two URLs |
| Voice | `qa_platform/voice/service.py`, `model.py`, `nav_registry.py`, `web/js/voice.js`, `web/js/mission-panel.js`, `web/js/pages/command-center.js` | dictation into the box, Send, plan card, live step status, new session |
| Requirement-Driven QA | `qa_platform/reqqa/*`, `qa_platform/api/reqqa.py`, `web/js/pages/requirement-qa.js` | analysis, strategy, plan and suites, cases, data, coverage, defect verification, guided testing |
| Recorder | `qa_platform/automation/recorder.py`, `service.py`, `date_rules.py` | evidence per step (screenshots, console, network), masking |
| Database | `qa_platform/storage/db.py` | migrations 24 (`missions`, `mission_audit`) and 25 (`reqqa_*`); only tables are added |
| Wiring | `qa_platform/main.py`, `runtime.py`, `config.py`, `events/names.py`, `notifications.py`, `web/js/app.js`, `web/css/app.css` | routers, services, `orchestrator` settings, events, pages |
| Version, installer | `qa_platform/__init__.py`, `packaging/cumulative-patch/*`, `packaging/setup/*`, `.github/workflows/ci.yml` | 23.18.0; accepts 23.16.1; new verify checks |
| Tests | `tests/test_orchestrator_231700.py`, `tests/test_reqqa_231800.py`, `tests/test_cumulative_patch_231800.py` | new |
