"""The 23.18.0 cumulative upgrade (23.3.35 to 23.18.0: Requirement-Driven QA with Guided Browser Testing and the AI QA Orchestrator in Voice Radar; many generated test cases created in a TFS suite at once; fast voice commands and the Universal Element Identification Engine; "Generate test cases with AI" on the Test Cases page fixed and faster; TFS defects from every result, the Workflow Operator that
remembers your data and sign-in details, Arabic voice understood and answered, hands-free listening; plus every release
from 23.4.0 to 23.14.1) installed on real 23.3.35 to 23.14.1 trees (git archive of each release commit): apply, verify,
rollback, apply again, the knowledge database migration with its data kept, the automatic rollback after a failure,
refusal of a wrong version and of a changed patch file, the offline OCR runtime, the side-by-side install for a
protected application folder, the browser extension update files, the installed Arabic voice kept, and that the
installer needs no network and no administrator rights.

Not verified here (no Windows in this environment): the Windows wrappers (APPLY_PATCH.cmd / .ps1) and the OCR engine
probe with the bundled Windows wheels on Windows / Python 3.13. On Linux the installer reports the OCR probe as SKIP;
the unpacking, swap and rollback of the runtime are exercised with --force-ocr.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif('__version__ = "23.18.0"' not in (ROOT / "qa_platform" / "__init__.py").read_text(encoding="utf-8"),
                                reason="builds the patch from this checkout: only meaningful on the 23.18.0 tree")
NAME = "SkyGuard_SGQA-23.3.35_to_23.18.0_Patch_Files"
WHEELS = Path(os.environ.get("SKYGUARD_OCR_WHEELS", "/tmp/claude-0/wheels/win"))
PKG = ROOT / "packaging" / "cumulative-patch"
RELEASES = {"23.3.35": "6d448fa", "23.4.0": "53e80093fe99272f27dc424392d1fd3d746b3c7c", "23.5.0": "900e4e0",
            "23.6.0": "c229f6b", "23.6.1": "e344315", "23.7.0": "fbefa64", "23.7.1": "a15c01f", "23.7.2": "51a9a29",
            "23.8.0": "c838bf8", "23.9.0": "33b3a50", "23.10.0": "8c8dcc4",
            "23.11.0": "292743c", "23.11.1": "8e8df0d", "23.11.2": "54b69f0", "23.12.0": "fd5a117",
            "23.13.0": "e0f9ac4", "23.13.1": "0a7ed57", "23.13.2": "89a6429", "23.13.3": "9b42d1b",
            "23.14.0": "18d9fde", "23.14.1": "cd0a585", "23.15.0": "474d0b1", "23.15.1": "f40db9b", "23.16.0": "8e822e3",
            "23.16.1": "4776a20"}
AGENT = ("23.5.0", "23.6.0", "23.6.1", "23.7.0", "23.7.1", "23.7.2", "23.8.0", "23.9.0", "23.10.0",
         "23.11.0", "23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1")  # versions that have the Operations Agent (skyguard_agent)


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    try:
        for commit in RELEASES.values():
            _git("cat-file", "-e", commit)
    except (subprocess.CalledProcessError, FileNotFoundError):
        pytest.skip("the release commits are not in this checkout")
    if not list(WHEELS.glob("rapidocr-*.whl")):
        pytest.skip(f"the Windows OCR wheels are not in {WHEELS} (set SKYGUARD_OCR_WHEELS)")
    out = tmp_path_factory.mktemp("build")
    r = subprocess.run([sys.executable, str(PKG / "build_patch.py"), "--out", str(out), "--ocr-wheels", str(WHEELS)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return out / NAME


def _install(base: Path, version: str) -> tuple[Path, Path]:
    app = base / "app"
    app.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(_git("archive", "--format=tar", RELEASES[version])), mode="r:") as tar:
        members = [m for m in tar.getmembers() if m.name.split("/")[0] in ("qa_platform", "web", "skyguard_agent")]
        tar.extractall(app, members=members, filter="data")
    data = base / "data"
    data.mkdir()
    env = {**os.environ, "QA_HOME": str(data), "PYTHONDONTWRITEBYTECODE": "1"}
    subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, '.'); from qa_platform.config import Paths; "
                    "from qa_platform.storage.db import Database; d = Database(Paths().ensure().db_file); d.close()"],
                   cwd=app, env=env, check=True, capture_output=True)
    assert _version(app) == version
    if (app / "skyguard_agent").is_dir():  # 23.5.0 / 23.6.0: the agent's knowledge database with an application in it
        subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, '.'); from pathlib import Path; "
                        "from qa_platform.config import Paths; from skyguard_agent.store import Store; "
                        "s = Store(Path(Paths().ensure().root) / 'opsagent' / 'knowledge.sqlite3'); "
                        "s.execute(\"INSERT INTO applications (id, name, base_url, created_at, updated_at) VALUES "
                        "('app-1', 'FleetOps', 'http://fleet.local', 't', 't')\"); s.close()"],
                       cwd=app, env=env, check=True, capture_output=True)
    return app, data


def _run(stage: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(stage / "install_patch.py"), *args, "--skip-running-check"],
                          capture_output=True, text=True, timeout=900)


def _version(app: Path) -> str:
    for line in (app / "qa_platform" / "__init__.py").read_text().splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip("\"'")
    return "?"


def _rows(db: Path) -> dict[str, int]:
    conn = sqlite3.connect(db)
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {n: conn.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}
    finally:
        conn.close()


def test_patch_contents(built):
    manifest = json.loads((built / "PATCH_MANIFEST.json").read_text())
    assert manifest["version"] == "23.18.0"
    assert manifest["baseline"] == ["23.3.35", "23.4.0", "23.5.0", "23.6.0", "23.6.1", "23.7.0", "23.7.1", "23.7.2",
                                    "23.8.0", "23.9.0", "23.10.0", "23.11.0", "23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"]
    wheels = json.loads((built / "ocr-runtime" / "WHEELS.json").read_text())
    assert manifest["ocr_wheels"] == len(wheels) >= 5
    assert any(w.startswith("rapidocr-") for w in wheels) and any(w.startswith("onnxruntime-") for w in wheels)
    assert manifest["extension_version"] == "1.6.0"
    files = manifest["files"]
    for must in ("qa_platform/__init__.py", "qa_platform/automation/components.py",
                 "qa_platform/automation/js/components.js", "qa_platform/automation/semantic.py",
                 "qa_platform/design/service.py", "skyguard_agent/agent.py", "skyguard_agent/locator.py",
                 "web/js/pages/ops-agent.js", "web/js/pages/history.js", "skyguard_agent/understanding.py",
                 "skyguard_agent/journal.py", "skyguard_agent/assistant.py", "skyguard_agent/store.py",
                 "qa_platform/api/opsagent.py", "qa_platform/opsagent/service.py", "qa_platform/automation/runner.py",
                 "qa_platform/automation/js/recorder.js", "qa_platform/automation/recorder.py",
                 "qa_platform/automation/pytest_export.py", "web/js/pages/automation.js",
                 "qa_platform/automation/framework/steps.py", "qa_platform/automation/framework/walker.py",
                 "qa_platform/automation/framework/builder.py", "qa_platform/automation/framework/studio.py",
                 "qa_platform/automation/framework/template/utilities/reporting.py",
                 "qa_platform/automation/framework/template/utilities/locators.py",
                 "qa_platform/comparison/workspace.py", "qa_platform/comparison/formula.py",
                 "qa_platform/comparison/screen_reader.py", "qa_platform/api/workspace.py",
                 "web/js/pages/integration-workspace.js", "qa_platform/storage/db.py",
                 "qa_platform/comparison/filters.py", "qa_platform/comparison/semantics.py",
                 "qa_platform/comparison/ocr.py", "qa_platform/comparison/ocr_worker.py",
                 "qa_platform/comparison/extract_web.py", "qa_platform/automation/browser.py",
                 "skyguard_agent/autopilot.py", "skyguard_agent/navrec.py", "qa_platform/api/agent_simple.py",
                 "qa_platform/comparison/guided_nav.py", "web/js/pages/ai-agent.js", "skyguard_agent/js/agent_dom.js",
                 "qa_platform/automation/smart_wait.py", "qa_platform/automation/python_scripts.py",
                 "qa_platform/defects/service.py", "qa_platform/defects/triage.py", "qa_platform/api/defects.py",
                 "web/js/python-editor.js", "web/js/smart-wait-ui.js", "web/js/pages/defect-review.js",
                 "skyguard_agent/intent.py", "skyguard_agent/executor.py", "skyguard_agent/planner.py"):
        assert must in files, must
    assert not any("__pycache__" in f or f.startswith(("tests/", "data/")) for f in files)
    assert "web/js/pages/comparison.js" not in files  # the separate comparison pages were removed
    for tool in ("APPLY_PATCH.cmd", "APPLY_PATCH.ps1", "ROLLBACK_PATCH.cmd", "VERIFY_PATCH.cmd", "install_patch.py",
                 "UPDATE_EXTENSION.cmd", "UPDATE_EXTENSION.ps1", "DIAGNOSE_SITE.cmd", "DIAGNOSE_SITE.ps1",
                 "VERIFY_LIVE_SITE.cmd", "VERIFY_LIVE_SITE.ps1", "SHA256_CHECKSUM.txt", "stop_skyguard.ps1"):
        assert (built / tool).is_file(), tool
    for crlf in ("APPLY_PATCH.cmd", "UPDATE_EXTENSION.cmd", "UPDATE_EXTENSION.ps1", "DIAGNOSE_SITE.cmd", "DIAGNOSE_SITE.ps1"):
        assert b"\r\n" in (built / crlf).read_bytes(), crlf
    ext = built / "browser-extension-update"
    assert json.loads((ext / "extension" / "manifest.json").read_text())["version"] == "1.6.0"
    for must in ("app/companion_main.py", "app/skyguard_companion/server.py", "app/skyguard_agent/understanding.py",
                 "extension/background.js", "extension/lib/agent_dom.js", "app/skyguard_agent/navrec.py",
                 "app/skyguard_agent/autopilot.py", "app/skyguard_agent/intent.py"):
        assert (ext / must).is_file(), must
    assert not any("__pycache__" in str(p) for p in ext.rglob("*"))
    sums = dict(reversed(line.split("  ", 1)) for line in (built / "SHA256_CHECKSUM.txt").read_text().splitlines())
    assert "install_patch.py" in sums and "app/qa_platform/__init__.py" in sums
    assert "browser-extension-update/app/skyguard_agent/understanding.py" in sums
    assert "tests/site/tripcom/flights.html" in sums and "previous-23.7.0/PATCH_CHANGELOG.md" in sums
    assert "previous-23.6.1/ROOT_CAUSE_REPORT.md" in sums and "previous-23.7.1/ROOT_CAUSE_REPORT.md" in sums
    assert "PATCH_CHANGELOG.md" in sums and "USER_GUIDE.md" in sums and "tests/site/saucedemo/checkout-step-two.html" in sums
    assert "previous-23.8.0/PATCH_CHANGELOG.md" in sums and "RELEASE_INCLUSION_MANIFEST.md" in sums
    assert "previous-23.9.0/evidence/lineage-4-dubai-fail-detail.png" not in sums  # evidence stays with its release
    assert "KNOWN_LIMITATIONS.md" in sums and "SECURITY_REPORT.md" in sums and "TEST_REPORT.md" in sums
    assert "tests/site/integration_live/filters.html" in sums and "tests/site/integration_ocr/truth.json" in sums
    assert any(k.startswith("ocr-runtime/wheels/rapidocr-") for k in sums)
    assert "tests/test_ai_automation_steps_23720.py" in sums and "previous-23.7.2/PATCH_CHANGELOG.md" in sums
    assert "tests/test_integration_workspace_23800.py" in sums and "tests/site/integration/app_c.html" in sums
    assert "tests/test_integration_ocr_browser_23900.py" in sums and "tests/test_cumulative_patch_23900.py" in sums
    assert "previous-23.9.0/PATCH_CHANGELOG.md" in sums and "tests/test_guided_comparison_231000.py" in sums
    assert "tests/report_site.py" in sums and "tests/test_autopilot_231000.py" in sums
    assert "previous-23.10.0/PATCH_CHANGELOG.md" in sums and "tests/test_smart_wait_231100.py" in sums
    assert "tests/test_python_editor_231100.py" in sums and "tests/test_comparison_tfs_231100.py" in sums
    assert "tests/ajax_site.py" in sums and "tests/test_ui_231100.py" in sums
    assert "previous-23.11.0/PATCH_CHANGELOG.md" in sums and "tests/test_ai_agent_repair_231101.py" in sums
    assert "tests/transport_flow_site.py" in sums and "tests/test_ui_231101.py" in sums
    assert "tests/test_extension_130.py" in sums and "ROOT_CAUSE_ANALYSIS.md" in sums
    assert "previous-23.11.1/PATCH_CHANGELOG.md" in sums and "tests/test_missing_info_231102.py" in sums
    assert "tests/test_ui_231102.py" in sums and "tests/test_ui_231200.py" in sums and "tests/test_ui_231300.py" in sums
    assert "previous-23.12.0/PATCH_CHANGELOG.md" in sums and "app/ENABLE_HTTPS.cmd" in sums
    assert "app/INSTALL_SPEECH_MODEL.cmd" in sums and "app/INSTALL_SPEECH_MODEL.ps1" in sums and "app/GET_FASTER_WHISPER_MODEL.ps1" in sums
    assert "previous-23.14.0/PATCH_CHANGELOG.md" in sums and "tests/test_tfs_speed_231401.py" in sums
    assert "previous-23.15.0/PATCH_CHANGELOG.md" in sums and "tests/test_tfs_defect_fix_231500.py" in sums
    assert "previous-23.13.2/PATCH_CHANGELOG.md" in sums and "tests/test_arabic_page_231303.py" in sums
    for rel in ("app/qa_platform/sectest/service.py", "app/qa_platform/fusetest/service.py", "app/qa_platform/amqtest/service.py",
                "app/qa_platform/itest/actions.py", "app/web/js/result-actions.js", "app/web/js/pages/security.js",
                "app/web/js/pages/integration-testing.js", "COMPATIBILITY_MATRIX.md", "DEPENDENCY_INVENTORY.md"):
        assert rel in sums, rel
    assert "previous-23.13.0/PATCH_CHANGELOG.md" in sums and "tests/test_arabic_voice_231300.py" in sums
    assert "app/INSTALL_ARABIC_VOICE.cmd" in sums and "app/INSTALL_ARABIC_VOICE.ps1" in sums and "app/GET_ARABIC_VOICE.ps1" in sums
    assert "previous-23.11.2/PATCH_CHANGELOG.md" in sums and "tests/test_api_testing_231200.py" in sums
    app = built / "app" / "qa_platform"
    assert '__version__ = "23.18.0"' in (app / "__init__.py").read_text()
    assert "def classify" in (built / "app" / "skyguard_agent" / "intent.py").read_text()
    assert "class SmartWait" in (app / "automation" / "smart_wait.py").read_text()
    assert "class PythonScripts" in (app / "automation" / "python_scripts.py").read_text()
    assert "class Autopilot" in (built / "app" / "skyguard_agent" / "autopilot.py").read_text()
    assert "def guided_import" in (app / "comparison" / "workspace.py").read_text()
    assert "class FilterSession" in (app / "comparison" / "filters.py").read_text()
    assert "class Workspace" in (app / "comparison" / "workspace.py").read_text()
    assert "def plan_steps" in (app / "automation" / "framework" / "steps.py").read_text()
    assert "_counter_row_click" in (app / "automation" / "runner.py").read_text()
    assert "set_count" in (built / "app" / "web" / "js" / "pages" / "automation.js").read_text()


def test_installer_needs_no_network_and_no_administrator():
    here = PKG
    py = (here / "install_patch.py").read_text(encoding="utf-8")
    assert not re.search(r"^\s*(import|from)\s+(urllib|http|requests|httpx|ftplib|smtplib)\b", py, re.M)
    for f in [*here.glob("*.*"), *(here.parent / "setup").glob("*.*")]:
        text = f.read_text(encoding="utf-8", errors="replace")
        assert not re.search(r"RunAs|HKLM:|HKEY_LOCAL_MACHINE|requireAdministrator|Program Files|sc\.exe|New-Service",
                             text, re.I), f.name


def test_wrong_version_is_refused(built, tmp_path):
    app, data = _install(tmp_path / "old", "23.4.0")
    init = app / "qa_platform" / "__init__.py"
    init.write_text(init.read_text().replace("23.4.0", "23.3.31"))
    r = _run(built, "apply", "--app", str(app), "--data", str(data))
    assert r.returncode == 1 and "installs on 23.3.35, 23.4.0, 23.5.0, 23.6.0, 23.6.1, 23.7.0, 23.7.1, 23.7.2, 23.8.0, 23.9.0, 23.10.0, 23.11.0, 23.11.1, 23.11.2, 23.12.0, 23.13.0, 23.13.1, 23.13.2, 23.13.3, 23.14.0, 23.14.1, 23.15.0, 23.15.1, 23.16.0 or 23.16.1" in r.stderr
    assert "Nothing was changed" in r.stderr and "earlier patches" in r.stderr
    assert _version(app) == "23.3.31"
    # a version that is not a release (newer, or made up) is refused the same way, and detect says so
    init.write_text(init.read_text().replace("23.3.31", "23.14.2"))
    r = _run(built, "apply", "--app", str(app), "--data", str(data))
    assert r.returncode == 1 and "not one of the SkyGuard QA releases" in r.stderr and _version(app) == "23.14.2"
    d = subprocess.run([sys.executable, str(built / "install_patch.py"), "detect", "--app", str(app), "--data", str(data),
                        "--ini", str(tmp_path / "d.ini")], capture_output=True, text=True)
    out = json.loads(d.stdout)
    assert d.returncode == 3 and out["supported"] is False and out["version"] == "23.14.2"
    assert "supported=0" in (tmp_path / "d.ini").read_text(encoding="utf-16")


def test_changed_patch_file_is_refused(built, tmp_path):
    stage = tmp_path / "patch"
    shutil.copytree(built, stage)
    target = stage / "app" / "skyguard_agent" / "understanding.py"
    target.write_text(target.read_text() + "\n# changed\n")
    app, data = _install(tmp_path / "inst", "23.6.0")
    r = _run(stage, "apply", "--app", str(app), "--data", str(data))
    assert r.returncode == 1 and "damaged or changed" in r.stderr
    assert _version(app) == "23.6.0" and not (app / "skyguard_agent" / "understanding.py").exists()


def test_failure_after_copy_rolls_back(built, tmp_path):
    app, data = _install(tmp_path / "inst", "23.4.0")
    before = _rows(data / "qa_platform.sqlite3")
    r = _run(built, "apply", "--app", str(app), "--data", str(data), "--fail-after-copy")
    assert r.returncode == 1 and "previous version was restored" in r.stderr
    assert _version(app) == "23.4.0"
    assert not (app / "skyguard_agent").exists() and not (app / "PATCH_FILES_23.18.0.json").exists()
    assert _rows(data / "qa_platform.sqlite3") == before


def _knowledge(data: Path) -> tuple[int, set[str], int]:
    conn = sqlite3.connect(data / "opsagent" / "knowledge.sqlite3")
    try:
        return (conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0],
                {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")},
                conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0])
    finally:
        conn.close()


@pytest.mark.parametrize("version", list(RELEASES))
def test_apply_verify_rollback_and_apply_again(built, tmp_path, version):
    app, data = _install(tmp_path / "inst", version)
    before = _rows(data / "qa_platform.sqlite3")
    r = _run(built, "apply", "--app", str(app), "--data", str(data))
    assert r.returncode == 0, r.stdout + r.stderr
    assert _version(app) == "23.18.0"
    assert "Missing information follow-up (23.11.2)" in r.stdout and "AI Agent repair (23.11.1)" in r.stdout
    assert "API Testing and new agents (23.12.0)" in r.stdout and "Edge, healing, AI Agent, HTTPS (23.13.0)" in r.stdout
    assert "Arabic voice replies and speech model helpers (23.13.1)" in r.stdout
    assert "Spoken AI Agent replies in English and Arabic (23.13.2)" in r.stdout
    assert "Arabic commands translated literally, page choices (23.13.3)" in r.stdout
    assert "Security, Fuse, ActiveMQ, result actions, voice (23.14.0)" in r.stdout and "Arabic voice kept" in r.stdout
    assert "TFS defects from every result, Workflow Operator memory, Arabic voice (23.15.0)" in r.stdout
    assert "Test Cases page AI generation: schema, lenient JSON, faster review (23.15.1)" in r.stdout
    assert "Fast voice commands and element engine (23.16.0)" in r.stdout
    assert "Many test cases created in a suite at once (23.16.1)" in r.stdout
    assert "AI QA Orchestrator and Requirement-Driven QA (23.17.0, 23.18.0)" in r.stdout
    assert "Orchestrator and Requirement-Driven QA tables" in r.stdout
    assert "Security, Fuse and ActiveMQ tables" in r.stdout
    assert "Python editor, Smart Wait, Defect Review (23.11.0)" in r.stdout and "Review and Python tables" in r.stdout
    assert "Comparison 23.9.0 (filters, meaning)" in r.stdout and "Maximized browser policy" in r.stdout
    assert "AI Agent and guided recording (23.10.0)" in r.stdout
    assert "Offline OCR engine" in r.stdout  # SKIP on Linux: the bundled runtime is for Windows / Python 3.13
    assert "Passive learning engine (23.7.0)" in r.stdout and "Component engine (23.7.1)" in r.stdout
    assert "Step reader (23.7.2)" in r.stdout and "Integration Comparison (23.8.0)" in r.stdout
    assert "FAIL" not in r.stdout
    kver, ktables, kapps = _knowledge(data)
    assert kver == 3 and {"observations", "app_model", "conversation_state", "remembered_values", "remembered_prompts",
                          "app_secrets"} <= ktables  # 23.16.0: knowledge schema 3
    assert kapps == (1 if version in AGENT else 0)  # the agent's earlier knowledge is kept
    after = _rows(data / "qa_platform.sqlite3")
    assert all(after.get(t, 0) >= n for t, n in before.items())
    conn = sqlite3.connect(data / "qa_platform.sqlite3")
    assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 25  # 24: AI QA Orchestrator, 25: Requirement-Driven QA
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"cmp_ws_screens", "cmp_ws_state", "cmp_ws_configs", "cmp_ws_decisions"} <= tables
    assert {"api_apps", "api_tests", "api_test_versions", "api_suites", "api_runs", "api_results", "api_scripts",
            "api_audit"} <= tables
    assert {"defect_events", "script_python", "script_python_state"} <= tables
    assert {"itest_targets", "itest_runs", "itest_results", "itest_cases", "itest_audit", "sec_findings", "sec_app_maps",
            "ai_analyses", "email_outbox"} <= tables
    conn.close()

    v = _run(built, "verify", "--app", str(app), "--data", str(data))
    assert v.returncode == 0 and "FAIL" not in v.stdout, v.stdout + v.stderr

    rb = _run(built, "rollback", "--app", str(app), "--data", str(data))
    assert rb.returncode == 0, rb.stdout + rb.stderr
    assert _version(app) == version
    assert (app / "skyguard_agent" / "understanding.py").exists() == (version in ("23.7.0", "23.7.1", "23.7.2", "23.8.0",
                                                                                 "23.9.0", "23.10.0", "23.11.0", "23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"))
    assert (app / "skyguard_agent" / "autopilot.py").exists() == (version in ("23.10.0", "23.11.0", "23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"))
    assert (app / "skyguard_agent" / "intent.py").exists() == (version in ("23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"))
    assert (app / "qa_platform" / "automation" / "smart_wait.py").exists() == (version in ("23.11.0", "23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"))
    assert (app / "qa_platform" / "automation" / "python_scripts.py").exists() == (version in ("23.11.0", "23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"))
    assert (app / "web" / "js" / "python-editor.js").exists() == (version in ("23.11.0", "23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"))
    assert (app / "skyguard_agent").exists() == (version in AGENT)
    assert (app / "qa_platform" / "automation" / "components.py").exists() == (version in ("23.6.0", "23.6.1", "23.7.0",
                                                                                             "23.7.1", "23.7.2", "23.8.0",
                                                                                             "23.9.0", "23.10.0", "23.11.0", "23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"))
    assert ("_counter_row_click" in (app / "qa_platform" / "automation" / "runner.py").read_text()) is (version in ("23.7.1", "23.7.2", "23.8.0", "23.9.0", "23.10.0", "23.11.0", "23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"))
    assert (app / "qa_platform" / "automation" / "framework" / "steps.py").exists() == (version in ("23.7.2", "23.8.0", "23.9.0", "23.10.0", "23.11.0", "23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"))
    assert (app / "qa_platform" / "comparison" / "workspace.py").exists() == (version in ("23.8.0", "23.9.0", "23.10.0", "23.11.0", "23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"))
    assert (app / "qa_platform" / "comparison" / "filters.py").exists() == (version in ("23.9.0", "23.10.0", "23.11.0", "23.11.1", "23.11.2", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"))
    assert _knowledge(data)[0] == 3  # data is never deleted by a rollback (the 23.16.0 tables are ignored by older versions)
    if version in AGENT:  # the older agent opens the schema 2 knowledge database as it is
        out = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, '.'); from pathlib import Path; "
                              "from qa_platform.config import Paths; from skyguard_agent.store import Store; "
                              "s = Store(Path(Paths().ensure().root) / 'opsagent' / 'knowledge.sqlite3'); "
                              "print(s.query_one('SELECT COUNT(*) AS n FROM applications')['n']); s.close()"],
                             cwd=app, env={**os.environ, "QA_HOME": str(data)}, capture_output=True, text=True)
        assert out.returncode == 0 and out.stdout.strip() == "1", out.stderr

    again = _run(built, "apply", "--app", str(app), "--data", str(data))
    assert again.returncode == 0, again.stdout + again.stderr
    assert _version(app) == "23.18.0"
    assert json.loads((app / "PATCH_HISTORY.json").read_text())[-1] == {**json.loads(
        (app / "PATCH_HISTORY.json").read_text())[-1], "version": "23.18.0", "from": version}


# ---- the offline OCR runtime (23.9.0) and protected application folders -----------------------------------------------

def test_ocr_runtime_is_staged_swapped_and_rolled_back(built, tmp_path):
    app, data = _install(tmp_path / "inst", "23.8.0")
    site = app / "runtime" / "ocr" / "site-packages"
    site.mkdir(parents=True)
    (site / "OLD_RUNTIME.txt").write_text("the runtime that was there before")
    r = _run(built, "apply", "--app", str(app), "--data", str(data), "--force-ocr")
    assert r.returncode == 0, r.stdout + r.stderr
    for pkg in ("rapidocr", "onnxruntime", "cv2", "numpy", "PIL"):
        assert (site / pkg).is_dir(), pkg
    assert not (site / "OLD_RUNTIME.txt").exists()
    assert json.loads((site / "SKYGUARD_OCR_RUNTIME.json").read_text())["patch"] == "23.18.0"
    # the Microsoft C++ runtime that the OCR worker loads before ONNX Runtime and OpenCV (older System32 copies
    # end the worker with an access violation on Windows 10 PCs without a recent Visual C++ redistributable)
    for dll in ("msvcp140.dll", "msvcp140_1.dll", "concrt140.dll"):
        assert (site / "_msvc" / dll).is_file(), dll
    assert not (site / "Scripts").exists() and not list(site.glob("*.dll"))
    assert not list(site.parent.glob("site-packages.staging-*"))       # the staging folder became the runtime
    assert list(site.parent.glob("site-packages.before-23.18.0-*"))     # the previous runtime is kept for rollback
    # the application finds it where it looks (qa_platform.comparison.ocr.runtime_sites)
    out = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, '.'); from qa_platform.comparison import ocr; "
                          "print(ocr._bundled_site())"], cwd=app, env={**os.environ, "QA_HOME": str(data)},
                         capture_output=True, text=True)
    assert out.stdout.strip() == str(site), out.stderr
    rb = _run(built, "rollback", "--app", str(app), "--data", str(data))
    assert rb.returncode == 0, rb.stdout + rb.stderr
    assert (site / "OLD_RUNTIME.txt").read_text() == "the runtime that was there before"
    assert not (site / "rapidocr").exists()


def test_failed_apply_restores_the_previous_ocr_runtime(built, tmp_path):
    stage = tmp_path / "patch"
    shutil.copytree(built, stage)
    app, data = _install(tmp_path / "inst", "23.8.0")
    site = app / "runtime" / "ocr" / "site-packages"
    site.mkdir(parents=True)
    (site / "OLD_RUNTIME.txt").write_text("before")
    # make the verification fail after the runtime was swapped in: a broken workspace module
    bad = stage / "app" / "qa_platform" / "comparison" / "filters.py"
    bad.write_text(bad.read_text() + "\nraise RuntimeError('broken on purpose')\n")
    manifest = json.loads((stage / "PATCH_MANIFEST.json").read_text())
    import hashlib
    manifest["files"]["qa_platform/comparison/filters.py"] = hashlib.sha256(bad.read_bytes()).hexdigest()
    (stage / "PATCH_MANIFEST.json").write_text(json.dumps(manifest))
    r = _run(stage, "apply", "--app", str(app), "--data", str(data), "--force-ocr")
    assert r.returncode == 1 and "previous version was restored" in r.stderr, r.stdout + r.stderr
    assert _version(app) == "23.8.0"
    assert (site / "OLD_RUNTIME.txt").read_text() == "before" and not (site / "rapidocr").exists()


def test_damaged_ocr_wheel_is_refused(built, tmp_path):
    stage = tmp_path / "patch"
    shutil.copytree(built, stage)
    w = next((stage / "ocr-runtime" / "wheels").glob("rapidocr-*.whl"))
    w.write_bytes(w.read_bytes()[:-10])
    app, data = _install(tmp_path / "inst", "23.8.0")
    r = _run(stage, "apply", "--app", str(app), "--data", str(data), "--force-ocr")
    assert r.returncode == 1 and "OCR runtime files are damaged" in r.stderr
    assert _version(app) == "23.8.0"


def test_protected_application_folder_is_never_forced_and_side_by_side_works(built, tmp_path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("install_patch_231300", built / "install_patch.py")
    ip = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ip)
    app, data = _install(tmp_path / "inst", "23.8.0")
    real = ip.writable
    monkeypatch.setattr(ip, "writable", lambda folder: False if Path(folder).resolve() == app.resolve() else real(folder))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    rc = ip.main(["apply", "--app", str(app), "--data", str(data), "--skip-running-check"])
    assert rc == 1 and _version(app) == "23.8.0"                        # nothing changed, the user is told why
    rc = ip.main(["apply", "--app", str(app), "--data", str(data), "--skip-running-check", "--side-by-side"])
    assert rc == 0
    copy = tmp_path / "local" / "SkyGuardQA" / "app-23.18.0"
    assert _version(copy) == "23.18.0" and _version(app) == "23.8.0"   # the original is untouched
    launcher = (copy / "START_SKYGUARD_23.18.0.cmd").read_bytes()
    assert b"\r\n" in launcher and str(data).encode() in launcher


@pytest.mark.parametrize("version", ["23.3.35", "23.12.0", "23.13.0", "23.13.1", "23.13.2", "23.13.3", "23.14.0", "23.14.1", "23.15.0", "23.15.1", "23.16.0", "23.16.1"])
def test_detect_reports_what_setup_shows(built, tmp_path, version):
    """The Setup wizard's Detect page: version, supported, folders, running; reads only."""
    app, data = _install(tmp_path / "inst", version)
    ini = tmp_path / "detect.ini"
    r = subprocess.run([sys.executable, str(built / "install_patch.py"), "detect", "--app", str(app.parent), "--python", sys.executable,
                        "--ini", str(ini)], capture_output=True, text=True, env={**os.environ, "QA_HOME": str(data)})
    out = json.loads(r.stdout)
    assert r.returncode == 0 and out["supported"] and out["version"] == version and out["found"]
    assert out["data"] == str(data) and out["running"] is False and "can be upgraded to 23.18.0" in out["message"]
    text = ini.read_text(encoding="utf-16")
    assert f"version={version}" in text and "supported=1" in text
    assert _version(app) == version  # nothing changed


