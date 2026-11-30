# Source and architecture audit: 23.16.0

23.15.1 (commit `f40db9b`, PR #67) is the latest release in the source history (it is on its release branch; `main`
is at 23.15.0). 23.16.0 is built on 23.15.1, so the version goes 23.15.1 → 23.16.0.

## What 23.16.0 changes

| Area | File | Change |
|---|---|---|
| Speech server | `qa_platform/voice/whisper_server.py` | one encoder pass per command (detection limited to Arabic / English), Silero VAD, transcription length cap, warm-up, GPU float16 with CPU int8 fallback, timing breakdown in the answer |
| Speech server control | `qa_platform/voice/fw_service.py` | device setting; ready state cached 20 s |
| Page registry | `qa_platform/voice/nav_registry.py` (new) | reads the menu (`web/js/app.js` `NAV`), Arabic names for every page |
| Fast router | `qa_platform/voice/fast_router.py` (new) | Arabic / English normalization, wake-name removal by sound, levels 1 and 2, "did you mean" choices |
| Voice service | `qa_platform/voice/service.py`, `intents.py`, `api/voice.py`, `config.py` | fast path before the rules and the AI; at most one AI translation; AI call meter; `/api/voice/performance`; speed settings |
| Voice pages | `web/js/voice.js`, `web/js/pages/voice.js`, `web/js/pages/command-center.js` | end-of-speech setting, client timings, choice buttons, advanced speed settings and diagnostics |
| Element engine (browser) | `qa_platform/automation/js/locator_engine.js` (new) | `actionable`, `describe` (fingerprint, ranked locators), `find` (scored matches), selector evaluator |
| Element engine (Python) | `qa_platform/automation/locator_engine.py` (new) | `locate`, `choose` (threshold and margin), `Ambiguous` |
| Recorder, fingerprint | `automation/js/recorder.js`, `automation/js/fingerprint.js`, `automation/recorder.py` | composed path, actionable element, shadow DOM fields, engine fingerprint merged with the legacy one, iframe selectors without generated ids, suggestion detection fixed |
| Playback, healing | `automation/runner.py`, `automation/dsl.py` | one-element rule for every recorded locator, engine scoring for several matches, healing inside the step's iframe with engine candidates; new optional fingerprint fields |
| Engine loaded in | `automation/discovery.py`, `automation/recorder.py`, `automation/runner.py`, `automation/framework/studio.py`, `comparison/guided_nav.py` | `locator_engine.js` injected before the other scripts |
| pytest export | `automation/pytest_export.py` | ranked locators, row / section hints, "one element or stop", browser from Preferences |
| Extension 1.6.0 | `browser-extension/extension/lib/locator_engine.js`, `background.js`, `manifest.json`, `skyguard_agent/js/agent_dom.js` | the same engine loaded before the page reader; observer events carry the engine's locators |
| Version, installer | `qa_platform/__init__.py`, `packaging/cumulative-patch/*`, `packaging/setup/*`, `packaging/browser-extension/*` | 23.16.0; accepts 23.15.1; differential OCR runtime; manual folder without the duplicated wheels; size report |
| Tests | `tests/test_voice_fast_231600.py`, `tests/test_element_engine_231600.py`, `tests/hard_site.py`, `tests/voice_dataset/*`, `tests/test_cumulative_patch_231600.py` | new |
