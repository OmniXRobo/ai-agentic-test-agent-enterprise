# Compatibility matrix: SkyGuard QA 23.16.0

> **23.16.0:** as 23.15.1 (`previous-23.15.1/COMPATIBILITY_MATRIX.md`). Upgrades from 23.3.35 through 23.15.1;
> 23.16.0 again repairs. Recordings and scripts of every earlier version play back unchanged (the new fingerprint
> fields are optional). Exported pytest files need Playwright for Python (any version that has
> `Locator.evaluate_all`, 1.14 or later). Speech: Faster-Whisper 1.x with CTranslate2 4.x (the bundled versions);
> GPU only with CUDA builds of CTranslate2 (not verified here). Browser extension 1.6.0 on Edge / Chrome with
> Manifest V3 (as 1.5.0).