def test_setup_repairs_an_installed_23_14_1(built, tmp_path):
    """Setup over 23.18.0 itself (for example an install that does not start) is offered as a repair and re-applies."""
    app, data = _install(tmp_path / "inst", "23.13.3")
    assert _run(built, "apply", "--app", str(app), "--data", str(data)).returncode == 0
    (app / "qa_platform" / "api" / "apitesting.py").write_text("raise RuntimeError('broken')\n")  # a damaged install
    ini = tmp_path / "detect.ini"
    r = subprocess.run([sys.executable, str(built / "install_patch.py"), "detect", "--app", str(app.parent), "--python", sys.executable,
                        "--ini", str(ini)], capture_output=True, text=True, env={**os.environ, "QA_HOME": str(data)})
    out = json.loads(r.stdout)
    assert r.returncode == 0 and out["supported"] and out["already_latest"] and "repair" in out["message"]
    r = _run(built, "apply", "--app", str(app), "--data", str(data))
    assert r.returncode == 0, r.stderr
    assert "Patched 23.18.0 -> 23.18.0" in r.stdout and "RuntimeError" not in (app / "qa_platform" / "api" / "apitesting.py").read_text()


def test_setup_log_option_writes_every_message(built, tmp_path):
    app, data = _install(tmp_path / "inst", "23.13.3")
    log = tmp_path / "logs" / "setup.txt"
    r = _run(built, "apply", "--app", str(app), "--data", str(data), "--log", str(log))
    assert r.returncode == 0, r.stdout + r.stderr
    text = log.read_text(encoding="utf-8")
    assert "Patched 23.13.3 -> 23.18.0" in text and "TFS defects from every result, Workflow Operator memory, Arabic voice (23.15.0)" in text


