SkyGuard QA 23.18.0 - cumulative upgrade from SGQA-23.3.35 (Requirement-Driven QA, Guided Browser Testing &
Playwright Recorder and the AI QA Orchestrator in Voice Radar, on top of 23.16.1)
===============================================================================================

WHAT THIS IS
  One upgrade that brings any installed SkyGuard QA from 23.3.35, 23.4.0, 23.5.0, 23.6.0, 23.6.1, 23.7.0, 23.7.1,
  23.7.2, 23.8.0, 23.9.0, 23.10.0, 23.11.0, 23.11.1, 23.11.2, 23.12.0, 23.13.0, 23.13.1, 23.13.2, 23.13.3, 23.14.0,
  23.14.1, 23.15.0, 23.15.1, 23.16.0 or 23.16.1 to 23.18.0, including every release in between. Any other version is refused and nothing is
  changed. No internet. Windows 10 (1909 or later) or Windows 11.

  New in 23.18.0 (details: PATCH_CHANGELOG.md, REQUIREMENT_DRIVEN_QA.md, VOICE_QA_ORCHESTRATOR.md,
  fixes: ROOT_CAUSE_ANALYSIS.md, limits: KNOWN_LIMITATIONS.md):
  - REQUIREMENT-DRIVEN QA (Test Design). User stories, change requests and defects from TFS are analysed into a
    test strategy, a test plan with suites, test cases, synthetic test data and a coverage matrix measured on the
    acceptance criteria. Everything is saved in TFS linked to the work item; running it twice creates nothing twice.
    Failed tests become draft bugs that reach TFS only after you approve them.
  - GUIDED BROWSER TESTING & PLAYWRIGHT RECORDER (Automation Studio). Perform a test in a real browser: each step is
    recorded with screenshots, console errors and failed requests (passwords, codes and tokens masked). A Playwright
    script is generated and played back, and the approved test case goes to TFS with its evidence.
  - AI QA ORCHESTRATOR IN VOICE RADAR (23.17.0, not released on its own). The mic writes into the box, Send sends it.
    A QA instruction becomes a plan with the agent for each step and the approvals it needs; after you approve it,
    the existing agents run it step by step with live status, Pause / Resume / Cancel / Retry, a QA report and email.
  - Fixes: "what is running" while an agent runs; time values recorded near midnight.
  - Two new database migrations (24 and 25, tables only). Everything from 23.16.1 and earlier is kept.

  New in 23.16.1 (details: previous-23.16.1/PATCH_CHANGELOG.md):
  - "CREATE SELECTED TEST CASES IN THIS SUITE" WORKS WITH SELECT ALL. Test Cases page: with many generated test
    cases selected it stopped with "Not found on the TFS server." while one test case at a time worked. All the
    selected cases went to TFS in one request, including the cases set to "Reuse existing #..."; when TFS could not
    find one of those test cases it refused the whole request. Now:
    * a reused test case TFS cannot find (deleted, or in another project) is replaced by a new test case,
    * the other test cases reach the suite even when TFS refuses one; that one is listed with TFS's own reason
      and marked "not in the suite yet", and Create adds it later without creating it again,
    * each test case is recorded the moment TFS creates it, so a retry never creates duplicates,
    * the closest existing test case is proposed for reuse (was the last one listed), and each one is sent once,
    * Create waits while "Create in TFS when done" is still working on the same cases (no double create).
  - Every "Not found on the TFS server" message now says what TFS could not find.
  - Everything from 23.16.0 and earlier is kept (no database change).

  New in 23.16.0 (details: previous-23.16.0/PATCH_CHANGELOG.md, measurements:
  previous-23.16.0/VOICE_PERFORMANCE_REPORT.md and previous-23.16.0/BROWSER_AUTOMATION_TEST_REPORT.md):
  - VOICE COMMANDS ANSWER FAST. "Open notifications", "افتح الإشعارات", "open scheduled runs": page names are matched
    on this PC in milliseconds, from the application's own menu (every page, English and Arabic names), and the
    local AI is never called for them. Arabic used to wait for up to four local AI calls; it no longer does.
  - THE SPEECH MODEL WORKS ONCE PER COMMAND instead of two to four times ("English and Arabic" detected the
    language, then transcribed, then transcribed again in Arabic). Measured on the same PC and model: Arabic
    median 2.4 s -> 1.6 s (slowest 10 %: 3.6 s -> 1.8 s), English 2.2 s -> 1.6 s, with fewer recognition errors.
  - A spoken command ends after 0.7 s of quiet (was 1.2 s); adjustable under Voice > Advanced: speed.
  - When the recognizer garbles a page name, the voice popup asks "Did you mean ...?" with the pages as buttons,
    instead of waiting on the AI.
  - ONE ELEMENT ENGINE for Guided Browser Automation (recording and playback), self-healing, AI-Driven and Hybrid
    automation, Discovery, the guided comparison recorder, the exported pytest files and the browser extension:
    each recorded element keeps its role, name, label, row (business key), section and several independent
    locators. A click on an icon is recorded on its button. When several elements look the same (three "Select"
    buttons), the one in the recorded row is used; if they still cannot be told apart the step stops and NOTHING is
    clicked. No screen position is ever used.
  - Smaller download: the second copy of the OCR runtime in Manual_Install was removed (it is inside Setup.exe).
    An OCR runtime already installed and identical is kept instead of unpacked again.
  - Browser extension 1.6.0 (same extension ID): the same element engine.

  New in 23.15.1 (details: previous-23.15.1/PATCH_CHANGELOG.md):
  - "GENERATE TEST CASES WITH AI" ON THE TEST CASES PAGE WORKS WITH THE LOCAL MODEL. It stopped with "The
    On-Premise AI did not return valid structured output" while AI Test Design worked for the same story. The Test
    Cases page did not send the answer format to the AI server (AI Test Design always did); now it does, and an
    almost-right answer is repaired instead of refused, case by case.
  - FASTER, SAME QUALITY: the AI server enforces valid criterion ids and at least two steps per case, texts stay
    short, and only the cases the quality rules flag are reviewed a second time.
  - The browser companion answers a refused request cleanly on Windows.
  - Everything from 23.15.0 and earlier is kept (no database change).

  New in 23.15.0 (details: previous-23.15.0/PATCH_CHANGELOG.md):
  - CREATE TFS DEFECT WORKS FROM EVERY RESULT. Vulnerability Scanning, Execution History (a failed run and a run you
    stopped) and Performance Results (passed or failed) answered "Request validation failed"; they now open a
    preview and create the defect. The page sent the severity as a number and the API asked for text: that was the
    whole cause.
  - The defect reads like a defect: numbered steps with their result, Expected result, Actual result, the error, the
    browser, address, script and run - not an escaped JSON dump.
  - The evidence is attached: the run's screenshots (the failed step first), the trace, the video, the report and
    the result files are uploaded to the TFS work item. For a performance run, qa-report.pdf and metrics.json.
  - "Approve and send to TFS now" creates the bug in one step; Defect Review (review, approve, publish) is
    unchanged, a duplicate is reported instead of creating a second bug, and a TFS refusal keeps the draft.
  - THE AI AGENT IS NOW THE WORKFLOW OPERATOR (same page, same link). It stops asking twice:
    * one preview, then a plain "yes" ("go ahead", "run it", or in Arabic) runs it - no more waiting at WAITING,
    * what you typed while teaching, and the values you used last time, fill what your request leaves unsaid (the
      preview says where each value came from),
    * one request becomes many records: "create 10 trips with the same data, one per day, drivers: A, B, C",
    * your usual requests are remembered and offered as suggestions,
    * THE SIGN-IN PASSWORD AND AN AUTHORIZATION CODE YOU TYPE WHILE TEACHING ARE KEPT for you, in the Windows
      Credential Manager, masked everywhere as ******** - a one-time code (SMS, authenticator) is never kept.
  - VOICE IN THE LANGUAGE YOU SPEAK. Arabic as the recognizer writes it is understood ("open notifications",
    "open the dashboard") and answered in Arabic; "English and Arabic" really detects Arabic now; a page name said
    with a small slip still opens the page.
  - LISTEN ALWAYS: press it once in the voice popup (or in the extension's chat) and speak one request after
    another with no button in between. Press Stop listening when you are done.
  - Browser extension 1.5.0 (same extension ID): the new name, Listen always, and the agent core of 23.15.0.
    Run UPDATE_EXTENSION.cmd, then press Reload on the SkyGuard card of edge://extensions.
  - Everything from 23.14.x is kept, including your Arabic voice, speech model and voice settings (Setup checks
    this; it never downloads them).

  New in 23.14.1:
  - TFS is fast again on every TFS page for accounts with their own PAT and project; the Dashboard shows everything
    at once and never waits more than 8 seconds for TFS; Connection Test is quicker.
  - Test design, test data, script generation, voice commands, reports and defect analysis use YOUR PAT and project.

  New in 23.14.0 (details: PATCH_CHANGELOG.md, guides: USER_GUIDE.md):
  - Security Testing menu (8 screens): AI Security Assessment, Application Discovery, Vulnerability Scanning,
    Security Test Scenarios, Security Findings, Security Regression, Security Reports, Security Preferences.
    OWASP checks, read-only discovery, OWASP ZAP on this PC (optional, pre-staged), bounded fuzzing, authorization
    recorded before any run, nothing state-changing on Production.
  - Integration Testing > Red Hat Fuse Testing (8 tabs): connections (Karaf, Spring Boot, EAP or black box), route
    discovery and mapping, AI test designer, execution, monitoring, transformation comparison, results and defects.
    Read-only: routes are never started, stopped, restarted or changed.
  - Integration Testing > ActiveMQ Testing (Classic and Artemis, 8 tabs): publish and verify, consumer, retry and
    dead-letter, TTL, priority, selectors, monitoring. Only the test destinations you authorize; never purges and
    never consumes business messages.
  - The same buttons on every result: Analyze with AI, Create TFS Defect, Generate PDF Report, Email Developer,
    View Evidence, Retest (a passed result: evidence, PDF and email only).
  - Settings > Email / SMTP: company SMTP server, CA certificate, allowed recipient domains, attachment limits,
    developer directory, Test connection and the send history. Nothing is sent before you press Send and confirm.
  - Dashboard figures for Security, Fuse, ActiveMQ and the shared actions (click to open the items behind them).
  - Agent Workflow lists the new agents; voice commands open the new screens (English and Arabic); Voice settings
    have Test microphone, Test Arabic transcription and Test command interpretation.
  - Your Arabic voice and speech model are kept exactly as installed (Setup checks this; it never downloads them).

  WHERE IS THE SKYGUARD QA FOLDER? (INSTALL_ARABIC_VOICE.cmd, GET_ARABIC_VOICE.ps1, INSTALL_SPEECH_MODEL.cmd)
    Paste this into the File Explorer address bar:  %LOCALAPPDATA%\Programs\AIAgenticTestAgent\app
    If Setup made a side-by-side copy:              %LOCALAPPDATA%\SkyGuardQA\app-23.18.0
    Or right-click the SkyGuard QA shortcut > Open file location.

  New in 23.13.3:
  - AI Agent: Arabic translated literally, page choices as buttons, replies in the language spoken; websites
    whose address changes on every visit are recognized. Browser extension 1.4.3.

  New in 23.13.2:
  - AI Agent page: a request made by voice gets a spoken reply, in English for English and in Arabic (the Arabic
    voice) for Arabic. The browser extension 1.4.2 does the same (UPDATE_EXTENSION.cmd).

  New in 23.13.1:
  - Arabic replies are spoken by an Arabic voice, male or female as you choose (Voice settings > Arabic reply voice).
    The offline Arabic voice is installed once: GET_ARABIC_VOICE.ps1 on a PC with Internet, then
    INSTALL_ARABIC_VOICE.cmd in the SkyGuard QA folder. A Windows Arabic voice (Naayf, Hoda) is used when installed.
  - The agent's name said in Arabic is understood however the recognizer spells it, and common misheard Arabic
    command words still work (for example "Captain, open page" heard badly).
  - INSTALL_SPEECH_MODEL.cmd (the Voice hint referred to it) installs the Arabic speech model offline; a model
    folder with another name (for example small.ar) is used for Arabic automatically.

  New in 23.13.0:
  - Microsoft Edge is used for AI-Driven, Discovery and Hybrid when it is chosen in Preferences; a browser that is
    not installed is replaced by the next one (Preferences, Edge, Chrome).
  - Dashboard: charts first, click any chart to see the items behind it; AI analysis at the bottom.
  - Report bar on every testing page: Generate AI result, Create TFS defect, Send email (PDF). Analytics AI.
  - Defect Review: "Assign to" is a list of the people in your TFS project.
  - Users: email, own TFS project and Personal Access Token (required); welcome email with the address, user name,
    first password and the user manual (PDF).
  - HTTPS with a friendly name (for example https://skyguard-qa/), made offline on this PC.
  - Healing is kept in the script; dynamic URLs; Guided Browser tabs; API Testing Open and TLS fixes.
  - AI Agent: Arabic commands, public websites without an account, one browser window, the lifecycle filter fix.
  - Voice: Arabic and UAE Arabic; the chosen male voice no longer answers with a female voice.

HOW TO INSTALL (5 minutes)
  1. Close SkyGuard QA.
  2. Double-click  SkyGuard_SGQA-23.3.35_to_Latest_Offline_Setup.exe
     Welcome -> Detect (finds your installation and version) -> Backup -> Install -> Verify -> Finish.
     If Windows shows "Windows protected your PC": More info -> Run anyway (the program is not code-signed).
  3. In the browser press Ctrl+F5 once. (From 23.12.0 or older: open Users and add each person's email, TFS project
     and PAT.)
  4. Arabic voice: nothing to do if it already works (it is kept). If Setup reports it missing, run
     INSTALL_ARABIC_VOICE.cmd once with the zip from GET_ARABIC_VOICE.ps1 (see above).
  5. Try voice: say "open scheduled runs" or "افتح الإشعارات"; the page opens at once. Voice > Advanced
     diagnostics shows where the time went (speech, recognition, matching).
  6. Recordings made before 23.16.0 play back as before; record again to get the new element fingerprints.

  If your PC does not allow starting the .exe: open the folder Manual_Install and double-click APPLY_PATCH.cmd.
  It does the same upgrade, with the same checks, backup and automatic restore. It does not repeat the OCR runtime
  (that is inside the .exe): it upgrades any PC that already has an OCR runtime (installed by Setup from 23.9.0 on;
  it is kept and checked), and on a PC without one it stops before changing anything and says so.

  Browser extension users: run UPDATE_EXTENSION.cmd from SkyGuard_Offline_Edge_Chrome_Agent_Extension.zip
  (extension 1.6.0), then press Reload on the SkyGuard card of edge://extensions. The extension keeps its ID, so
  nothing has to be paired or allowed again.

YOUR DATA
  Backed up before anything changes (patch-backups folder in your installation). Never deleted. If any step fails,
  the previous version is restored automatically. To undo later: patch-tools\23.18.0\ROLLBACK_PATCH.cmd.
  The Arabic voice, the speech models and the voice settings are not touched; Setup verifies they are unchanged.

IN THIS FOLDER
  SkyGuard_SGQA-23.3.35_to_Latest_Offline_Setup.exe   the installer (wizard; unattended: /S /APP="<folder>")
  INSTALLATION_GUIDE.md          step by step, unattended install, protected folders, rollback, troubleshooting
  PATCH_CHANGELOG.md             what is new in 23.18.0
  USER_GUIDE.md                  Requirement-Driven QA, guided testing and the orchestrator, step by step
  REQUIREMENT_DRIVEN_QA.md       Requirement-Driven QA and Guided Browser Testing in full
  VOICE_QA_ORCHESTRATOR.md       the AI QA Orchestrator in Voice Radar in full
  previous-23.16.0\              voice and element engine reports of 23.16.0 (measured)
  COMPATIBILITY_MATRIX.md        Fuse, ActiveMQ, ZAP, SMTP, browser and Windows versions: tested or not
  DEPENDENCY_INVENTORY.md        what each feature needs, all offline
  ROOT_CAUSE_ANALYSIS.md         what was found and changed, and why
  RELEASE_INCLUSION_MANIFEST.md  every release included (23.4.0 to 23.18.0) and what each one added
  SECURITY_REPORT.md             security checks, controls and residual risks
  sbom.cdx.json                  software bill of materials (CycloneDX 1.5)
  TEST_REPORT.md, test-results\  what was tested, passed, failed, skipped or not executed
  KNOWN_LIMITATIONS.md           what was not verified, and why
  FINAL_RELEASE_REPORT.md        summary of the release
  SOURCE_ARCHITECTURE_AUDIT.md   where each part is, and the release number
  Manual_Install\                the same upgrade without the .exe (the OCR runtime is only in the .exe)
  SHA256SUMS.txt                 SHA-256 of every file here (certutil -hashfile <file> SHA256)
