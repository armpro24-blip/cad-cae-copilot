"""After an edit and a new solve, the session-start context describes the current state."""

from __future__ import annotations

import asyncio
import json

import pytest

from app import mcp_server
from app.agent_context import _cae_block
from app.cad_observation import _built_model_has_faces


def _block(**impact) -> dict:
    cae = {
        "solver_status": {"solver_execution": "not_run", "mesh_generation": "not_run", "stress_validation": "not_validated"},
        "mapping": {"stale": True, "stale_reason": "moved", "mappings": [{"face_ids": ["face_002"]}]},
    }
    runs = {"status": {"latest_run_id": "run_002"},
            "runs": [{"run_id": "run_002", "state": "completed", "solved": True, "errors": []}]}
    return _cae_block({"cae": cae}, {"simulation_run": runs}, {
        "stale": False, "geometry_revision": 1, "last_validated_geometry_revision": 1,
        "validated_by_run_id": "run_002", **impact})


def test_a_current_solve_clears_the_flags_an_earlier_edit_left() -> None:
    block = _block()
    assert block["mapping"] == {"mappings": [{"face_ids": ["face_002"]}]}
    assert block["solver_status"] == {
        "solver_execution": "completed", "mesh_generation": "completed", "stress_validation": "not_validated"}


def test_the_flags_stay_while_the_last_solve_is_for_older_geometry() -> None:
    block = _block(geometry_revision=2, stale=True)
    assert block["mapping"]["stale"] is True
    assert block["solver_status"]["mesh_generation"] == "not_run"


@pytest.mark.parametrize("names, topology, has_faces", [
    ({"geometry/source.py"}, {"entities": [{"type": "solid"}, {"type": "face"}]}, True),
    ({"geometry/source.py"}, {"entities": [{"type": "solid"}]}, False),
    ({"geometry/source.py"}, None, False),
    # Imported topology is judged by its own extraction metadata.
    ({"geometry/source.py"}, {"metadata": {}, "entities": [{"type": "face"}]}, False),
    (set(), {"entities": [{"type": "face"}]}, False),
])
def test_only_the_workbench_build_vouches_for_its_faces(names, topology, has_faces) -> None:
    assert _built_model_has_faces(names, topology) is has_faces


def test_a_built_model_is_not_reported_as_missing_its_faces(tmp_path, monkeypatch) -> None:
    pytest.importorskip("build123d", reason="the model is built with the real CAD kernel")
    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path))
    monkeypatch.setattr(mcp_server, "_BACKEND_URL", "")
    server = mcp_server._build_mcp_server()

    def call(tool: str, **args) -> dict:
        result = asyncio.run(server.call_tool(tool, args))
        return json.loads(getattr(result, "content", result)[0].text)

    call("aieng_agent_readme")
    project = call("aieng_create_project", name="block")["id"]
    built = call("cad_execute_build123d", project_id=project, thumbnail=False,
                 code="from build123d import *\nSIZE = 20.0\nresult = Box(SIZE, 10, 10)\nresult.label = 'block'")
    assert built["status"] == "ok", built

    missing = call("aieng_agent_context", project_id=project)["cad"]["missing_information"]
    assert missing == ["explicit load_candidates", "explicit support_candidates"]
    call("cae_setup_static", project_id=project, material="Al6061-T6", fix="left",
         load={"at": "right", "force_n": 10, "direction": "-Z"})
    context = call("aieng_agent_context", project_id=project)
    assert "missing_information" not in context["cad"]
    assert context["warnings"] == []
    assert str(tmp_path) not in json.dumps(context)
