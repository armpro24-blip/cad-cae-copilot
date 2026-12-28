"""A stored `local` scope must be re-checked against the live source (M3 dogfood).

The feature graph is an artifact: it is written once, by whatever binder existed
at the time, and is served as current forever after. Measured on a bracket built
before the constant→part fix of 2026-08-11 — `PLATE_THICKNESS` dimensions the
plate AND positions the rib, but the stored graph attached it to `rib_main` as a
`named_part`, so:

- `cad.list_editable_parameters` reported `scope: "local"` — documented as "the
  safe single-part edit";
- `cad.edit_parameter` resolves its scope-risk gate from that same graph, so
  editing "the rib's thickness" skipped `confirmScopeRisk` entirely and resized
  the plate.

`regression_diff` still reports `collateral_change` afterwards and the pre-edit
snapshot makes it recoverable — but the flag whose whole job is to warn BEFORE
was reading yesterday's answer. Constant→part binding is pure text analysis, so
the live answer is available at read time.
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from app.agent_autopilot.parameter_binding import build_parameter_index, scopes_from_source
from app.cad_generation import _constant_is_shared_in_source

# PLATE_THICKNESS dimensions the plate and positions the rib; RIB_THICKNESS is
# the rib's alone. This is the shape the fixture in AGENTS.md recommends.
_SOURCE = """from build123d import *

PLATE_LENGTH = 120.0
PLATE_THICKNESS = 6.0
RIB_THICKNESS = 5.0

with BuildPart() as bp:
    Box(PLATE_LENGTH, 80.0, PLATE_THICKNESS, align=(Align.CENTER, Align.CENTER, Align.MIN))
base_plate = bp.part
base_plate.label = "base_plate"

rib_main = rib(40.0, 25.0, RIB_THICKNESS)
rib_main = rib_main.moved(Location((0, 0, PLATE_THICKNESS)))
rib_main.label = "rib_main"

result = Compound(children=[base_plate, rib_main])
"""

# The STALE graph: PLATE_THICKNESS attached to the rib as a plain named part.
_STALE_GRAPH = {
    "format_version": "0.1.0",
    "features": [
        {"id": "feat_body_001", "name": "base_plate", "type": "named_part",
         "parameters": {"length_mm": {"cad_parameter_name": "PLATE_LENGTH",
                                      "current_value": 120.0}}},
        {"id": "feat_body_002", "name": "rib_main", "type": "named_part",
         "parameters": {"thickness_mm": {"cad_parameter_name": "PLATE_THICKNESS",
                                         "current_value": 6.0},
                        "rib_thickness": {"cad_parameter_name": "RIB_THICKNESS",
                                          "current_value": 5.0}}},
    ],
}


def _by_constant(entries: list[dict]) -> dict[str, dict]:
    return {e["cad_parameter_name"]: e for e in entries}


def test_without_the_source_the_stale_scope_is_reported_as_is() -> None:
    """Baseline — this is what an agent saw, and why it is not enough."""
    entries = _by_constant(build_parameter_index(_STALE_GRAPH))
    assert entries["PLATE_THICKNESS"]["scope"] == "local"


def test_a_shared_constant_is_corrected_to_global_and_says_why() -> None:
    entries = _by_constant(build_parameter_index(_STALE_GRAPH, _SOURCE))
    shared = entries["PLATE_THICKNESS"]
    assert shared["scope"] == "global", "a constant touching two parts is not a local edit"
    assert shared["scope_source"] == "source_usage"
    assert "more than one named part" in shared["scope_note"]
    assert "rib_main" in shared["scope_note"], "name the feature it was filed under"


def test_genuinely_local_parameters_are_left_alone() -> None:
    """The correction must not turn every parameter into a scary one."""
    entries = _by_constant(build_parameter_index(_STALE_GRAPH, _SOURCE))
    for constant in ("PLATE_LENGTH", "RIB_THICKNESS"):
        assert entries[constant]["scope"] == "local", constant
        assert "scope_note" not in entries[constant]


def test_scope_is_only_ever_widened() -> None:
    """A stored global/unscoped already demands confirmation — never relax it."""
    graph = {"features": [
        {"id": "feat_global_params", "name": "Global Parameters", "type": "global_params",
         "parameters": {"radius_mm": {"cad_parameter_name": "FILLET_RADIUS"}}},
        {"id": "feat_model_params", "name": "Model Parameters", "type": "model_params",
         "parameters": {"diameter_mm": {"cad_parameter_name": "HOLE_DIAMETER"}}},
    ]}
    entries = _by_constant(build_parameter_index(graph, _SOURCE))
    assert entries["FILLET_RADIUS"]["scope"] == "global"
    assert entries["HOLE_DIAMETER"]["scope"] == "unscoped"


def test_scopes_from_source_degrades_quietly() -> None:
    assert scopes_from_source("", {"X"}) == {}
    assert scopes_from_source(_SOURCE, set()) == {}
    assert scopes_from_source(None, {"PLATE_THICKNESS"}) == {}


_LOOP = """
for i in range(4):
    p = Pos(20 * i, 0, PLATE) * Cylinder(PIN_R, 30)
    p.label = f"pin_{i}"
    parts.append(p)
