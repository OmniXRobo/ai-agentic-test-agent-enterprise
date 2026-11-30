# Known limitations: 23.16.0

Everything in `previous-23.15.1/KNOWN_LIMITATIONS.md` still applies. New in 23.16.0:

## Voice

* **Measured on a 4-core Linux machine without a GPU, not on your PC.** From the end of speech to the page opening is
  about 2.2 to 2.3 s there (0.7 s end-of-speech silence + about 1.5 s speech model + a few ms matching). **The 1 to 2 s
  goal is not fully reached on such a machine.** A CUDA GPU (Device: auto) or a shorter end-of-speech silence brings it
  down; neither was measurable here (no GPU, and a shorter silence is a trade-off with cutting people off).
* **The audio was synthetic** (espeak-ng / MBROLA). Synthetic Arabic is recognized much worse than a person's voice,
  so the Arabic accuracy figures (CER 0.37 to 0.61) and the Arabic end-to-end routing (14 of 80 opened directly,
  11 asked, 0 wrong) understate what a person gets. The scripts in `tests/voice_dataset/` measure your own
  recordings the same way.
* **The local AI model (Qwen2.5 1.5B) was not available here** (model downloads are blocked in the build
  environment). AI time was measured with a stand-in that takes 1 s per call; the count of calls is exact, the time
  depends on your model and PC. Navigation makes zero AI calls either way.
* **GPU support is untested**: the code chooses CUDA with float16 when CTranslate2 reports a GPU and falls back to the
  CPU, but no GPU was available to measure it. The default stays `cpu`.
* "Arabic" only (language fixed) recognition is not faster than in 23.15.1 at the median (it already encoded once);
  its slowest cases are.
* A page name garbled beyond recognition is still sent to the rules and the local AI (as before), which takes as long
  as your model takes.

## Element engine

* **Tested on the offline hard-components site and the existing fixture sites, in Chromium**, headless. Edge and
  Chrome use the same engine through Playwright; the extension's side panel was checked statically (syntax, the
  engine is loaded before the page reader, same files as SkyGuard), not in a live Edge window here.
* **Closed shadow roots** cannot be read by any script; elements inside them are not found by the fingerprint
  (open shadow roots are).
* **Canvas, image-only or pixel-drawn controls** have no DOM to identify; they are not supported (no coordinate
  clicking is used, by design).
* **Virtualized lists**: an item that is not rendered at all at playback time is not searched for by scrolling; the
  step waits for it as before. The hard site's test uses an item that is rendered.
* **The Qwen tie-breaker for ambiguous elements was not added**: when two elements are equally good, the step stops
  and shows the candidates (and, as before, offers them under Self-healing for a person to confirm). No element is
  clicked on a guess.
* Recordings made before 23.16.0 have no engine fingerprint; they play back with their recorded selectors as
  before, and the engine only steps in when those match several elements or none. Recording again gives them the
  full fingerprint.
* The recorder's existing date heuristic records a calendar date as "today + N days" when it is near today (as in
  earlier releases).

## Package

* The **manual-install folder no longer carries the OCR runtime** (it is inside Setup.exe). It upgrades a PC that
  already has an OCR runtime (installed by Setup from 23.9.0 on); a runtime older than 23.15.x is kept as it is (the
  OCR engine is probed during verification) instead of being updated to this release's wheels. On a PC without any
  OCR runtime it stops before changing anything; such a PC must run Setup.exe.
* Setup.exe is not code-signed (no certificate was supplied); Windows SmartScreen shows "Unknown publisher".
* **Windows was not available here.** The Windows wrappers (APPLY_PATCH.cmd / .ps1, UPDATE_EXTENSION), the Setup wizard
  on Windows and the OCR probe with the Windows wheels run in the repository's Windows CI, not in this build.
