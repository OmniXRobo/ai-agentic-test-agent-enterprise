# Changelog: SkyGuard QA 23.16.0

Cumulative on 23.15.1 (commit `f40db9b`, PR #67). One upgrade for every release from 23.3.35 to 23.15.1. Everything
works offline: nothing is downloaded during the install or at run time. No database change (main database still
**23 migrations**, knowledge database still **schema 3**), no new Python dependency, no new download, browser
extension **1.6.0** (same extension ID). Earlier changes: `previous-23.15.1/`, `previous-23.15.0/` ...

## Fast voice commands (English, Arabic and both)

Cause and measurements: `ROOT_CAUSE_ANALYSIS.md`, `VOICE_PERFORMANCE_REPORT.md`.

* **Hybrid fast command engine.** Level 1: a page said by its name opens at once. Level 2: a page said with a
  slip, in Arabic or in both languages, is matched by sound and spelling (diacritics, alef and hamza forms, ة/ه,
  ى/ي, the article ال, Arabic-Indic digits and punctuation are normalized). Level 3: real requests ("generate test
  cases for story 118") go to the rules and the local AI as before. **Navigation never calls the local AI.**
* **Pages come from the application's own menu.** All 57 pages of the left menu can be opened by voice; a page added
  to the menu later is included automatically. Each page has Arabic names (Modern Standard, Gulf usage and the
  English word in Arabic letters). "Open scheduled runs" works.
* **Not sure? It asks.** When the recognizer garbles a page name, the reply asks "Did you mean ...?" with the likely
  pages as buttons; a press opens the page.
* **The wake name is removed by sound** ("Captain", "كابتن", "جاهب تان", "كابدان" ...).
* **Arabic replies to navigation are fixed sentences** ("حاضر، فتحت الإشعارات."), with no translation call.
* **The speech model works once per command**: one encoder pass, reused for the language detection (Arabic or English
  only) and the transcription, with voice activity detection, a cap on the transcription length, warm-up at start,
  int8 on the CPU, and a CUDA GPU with float16 when one is present and `Device` is set to `auto` (CPU fallback).
* **A command ends after 0.7 s of quiet** (was 1.2 s); `Voice > Advanced: speed` sets it (0.3 to 3 s), the beam size,
  CPU threads, the device and the fast commands switch.
* **Advanced diagnostics: voice performance** (Voice page, advanced section only): per command the capture, end of
  speech, recognition, matching and AI times, the number of AI calls and the level, and the CPU and memory of the
  application and the speech server.
* The connection to the speech server is kept open and its ready state is cached.

## Universal Element Identification Engine

Measurements: `BROWSER_AUTOMATION_TEST_REPORT.md`.

* **One engine** (`automation/js/locator_engine.js` and `automation/locator_engine.py`) for Guided Browser
  Automation (recording and playback), self-healing, AI-Driven and Hybrid automation, Discovery, the scheduled runs
  (they use playback), the guided comparison recorder, the exported pytest files and the Edge / Chrome extension.
* **The element a person meant is recorded**: a click on an SVG icon or a span inside a control is recorded on the
  control (the button, or the clickable card or div); shadow-DOM fields, checkboxes and selects are recorded.
* **Each element keeps a fingerprint**: role, accessible name, text, label, placeholder, stable attributes, section,
  table row business key and column, nearby text, shadow hosts and a ranked list of independent locators (test id,
  id, name, role and name, label, placeholder, aria-label, title, row, section, text, anchored CSS), each with how many
  elements it matches when recorded.
* **Never the first of several**: playback uses a locator only when it matches exactly one visible element. When it
  matches several, the matches are scored against the fingerprint (row key, section, text ...) and one is used only
  when it clearly wins; otherwise the step stops with the candidates and **nothing is clicked**. Two identical
  elements side by side in the same parent are never told apart by the text before them alone.
* **Generated ids and classes are ignored** (hash-like tails such as `x-ivdi2ws`, CSS-in-JS class names), also for
  iframe selectors, so a recording survives a reload that renames everything.
* **Nested iframes and open shadow DOM** are found again; healing searches the step's iframe and open shadow roots.
* **Exported pytest / Playwright files** carry the ranked locators and the row / section hints, apply the same "one
  element or stop" rule, and open the browser chosen in Preferences (Microsoft Edge on most PCs).
* **Old recordings keep working**: their selector and alternates are tried first, exactly as before; the fingerprint
  scoring is used when they match several elements or none.
* Passwords stay out of recordings (the credential placeholder, as before); a field that records a typed suggestion
  is no longer confused with a button pressed later.

## Installer and package

* **About half the download.** The manual-install folder no longer repeats the OCR runtime wheels that Setup.exe
  already carries (`PACKAGE_SIZE_REPORT.md`). The manual installer keeps the OCR runtime the PC already has (and
  probes it); on a PC without one it stops before changing anything and says to run Setup.exe.
* **An identical OCR runtime is kept**, not unpacked again (faster, and DLLs a running OCR worker holds are never
  touched).
* New verification step "Fast voice commands and element engine (23.16.0)".
* Accepts 23.15.1 as a starting version; 23.16.0 again repairs.

## Browser extension 1.6.0

The extension and its companion load the same element engine (`lib/locator_engine.js`) before the page reader, so
the side panel's clicks, the guided learning observer and SkyGuard describe elements the same way. No new permission.