"""
_HELPER = """
def pin(x, name):
    p = Pos(x, 0, PLATE) * Cylinder(PIN_R, 30)
    p.label = name
    return p
"""
_KEYWORD = """
for i in range(4):
    parts.append(
        boss(2 * PIN_R, 30, label=f"pin_{i}").moved(Location((20 * i, 0, PLATE)))
    )
"""


@pytest.mark.parametrize("pins", [_LOOP, _HELPER, _KEYWORD])
def test_a_constant_that_builds_computed_labels_is_shared(pins: str, tmp_path: Path) -> None:
    """The pins' names are computed, so the text never shows that PLATE moves them."""
    source = """from build123d import *
PLATE = 8.0
PLATE_W = 160.0
PIN_R = 4.0
parts = []
base = Box(240, PLATE_W, PLATE)
base.label = "base_plate"
""" + pins
    assert scopes_from_source(source, {"PLATE", "PLATE_W", "PIN_R"}) == {
        "PLATE": "global", "PLATE_W": "local", "PIN_R": "global"}
    package = _package(tmp_path, source)
    assert _constant_is_shared_in_source(package, "PLATE")
    assert not _constant_is_shared_in_source(package, "PLATE_W")


# ── the edit gate ────────────────────────────────────────────────────────────

def _package(tmp_path: Path, source: str | None) -> Path:
    pkg = tmp_path / "p.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("metadata.json", "{}")
        if source is not None:
            zf.writestr("geometry/source.py", source)
    return pkg


def test_listing_discloses_the_edit_gate_before_confirmation(tmp_path: Path) -> None:
    import json

    from app import runtime
    from app.main import Settings, create_app, default_project, save_project
    from app.project_io import project_dir

    settings = Settings(
        platform_root=tmp_path / "platform", workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data", aieng_root=tmp_path / "aieng",
        sample_step=tmp_path / "sample.step",
    )
    create_app(settings)
    project = default_project("scope-discovery")
    project["aieng_file"] = "scope.aieng"
    pid = save_project(settings, project)["id"]
    package = project_dir(settings, pid) / project["aieng_file"]
    graph = {"features": [
        *_STALE_GRAPH["features"],
        {"id": "global", "type": "global_params",
         "parameters": {"FILLET_RADIUS": {"current_value": 2.0}}},
        {"id": "model", "type": "model_params",
         "parameters": {"DRILL_DIAMETER": {"current_value": 4.0}}},
    ]}
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("graph/feature_graph.json", json.dumps(graph))
        zf.writestr("geometry/source.py", _SOURCE + "\nFILLET_RADIUS = 2.0\nDRILL_DIAMETER = 4.0\n")
    before = package.read_bytes()
    listed = runtime.invoke_tool("cad.list_editable_parameters", {"project_id": pid})
    assert listed["status"] == "ok", listed
    entries = _by_constant(listed["parameters"])
    assert entries["RIB_THICKNESS"]["scope_risk"] is None
    assert entries["PLATE_THICKNESS"]["scope_risk"]["detected_from"] == "source_usage"
    assert "explicit" in listed["message"] and "confirmScopeRisk" in listed["message"]
    for name, scope in (("FILLET_RADIUS", "global"), ("DRILL_DIAMETER", "unscoped"),
                        ("PLATE_THICKNESS", "global")):
        entry = entries[name]
        assert "confirmScopeRisk" not in entry
        risk = entry["scope_risk"]
        assert risk["scope"] == entry["scope"] == scope
        assert risk["confirmation_field"] == "confirmScopeRisk"
        rejected = runtime.invoke_tool("cad.edit_parameter", {
            "project_id": pid, "featureId": entry["featureId"],
            "parameterName": entry["parameterName"], "newValue": 7.0,
        })
        assert rejected["code"] == "scope_risk_confirmation_required", rejected
        assert rejected["scope_risk"] == risk
        assert package.read_bytes() == before


