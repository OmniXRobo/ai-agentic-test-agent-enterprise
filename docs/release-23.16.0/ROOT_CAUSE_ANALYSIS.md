# Root cause analysis: SkyGuard QA 23.16.0

## 1. Voice commands slow, Arabic stuck on "Understanding..."

**Reported:** in the AI Voice Command Center, "جاهب تان افتا الالانات" (the recognizer's text for "Captain, open
notifications") stayed on *Understanding...*, while "captain open agent workflow" worked. Arabic and "English and
Arabic" felt slower than in earlier releases.

**How it was found:** the speech servers of 23.14.1 and 23.15.1 were taken from the source history and run side by
side with the new one on the same 180 recordings, and each version's `VoiceService.handle` was run on the same 49
sentences with a local AI that counts its calls. Numbers: `VOICE_PERFORMANCE_REPORT.md`.

| # | Cause (measured) | Where | Fix in 23.16.0 |
|---|---|---|---|
| 1 | With language "auto", faster-whisper encodes the audio once to detect the language and again to transcribe (the encoder is ~85 % of the time); 23.15.0 (`2b377f6`) added another Arabic pass when the detection was unsure, so short Arabic commands were encoded 3 to 4 times. Short Arabic was also detected as English, French or Romanian. | `qa_platform/voice/whisper_server.py` | One encoder pass per command, reused for detection (limited to Arabic and English) and transcription; Silero VAD trims silence; a cap on the transcription length; warm-up at start; GPU (float16) with CPU int8 fallback. |
| 2 | One Arabic command could call the local AI up to 4 times (translate, intent, intent again on the word-list text, translate the reply), each with a 60 s limit; measured: 37 calls for 24 Arabic navigation commands. | `qa_platform/voice/service.py` | A local router answers navigation in milliseconds without the AI (levels 1 and 2); the AI is only used for real requests (level 3), at most once to translate, never for the retry, and the reply is translated only when it carries content. |
| 3 | "Scheduled runs" was missing from the hand-written page list; "runs" opened Execution History. | `qa_platform/voice/intents.py` | Pages are read from the menu (`web/js/app.js`) at start: 57 pages, each with its Arabic names (`nav_registry.py`). |
| 4 | The wake name as recognized ("جاهب تان", "كابدان") was not removed, so the page words did not match. | `service.py` | Removed by sound (edit distance on the consonant skeleton), also when split into two words. |
| 5 | The browser waited 1.2 s of silence after speech. | `web/js/voice.js` | 0.7 s by default, adjustable 0.3 to 3 s (Voice > Advanced: speed). |
| 6 | Each transcription made two readiness probes and opened a new connection. | `fw_service.py`, `service.py` | Ready state cached 20 s; one persistent connection. |

The screenshot sentence now gets an answer at once: the notifications page, or a question with the likely pages as
buttons. It never waits on the AI (`tests/test_voice_fast_231600.py::test_the_screenshot_sentence_answers_at_once`).

## 2. Fragile recorded steps (`#root > div > div:nth-...`, `div[aria-label="Kochi"]`)

**Reported:** Guided Browser Automation recorded selectors that depend on the page's structure or on the first of
several similar elements.

**Causes:**

* A click was recorded on the exact node under the mouse (often an SVG path or a span) and then generalized by a
  structural CSS path when the element had no stable id. A layout change, a wrapper div or a new random id broke it.
* When a recorded selector matched several elements (three "Select" buttons), playback used the first one.
* Healing (which already required a clear winner) compared candidates on a smaller fingerprint without the row key,
  section or shadow host, so identical buttons in different rows looked the same to it.
* iframes inside iframes were recorded by their (random) id; open shadow DOM fields were not recorded at all because
  `change` does not leave a shadow root.

**Fix (the Universal Element Identification Engine):** one JavaScript engine (`automation/js/locator_engine.js`) and
one Python side (`automation/locator_engine.py`) used by the recorder, playback, healing, the AI-Driven and Hybrid
automation, Discovery, the guided comparison recorder, the exported pytest files and the browser extension:

* the element a person meant is found from the event path (the button around the icon, the clickable card around the
  text);
* each element keeps a fingerprint: role, accessible name, text, label, placeholder, stable attributes, section, table
  row business key and column, nearby text, shadow hosts, and a ranked list of independent locators, each with how
  many elements it matches;
* playback uses a locator only when it matches **exactly one** visible element; several matches are scored against the
  fingerprint and one is used only when it clearly wins; otherwise the step stops and **nothing is clicked**;
* generated ids and classes (hash-like tails, CSS-in-JS names) are never used as locators or as iframe selectors.

Measured on the offline hard-components site: `BROWSER_AUTOMATION_TEST_REPORT.md`.

## 3. A large download

The 23.15.1 release zip (240.1 MB) carried the offline OCR runtime twice: inside Setup.exe and again in
`Manual_Install/ocr-runtime/wheels` (116.8 MB). 23.16.0 keeps one copy (in Setup.exe); the manual folder keeps the runtime
the PC already has (probed during verification) and stops before changing anything on a PC without one. An identical installed runtime is
kept instead of unpacked again, which also avoids touching DLLs a running OCR worker may hold (one source of
"Access is denied"). Sizes: `PACKAGE_SIZE_REPORT.md`.
