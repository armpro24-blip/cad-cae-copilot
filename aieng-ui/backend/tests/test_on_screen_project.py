"""An agent learns which project the user is looking at, and can switch the open window."""

import pytest
from fastapi.testclient import TestClient

from app import agent_activity
from app import runtime as rt
from app.viewing import last_viewed


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path / "data"))
    from app.config import Settings
    from app.main import create_app

    agent_activity.reset()
    settings = Settings.from_env()
    client = TestClient(create_app(settings))
    ids = [client.post("/api/projects", json={"name": name}).json()["id"] for name in ("Bracket", "Cover")]
    yield client, settings, ids
    agent_activity.reset()


def test_context_without_an_id_is_the_project_last_shown(workbench) -> None:
    client, _settings, (bracket, cover) = workbench
    assert rt.invoke_tool("aieng.agent_context", {})["code"] == "no_project_on_screen"
    assert "on_screen" not in rt.invoke_tool("aieng.list_projects", {})

    for shown in (cover, bracket):
        assert client.put(f"/api/workbench/viewing/{shown}").status_code == 200
        context = rt.invoke_tool("aieng.agent_context", {})
        assert context["on_screen"]["project_id"] == shown
        assert context["project"] == rt.invoke_tool("aieng.agent_context", {"project_id": shown})["project"]
    assert rt.invoke_tool("aieng.list_projects", {})["on_screen"]["name"] == "Bracket"

    # A named project wins over the screen.
    assert "on_screen" not in rt.invoke_tool("aieng.agent_context", {"project_id": cover})


def test_a_deleted_or_unknown_project_is_never_on_screen(workbench) -> None:
    client, settings, (bracket, _cover) = workbench
    client.put(f"/api/workbench/viewing/{bracket}")
    assert client.put("/api/workbench/viewing/nope").status_code == 404
    assert last_viewed(settings)["project_id"] == bracket
    client.delete(f"/api/projects/{bracket}")
    assert last_viewed(settings) is None
    (settings.data_root / "viewing.json").write_text("{", encoding="utf-8")
    assert last_viewed(settings) is None


def test_showing_a_project_reaches_the_open_windows(workbench) -> None:
    client, _settings, (bracket, _cover) = workbench
    assert client.post(f"/api/workbench/show/{bracket}").json() == {"windows": 0}
    window = agent_activity.subscribe()
    assert client.post(f"/api/workbench/show/{bracket}").json() == {"windows": 1}
    event = window.get_nowait()
    assert (event["type"], event["project_id"]) == ("show_project", bracket)
    assert client.post("/api/workbench/show/nope").status_code == 404
