# Package size report: SkyGuard QA 23.16.0

Measured on the built files (bytes as stored in the zip); nothing here is estimated.

| | Previous release zip | This release zip | Change |
|---|---:|---:|---:|
| Size | 229.0 MB (240,148,221 bytes) | 117.8 MB (123,558,006 bytes) | 48.5% smaller |
| Files | 660 | 669 | +9 |

Previous: `SkyGuard_SGQA-23.3.35_to_Latest_Cumulative_Patch.zip`.

## Largest components of this release

| Component | Size in zip | Previous | Why it is needed |
|---|---:|---:|---|
| SkyGuard_SGQA-23.3.35_to_Latest_Offline_Setup.exe | 113.5 MB | 113.5 MB | the installer with its payload: the application files, the offline OCR runtime wheels (RapidOCR, ONNX Runtime, OpenCV, NumPy, Pillow ...) and the installer itself |
| Manual_Install/app | 2.8 MB | 2.8 MB | the changed application files (the cumulative upgrade from 23.3.35) |
| Manual_Install/tests | 0.4 MB | 0.4 MB | the regression tests and their offline fixture sites (VERIFY_PATCH.cmd) |
| Manual_Install/browser-extension-update | 0.3 MB | 0.2 MB | the extension 1.6.0 and its companion update |
| Manual_Install/previous-23.12.0 | 0.0 MB | 0.0 MB | release document or check file |
| Manual_Install/previous-23.15.0 | 0.0 MB | 0.0 MB | release document or check file |
| Manual_Install/previous-23.14.0 | 0.0 MB | 0.0 MB | release document or check file |
| SHA256SUMS.txt | 0.0 MB | 0.0 MB | release document or check file |

## What was removed and why

* The second copy of the OCR runtime wheels in `Manual_Install/ocr-runtime/wheels` (111.4 MB in the previous zip). The same wheels are inside Setup.exe. The manual installer keeps their SHA-256 list. On a PC that already has this runtime (23.15.x) it is kept; an earlier release's runtime (23.9.0 to 23.14.1) is kept and the OCR engine is checked during verification; on a PC with no OCR runtime it stops before changing anything and asks for Setup.exe.
* Never in the package: logs, screenshots and run evidence, caches and `__pycache__`, old zips, databases, git history, node_modules, and the speech / language models (the installed ones are reused).

## What was kept on purpose

* Every runtime dependency the application needs offline: the OCR runtime (in Setup.exe), the application files, the extension update, the logos, robot images and fonts under `web/`.
* The release documents and the regression tests (small).