def test_stored_part_owners_gate_single_and_group_edits(tmp_path: Path, monkeypatch) -> None:
    import json

    from fastapi.testclient import TestClient

    from app import app_factory, cad_generation, runtime
    from app.main import default_project, save_project
    from app.project_io import project_dir
    from test_parametric_edit_proposal import _make_settings

    settings = _make_settings(tmp_path)
    app = app_factory.create_app(settings)
    project = default_project("assembly")
    project["aieng_file"] = "assembly.aieng"
    pid = save_project(settings, project)["id"]
    package = project_dir(settings, pid) / project["aieng_file"]
    features = [
        {"id": side, "name": f"rail_{side}", "type": "named_part", "parameters": {
            f"{side}_width": {"cad_parameter_name": "WIDTH", "current_value": 5},
            "height": {"cad_parameter_name": "HEIGHT", "current_value": 5},
            "offset": {"cad_parameter_name": f"{side}_OFFSET", "current_value": 5},
        }}
        for side in ("A", "B")
    ]
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("graph/feature_graph.json", json.dumps({"features": features}))
        archive.writestr("geometry/source.py", "WIDTH = 5\nHEIGHT = 5\nA_OFFSET = 5\nB_OFFSET = 5\n")
    before = package.read_bytes()
    monkeypatch.setattr(cad_generation, "_compute_parameter_edit_preview",
                        lambda *a, **kw: {"status": "error", "code": "reached_preview"})
    listed = runtime.invoke_tool("cad.list_editable_parameters", {"project_id": pid})
    assert listed["summary"]["by_scope"] == {"global": 4, "local": 2, "unscoped": 0}
    for entry in listed["parameters"]:
        args = {"project_id": pid, "featureId": entry["featureId"],
                "parameterName": entry["parameterName"], "newValue": 6}
        proposal = runtime.invoke_tool("cad.propose_edit_parameter", args)
        assert proposal["scope"] == entry["scope"]
        assert proposal["scope_risk"] == entry["scope_risk"]
        assert proposal["approval_required"] is True
        assert proposal["next_action"]["input"]["confirmScopeRisk"] is False
        result = runtime.invoke_tool("cad.edit_parameter", proposal["next_action"]["input"])
        if entry["parameterName"] == "offset":
            assert entry["scope"] == "local" and entry["scope_risk"] is None
            assert result["code"] == "reached_preview"
        else:
            assert entry["scope"] == "global"
            assert result["code"] == "scope_risk_confirmation_required"
            assert result["scope_risk"] == entry["scope_risk"]
            for flag, code in (("false", "scope_risk_confirmation_required"), (True, "reached_preview")):
                assert runtime.invoke_tool("cad.edit_parameter", {**args, "confirmScopeRisk": flag})["code"] == code

    url = f"/api/projects/{pid}/parametric-edit-proposals"
    client = TestClient(app)
    proposal = client.post(url, json={"featureId": "A", "parameterName": "height", "newValue": 6}).json()
    apply_url = f"{url}/{proposal['proposal_id']}/apply"
    rejected = client.post(apply_url, json={"confirmScopeRisk": "false"}).json()
    assert rejected["code"] == "scope_risk_confirmation_required"
    assert client.post(apply_url, json={"confirmScopeRisk": True}).json()["code"] == "reached_preview"

    group = {"project_id": pid, "featureId": "A", "expected_revision_id": "0", "edits": [
        {"parameterName": "WIDTH", "newValue": 6}, {"parameterName": "height", "newValue": 7},
    ]}
    assert runtime.invoke_tool("cad.edit_parameters", group)["code"] == "scope_risk_confirmation_required"
    group["confirmScopeRisk"] = True
    assert runtime.invoke_tool("cad.edit_parameters", group)["code"] == "reached_preview"
    group["edits"][1]["parameterName"] = "offset"
    assert runtime.invoke_tool("cad.edit_parameters", group)["code"] == "scope_mismatch"
    assert package.read_bytes() == before


def test_the_edit_gate_sees_the_shared_constant(tmp_path: Path) -> None:
    pkg = _package(tmp_path, _SOURCE)
    assert _constant_is_shared_in_source(pkg, "PLATE_THICKNESS") is True
    assert _constant_is_shared_in_source(pkg, "RIB_THICKNESS") is False
    assert _constant_is_shared_in_source(pkg, "PLATE_LENGTH") is False


def test_the_edit_gate_never_fails_an_edit_on_a_missing_source(tmp_path: Path) -> None:
    """Best-effort: without a readable source the gate behaves exactly as before."""
    assert _constant_is_shared_in_source(_package(tmp_path, None), "PLATE_THICKNESS") is False
    assert _constant_is_shared_in_source(tmp_path / "absent.aieng", "PLATE_THICKNESS") is False
    assert _constant_is_shared_in_source(_package(tmp_path, _SOURCE), "") is False


def test_an_undecodable_source_costs_nothing_but_the_enrichment(tmp_path: Path) -> None:
    """Scope enrichment is a bonus; losing it must not lose the index itself."""
    pkg = tmp_path / "bad.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/source.py", b"\xff\xfe not utf-8 \xff")
    assert _constant_is_shared_in_source(pkg, "PLATE_THICKNESS") is False

    # and the index still carries every stored parameter
    entries = _by_constant(build_parameter_index(_STALE_GRAPH, None))
    assert set(entries) == {"PLATE_LENGTH", "PLATE_THICKNESS", "RIB_THICKNESS"}