def _voice(app: Path, data: Path) -> None:
    """A working Arabic setup as 23.13.1 to 23.13.3 install it: Faster-Whisper with models/small.ar, Piper with
    ar_JO-kareem, and the voice settings."""
    fw = app / "runtime" / "faster-whisper"
    (fw / "lib" / "faster_whisper").mkdir(parents=True)
    for m in ("small.ar", "small.en"):
        (fw / "models" / m).mkdir(parents=True)
        (fw / "models" / m / "model.bin").write_bytes(b"model " + m.encode())
        (fw / "models" / m / "config.json").write_text("{}")
    pp = app / "runtime" / "piper"
    (pp / "voices").mkdir(parents=True)
    (pp / "piper.exe").write_bytes(b"MZ")
    (pp / "voices" / "ar_JO-kareem-medium.onnx").write_bytes(b"onnx")
    (pp / "voices" / "ar_JO-kareem-medium.onnx.json").write_text('{"language": {"family": "ar"}}')
    settings = json.loads((data / "settings.json").read_text()) if (data / "settings.json").exists() else {}
    settings["voice"] = {**settings.get("voice", {}), "stt_engine": "local", "stt_api": "faster-whisper", "language": "auto",
                         "fw_model": "small.ar", "radio_voice": "ar_JO-kareem-medium", "arabic_voice_gender": "Male",
                         "speak_replies": True}
    (data / "settings.json").write_text(json.dumps(settings, indent=1))


