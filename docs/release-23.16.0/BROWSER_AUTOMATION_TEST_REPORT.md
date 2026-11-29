# Browser automation test report: SkyGuard QA 23.16.0

Measured in the build environment on 29 November 2026 in a real headless Chromium (Playwright 1.63). The site, the
tests and the comparison script are in the patch, so the run can be repeated.

## The offline hard-components site (`tests/hard_site.py`)

A booking console with no test ids at all, where **every page load gives every element a new random id and class
name** (as CSS-in-JS frameworks do). It has: a "Save changes" span in nested divs (no id, no button), a clickable SVG
icon in a div (no button), a custom dropdown, an autocomplete, a date picker, a table with three identical "Select"
buttons (the business key is the city), two identical "Delete" buttons in two address cards, a button inside an
iframe inside an iframe, an open shadow-DOM promo widget (field and button), a button that appears after an AJAX
delay, a virtualized list, a text field and a password field.

**Version B** (`?v=b`) is the same application after a redesign: sections in the reverse order, extra wrapper divs
around most controls, the table rows shuffled with a new row on top (Rome), dropdown and suggestion options in another
order, the two address cards swapped, the calendar week starting on another day (every day moves in the grid), the AJAX
answer twice as slow (1.8 s), and a narrower layout. Playback of B also runs in a **smaller window** (820 x 640 instead
of 1366 x 768).

Every action the application receives is reported to the test server, so the result is what the **application**
saw, not what the automation thinks it did.

## Test: record on version A, play back on version B

13 actions are recorded on version A with the SkyGuard recorder (`test_element_engine_231600.py`), then the same
recording is played back on version B in the smaller window.

| | 23.15.1 | **23.16.0** |
|---|---|---|
| Actions the application received correctly on B | 8 of 13 | **13 of 13** |
| **Wrong element clicked** | **1** (clicked "Select" in the **Rome** row instead of Dubai) | **0** |
| Steps whose element was not found | 4: the SVG icon (recorded as `#<random id> > svg`), the button in the nested iframe (iframe recorded by its random id), the shadow-DOM promo field (not recorded at all: only a click on the widget host), the virtualized list row | 0 |
| Run status | stops at the first missing element (the icon, after 3 actions) | PASSED |
| Typed password in the saved script | no | no (credential placeholder) |
| Playback time on B | stops after 49 s (re-run step by step: 590 s in total) | 51 s |

How the 23.15.1 column was measured: the same script (`compare_replay.py`, in the build notes) recorded and played
back with the 23.15.1 application (`f40db9b`); because 23.15.1 stops at the first missing element, the failed step
was removed and the playback repeated until it completed, to count every component.

What made the difference (23.16.0 log of the run): "2 elements match role=button[name="Delete"]; used the one that
matches the recorded element (confidence 0.96)"; the "Select" step found the row by its business key (Dubai); the
icon was recorded on its clickable container (`div[title="Refresh data"]`); the nested iframes were recorded by
their titles, not their random ids.

## Test: the exported pytest / Playwright file

The recording from version A was exported with **Download as pytest** and run as a plain Python file (outside
SkyGuard) against version B. Result: **all 13 actions received correctly**, exit code 0. The exported file carries the
ranked locators and the row / section / nearby-text hints and applies the same "one element or stop" rule.

## Test: ambiguity is never resolved by guessing

| Situation | Expected | Result |
|---|---|---|
| A step recorded with no row key whose only locator is gone; the page has four identical "Select" buttons | the step stops; nothing clicked | stopped, no "select" reached the application; the candidates were offered under Self-healing for a person to confirm |
| A recorded locator `text=Select` that now matches four buttons, with the row key "Kochi" | the Kochi row's button | clicked "Select" in the Kochi row (score 1.00 against 0.41 for the others) |

## Other checks

* Recording: the SVG icon is recorded on its container with the container's title; the nested-iframe button with an
  iframe chain of two titles; the shadow-DOM field and button are recorded; the password as a credential
  placeholder; a click on a button that appeared after typing in a field is a click, not a "suggestion".
* No recorded locator or playback uses an X/Y position.
* Healing searches the step's iframe and open shadow roots, and uses engine candidates with a minimum confidence and
  a margin over the runner-up.

## Existing suites

The existing recorder, playback, healing, component, guided-comparison, extension and export suites were run on
23.16.0: see `TEST_REPORT.md`.

## Not covered here

Microsoft Edge itself (the engine runs the same way through Playwright's Edge channel; Edge is not installed in the
build environment), a closed shadow root (not readable by any script), canvas-drawn controls, and virtualized lists
whose target row is not rendered at playback time (`KNOWN_LIMITATIONS.md`).
