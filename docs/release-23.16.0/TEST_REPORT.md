# Test report: SkyGuard QA 23.16.0

Run on Linux (4 cores, no GPU), Python 3.13, Playwright 1.63 with headless Chromium, in the build environment on
29 November 2026. The Windows wrappers and the Setup wizard on Windows run in the repository's Windows CI.

| Suite | Result |
|---|---|
| New: `tests/test_voice_fast_231600.py` (every menu page is a voice page with Arabic names, the 49-sentence dataset routes as expected, matching under 20 ms, Arabic normalization, **navigation makes zero local AI calls** in English, Arabic and mixed, the screenshot sentence answers at once, the speech server encodes once per command with the real model) | 63 passed |
| New: `tests/test_element_engine_231600.py` (record 13 actions on the hard-components site, play back on the redesigned version in a smaller window, run the exported pytest file outside SkyGuard; ambiguity stops with nothing clicked; row key picks the right "Select") | 3 passed |
| Old against new, hard-components site (`BROWSER_AUTOMATION_TEST_REPORT.md`) | 23.15.1: 8 of 13 actions correct, 1 wrong click, 4 not found. 23.16.0: 13 of 13, 0 wrong |
| Old against new, voice (`VOICE_PERFORMANCE_REPORT.md`) | speech servers of 23.14.1, 23.15.1 and 23.16.0 on the same 180 recordings; AI calls counted for the same 49 sentences |
| Full existing suite, first run on 23.16.0 (new test files run separately, above) | 1,210 passed, 528 skipped, **7 failed** (all 7 pass on 23.15.1) |
| The 7 failures, fixed | voice: "show failed tests", "show inactive test plans", "show failed broker tests" and "update the test suites" were taken by the new fast router as page names; the fixed rules now win when they know the sentence as something more specific. Recorder: a click on the Record bar's Pause button was recorded (the bar's shadow root was not seen as the bar); a date field got a structural CSS path before its form-group label; a shadow-DOM healing candidate had no unique selector, and two identical sibling buttons were told apart only by the text before them (now offered to a person, as before) |
| After the fixes: the 40 affected test files (voice, Arabic, recorder, playback, healing, components, date picker, automation, discovery, guided comparison, extension, export, UI) | 437 passed, 3 skipped, 0 failed |
| Installer: `tests/test_cumulative_patch_231600.py` (build, apply, verify, rollback, apply again on every release tree 23.3.35 to 23.15.1; wrong version and changed file refused; automatic rollback; OCR runtime kept when identical; manual folder without wheels on a PC with a current, an older or no OCR runtime; Setup detect and repair) | 48 passed (the first run found the new 23.16.0 verify check itself broken, so every upgrade was rolled back automatically, nothing lost; fixed and re-run) |
| Security: bandit on the changed files | 0 high; 3 medium (B608) on unchanged parameterized SQL lines (`SECURITY_REPORT.md`) |

The full suite was not run a second time after the fixes (it takes 41 minutes here); the files the fixes touch were.