def test_working_arabic_voice_is_detected_kept_and_never_downloaded(built, tmp_path):
    app, data = _install(tmp_path / "inst", "23.13.3")
    _voice(app, data)
    voice_files = {p: p.read_bytes() for p in (app / "runtime").rglob("*") if p.is_file()}
    voice_cfg = json.loads((data / "settings.json").read_text())["voice"]
    r = _run(built, "apply", "--app", str(app), "--data", str(data))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "3 speech model(s) / voice(s) and the voice settings unchanged" in r.stdout
    assert re.search(r"Arabic voice kept\s+PASS", r.stdout), r.stdout
    assert "Arabic-capable speech model: small.ar" in r.stdout and "Offline Arabic voice: ar_JO-kareem-medium (Piper)" in r.stdout
    assert {p: p.read_bytes() for p in (app / "runtime").rglob("*") if p.is_file() and "ocr" not in p.parts} == \
        {p: b for p, b in voice_files.items() if "ocr" not in p.parts}
    assert json.loads((data / "settings.json").read_text())["voice"] == voice_cfg
    backup = next(tmp_path.rglob("patch-backups/23.13.3-to-23.18.0-*"))
    before = json.loads((backup / "VOICE_BEFORE.json").read_text())
    assert set(before["models"]) == {"small.ar", "small.en"} and "ar_JO-kareem-medium" in before["voices"]
    # applying again (repair) is idempotent: the voice is still the same
    r = _run(built, "apply", "--app", str(app), "--data", str(data))
    assert r.returncode == 0 and re.search(r"Arabic voice kept\s+PASS", r.stdout), r.stdout + r.stderr


