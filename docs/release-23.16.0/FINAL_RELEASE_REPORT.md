# Final release report: SkyGuard QA 23.16.0

| Item | Status |
|---|---|
| Voice root cause | Measured, not guessed (`ROOT_CAUSE_ANALYSIS.md`): the speech model encoded each Arabic command 2 to 4 times, and Arabic navigation called the local AI (37 calls for 24 commands) |
| Speech recognition speed | 23.15.1 to 23.16.0 on the same 180 recordings: English median 2,238 to 1,558 ms (30 % faster), Arabic 2,413 to 1,608 ms (33 % faster), slowest Arabic 6,189 to 2,055 ms; recognition errors lower in both languages (`VOICE_PERFORMANCE_REPORT.md`) |
| Navigation and the local AI | 0 AI calls for navigation in English, Arabic and both (was 37 for 24 Arabic commands); checked on every build by `tests/test_voice_fast_231600.py` |
| Pages by voice | All 57 pages of the left menu, read from the menu itself, with Arabic names; "Open scheduled runs" works |
| 1 to 2 s goal | **Not fully reached on a 4-core PC without a GPU**: about 2.2 to 2.3 s from the end of speech (0.7 s silence + about 1.5 s speech model). GPU support is in the code but untested here |
| Element identification engine | One engine for recording, playback, healing, AI and Hybrid automation, Discovery, schedules, the guided comparison recorder, the exported pytest files and the browser extension |
| Record on one version, play back on a redesigned one (smaller window) | 23.15.1: 8 of 13 actions correct, 1 wrong element clicked, 4 not found. 23.16.0: 13 of 13, 0 wrong (`BROWSER_AUTOMATION_TEST_REPORT.md`) |
| Ambiguity | Never resolved by guessing: the step stops with the candidates and nothing is clicked |
| Passwords | Never in recordings or exported files (credential placeholder) |
| Package | Cumulative 23.3.35 to 23.16.0; the duplicate OCR runtime copy is removed (`PACKAGE_SIZE_REPORT.md` for the measured sizes); no database change, no new dependency, extension 1.6.0 |
| Tests | `TEST_REPORT.md`: 7 regressions found by the full suite were fixed; the affected 40 files then passed (437); installer 48 passed on every release from 23.3.35 to 23.15.1 |
| Security | `SECURITY_REPORT.md`: no high finding |
| Not verified here | Windows itself (wrappers, Setup wizard and OCR probe run in the Windows CI), Microsoft Edge (same engine through Playwright's Edge channel), a GPU, the local Qwen model (a stand-in measured the call counts), real human Arabic speech (synthetic audio used) (`KNOWN_LIMITATIONS.md`) |
