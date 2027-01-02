def test_status_names_a_running_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_HOME", str(tmp_path))
    from fastapi.testclient import TestClient
    from qa_platform.main import create_app
    app = create_app()
    with TestClient(app) as c:
        rt = app.state.runtime
        with rt.design.planning.activity("Long planning job"):
            r = c.post("/api/voice/commands", json={"text": "what is running", "conversation_id": "conv-status-0001", "source": "typed"})
            assert r.status_code == 200, r.text
            assert "Test Planning & Strategy Agent" in r.json()["say"], r.json()["say"]