def test_missing_arabic_voice_is_reported_not_installed(built, tmp_path):
    app, data = _install(tmp_path / "inst", "23.13.3")
    settings = json.loads((data / "settings.json").read_text()) if (data / "settings.json").exists() else {}
    settings["voice"] = {"language": "ar"}
    (data / "settings.json").write_text(json.dumps(settings))
    r = _run(built, "apply", "--app", str(app), "--data", str(data))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "No Arabic-capable speech model" in r.stdout and "No offline Arabic voice" in r.stdout
    assert "Not installed (optional, nothing was downloaded)" in r.stdout
    assert not (app / "runtime" / "piper").exists() and not (app / "runtime" / "faster-whisper").exists()


# ---- 23.16.0: differential OCR runtime and the manual folder without the duplicated wheels -------------------------

def _installer(built):
    import importlib.util
    spec = importlib.util.spec_from_file_location("install_patch_231800", built / "install_patch.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fake_runtime(app: Path, wheels: list[str]) -> Path:
    site = app / "runtime" / "ocr" / "site-packages"
    for pkg in ("rapidocr", "onnxruntime", "cv2", "numpy", "PIL"):
        (site / pkg).mkdir(parents=True, exist_ok=True)
    (site / "SKYGUARD_OCR_RUNTIME.json").write_text(json.dumps({"patch": "23.15.1", "wheels": wheels}), encoding="utf-8")
    return site


def test_identical_ocr_runtime_is_kept_not_unpacked(built, tmp_path):
    ip = _installer(built)
    want = sorted(json.loads((built / "ocr-runtime" / "WHEELS.json").read_text()))
    app = tmp_path / "app"
    site = _fake_runtime(app, want)
    (site / "MARKER").write_text("kept")
    assert ip.ocr_current(app, set(want))
    info = ip.install_ocr(built, app, sys.executable, "20260101-000000")
    assert info == {"installed": False, "reason": "already current"}
    assert (site / "MARKER").read_text() == "kept" and not list(site.parent.glob("site-packages.before-*"))
    # a different wheel set is not "current"
    assert not ip.ocr_current(app, set(want[:-1]))


def test_manual_folder_without_wheels(built, tmp_path):
    """The release zip's manual folder carries WHEELS.json but not the wheels (they are inside Setup.exe)."""
    ip = _installer(built)
    stage = tmp_path / "manual"
    shutil.copytree(built, stage)
    shutil.rmtree(stage / "ocr-runtime" / "wheels")
    want = sorted(json.loads((stage / "ocr-runtime" / "WHEELS.json").read_text()))
    app = tmp_path / "app"
    _fake_runtime(app, want)
    ip.check_ocr_wheels(stage, app, None)                       # same runtime installed: fine
    older = tmp_path / "older"
    _fake_runtime(older, want[:3])
    ip.check_ocr_wheels(stage, older, None)                     # an earlier release's runtime: kept, probed in verify
    bare = tmp_path / "bare"
    (bare / "runtime").mkdir(parents=True)
    with pytest.raises(ip.PatchError, match="Run SkyGuard_SGQA-23.3.35_to_Latest_Offline_Setup.exe"):
        ip.check_ocr_wheels(stage, bare, None)                  # no runtime at all: nothing changed, says what to run
    ip.check_ocr_wheels(stage, bare, sys.executable)            # not Windows / Python 3.13: the runtime is skipped anyway
