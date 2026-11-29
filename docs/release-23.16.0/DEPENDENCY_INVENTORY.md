# Dependency inventory: SkyGuard QA 23.16.0

> **23.16.0:** no new Python package and no new download. `fast_router.py`, `nav_registry.py` and `locator_engine.py`
> use only the Python standard library. The speech server uses the Silero VAD model that is part of the
> faster-whisper wheel already installed (`faster_whisper/assets`). `locator_engine.js` is plain JavaScript injected
> through Playwright or the extension's existing `scripting` permission. The OCR runtime wheels are exactly the ones
> 23.15.1 shipped (`packaging/setup/ocr-wheels.txt`). The full inventory is unchanged:
> `previous-23.15.1/DEPENDENCY_INVENTORY.md`.
