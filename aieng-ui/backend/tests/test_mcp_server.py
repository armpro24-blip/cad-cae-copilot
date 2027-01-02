"""Tests for the MCP server bridge over the runtime tool registry.

Covers:
- Tool registration: every registered runtime tool surfaces in the MCP server.
- Schema attachment: curated schemas in runtime_tool_schemas.TOOL_SCHEMAS are
  attached to the corresponding FastMCP Tool object.
- High-frequency tools have non-trivial schemas (project_id at minimum).
- Approval-gated tools surface their approval requirement in the description.
- invoke_tool() dispatches to the registered handler and returns its result.
- Unknown tool names produce a structured error, not a crash.
"""

from __future__ import annotations

import hashlib
import copy
import json
import re
from typing import Any

import pytest

from app import runtime as _rt
from app.mcp_server import _build_mcp_server, _coerce_result
from app.runtime_tool_schemas import TOOL_SCHEMAS


# ── registry / schema integration ─────────────────────────────────────────────

@pytest.fixture(scope="module")
def mcp_server():
    """Build the MCP server once per module — boots create_app() too."""
    return _build_mcp_server()


@pytest.fixture(scope="module")
def mcp_server_with_experimental():
    """The server with experimental tools listed (``--experimental-tools``)."""
    return _build_mcp_server(experimental_tools=True)


def test_default_mcp_tool_definition_budget(monkeypatch) -> None:
    import asyncio

    for setting in ("COMPACT_SURFACE", "EXPERIMENTAL_TOOLS", "REQUIRE_GUIDES", "APPROVAL_MODE"):
        monkeypatch.delenv(f"AIENG_MCP_{setting}", raising=False)
    tools = asyncio.run(_build_mcp_server().list_tools())
    definitions = [tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in tools]
    # Default JSON spacing also bounds compact serialization.
    chars = len(json.dumps(definitions, ensure_ascii=False))
    assert chars <= 150_000, f"{len(tools)} default MCP tools use {chars:,} characters"


def test_tool_schemas_drop_only_defaults_and_generated_titles() -> None:
    from app.mcp_server import _without_schema_defaults

    schema = {
        "type": "object", "title": "Generated", "additionalProperties": True, "required": ["title"],
        "properties": {
            "title": {"type": "string", "title": "Title", "default": None},
            "options": {"type": "object", "additionalProperties": False, "default": {"title": "kept"},
                        "enum": [{"title": "kept"}]},
            "map": {"type": "object", "additionalProperties": {"type": "number", "title": "Value"}},
            "flag": {"type": "boolean", "default": False},
        },
    }
    original = copy.deepcopy(schema)
    assert _without_schema_defaults(schema) == {
        "type": "object", "required": ["title"],
        "properties": {
            "title": {"type": "string"},
            "options": {"type": "object", "additionalProperties": False, "default": {"title": "kept"},
                        "enum": [{"title": "kept"}]},
            "map": {"type": "object", "additionalProperties": {"type": "number"}},
            "flag": {"type": "boolean", "default": False},
        },
    }
    assert schema == original


def _tool_dict(mcp) -> dict[str, Any]:
    return dict(mcp._tool_manager._tools)


def _mcp_name(tool_name: str) -> str:
    """External FastMCP tool name; internal runtime names stay dotted."""
    return tool_name.replace(".", "_")


def _tool_text(call_result: Any) -> str:
    """Extract the text payload returned by ``call_tool``, on either SDK major.

    mcp 1.x returned a bare list of content blocks; 2.x returns a
    ``CallToolResult`` carrying them under ``.content``. Both are unwrapped here
    so the assertions stay about the payload rather than the envelope.
    """
    content = getattr(call_result, "content", call_result)
    if isinstance(content, (list, tuple)) and content:
        first = content[0]
        return getattr(first, "text", str(first))
    return str(content)


def _hint(annotations: Any, name: str) -> Any:
    """Read a tool-annotation hint on either SDK major.

    mcp 1.x named the fields in camelCase; 2.x renamed them to snake_case while
    keeping the camelCase serialization ALIAS — so construction is unchanged
    (the server still passes `readOnlyHint=...`) but attribute reads move.
    """
    snake = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
    for attr in (name, snake):
        if hasattr(annotations, attr):
            return getattr(annotations, attr)
    raise AttributeError(f"no {name}/{snake} on {type(annotations).__name__}")


def _read_guide(mcp, topic: str) -> None:
    import asyncio

    result = asyncio.run(mcp.call_tool(_mcp_name("aieng.guide"), {"topic": topic}))
    payload = json.loads(_tool_text(result))
    assert payload["mode"] in {"topic", "full"}


def test_mcp_server_registers_runtime_tools(mcp_server) -> None:
    tools = _tool_dict(mcp_server)
    assert len(tools) >= 10
    assert _mcp_name("aieng.guide") in tools
    assert _mcp_name("aieng.inspect_package") in tools
    assert _mcp_name("cae.run_solver") in tools
    assert _mcp_name("postprocess.generate_computed_metrics") in tools


@pytest.fixture
def empty_receiver(tmp_path, monkeypatch):
    import asyncio
    from app import mcp_server as ms

    data = tmp_path / "data"
    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(data))
    monkeypatch.setattr(ms, "_BACKEND_URL", "")
    server = _build_mcp_server()
    _read_guide(server, "full")

    def call(tool, **args):
        return json.loads(_tool_text(asyncio.run(server.call_tool(tool, args))))

    pid = call("aieng_create_project", name="Receiver")["id"]
    return call, data / "projects" / pid


@pytest.fixture
def receive_project(tmp_path, empty_receiver, solver_archive):
    call, project = empty_receiver
    source = tmp_path / "received.aieng"
    fork = solver_archive("fork.aieng")
    source.write_bytes(fork.read_bytes())
    return call, project, source


def test_compare_runs_load_envelope(tmp_path, monkeypatch) -> None:
    import asyncio
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app import mcp_server as ms
    from app.config import Settings
    from app.project_io import default_project, project_dir, save_project
    from app.runtime_registry import cae

    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(ms, "_BACKEND_URL", "")
    server = _build_mcp_server()
    _read_guide(server, "cae")
    tool = _tool_dict(server)["cae_compare_runs"]
    assert _hint(tool.annotations, "readOnlyHint")
    assert "load_envelope" in tool.description
    assert tool.parameters["required"] == ["project_id"]
    schema = tool.parameters["properties"]["load_envelope"]
    assert set(schema["required"]) == {"component", "limit_mm"}
    assert schema["properties"]["component"]["enum"] == ["Ux", "Uy", "Uz"]
    assert "redistribute_force_n" in tool.description
    assert "min_share_fraction" in tool.description
    share = schema["properties"]["min_share_fraction"]
    assert share["type"] == "number"
    assert share["minimum"] == 0 and share["maximum"] == 0.5
    assert "default" not in share
    force_schema = schema["properties"]["redistribute_force_n"]
    assert force_schema["minItems"] == force_schema["maxItems"] == 3
    assert force_schema["items"]["type"] == "number"

    settings = Settings.from_env()
    project = save_project(settings, {**default_project("review"), "aieng_file": "fixture.aieng"})
    pid = project["id"]
    package = project_dir(settings, pid) / "fixture.aieng"
    review = Mock(return_value={"status": "insufficient_evidence", "runs": [], "governing": None})
    monkeypatch.setitem(sys.modules, "aieng.simulation.load_envelope", SimpleNamespace(review_load_envelope=review))
    monkeypatch.setattr(cae, "_compare_runs", Mock(side_effect=AssertionError("unexpected ordinary comparison")))

    def call(envelope, **options):
        args = {"project_id": pid, "load_envelope": envelope, **options}
        return json.loads(_tool_text(asyncio.run(server.call_tool("cae_compare_runs", args))))

    valid = {"component": "Uz", "limit_mm": 0.5}
    assert call(valid)["code"] == "missing_package_path"
    package.touch()
    pair = {**valid, "run_ids": ["run_003", "run_001"]}
    split = {**pair, "redistribute_force_n": [0, 0, -90]}
    for envelope in (
        valid, pair, split, {**valid, "run_ids": ["tubecheck", "run_1"]},
        {**pair, "redistribute_force_n": [12.5, 0, 0]},
        *({**split, "min_share_fraction": n} for n in (0, 0.2, 0.5)),
    ):
        assert call(envelope)["status"] == "insufficient_evidence"
        review.assert_called_once_with(str(package.resolve()), **envelope)
        review.reset_mock()

    assert call(split, baseline_run="run_001")["code"] == "invalid_input"
    for misplaced in ({"redistribute_force_n": [0, 0, -90]}, {"min_share_fraction": 0.2}):
        result = asyncio.run(server.call_tool("cae_compare_runs", {"project_id": pid, **misplaced}))
        assert json.loads(_tool_text(result))["code"] == "invalid_input"
    for key in ("package_path", "packagePath"):
        assert call(valid, **{key: str(package)})["code"] == "invalid_input", key
        args = {key: str(package), "load_envelope": valid}
        result = asyncio.run(server.call_tool("cae_compare_runs", args))
        assert json.loads(_tool_text(result))["code"] == "invalid_input", key
    for key in ("baseline_run", "currentRun", "load_case_id", "unknown_option", "project_id"):
        assert call(valid, **{key: None})["code"] == "invalid_input", key
    for invalid in (
        None, False, {}, {**valid, "component": "U"}, {**valid, "extra": 0},
        *({**valid, "limit_mm": n} for n in (False, 0, -1, "1", float("inf"), float("nan"), 10**400)),
        *({**valid, "run_ids": ids} for ids in (None, [], ["../run_1"], ["run_001", "run_001"])),
        {**valid, "redistribute_force_n": [0, 0, -90]},
        {**pair, "min_share_fraction": 0},
        *({**split, "min_share_fraction": n} for n in (
            None, False, "0.2", -0.01, 0.501, float("nan"), float("inf"),
        )),
        *({**split, "run_ids": ids} for ids in (
            ["run_001"], ["run_001", "run_001"], ["run_001", "run_002", "run_003"],
        )),
        *({**pair, "redistribute_force_n": force} for force in (
            None, "90", [0, 90], [0, 0, 90, 0], [False, 0, 90], [0, 0, "90"],
            [0, 0, 0], [0, 1, -90], [0, 0, float("nan")], [0, 0, float("inf")], [0, 0, 10**400],
        )),
    ):
        assert call(invalid)["code"] == "invalid_input", invalid
    review.assert_not_called()
    review.side_effect = ValueError("invalid review")
    assert call(valid)["message"] == "invalid review"


def test_compare_steps_in_one_import(receive_project):
    from pathlib import Path
    from aieng.package import create_package
    from test_step_pair import _step

    pytest.importorskip("build123d")
    from build123d import Box, Compound, Pos

    call, project, source = receive_project
    create_package("pair", source, overwrite=True)
    fixed = Pos(10, 0, 0) * Box(1, 1, 1)
    for member, width in (("source", 1), ("generated", 3)):
        _step(source, member, Compound(children=[Box(width, 1, 1), fixed]))
    pid = project.name
    active = Path(call("aieng_convert", project_id=pid, sourcePath=str(source))["out_path"])
    before = active.read_bytes()

    def inspect(**args):
        return call("aieng_inspect_package", project_id=pid, **args)

    for ref, delivered in (("source", "generated"), ("generated", "source")):
        target = dict(project_id=pid, reference_member=ref)
        assert "delivered_member" in inspect(compare_step_to=target)["message"]
        assert "distinct" in inspect(compare_step_to=dict(target, delivered_member=ref))["message"]
        target["delivered_member"] = delivered
        assert "body_map" in inspect(compare_step_to=target)["message"]
        mapping = {"pairs": [dict(reference=i, delivered=i) for i in ("body_001", "body_002")]}
        for side, member in (("reference", ref), ("delivered", delivered)):
            mapping[side + "_sha256"] = inspect(face_query=dict(step_member=member))["sha256"]
        result = inspect(compare_step_to=dict(target, body_map=mapping))
        assert result["reference"]["project_id"] == result["delivered"]["project_id"] == pid
        assert result["reference"]["member"] == f"geometry/{ref}.step"
        assert result["delivered"]["member"] == f"geometry/{delivered}.step"
        assert "No revision history" in result["scope"]
        volumes = [sum(pair[key]["volume_mm3"] for pair in result["body_pairs"]) for key in ("added", "removed")]
        assert volumes == pytest.approx([2, 0] if ref == "source" else [0, 2])
        mapping["delivered_sha256"] = mapping["reference_sha256"]
        assert "Stale delivered" in inspect(compare_step_to=dict(target, body_map=mapping))["message"]
    assert active.read_bytes() == before


def test_inspect_protection(empty_receiver):
    from pathlib import Path
    from zipfile import ZipFile

    call, project = empty_receiver
    package = project / "test.aieng"
    metadata = project / "metadata.json"
    metadata.write_text(json.dumps(dict(json.loads(metadata.read_text()), aieng_file=package.name)))

    def inspect():
        return call("aieng_inspect_package", project_id=project.name)["cae"]

    carrier = Path(__file__).resolve().parents[3] / "docs/assets/gripper/carrier.aieng"
    package.write_bytes(carrier.read_bytes())
    regions = inspect()["protected_regions"]
    assert {row["feature_id"] for row in regions} == {"hub", "cup_1", "cup_2", "cup_3", "cup_4"}
    cup = next(row for row in regions if row["feature_id"] == "cup_4")
    assert cup["allowed_operations"] == []
    assert cup["forbidden_operations"] == ["move", "resize", "remove"]
    assert cup["reason"] == "Keep the full 12 mm depth from radius 5 to 11 mm."

    constraint = dict(id="c1", type="preserve_interface", target="rim", reason="fit")
    rule = dict(feature_id="rim", allowed_operations=["paint"], forbidden_operations=["move"], reason="seal")
    with ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", "{}")
        archive.writestr("graph/constraints.json", json.dumps({"constraints": [constraint]}))
    assert inspect()["protected_regions"] == [constraint]
    with ZipFile(package, "a") as archive:
        rows = [None, dict(rule, forbidden_operations="move"), rule]
        archive.writestr("ai/protected_regions.json", json.dumps({"protected_regions": rows}))
    cae = inspect()
    assert cae["constraints_count"] == 1
    assert cae["protected_regions"] == [constraint, dict(rule, source="ai/protected_regions.json")]


def test_archived_stress_peak(empty_receiver, mcp_server):
    from zipfile import ZipFile

    call, project = empty_receiver
    tool = "aieng_inspect_package"
    props = _tool_dict(mcp_server)[tool].parameters["properties"]
    assert "stress_peak_run" in props
    assert props["include_static_setup"]["type"] == "boolean"
    metadata = project / "metadata.json"
    package = project / "test.aieng"
    metadata.write_text(json.dumps(dict(json.loads(metadata.read_text()), aieng_file=package.name)))
    prefix = "simulation/runs/static/"
    with ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", '{"units":{"length":"mm","stress":"MPa"}}')
        archive.writestr(prefix + "solver_input.inp", "*STEP\n*STATIC\n*END STEP")
        archive.writestr(prefix + "outputs/result.frd",
                         "    2C                         2     1\n"
                         " -1         2 3.00000E+00 4.00000E+00 0.00000E+00\n"
                         " -1         1 0.00000E+00 0.00000E+00-5.00000E+00\n -3\n"
                         "  100CL  101 1.000000000           2                     0    1           1\n"
                         " -4  STRESS      6    1\n -5  SXY\n -5  SYY\n -5  SZZ\n -5  SXX\n -5  SYZ\n -5  SZX\n"
                         + " -1         1" + " 0.00000E+00" * 6 + "\n"
                         + " -1         2 2.00000E+00" + " 0.00000E+00" * 5 + "\n -3\n")
    before = package.read_bytes()

    def inspect(run="static", **args):
        return call(tool, project_id=project.name, stress_peak_run=run, **args)

    peak = inspect()
    assert peak["max_von_mises_mpa"] == pytest.approx(12 ** 0.5)
    assert peak["peak_nodes"] == [{"node_id": 2, "undeformed_global_xyz": [3, 4, 0]}]
    assert peak["frd_member"] == prefix + "outputs/result.frd"
    assert peak["geometry_link"]["status"] == "unverified"
    assert inspect(include_static_setup=True) == peak
    for value in (True, False):
        assert "requires stress_peak_run" in call(tool, project_id=project.name, include_static_setup=value)["message"]
    for value in (1, "true", None):
        assert "must be boolean" in inspect(include_static_setup=value)["message"]
    for run in ("../static", "", "missing"):
        assert inspect(run)["status"] == "error"
    for conflict in (dict(face_query={}), dict(compare_step_pair=True), dict(compare_step_to={}),
                     dict(displacement_peak_run="static")):
        assert "Cannot combine" in inspect(**conflict)["message"]
        assert "Cannot combine" in inspect(include_static_setup=True, **conflict)["message"]
    assert package.read_bytes() == before


def test_archived_stress_peak_static_setup(empty_receiver, tmp_path):
    from pathlib import Path

    call, project = empty_receiver
    fixture = Path(__file__).resolve().parents[3] / "scripts/bench/agent_ab/step_handover/package_audit/named_cases.aieng"
    source = tmp_path / "received.aieng"
    source.write_bytes(fixture.read_bytes())
    received = call("aieng_convert", project_id=project.name, sourcePath=str(source))
    active = Path(received["out_path"])
    before = active.read_bytes()

    def inspect(**args):
        return call("aieng_inspect_package", project_id=project.name, **args)

    peak = inspect(displacement_peak_run="run_001")
    setup = {key: peak[key] for key in ("static_model", "force_balance")}
    stress = inspect(stress_peak_run="run_001")
    assert "max_von_mises_mpa" in stress
    assert stress.keys().isdisjoint(setup.keys() | {"load_set_displacements", "load_set_displacement_bounds"})
    assert inspect(stress_peak_run="run_001", include_static_setup=False) == stress
    assert inspect(stress_peak_run="run_001", include_static_setup=True) == stress | setup
    assert active.read_bytes() == before


def test_archived_displacement_peak(empty_receiver, tmp_path) -> None:
    import asyncio
    from pathlib import Path

    call, project = empty_receiver
    source = tmp_path / "received.aieng"
    original = (Path(__file__).resolve().parents[3] / "docs/assets/gripper/carrier.aieng").read_bytes()
    source.write_bytes(original)
    received = call("aieng_convert", project_id=project.name, sourcePath=str(source))
    active = Path(received["out_path"])

    server = _build_mcp_server()
    _read_guide(server, "full")
    tool = "aieng_inspect_package"
    assert "displacement_peak_run" in _tool_dict(server)[tool].parameters["properties"]

    def inspect(**args):
        result = asyncio.run(server.call_tool(tool, {"project_id": project.name, **args}))
        return json.loads(_tool_text(result))

    assert "members" in inspect()
    for run, node, xyz, vector, magnitude in (
        ("run_001", 691, [88.0591, 47.9049, 12], [0.00710045, 0.00263926, -0.0837471], 0.08408899358),
        ("run_002", 1008, [87.6791, -48.9605, 12], [0.00712172, -0.00262854, -0.0839591], 0.08430159305),
    ):
        peak = inspect(displacement_peak_run=run)
        assert peak["run_id"] == run and peak["length_unit"] == "mm"
        assert peak["frd_member"] == f"simulation/runs/{run}/outputs/result.frd"
        assert peak["max_magnitude"] == pytest.approx(magnitude)
        assert peak["peak_node_count"] == 1
        forces = peak["static_forces"]
        assert forces["support"]["nset"] == "HUB"
        assert forces["support"]["fixed_translations"] == ["X", "Y", "Z"]
        assert forces["support"]["node_count"] == (266 if run == "run_001" else 496)
        assert forces["loaded"]["applied_n"] == pytest.approx([0, 0, -600])
        assert forces["group_count"] == len(forces["groups"]) == 4
        for group in forces["groups"]:
            expected_z = -100 if group["max_mm"][0] < 0 else -200
            assert group["applied_n"] == pytest.approx([0, 0, expected_z])
        assert forces["dat_member"] == f"simulation/runs/{run}/outputs/result.dat"
        assert forces["reaction_n"] == pytest.approx([0, 0, 600], abs=1e-8)
        assert forces["residual_n"] < 1e-8
        assert peak["peak_nodes"] == [dict(node_id=node, vector=vector, undeformed_global_xyz=xyz)]
    for invalid in ("", "../run_001", "run_001/outputs/result.frd", "run_003"):
        assert inspect(displacement_peak_run=invalid)["status"] == "error"
    assert inspect(displacement_peak_run="run_001", face_query={})["status"] == "error"
    assert source.read_bytes() == active.read_bytes() == original


def test_peak_ties_and_invalid_archives(tmp_path) -> None:
    from zipfile import ZipFile
    from aieng.simulation.displacement_peak import archived_displacement_peak

    package = tmp_path / "test.aieng"
    deck = "*STEP\n*STATIC\n*END STEP"
    mesh = "    2C                         2     1\n"
    rows = " -1         2 3.00000E+00 4.00000E+00 0.00000E+00\n -1         1 0.00000E+00 0.00000E+00-5.00000E+00\n"
    header = ("  100CL  101 1.000000000           2                     0    1           1\n"
              " -4  DISP        3    1\n -5  D1\n -5  D2\n -5  D3\n")
    field = header + rows + " -3\n"

    def query(result, procedure=deck):
        with ZipFile(package, "w") as archive:
            archive.writestr("manifest.json", '{"units":{"length":"mm"}}')
            archive.writestr("simulation/runs/test/solver_input.inp", procedure)
            archive.writestr("simulation/runs/test/outputs/result.frd", mesh + rows + " -3\n" + result)
        return archived_displacement_peak(package, "test")

    peak = query(field)
    assert peak["peak_node_count"] == 2 and peak["max_magnitude"] == 5
    assert [n["node_id"] for n in peak["peak_nodes"]] == [1, 2]
    for invalid in ("", field + field, field.removesuffix(" -3\n"),
                    field.replace("D2", "D1"), field.replace("E+00\n -3", "E+0\n -3"),
                    field.replace("-5.00000E+00", "         NaN"), field.replace("-1         2 ", "-1         1 ")):
        with pytest.raises(ValueError):
            query(invalid)
    with pytest.raises(ValueError, match="static"):
        query(field, deck.replace("*STATIC", "*BUCKLE"))


@pytest.mark.parametrize("named", [True, False])
def test_inspect_saved_cases(receive_project, named):
    from pathlib import Path

    call, project, source = receive_project
    if named:
        trial = Path(__file__).resolve().parents[3] / "scripts/bench/agent_ab/step_handover"
        source = trial / "package_audit/named_cases.aieng"
    received = call("aieng_convert", project_id=project.name, sourcePath=str(source))
    active = Path(received["out_path"])
    before = active.read_bytes()
    summary = call("aieng_inspect_package", project_id=project.name)
    assert active.read_bytes() == before
    if not named:
        assert "step_load_cases" not in summary
        return

    screen = summary["step_load_cases"]
    assert screen["status"] == "ok" and screen["verdict"] == "unverified"
    assert screen["allowable_mpa"] == 20 and screen["displacement_limit_mm"] == 0.04
    assert screen["whole_part"]["governing_case"] == "X"
    assert {r["name"]: r["governing_case"] for r in screen["regions"]} == {"east": "X", "north": "Y"}
    assert screen["thinning_allowed"] is False and "no strength verification" in screen["scope"]


def test_flush_interval_acceptance(mcp_server):
    from app.cad_acceptance import _check_inputs

    tools = _tool_dict(mcp_server)
    assert "min_plane_distance_mm" in tools["cad_validate_targets"].description
    for name in ("cad_validate_targets", "cad_save_acceptance"):
        item = tools[name].parameters["properties"]["targets"]["items"]
        assert item["properties"]["min_plane_distance_mm"]["minimum"] == 0

    def check(target):
        _check_inputs(dict(project_id="p", expected_acceptance_id="a" * 64, targets=[target]))

    pair = dict(kind="faces_flush_within", part_a="a", part_b="b")
    check(pair)
    check(dict(pair, face_a="max_z", face_b="max_z", tolerance_mm=1))
    gap = dict(pair, face_a="max_z:1", face_b="min_z", min_plane_distance_mm=0, tolerance_mm=0.5)
    check(gap)
    check(dict(gap, face_a="max_z@1,2", face_b="min_z@1,2", min_plane_distance_mm=0.5))
    for key in ("face_a", "face_b", "tolerance_mm"):
        with pytest.raises(ValueError):
            check({k: v for k, v in gap.items() if k != key})
    for change in (dict(face_b="max_z"), dict(min_plane_distance_mm=1), dict(min_plane_distance_mm=-1),
                   dict(min_plane_distance_mm=False), dict(tolerance_mm=True), dict(tolerance_mm=float("inf")),
                   dict(min_plane_distance_mm=float("nan")), dict(min_plane_distance_mm="0")):
        with pytest.raises(ValueError):
            check({**gap, **change})


@pytest.mark.parametrize("scope", [{}, {"part": "sleeve"}])
def test_portable_acceptance_through_bore(tmp_path, empty_receiver, scope):
    from zipfile import ZipFile
    from aieng.package import create_package

    b = pytest.importorskip("build123d")
    call, project = empty_receiver
    source = tmp_path / "sleeve.aieng"
    step = source.with_suffix(".step")
    b.export_step(b.Cylinder(10, 10) - b.Cylinder(4, 12), step)
    create_package("sleeve", source, overwrite=True)
    with ZipFile(source, "a") as archive:
        archive.write(step, "geometry/generated.step")
        archive.writestr("geometry/topology_map.json", json.dumps({
            "format_version": "0.1.0", "entities": [
                {"id": "sleeve", "type": "solid", "bounding_box": [-10, -10, -5, 10, 10, 5]},
            ],
        }))
    args = {"project_id": project.name}
    assert call("aieng_convert", **args, sourcePath=str(source))["status"] == "completed"
    bore = dict(kind="through_bore", id="axis", start_mm=[0, 0, 5], end_mm=[0, 0, -5], diameter_mm=8, **scope)
    pin = dict(bore, kind="pin_passage", diameter_mm=6)
    checks = call("cad_validate_targets", **args, targets=[
        pin, dict(pin, id="blocked", diameter_mm=9), dict(pin, id="wrong", end_mm=[0, 0, -4])])
    assert [r["status"] for r in checks["targets"]] == ["pass", "fail", "fail"], checks
    reviewed = call("cad_validate_targets", **args, targets=[bore])
    key = reviewed["acceptance_id"]
    for bad in (dict(bore, part=""), dict(bore, part=0), dict(bore, tolerance_mm=1), dict(bore, end_mm=bore["start_mm"]),
                dict(bore, start_mm=[0, 0]), dict(bore, end_mm=[0, True, 5]),
                dict(bore, diameter_mm=0), {k: v for k, v in bore.items() if k != "diameter_mm"}):
        result = call("cad_save_acceptance", **args, targets=[bad], expected_acceptance_id=key)
        assert result["code"] == "invalid_acceptance", (bad, result)
    saved = call("cad_save_acceptance", **args, targets=[bore], expected_acceptance_id=key)
    assert saved["status"] == "completed", saved
    reader = {"project_id": call("aieng_create_project", name="Independent")["id"]}
    assert call("aieng_convert", **reader, sourcePath=saved["path"])["status"] == "completed"
    record = call("aieng_inspect_package", **reader)["cad_acceptance"]
    assert record["status"] == "unverified" and record["targets"] == [bore]
    replay = call("cad_validate_targets", **reader, targets=record["targets"],
                  expected_acceptance_id=record["acceptance_id"])
    assert replay["acceptance_id"] == key and replay["verdict"] == "pass", replay


def test_portable_acceptance_assembly(receive_project):
    from pathlib import Path
    from zipfile import ZipFile
    from aieng.package import create_package

    b = pytest.importorskip("build123d")
    call, project, source = receive_project
    step = source.with_suffix(".step")
    sleeve = b.Cylinder(10, 10) - b.Cylinder(4.5, 12)
    b.export_step(b.Compound(children=[sleeve, b.Cylinder(4, 10)]), step)
    create_package("insert", source, overwrite=True)
    with ZipFile(source, "a") as archive:
        archive.write(step, "geometry/generated.step")
        archive.writestr("geometry/topology_map.json", json.dumps({
            "format_version": "0.1.0", "entities": [
                {"id": name, "name": name, "type": "solid", "bounding_box": [-r, -r, -5, r, r, 5]}
                for name, r in (("sleeve", 10), ("shaft", 4))
            ],
        }))
    args = {"project_id": project.name}
    result = call("aieng_convert", **args, sourcePath=str(source))
    assert result["status"] == "completed", result
    assert "cad_acceptance" not in call("aieng_inspect_package", **args)
    assert call("aieng_agent_context", **args)["agent_brief"]["package_acceptance"]["status"] == "absent"
    pair = {"part_a": "shaft", "part_b": "sleeve"}
    targets = [
        {"kind": "radial_fit_within", **pair, "fit_point_mm": [0, 0, 0], "min_clearance_mm": 0.4},
        {"kind": "faces_flush_within", **pair, "face_a": "max_z", "face_b": "max_z"},
        {"kind": "no_interference", **pair},
    ]
    reviewed = call("cad_validate_targets", **args, targets=targets)
    assert reviewed["verdict"] == "pass", reviewed
    key = reviewed["acceptance_id"]
    save = dict(**args, expected_acceptance_id=key)
    assert call("cad_save_acceptance", **save, targets=targets[::-1])["code"] == "acceptance_mismatch"
    assert not (project / "exports").exists()
    saved = call("cad_save_acceptance", **save, targets=targets)
    assert saved["status"] == "completed" and "metadata" in saved["warning"], saved
    assert Path(result["out_path"]).read_bytes() == source.read_bytes()
    with ZipFile(saved["path"]) as archive, ZipFile(source) as original:
        member = "validation/cad_acceptance.json"
        assert archive.namelist() == original.namelist() + [member]
        assert all(archive.read(k) == original.read(k) for k in original.namelist())
        assert json.loads(archive.read(member)) == {"version": 1, "targets": targets, "acceptance_id": key}

    reader = {"project_id": call("aieng_create_project", name="Independent")["id"]}
    active = Path(call("aieng_convert", **reader, sourcePath=saved["path"])["out_path"])
    discovered = call("aieng_inspect_package", **reader)["cad_acceptance"]
    assert discovered["status"] == "unverified" and discovered["targets"] == targets
    assert call("cad_validate_targets", **reader)["code"] == "missing_targets"
    replay = call("cad_validate_targets", **reader, targets=discovered["targets"],
                  expected_acceptance_id=discovered["acceptance_id"])
    assert replay["acceptance_id"] == key and replay["targets"] == reviewed["targets"]
    changed = [dict(targets[0], min_clearance_mm=0.6), *targets[1:]]
    revision = call("cad_validate_targets", **reader, targets=changed)
    assert revision["verdict"] == "fail" and revision["acceptance_id"] != key

    # Widen the bore without changing external bounds; the old record is now stale.
    from app.cad_generation import _replace_member

    sleeve = b.Cylinder(10, 10) - b.Cylinder(4.75, 12)
    b.export_step(b.Compound(children=[sleeve, b.Cylinder(4, 10)]), step)
    _replace_member(active, "geometry/generated.step", step.read_bytes())
    original_bytes = active.read_bytes()
    assert call("aieng_inspect_package", **reader)["cad_acceptance"]["status"] == "invalid"
    stale_checks = call("aieng_agent_context", **reader)["agent_brief"]["package_acceptance"]
    assert stale_checks["status"] == "invalid" and "targets" not in stale_checks
    assert "acceptance_id" not in stale_checks and "Stop" in stale_checks["guidance"]
    fresh = call("cad_validate_targets", **reader, targets=changed)
    assert fresh["verdict"] == "pass" and fresh["acceptance_id"] != revision["acceptance_id"]
    update = dict(**reader, targets=changed, expected_acceptance_id=fresh["acceptance_id"])
    blocked = call("cad_save_acceptance", **update)
    assert blocked["code"] == "acceptance_already_present" and "replace_existing=true" in blocked["message"]
    stale = dict(update, expected_acceptance_id=revision["acceptance_id"])
    assert call("cad_save_acceptance", **stale, replace_existing=True)["code"] == "acceptance_mismatch"
    copy = call("cad_save_acceptance", **update, replace_existing=True)
    assert copy["status"] == "completed" and active.read_bytes() == original_bytes
    with ZipFile(active) as original, ZipFile(copy["path"]) as archive:
        assert sorted(archive.namelist()) == sorted(original.namelist())
        assert all(archive.read(k) == original.read(k) for k in original.namelist() if k != member)
        assert json.loads(archive.read(member)) == {
            "version": 1, "targets": changed, "acceptance_id": fresh["acceptance_id"],
        }
    final = {"project_id": call("aieng_create_project", name="Recheck")["id"]}
    call("aieng_convert", **final, sourcePath=copy["path"])
    checks = call("aieng_inspect_package", **final)["cad_acceptance"]
    assert checks["status"] == "unverified" and checks["targets"] == changed
    assert call("cad_validate_targets", **final, targets=checks["targets"],
                expected_acceptance_id=checks["acceptance_id"])["verdict"] == "pass"

    motion = {
        "axis_origin_mm": [0, 0, 0], "axis_direction": [0, 0, 1], "travel_deg": -360,
        "moving_body_ids": ["shaft"], "fixed_body_ids": ["sleeve"],
        "clearance_body_ids": ["sleeve"], "min_clearance_mm": 0.6,
    }
    rotated = call("cad_save_acceptance", **final, targets=changed, replace_existing=True,
                   expected_acceptance_id=fresh["acceptance_id"], motion_criteria=motion)
    assert rotated["status"] == "completed", rotated
    recipient = {"project_id": call("aieng_create_project", name="Motion")["id"]}
    call("aieng_convert", **recipient, sourcePath=rotated["path"])
    record = call("aieng_inspect_package", **recipient)["cad_acceptance"]
    assert record["version"] == 3 and record["status"] == "unverified"
    assert record["motion_criteria"] == motion and re.fullmatch("[0-9a-f]{64}", record["motion_id"])
    assert record["acceptance_id"] == fresh["acceptance_id"]
    brief = call("aieng_agent_context", **recipient)["agent_brief"]
    assert brief["cad_acceptance"]["status"] == "absent"
    assert brief["package_acceptance"] == {"scope": "package", **record}
    assert record["targets"] == changed and "starting pose only" in record["guidance"]
    assert call("cad_validate_targets", **recipient)["code"] == "missing_targets"
    assert call("cad_validate_targets", **recipient, targets=changed)["acceptance_id"] == record["acceptance_id"]


def test_portable_acceptance_static_fork(receive_project):
    from pathlib import Path
    from zipfile import ZipFile
    from app.cad_generation import _replace_member

    call, project, source = receive_project
    args = {"project_id": project.name}
    active = Path(call("aieng_convert", **args, sourcePath=str(source))["out_path"])
    targets = [{"kind": "part_count", "count": 1}]
    key = call("cad_validate_targets", **args, targets=targets)["acceptance_id"]
    save = dict(**args, targets=targets, expected_acceptance_id=key)
    split = {"face_013": [0, 0, -60], "face_014": [0, 0, -30]}
    static = {
        "max_mass_g": 200,
        "isotropic_material": {"youngs_modulus_mpa": 69000, "poisson_ratio": 0.33, "density_kg_m3": 2700},
        "fully_fixed_faces": ["face_001"],
        "load_cases_n": [split, {"face_013": [0, 0, -30], "face_014": [0, 0, -60]}],
        "gravity": False,
        "loaded_whole_face_max_abs": {"component": "Uz", "limit_mm": 0.1},
        "target_mesh_sizes_mm": [4, 2],
        "max_relative_change": 0.05,
        "require_force_and_moment_balance": True,
    }
    for bad in (
        dict(run_id="run_003"), dict(max_mass_g=True), dict(max_mass_g=0), dict(gravity=True),
        dict(isotropic_material=dict(static["isotropic_material"], poisson_ratio=0.5)),
        dict(require_force_and_moment_balance=False), dict(target_mesh_sizes_mm=[2, 4]),
        dict(max_relative_change=-1), dict(fully_fixed_faces=["face_001", "face_001"]),
        dict(load_cases_n=[split, dict(reversed(list(split.items())))]),
        dict(load_cases_n=[{"face_013": [0, 0, 0]}]), dict(fully_fixed_faces=["face_013"]),
        dict(loaded_whole_face_max_abs={"component": "magnitude", "limit_mm": 1}),
    ):
        result = call("cad_save_acceptance", **save, static_criteria={**static, **bad})
        assert result["code"] == "invalid_acceptance", (bad, result)
    for bad in (dict(fully_fixed_faces=["body_001"]), dict(load_cases_n=[{"face_999": [1, 0, 0]}])):
        result = call("cad_save_acceptance", **save, static_criteria={**static, **bad})
        assert result["code"] == "acceptance_mismatch", result
    assert not (project / "exports").exists()
    saved = call("cad_save_acceptance", **save, static_criteria=static)
    assert saved["acceptance_id"] == key and "CAD inputs only" in saved["warning"]
    assert source.read_bytes() == active.read_bytes()
    reader = {"project_id": call("aieng_create_project", name="Independent")["id"]}
    receipt = call("aieng_convert", **reader, sourcePath=saved["path"])
    received = Path(receipt["out_path"])
    assert receipt["package_sha256"] == saved["package_sha256"] == hashlib.sha256(received.read_bytes()).hexdigest()
    checks = call("aieng_inspect_package", **reader)["cad_acceptance"]
    assert checks["status"] == "unverified" and "not static_criteria" in checks["guidance"]
    assert checks["version"] == 2 and checks["static_criteria"] == static and checks["targets"] == targets
    brief = call("aieng_agent_context", **reader)["agent_brief"]
    assert brief["package_acceptance"] == {"scope": "package", **checks}
    assert checks["acceptance_id"] == key and "expected_acceptance_id" in checks["guidance"]
    assert received.read_bytes() == Path(saved["path"]).read_bytes()
    assert call("cad_validate_targets", **reader, targets=targets)["acceptance_id"] == key
    update = {**save, **reader, "replace_existing": True}
    assert call("cad_save_acceptance", **update)["code"] == "static_criteria_required"
    revised = dict(static, max_mass_g=190)
    copy = call("cad_save_acceptance", **update, static_criteria=revised)
    assert copy["acceptance_id"] == key and copy["package_sha256"] != saved["package_sha256"]
    assert copy["package_sha256"] == hashlib.sha256(Path(copy["path"]).read_bytes()).hexdigest()
    member = "validation/cad_acceptance.json"
    with ZipFile(copy["path"]) as archive:
        assert json.loads(archive.read(member))["static_criteria"] == revised
    assert received.read_bytes() == Path(saved["path"]).read_bytes()
    record = {"version": 2, "targets": targets, "acceptance_id": key, "static_criteria": static}
    for payload in (
        json.dumps(record).replace('"face_013":', '"face_013":[1,2,3],"face_013":'),
        json.dumps(record).replace("69000", "1e999"),
        json.dumps(record).replace("face_001", "face_999"),
        json.dumps(dict(record, version=1)),
        json.dumps({k: v for k, v in record.items() if k != "static_criteria"}),
    ):
        _replace_member(received, member, payload.encode())
        invalid = call("aieng_inspect_package", **reader)["cad_acceptance"]
        assert invalid["status"] == "invalid" and "static_criteria" not in invalid


def test_portable_acceptance_invalid_evidence(receive_project):
    from pathlib import Path
    from zipfile import ZipFile

    from aieng.package import create_package

    call, project, source = receive_project
    create_package("block", source, overwrite=True)
    with ZipFile(source, "a") as archive:
        archive.writestr("geometry/topology_map.json", json.dumps({
            "format_version": "0.1.0", "entities": [
                {"id": "block", "type": "solid", "bounding_box": [0, 0, 0, 1, 1, 1]},
            ],
        }))
    args = {"project_id": project.name}
    active = Path(call("aieng_convert", **args, sourcePath=str(source))["out_path"])
    target = {"kind": "part_count", "count": 1}
    key = call("cad_validate_targets", **args, targets=[target])["acceptance_id"]
    for targets in ([dict(target, request="private")], [target, target], [{"kind": "part_count"}],
                    [dict(target, id="target_001"), dict(target, count=2)], [dict(target, count=True)]):
        result = call("cad_save_acceptance", **args, targets=targets, expected_acceptance_id=key)
        assert result["code"] == "invalid_acceptance", result
    record = {"version": 1, "targets": [target], "acceptance_id": key}
    member = "validation/cad_acceptance.json"
    replacement = dict(**args, targets=[target], expected_acceptance_id=key, replace_existing=True)
    for payload in (json.dumps(dict(record, request="private")), json.dumps(dict(record, acceptance_id="bad")),
                    '{"version":1,' + json.dumps(record)[1:], json.dumps(record) + " " * 65536):
        active.write_bytes(source.read_bytes())
        with ZipFile(active, "a") as archive:
            archive.writestr(member, payload)
        invalid = call("aieng_inspect_package", **args)["cad_acceptance"]
        assert invalid["status"] == "invalid" and "targets" not in invalid
        assert call("cad_save_acceptance", **replacement)["code"] == "invalid_previous_acceptance"

    active.write_bytes(source.read_bytes())
    with ZipFile(active, "a") as archive:
        archive.writestr(member, json.dumps(record))
        archive.writestr("geometry/generated.step", b"changed")
    assert call("aieng_inspect_package", **args)["cad_acceptance"]["status"] == "invalid"
    active.write_bytes(source.read_bytes())
    with ZipFile(active, "a") as archive:
        archive.writestr(member, json.dumps(record))
        archive.writestr(member.upper(), json.dumps(record))
    assert call("aieng_inspect_package", **args)["cad_acceptance"]["status"] == "invalid"
    assert call("cad_save_acceptance", **replacement)["status"] == "error"
    assert not (project / "exports").exists()


def test_convert_step_pair(empty_receiver, tmp_path):
    from pathlib import Path
    from zipfile import ZipFile

    pytest.importorskip("build123d")
    from build123d import Box, Pos, export_step

    call, project = empty_receiver
    first, second = tmp_path / "first.step", tmp_path / "second.STP"
    export_step(Box(2, 2, 2), first)
    export_step(Pos(10, 0, 0) * Box(4, 2, 2), second)
    export_step(Box(99, 99, 99), tmp_path / "other.step")
    originals = first.read_bytes(), second.read_bytes()
    args = dict(project_id=project.name, sourcePath=str(first), secondStepPath=str(second))
    result = call("aieng_convert", **args)
    assert result["status"] == "completed" and result["source_type"] == "step", result
    assert result["shape_ir_execution"] is None
    assert result["imported"]["bodies"] == 2
    assert result["imported"]["size_mm"] == [13, 2, 2]
    assert result["step_enrichment"]["package_path"] == result["out_path"]
    active = Path(result["out_path"])
    metadata = json.loads((project / "metadata.json").read_text())
    assert project / metadata["aieng_file"] == active and not metadata.get("source_step")
    with ZipFile(active) as archive:
        assert archive.read("geometry/source.step") not in originals
        assert "geometry/source.py" not in archive.namelist()
    before = active.read_bytes()
    assert call("aieng_convert", **args)["status"] == "error"
    assert active.read_bytes() == before
    assert (first.read_bytes(), second.read_bytes()) == originals


def test_convert_step_pair_rejections(empty_receiver, tmp_path):
    call, project = empty_receiver
    first, second = tmp_path / "first.step", tmp_path / "second.stp"
    first.write_bytes(b"invalid")
    second.write_bytes(b"invalid")
    args = dict(project_id=project.name, sourcePath=str(first), secondStepPath=str(second))
    before = (project / "metadata.json").read_bytes()
    for override, reason in (
        ({"sourcePath": ""}, "sourcePath"),
        ({"secondStepPath": second.name}, "secondStepPath"),
        ({"secondStepPath": str(first)}, "different"),
        ({"sourcePath": str(first.with_suffix(".aieng"))}, "STEP/STP"),
        ({"secondStepPath": str(second.with_suffix(".json"))}, "STEP/STP"),
        ({"overwrite": True}, "only"),
        ({"outPath": str(tmp_path / "other.aieng")}, "only"),
        ({"converterId": "shape_ir_reference"}, "only"),
        ({"newRevision": True}, "only"),
        ({"executeShapeIr": True}, "only"),
        ({}, ""),
    ):
        result = call("aieng_convert", **(args | override))
        assert result["status"] == "error" and reason in result["message"], result
    assert (project / "metadata.json").read_bytes() == before
    assert not list(project.rglob("*.aieng"))
    assert not (tmp_path / "other.aieng").exists()


def test_import_validation_receipt(empty_receiver, tmp_path) -> None:
    from pathlib import Path
    from zipfile import ZipFile

    call, project = empty_receiver
    source = tmp_path / "incoming.aieng"
    with ZipFile(source, "w") as archive:
        archive.writestr("manifest.json", "{}")
    args = dict(project_id=project.name, sourcePath=str(source))
    failed = call("aieng_convert", **args)
    assert failed["status"] == "error" and "package_sha256" not in failed
    assert "validation passed" not in failed["message"].lower()

    sample = Path(__file__).resolve().parents[3] / "docs/assets/cantilever/beam.aieng"
    source.write_bytes(sample.read_bytes())
    result = call("aieng_convert", **args)
    assert result["status"] == "completed", result
    assert "imported" not in result
    assert result["package_sha256"] == hashlib.sha256(sample.read_bytes()).hexdigest()
    message = result["message"]
    assert "Package structure validation passed at import" in message
    assert "only for the exact archive bytes identified by package_sha256" in message
    assert "Warnings may remain" in message and "not engineering approval" in message


def test_receive_project_package(receive_project) -> None:
    from pathlib import Path
    from zipfile import ZipFile

    call, project, source = receive_project
    original = source.read_bytes()
    args = dict(project_id=project.name, sourcePath=str(source))
    result = call("aieng_convert", **args)
    assert result["status"] == "completed" and result["source_type"] == "aieng", result
    assert result["package_sha256"] == hashlib.sha256(original).hexdigest()
    assert "sidecar" in result["message"] and "history" in result["message"]
    recovery = call("aieng_agent_context", project_id=project.name)["agent_brief"]["cad_recovery"]
    assert result["cad_recovery"] == {"scope": "project_local", "can_undo": False, "can_redo": False}
    assert result["cad_recovery"].items() <= recovery.items()
    active = Path(result["out_path"])
    assert active.parent == project / "packages"
    summary = call("aieng_inspect_package", project_id=project.name)
    assert summary["project"]["aieng_file"] == f"packages/{active.name}"
    assert {"geometry/generated.step", "geometry/source.py",
            "simulation/runs/run_003/outputs/result.frd"} <= set(summary["members"])
    with ZipFile(source) as archive:
        assert summary["manifest"] == json.loads(archive.read("manifest.json"))
    other = source.with_name("another.aieng")
    other.write_bytes(original)
    assert call("aieng_convert", project_id=project.name, sourcePath=str(other))["status"] == "error"
    assert source.read_bytes() == active.read_bytes() == original
    assert list((project / "packages").iterdir()) == [active]


def test_receive_archive_limits(receive_project, monkeypatch) -> None:
    from zipfile import ZipFile
    from app.runtime_registry import aieng

    call, project, source = receive_project
    original = source.read_bytes()
    metadata = project / "metadata.json"
    before = metadata.read_bytes()
    with ZipFile(source) as archive:
        count = len(archive.infolist())
        expanded = sum(member.file_size for member in archive.infolist())
    assert len(original) < expanded
    args = dict(project_id=project.name, sourcePath=str(source))
    for size, entries, reason in (
        (len(original) - 1, count, "exceeds 512 MiB"),
        (expanded - 1, count, "expanded"),
        (expanded, count - 1, "entries"),
    ):
        monkeypatch.setattr(aieng, "_MAX_RECEIVE_BYTES", size)
        monkeypatch.setattr(aieng, "_MAX_RECEIVE_MEMBERS", entries)
        result = call("aieng_convert", **args)
        assert result["status"] == "error" and reason in result["message"], result
        assert metadata.read_bytes() == before and not any((project / "packages").iterdir())
        assert source.read_bytes() == original
    monkeypatch.setattr(aieng, "_MAX_RECEIVE_MEMBERS", count)
    assert call("aieng_convert", **args)["status"] == "completed"


def test_receive_refuses_invalid_or_occupied(receive_project) -> None:
    from zipfile import ZipFile

    call, project, source = receive_project
    original = source.read_bytes()
    metadata = project / "metadata.json"
    before = metadata.read_bytes()
    packages = project / "packages"
    args = dict(project_id=project.name, sourcePath=str(source))
    for options in ({"newRevision": True}, {"outPath": str(source)}, {"overwrite": True},
                    {"converterId": "step"}):
        assert call("aieng_convert", **args, **options)["status"] == "error", options
    bad = source.with_name("broken.aieng")
    for manifest in (b"null", b"{}"):
        with ZipFile(bad, "w") as archive:
            archive.writestr("manifest.json", manifest)
        assert call("aieng_convert", project_id=project.name, sourcePath=str(bad))["status"] == "error"
    for member in ("../outside", "MANIFEST.JSON", "extra.txt"):
        bad.write_bytes(original)
        with ZipFile(bad, "a") as archive:
            archive.writestr(member, b"crc-marker")
        if member == "extra.txt":
            bad.write_bytes(bad.read_bytes().replace(b"crc-marker", b"crc-broken"))
        failed = call("aieng_convert", project_id=project.name, sourcePath=str(bad))
        assert failed["status"] == "error", member
    assert not any(packages.iterdir())
    occupied = packages / source.name
    occupied.write_bytes(b"keep")
    assert call("aieng_convert", **args)["status"] == "error"
    assert occupied.read_bytes() == b"keep"
    assert metadata.read_bytes() == before and source.read_bytes() == original


def test_imported_step_edit_discovery_and_readback(tmp_path, monkeypatch) -> None:
    import asyncio
    import math
    from pathlib import Path
    from app import mcp_server as ms

    cad = pytest.importorskip("build123d")
    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(ms, "_BACKEND_URL", "")
    server = _build_mcp_server()
    tools = _tool_dict(server)
    for name in ("aieng_convert", "cad_validate_subpart"):
        assert "face_query" in tools[name].description
    assert "cad.validate_subpart" in tools["cad_export_step"].description
    assert "imported STEP" in tools["cad_execute_build123d"].parameters["properties"]["mode"]["description"]

    def call(tool, **args):
        response = asyncio.run(server.call_tool(tool, args))
        return json.loads(_tool_text(response))

    _read_guide(server, "full")
    source = tmp_path / "source.step"
    holes = [cad.Pos(x, 0, 0) * cad.Cylinder(2, 12) for x in (-10, 10)]
    cad.export_step(cad.Box(40, 20, 10) - holes, str(source))
    original = source.read_bytes()
    pid = call("aieng_create_project", name="Imported")["id"]
    project = {"project_id": pid}
    converted = call("aieng_convert", **project, sourcePath=str(source))
    assert converted["status"] == "completed", converted
    listing = call("cad_list_editable_parameters", **project)
    assert listing["parameters"] == []
    patch = call("aieng_apply_shape_ir_patch", **project, patch={"operations": []}, dry_run=True)
    assert patch["code"] == "not_shape_ir", patch
    for reply in (listing, patch):
        for token in ("cad.get_source", "has_base", "cad.execute_build123d", "append", "previous_result"):
            assert token in reply["message"]
    assert call("cad_get_source", **project)["has_base"] is True
    validator = tools["cad_validate_subpart"]
    assert _hint(validator.annotations, "readOnlyHint")
    assert "generated_step(sha256)" in validator.description
    assert "step_member=generated" in validator.description
    assert validator.parameters["properties"]["thumbnail"]["type"] == "boolean"
    package = Path(converted["out_path"])
    before = package.read_bytes()
    visual = asyncio.run(server.call_tool("cad_validate_subpart", {
        **project, "thumbnail": True,
        "code": f'result = imported_step("{hashlib.sha256(original).hexdigest()}") - Pos(10,0,0)*Cylinder(3,12)',
    }))
    assert json.loads(_tool_text(visual))["valid"]
    assert getattr(visual, "content", visual)[1].type == "image"
    assert package.read_bytes() == before
    plan = call("cad_confirm_modeling_plan", **project, summary="Enlarge one opening",
                steps=["Cut at positive X", "Export and check both openings"])
    assert plan["plan_confirmed"]
    edited = call("cad_execute_build123d", **project, mode="append", thumbnail=False,
                  code="result = previous_result - Pos(10, 0, 0) * Cylinder(3, 12)")
    assert edited["status"] == "ok", edited
    inspection = call("aieng_inspect_package", **project, face_query={"surface_type": "cylinder"})
    assert sorted((round(f["axis_point"][0], 3), round(f["radius"], 3))
                  for f in inspection["faces"]) == [(-10, 2), (10, 3)]
    before = package.read_bytes()
    saved = call("aieng_inspect_package", **project, face_query={"step_member": "generated"})
    second = call("cad_validate_subpart", **project, code=(
        f'result = generated_step("{saved["sha256"]}") - Pos(-10,0,0)*Cylinder(4,12)'
    ))
    assert second["valid"], second
    assert second["total_volume_mm3"] == pytest.approx(8000 - 250 * math.pi)
    assert package.read_bytes() == before
    exported = call("cad_export_step", **project, output_path="edited.step")
    before = package.read_bytes()
    measured = call("cad_validate_subpart", code=(
        "from build123d import import_step, GeomType\n"
        f"part = import_step({exported['path']!r})\n"
        "print(sorted((round(f.axis_of_rotation.position.X, 3), round(f.radius, 3)) "
        "for f in part.faces().filter_by(GeomType.CYLINDER)))"
    ))
    assert measured["mode"] == "inspect", measured
    assert measured["stdout"].strip() == "[(-10.0, 2.0), (10.0, 3.0)]"
    assert "step_portability" not in json.dumps(measured)
    preview = call("cad_validate_subpart", code=(
        f"import build123d as bd\nresult = bd.import_step({exported['path']!r})"
    ))
    assert preview["valid"], preview
    assert any(c["status"] == "warn" and "imported_step" in c["detail"] for c in preview["checks"])
    assert package.read_bytes() == before
    assert source.read_bytes() == original


def test_high_frequency_tools_carry_curated_schema(monkeypatch) -> None:
    monkeypatch.setenv("AIENG_FREECAD_DOCUMENT", "unavailable.FCStd")
    tools = _tool_dict(_build_mcp_server(experimental_tools=True))
    for name in TOOL_SCHEMAS.keys():
        external_name = _mcp_name(name)
        assert external_name in tools, f"curated-schema tool {name} not in MCP registry"
        params = tools[external_name].parameters
        assert isinstance(params, dict)
        assert params.get("type") == "object"
        # Most curated schemas are project-scoped. Global catalog/discovery
        # tools and aieng.convert intentionally operate without project_id.
        _no_project_id = {
            "aieng.list_projects",
            "aieng.agent_readme",
            "aieng.create_project",
            "aieng.guide",
            "aieng.convert",
            "aieng.convert_file",
            "aieng.compare_files",
            "aieng.find_projects_by_part",
            "cad.tolerance_stackup",
            "cad.document_dimension",
            "list_materials",
            "get_material_details",
            "compare_materials",
            "list_standard_parts",
            "get_standard_part_specs",
        }
        props = params.get("properties") or {}
        if name not in _no_project_id:
            assert "project_id" in props, f"{name}: expected project_id in schema properties"


def test_report_cad_review(mcp_server, receive_project):
    tools = _tool_dict(mcp_server)
    schema = tools["report_generate"].parameters["properties"]["cad_review"]
    assert set(schema["properties"]) == set(schema["required"]) == {"targets", "expected_acceptance_id"}
    assert schema["additionalProperties"] is False
    assert schema["properties"]["targets"] == tools["cad_save_acceptance"].parameters["properties"]["targets"]

    call, project, source = receive_project
    args = {"project_id": project.name}
    assert call("aieng_convert", **args, sourcePath=str(source))["status"] == "completed"
    targets = [dict(kind="part_count", count=1)]
    checked = call("cad_validate_targets", **args, targets=targets)
    review = dict(targets=targets, expected_acceptance_id=checked["acceptance_id"])
    result = call("report_generate", **args, cad_review=review)
    assert result["status"] == "completed"
    summary = result["summary"]["cad_review"]
    assert summary["verdict"] == "pass"
    row, = summary["items"]
    for field in ("id", "kind", "status", "expected", "measured", "detail"):
        assert isinstance(row[field], str)
    assert row["kind"] == "part_count" and row["status"] == "pass"
    assert "1" in row["expected"] and "1" in row["measured"]
    for field in ("geometry_id", "acceptance_id", "summary"):
        assert summary[field] == checked[field]


def test_preview_motion_schema(mcp_server):
    tools = _tool_dict(mcp_server)
    preview = tools["cad_validate_targets"].parameters["properties"]["preview_motion"]
    saved = tools["cad_save_acceptance"].parameters["properties"]["motion_criteria"]
    for key in ("type", "properties", "required", "additionalProperties"):
        assert preview[key] == saved[key]


def test_cae_tools_advertise_guided_workflow(mcp_server) -> None:
    """cae.prepare_solver_run and cae.apply_setup_patch mention recommended_next_calls and linear_static examples."""
    tools = _tool_dict(mcp_server)
    prepare = tools.get(_mcp_name("cae.prepare_solver_run"))
    assert prepare is not None
    assert "recommended_next_calls" in prepare.description.lower()

    patch = tools.get(_mcp_name("cae.apply_setup_patch"))
    assert patch is not None
    assert "linear_static" in patch.description.lower()
    params = patch.parameters or {}
    assert "project_id" in params.get("properties", {})


def test_experimental_tools_are_hidden_by_default_and_say_how_to_list_them(
    mcp_server, mcp_server_with_experimental
) -> None:
    """Each experimental tool is absent by default and present when enabled.

    Checking presence when enabled also catches a misspelt entry in
    EXPERIMENTAL_MCP_TOOLS, which would otherwise hide nothing and pass."""
    from app import mcp_server as ms
    from app.mcp_tool_surface import EXPERIMENTAL_MCP_TOOLS

    default = set(_tool_dict(mcp_server))
    enabled = set(_tool_dict(mcp_server_with_experimental))
    hidden = {_mcp_name(t) for t in EXPERIMENTAL_MCP_TOOLS}
    assert hidden <= enabled, f"not registered at all: {sorted(hidden - enabled)}"
    assert not hidden & default, sorted(hidden & default)
    assert enabled - hidden == default

    assert "AIENG_MCP_EXPERIMENTAL_TOOLS=1" in ms._server_instructions(False)
    assert "AIENG_MCP_EXPERIMENTAL_TOOLS" not in ms._server_instructions(True)
    # Some clients cut longer instructions, and the end is lost without a word.
    assert len(ms._SERVER_DESCRIPTION) < 2000


def test_core_loop_and_kept_optimization_tools_stay_listed(mcp_server) -> None:
    """Hiding the experimental families must not take the core loop with it."""
    tools = set(_tool_dict(mcp_server))
    kept = {
        "aieng.create_project", "cad.execute_build123d", "cad.edit_parameter",
        "cae.setup_static", "cae.run_simulation_pipeline", "cae.compare_runs",
        "opt.sizing_sweep", "opt.doe_sizing_study", "opt.derive_problem_from_cae",
        "opt.run_topology_optimization", "opt.writeback_to_shape_ir",
        "cad.insert_fasteners", "cad.export_step",
    }
    missing = {_mcp_name(t) for t in kept} - tools
    assert not missing, missing


def test_doe_materials_schema_and_dispatch(mcp_server, monkeypatch) -> None:
    from unittest.mock import Mock

    from jsonschema import Draft202012Validator

    from app import doe_sizing_runner

    tool = _tool_dict(mcp_server)["opt_doe_sizing_study"]
    schema = Draft202012Validator(tool.parameters)
    wall = {"featureId": "wall", "parameterName": "thickness", "values": [1, 2]}
    base = dict(project_id="p", parameters=[wall], displacement_limit=1, stress_limit=100)
    study = dict(base, materials=["Steel", "Aluminum"])
    schema.validate(study)
    schema.validate(dict(base, parameters=[wall, dict(wall, featureId="rib")]))
    assert not schema.is_valid(base)
    for invalid in ({"materials": []}, {"materials": ["Steel", "Steel"]},
                    {"method": "lhs"}, {"density": 1}, {"parameters": []}):
        assert not schema.is_valid({**study, **invalid}), invalid
    for limit in ("displacement_limit", "stress_limit"):
        assert not schema.is_valid({k: v for k, v in study.items() if k != limit})

    run = Mock(return_value={"status": "ok"})
    monkeypatch.setattr(doe_sizing_runner, "run_doe_sizing_study", run)
    assert _rt.invoke_tool("opt.doe_sizing_study", base)["code"] == "bad_input"
    _rt.invoke_tool("opt.doe_sizing_study", study)
    run.assert_called_once()
    assert run.call_args.kwargs["materials"] == study["materials"]


def test_experimental_tools_env_var_lists_them(monkeypatch) -> None:
    monkeypatch.setenv("AIENG_MCP_EXPERIMENTAL_TOOLS", "1")
    tools = _tool_dict(_build_mcp_server())
    assert _mcp_name("opt.propose_candidates") in tools


def test_ai_preprocessing_tool_is_registered(mcp_server_with_experimental) -> None:
    """ai_preprocessing.run_ai_preprocessing is registered with a curated schema."""
    tools = _tool_dict(mcp_server_with_experimental)
    name = _mcp_name("ai_preprocessing.run_ai_preprocessing")
    assert name in tools, "ai_preprocessing.run_ai_preprocessing not in MCP registry"
    tool = tools[name]
    assert "claude" in tool.description.lower() or "setup.yaml" in tool.description.lower()
    params = tool.parameters or {}
    props = params.get("properties", {})
    assert "project_id" in props
    assert "task_description" in props
    assert props["task_description"].get("type") == "string"


def test_tools_without_curated_schema_get_permissive_default(mcp_server) -> None:
    """A registered tool that has no entry in TOOL_SCHEMAS should still expose
    a usable (permissive) object schema, never a missing one."""
    tools = _tool_dict(mcp_server)
    permissive = {"type": "object", "additionalProperties": True}
    for name, tool in tools.items():
        if name in TOOL_SCHEMAS:
            continue
        assert tool.parameters == permissive or tool.parameters.get("type") == "object", (
            f"{name} has no schema and no permissive default"
        )


def test_mcp_guides_use_listed_names_only(monkeypatch) -> None:
    import asyncio

    monkeypatch.setattr("app.mcp_server._BACKEND_URL", "")
    server = _build_mcp_server(compact_surface=False)
    listed = _tool_dict(server)
    for dotted in ("aieng.agent_readme", "cad.execute_build123d", "cae.setup_static"):
        assert dotted not in server.instructions
        assert _mcp_name(dotted) in listed and _mcp_name(dotted) in server.instructions
    for topic, dotted in (("cad", "cad.validate_targets"), ("cae", "cae.compare_runs")):
        name = _mcp_name(dotted)
        assert name in listed
        for tool, args in (("aieng_agent_readme", {}), ("aieng_guide", {"topic": topic})):
            result = json.loads(_tool_text(asyncio.run(server.call_tool(tool, args))))
            raw = _rt.invoke_tool(tool.replace("_", ".", 1), args)
            assert dotted in raw["content"]
            assert dotted not in result["content"]
            assert re.search(rf"\b{name}\b", result["content"])
            assert result == {**raw, "content": result["content"]}


def test_forwarded_guide_preserves_non_tool_text(monkeypatch) -> None:
    import asyncio
    from app import mcp_server as ms

    server = _build_mcp_server(cad_surface=True)
    assert "cae_compare_runs" not in _tool_dict(server)
    unchanged = (
        r"cae.compare_runs cad.unknown cad.get_source.py docs/cad.get_source C:\cad.get_source "
        r"cad.get_source/file extra.cad.get_source pre-cad.get_source cad.get_source-id cad.get_source_v2"
    )
    page = {"mode": "topic", "topic": "cad", "content": "Call cad.get_source. " + unchanged}
    monkeypatch.setattr(ms, "_BACKEND_URL", "http://unused")
    monkeypatch.setattr(ms, "_forward_to_backend", lambda name, args: page)
    result = asyncio.run(server.call_tool("aieng_guide", {"topic": "cad"}))
    assert json.loads(_tool_text(result))["content"] == "Call cad_get_source. " + unchanged


def test_agent_readme_defaults_to_compact_and_full_mode_remains_available(mcp_server) -> None:
    import asyncio

    quick_raw = _tool_text(asyncio.run(mcp_server.call_tool(_mcp_name("aieng.agent_readme"), {})))
    full_raw = _tool_text(asyncio.run(mcp_server.call_tool(_mcp_name("aieng.agent_readme"), {"detail": "full"})))
    quick = json.loads(quick_raw)
    full = json.loads(full_raw)

    assert quick["mode"] == "quickstart"
    assert len(quick["content"]) < 14_000  # quickstart + the cad and cae contracts
    assert full["mode"] == "full"
    assert len(full["content"]) > 50_000
    # Both modes carry the registry identity for stale-session detection (#29).
    for result in (quick, full):
        assert result["registry"]["registry_hash"].startswith("sha256:")
        assert result["registry"]["tool_count"] > 0


@pytest.fixture
def project_call(tmp_path, monkeypatch):
    import asyncio
    from app import mcp_server as ms

    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "1")
    monkeypatch.setattr(ms, "_BACKEND_URL", "")
    server = _build_mcp_server()

    def call(tool, **args):
        return json.loads(_tool_text(asyncio.run(server.call_tool(tool, args))))

    return call


def test_build123d_preview_and_write_receipts(project_call):
    pytest.importorskip("build123d")
    project_call("aieng_guide", topic="full")
    pid = project_call("aieng_create_project", name="Preview")["id"]
    initial = project_call("cad_execute_build123d", project_id=pid, code="result = Box(10, 10, 5)", thumbnail=False)
    assert initial["status"] == "ok", initial
    assert project_call("cad_list_snapshots", project_id=pid)["count"] == 1

    args = dict(project_id=pid, code="result = Box(20, 10, 5)", thumbnail=False)
    for detail, cached in (("compact", False), ("full", True)):
        preview = project_call("cad_execute_build123d", **args, write_files=False, response_detail=detail)
        assert preview["status"] == "ok", preview
        assert preview["cache_hit"] is cached
        receipt = preview["receipt"]
        assert receipt["mutated"] is False
        assert receipt["artifacts_written"] == preview["written_artifacts"] == []
        assert receipt["next_actions"] == []
        assert "preview" in receipt["summary"].lower()
        assert project_call("cad_list_snapshots", project_id=pid)["count"] == 1

    saved = project_call("cad_execute_build123d", **args)
    assert saved["status"] == "ok", saved
    receipt = saved["receipt"]
    assert receipt["mutated"] is True
    assert "geometry/generated.step" in saved["written_artifacts"] and "artifacts_written" not in receipt
    assert any(a["tool"] == "cad.critique" for a in receipt["next_actions"])
    assert project_call("cad_list_snapshots", project_id=pid)["count"] == 2


@pytest.mark.parametrize("quickstart", [False, True])
def test_create_project_import_hint_does_not_unlock_convert(project_call, quickstart, tmp_path):
    if quickstart:
        assert project_call("aieng_agent_readme")["mode"] == "quickstart"
    project = project_call("aieng_create_project", name="Receiver")
    assert project["status"] == "empty" and project["name"] == "Receiver"
    assert project["created_at"] and project["message"]
    hint = project["import_hint"]
    assert "If" in hint and "import" in hint and "aieng_convert" in hint
    assert 'aieng_guide {"topic":"package"}' in hint

    args = {"project_id": project["id"], "sourcePath": str(tmp_path / "missing.step")}
    blocked = project_call("aieng_convert", **args)
    assert blocked["code"] == "guide_required" and blocked["required_topic"] == "package"
    assert project_call("aieng_guide", topic="package")["mode"] == "topic"
    assert project_call("aieng_convert", **args).get("code") != "guide_required"
    project_call("aieng_agent_readme")
    assert "import_hint" not in project_call("aieng_create_project", name="Second")


@pytest.mark.parametrize("onboarding", [{"include_package": True}, {"detail": "full"}, None])
def test_create_project_omits_unneeded_import_hint(project_call, monkeypatch, onboarding):
    if onboarding is None:
        monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
    else:
        project_call("aieng_agent_readme", **onboarding)
    result = project_call("aieng_create_project", name="Receiver")
    assert result["id"] and "import_hint" not in result


def test_create_project_failure_has_no_import_hint(project_call, monkeypatch):
    error = {"status": "error", "message": "Creation failed"}
    monkeypatch.setattr(_rt, "invoke_tool", lambda name, args: error)
    assert project_call("aieng_create_project", name="Receiver") == error


def test_invalid_package_quickstart_does_not_unlock_guides(monkeypatch) -> None:
    import asyncio
    from app import mcp_server as ms

    monkeypatch.setattr(ms, "_BACKEND_URL", "")
    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "1")
    mcp = ms._build_mcp_server()
    for args in (
        {"include_package": "true"},
        {"include_package": 1},
        {"include_package": None},
        {"include_package": True, "detail": "full"},
        {"include_package": True, "detail": "unknown"},
        {"include_package": True, "part": 1},
    ):
        result = json.loads(_tool_text(asyncio.run(mcp.call_tool("aieng_agent_readme", args))))
        assert result["code"] == "invalid_input", args
    blocked = json.loads(_tool_text(asyncio.run(mcp.call_tool("aieng_convert", {}))))
    assert blocked["read_topics"] == []


def test_topic_guide_is_available_through_mcp(mcp_server) -> None:
    import asyncio

    raw = _tool_text(asyncio.run(mcp_server.call_tool(_mcp_name("aieng.guide"), {"topic": "pointers"})))
    result = json.loads(raw)

    assert result["mode"] == "topic"
    assert result["topic"] == "pointers"
    assert "## Pointer syntax" in result["content"]


def test_advertised_guide_topics_match_refusals(monkeypatch) -> None:
    import asyncio

    monkeypatch.delenv("AIENG_MCP_REQUIRE_GUIDES", raising=False)
    mcp = _build_mcp_server()
    descriptions = {t.name: t.description for t in asyncio.run(mcp.list_tools())}
    for name in ("aieng_convert", "cad_get_source", "cae_run_solver",
                 "opt_sizing_sweep", "postprocess_refresh_cae_summary"):
        blocked = json.loads(_tool_text(asyncio.run(mcp.call_tool(name, {}))))
        assert blocked["code"] == "guide_required"
        topic = blocked["required_topic"]
        assert descriptions[name].count(f"[Requires guide: {topic}]") == 1
        assert blocked["next_call"]["tool"] in descriptions
        assert "aieng_guide once per session" in descriptions[name]
    assert descriptions["aieng_convert"].startswith("[Requires guide: package]")
    assert descriptions["cae_run_solver"].startswith("[APPROVAL REQUIRED] [Requires guide: cae]")
    for name in ("aieng_guide", "aieng_agent_readme", "aieng_inspect_package"):
        assert "[Requires guide:" not in descriptions[name]


def test_category_tool_is_blocked_until_required_guide_is_read(monkeypatch) -> None:
    import asyncio

    import app.mcp_server as ms

    captured: dict[str, Any] = {}

    def _probe(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        captured.update(inp)
        return {"status": "ok"}

    _rt.register_tool("cad.guarded_probe", _probe, description="guide guard probe")
    try:
        monkeypatch.delenv("AIENG_MCP_REQUIRE_GUIDES", raising=False)
        monkeypatch.setattr(ms, "_BACKEND_URL", "")
        mcp = ms._build_mcp_server()

        blocked = asyncio.run(mcp.call_tool("cad_guarded_probe", {"project_id": "p1"}))
        payload = json.loads(_tool_text(blocked))
        assert payload["code"] == "guide_required"
        assert payload["required_topic"] == "cad"
        next_call = payload["next_call"]
        assert next_call["tool"] in payload["message"] and "cad_guarded_probe" in payload["message"]
        assert captured == {}

        asyncio.run(mcp.call_tool(next_call["tool"], next_call["input"]))
        allowed = asyncio.run(mcp.call_tool("cad_guarded_probe", {"project_id": "p1"}))
        assert json.loads(_tool_text(allowed)) == {"status": "ok"}
        assert captured == {"project_id": "p1"}
    finally:
        _rt._REGISTRY.pop("cad.guarded_probe", None)


@pytest.mark.parametrize(("tool", "args"), [
    ("aieng_guide", {"topic": "cad"}),
    ("aieng_guide", {"topic": "cae"}),
    ("aieng_guide", {"topic": "full"}),
    ("aieng_agent_readme", {"detail": "full"}),
    ("aieng_agent_readme", {}),
    ("aieng_agent_readme", {"include_package": True}),
])
@pytest.mark.parametrize("elicit", [False, True])
def test_unavailable_guide_does_not_unlock_tools(monkeypatch, tmp_path, tool, args, elicit) -> None:
    import asyncio
    from app import agent_guides, mcp_server as ms

    monkeypatch.setattr(agent_guides, "canonical_agents_path", lambda: tmp_path / "absent.md")
    monkeypatch.setattr(ms, "_BACKEND_URL", "")
    monkeypatch.setattr(ms, "_elicit_approval_mode", lambda: elicit)
    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "1")
    agent_guides.clear_guide_cache()
    try:
        mcp = ms._build_mcp_server()
        result = json.loads(_tool_text(asyncio.run(mcp.call_tool(tool, args))))
        assert result["code"] == "guide_unavailable"
        for gated in ("cad_get_source", "cae_prepare_solver_run", "aieng_convert"):
            blocked = json.loads(_tool_text(asyncio.run(mcp.call_tool(gated, {"project_id": "unused"}))))
            assert blocked["code"] == "guide_required"
            assert blocked["read_topics"] == []
    finally:
        agent_guides.clear_guide_cache()


def test_full_guide_unlocks_all_guarded_categories(monkeypatch) -> None:
    import asyncio

    import app.mcp_server as ms

    called: list[str] = []

    def _probe(_inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        called.append("cae")
        return {"status": "ok"}

    _rt.register_tool("cae.guarded_probe", _probe, description="full guide guard probe")
    try:
        monkeypatch.delenv("AIENG_MCP_REQUIRE_GUIDES", raising=False)
        monkeypatch.setattr(ms, "_BACKEND_URL", "")
        mcp = ms._build_mcp_server()
        # A part on a topic that has no parts is ignored, even a value int()
        # cannot parse: a successful topic read must still unlock its category.
        served = json.loads(_tool_text(asyncio.run(
            mcp.call_tool(_mcp_name("aieng.guide"), {"topic": "cad", "part": "²"})
        )))
        assert "## CAD contract" in served["content"]

        # A later part does not carry the contracts, and an invalid part is
        # refused rather than read as part 1 — neither unlocks anything.
        for part in (2, 0, 1.5, -1, "x"):
            asyncio.run(mcp.call_tool(_mcp_name("aieng.guide"), {"topic": "full", "part": part}))
            blocked = json.loads(_tool_text(asyncio.run(mcp.call_tool("cae_guarded_probe", {"project_id": "p1"}))))
            assert blocked["code"] == "guide_required", f"part={part!r} unlocked the gate"

        first = json.loads(_tool_text(asyncio.run(mcp.call_tool("aieng_agent_readme", {"detail": "full"}))))
        page = first["next_call"]
        second = json.loads(_tool_text(asyncio.run(mcp.call_tool(page["tool"], page["input"]))))
        assert second["part"] == 2

        allowed = asyncio.run(mcp.call_tool("cae_guarded_probe", {"project_id": "p1"}))
        assert json.loads(_tool_text(allowed)) == {"status": "ok"}
        assert called == ["cae"]
    finally:
        _rt._REGISTRY.pop("cae.guarded_probe", None)


def test_guide_guard_can_be_explicitly_disabled(monkeypatch) -> None:
    import asyncio

    import app.mcp_server as ms

    called: list[str] = []

    def _probe(_inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        called.append("cad")
        return {"status": "ok"}

    _rt.register_tool("cad.unguarded_probe", _probe, description="disabled guide guard probe")
    try:
        monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
        monkeypatch.setattr(ms, "_BACKEND_URL", "")
        mcp = ms._build_mcp_server()

        assert all("[Requires guide:" not in t.description for t in asyncio.run(mcp.list_tools()))
        allowed = asyncio.run(mcp.call_tool("cad_unguarded_probe", {"project_id": "p1"}))
        assert json.loads(_tool_text(allowed)) == {"status": "ok"}
        assert called == ["cad"]
    finally:
        _rt._REGISTRY.pop("cad.unguarded_probe", None)


def test_approval_gated_tools_advertise_in_description(mcp_server) -> None:
    tools = _tool_dict(mcp_server)
    # Plan authorization and high-risk operations use the agent client's prompt.
    for approval_tool in ("cad.save_acceptance", "cad.confirm_modeling_plan", "cae.run_solver", "cad.restore_snapshot"):
        external_name = _mcp_name(approval_tool)
        assert external_name in tools, f"{approval_tool} missing from MCP server"
        assert "[APPROVAL REQUIRED]" in tools[external_name].description


@pytest.mark.parametrize(("flags", "notice"), [
    ({}, "trusted MCP client must prompt"),
    ({"AIENG_MCP_APPROVAL_MODE": "elicit"}, "MCP elicitation"),
    ({"AIENG_AGENTIC_PERMISSION_TOOL": "1"}, "workbench broker"),
    ({"AIENG_MCP_MANAGED_APPROVAL": "1", "AIENG_MCP_APPROVAL_MODE": "elicit"}, "workbench broker"),
    ({"AIENG_MCP_BLOCK_APPROVAL_TOOLS": "1", "AIENG_MCP_MANAGED_APPROVAL": "1"}, "inspection-only"),
])
def test_approval_owner_matches_dispatch(monkeypatch, flags, notice) -> None:
    for key in ("AIENG_AGENTIC_PERMISSION_TOOL", "AIENG_MCP_MANAGED_APPROVAL",
                "AIENG_MCP_BLOCK_APPROVAL_TOOLS", "AIENG_MCP_APPROVAL_MODE"):
        monkeypatch.delenv(key, raising=False)
    for key, value in flags.items():
        monkeypatch.setenv(key, value)
    tools = _tool_dict(_build_mcp_server())
    plan = tools["cad_confirm_modeling_plan"].description
    assert "does not write files or execute CAD" in plan
    assert "within that plan" in plan and "Separate tool approvals" in plan
    for description in (plan, tools["cae_run_solver"].description):
        assert description.count("[APPROVAL REQUIRED]") == 1
        assert notice in description
        assert "client should prompt" not in description
    assert notice not in tools["cad_execute_build123d"].description


def test_non_approval_tool_has_no_approval_marker(mcp_server) -> None:
    tools = _tool_dict(mcp_server)
    assert "[APPROVAL REQUIRED]" not in tools[_mcp_name("aieng.inspect_package")].description


def test_mcp_tools_advertise_standard_safety_annotations(mcp_server) -> None:
    tools = _tool_dict(mcp_server)
    cad_write = tools[_mcp_name("cad.execute_build123d")].annotations
    plan_confirmation = tools[_mcp_name("cad.confirm_modeling_plan")].annotations
    gated = tools[_mcp_name("cae.run_solver")].annotations
    read_only = tools[_mcp_name("aieng.inspect_package")].annotations

    assert cad_write is not None
    assert _hint(cad_write, "readOnlyHint") is False
    assert _hint(cad_write, "destructiveHint") is False
    assert plan_confirmation is not None
    assert _hint(plan_confirmation, "readOnlyHint") is False
    assert _hint(plan_confirmation, "destructiveHint") is True
    assert gated is not None
    assert _hint(gated, "readOnlyHint") is False
    assert _hint(gated, "destructiveHint") is True
    assert read_only is not None
    assert _hint(read_only, "readOnlyHint") is True
    assert _hint(read_only, "destructiveHint") is False


@pytest.mark.parametrize("tool_name", [
    "cae.setup_static",
    "cae.generate_mesh",
    "cae.generate_solver_input",
    "cae.apply_setup_patch",
    "cae.extract_solver_results",
    "opt.writeback_to_shape_ir",
    "aieng.convert",
    "report.generate",
    "cad.export_step",
    "aieng.export_handoff",
    "aieng.convert_file",
])
def test_tools_that_write_do_not_claim_to_be_read_only(mcp_server, tool_name: str) -> None:
    """Clients run `readOnlyHint: true` tools in parallel.

    These write the package but were registered without an explicit flag, and
    the old default (`not requires_approval`) called them read-only. Measured
    2026-11-05: a headless Claude Code agent sent `cae.setup_static` and
    `cae.generate_mesh` in one message, they ran concurrently, and the mesher
    read a half-written package (`BadZipFile`).
    """
    annotations = _tool_dict(mcp_server)[_mcp_name(tool_name)].annotations
    assert annotations is not None
    assert _hint(annotations, "readOnlyHint") is False


# ── FastMCP call_tool dispatch (real client path) ─────────────────────────────

@pytest.mark.parametrize("approval_mode", ["client", "elicit"])
def test_mcp_call_tool_forwards_all_fields(monkeypatch, approval_mode) -> None:
    """Named SDK signatures must preserve passthrough dispatch and injected context."""
    import asyncio
    import inspect

    import app.mcp_server as ms

    captured: dict[str, Any] = {}

    def _probe(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        captured.update(inp)
        return {"status": "ok"}

    _rt.register_tool(
        "test.echo_args",
        _probe,
        description="probe",
        input_schema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"}, "optional": {"type": "string"}, "json-only": {"type": "integer"},
            },
            "required": ["project_id"],
            "additionalProperties": True,
        },
    )
    try:
        monkeypatch.setattr(ms, "_BACKEND_URL", "")  # force in-process dispatch
        monkeypatch.delenv("AIENG_AGENTIC_PERMISSION_TOOL", raising=False)
        monkeypatch.delenv("AIENG_MCP_MANAGED_APPROVAL", raising=False)
        monkeypatch.setenv("AIENG_MCP_APPROVAL_MODE", approval_mode)
        mcp = ms._build_mcp_server()
        tool = _tool_dict(mcp)["test_echo_args"]
        params = inspect.signature(tool.fn).parameters
        context = approval_mode == "elicit"
        assert tool.context_kwarg == ("ctx" if context else None)
        assert list(params) == (["ctx"] if context else []) + ["project_id", "optional"]
        assert params["project_id"].default is inspect.Parameter.empty
        assert params["optional"].default is None
        asyncio.run(mcp.call_tool("test_echo_args", {"project_id": "p1", "json-only": 42, "_client": 1}))
        assert captured == {"project_id": "p1", "json-only": 42, "_client": 1}
    finally:
        _rt._REGISTRY.pop("test.echo_args", None)


def test_modeling_plan_confirmation_returns_without_cad_mutation(monkeypatch) -> None:
    import asyncio

    import app.mcp_server as ms

    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
    monkeypatch.delenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", raising=False)
    monkeypatch.delenv("AIENG_MCP_MANAGED_APPROVAL", raising=False)
    monkeypatch.delenv("AIENG_AGENTIC_PERMISSION_TOOL", raising=False)
    monkeypatch.setattr(ms, "_BACKEND_URL", "")
    mcp = ms._build_mcp_server()

    out = asyncio.run(mcp.call_tool("cad_confirm_modeling_plan", {
        "project_id": "p1",
        "summary": "Build a compact enclosure",
        "steps": ["Create shell", "Add vents", "Review proportions"],
        "assumptions": ["200 x 160 x 80 mm"],
        "scope": "Enclosure exterior and ventilation details",
    }))
    payload = json.loads(_tool_text(out))

    assert payload["status"] == "ok"
    assert payload["plan_confirmed"] is True
    assert "does not establish consent" in payload["message"]
    assert payload["project_id"] == "p1"
    assert payload["steps"] == ["Create shell", "Add vents", "Review proportions"]


def test_mcp_hard_block_refuses_gated_tool_before_dispatch(monkeypatch) -> None:
    """AIENG_MCP_BLOCK_APPROVAL_TOOLS=1 rejects gated tools before any execution path."""
    import asyncio

    import app.mcp_server as ms

    def _should_not_forward(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("blocked gated tool must not forward to backend")

    def _should_not_invoke(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("blocked gated tool must not invoke runtime")

    monkeypatch.setenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", "1")
    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
    monkeypatch.setenv("AIENG_AGENTIC_PERMISSION_TOOL", "1")
    monkeypatch.setattr(ms, "_BACKEND_URL", "http://127.0.0.1:8000")
    monkeypatch.setattr(ms, "_forward_to_backend", _should_not_forward)
    monkeypatch.setattr(_rt, "invoke_tool", _should_not_invoke)

    mcp = ms._build_mcp_server()
    out = asyncio.run(mcp.call_tool("cad_restore_snapshot", {"project_id": "p1", "snapshot_id": "snap_0001"}))
    payload = json.loads(_tool_text(out))
    assert payload["status"] == "error"
    assert payload["code"] == "approval_blocked"
    assert payload["tool"] == "cad.restore_snapshot"


def test_mcp_hard_block_refuses_solver_too(monkeypatch) -> None:
    import asyncio

    import app.mcp_server as ms

    monkeypatch.setenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", "1")
    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
    monkeypatch.setattr(ms, "_BACKEND_URL", "")

    mcp = ms._build_mcp_server()
    out = asyncio.run(mcp.call_tool("cae_run_solver", {"project_id": "p1"}))
    payload = json.loads(_tool_text(out))
    assert payload["code"] == "approval_blocked"
    assert payload["tool"] == "cae.run_solver"


def test_mcp_hard_block_refuses_nonapproval_cad_mutation(monkeypatch) -> None:
    """Inspection-only mode blocks CAD mutations even though they are no longer
    approval-gated (approval moved to the modeling-plan boundary; cad.execute_build123d
    is requires_approval=False, read_only=False). Regression guard for the gap that
    let block mode silently run CAD edits and broke the packaged headless smoke.
    """
    import asyncio

    import app.mcp_server as ms

    def _should_not_forward(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("blocked CAD mutation must not forward to backend")

    def _should_not_invoke(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("blocked CAD mutation must not invoke runtime")

    monkeypatch.setenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", "1")
    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
    monkeypatch.setattr(ms, "_BACKEND_URL", "http://127.0.0.1:8000")
    monkeypatch.setattr(ms, "_forward_to_backend", _should_not_forward)
    monkeypatch.setattr(_rt, "invoke_tool", _should_not_invoke)

    mcp = ms._build_mcp_server()
    out = asyncio.run(mcp.call_tool("cad_execute_build123d", {"project_id": "p1", "code": "result = None"}))
    payload = json.loads(_tool_text(out))
    assert payload["status"] == "error"
    assert payload["code"] == "approval_blocked"
    assert payload["tool"] == "cad.execute_build123d"


def test_mcp_hard_block_does_not_block_safe_tools(monkeypatch) -> None:
    import asyncio

    import app.mcp_server as ms

    captured: dict[str, Any] = {}

    def _safe(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        captured.update(inp)
        return {"status": "ok", "project_id": inp.get("project_id")}

    _rt.register_tool(
        "test.safe_read",
        _safe,
        requires_approval=False,
        read_only=True,  # a reader must say so; undeclared tools count as writers
        description="safe read",
        input_schema={"type": "object", "additionalProperties": True},
    )
    try:
        monkeypatch.setenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", "1")
        monkeypatch.setattr(ms, "_BACKEND_URL", "")
        mcp = ms._build_mcp_server()
        out = asyncio.run(mcp.call_tool("test_safe_read", {"project_id": "p1"}))
        payload = json.loads(_tool_text(out))
        assert payload == {"status": "ok", "project_id": "p1"}
        assert captured == {"project_id": "p1"}
    finally:
        _rt._REGISTRY.pop("test.safe_read", None)


def test_gated_tools_execute_normally_when_hard_block_unset(monkeypatch) -> None:
    import asyncio

    import app.mcp_server as ms

    captured: dict[str, Any] = {}

    def _gated(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        captured.update(inp)
        return {"status": "ok", "allowed": True}

    _rt.register_tool(
        "test.gated_write",
        _gated,
        requires_approval=True,
        description="gated write",
        input_schema={"type": "object", "additionalProperties": True},
    )
    try:
        monkeypatch.delenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", raising=False)
        monkeypatch.delenv("AIENG_AGENTIC_PERMISSION_TOOL", raising=False)
        monkeypatch.delenv("AIENG_MCP_MANAGED_APPROVAL", raising=False)
        monkeypatch.setattr(ms, "_BACKEND_URL", "")
        mcp = ms._build_mcp_server()
        out = asyncio.run(mcp.call_tool("test_gated_write", {"project_id": "p1"}))
        payload = json.loads(_tool_text(out))
        assert payload == {"status": "ok", "allowed": True}
        assert captured == {"project_id": "p1"}
    finally:
        _rt._REGISTRY.pop("test.gated_write", None)


def test_managed_approval_routes_gated_tool_through_broker(monkeypatch) -> None:
    """AIENG_MCP_MANAGED_APPROVAL=1: a gated tool must pass through the workbench
    approval broker; approve → executes, deny → never executes."""
    import asyncio

    import app.mcp_server as ms

    captured: dict[str, Any] = {}

    def _gated(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        captured.update(inp)
        return {"status": "ok", "allowed": True}

    _rt.register_tool(
        "test.gated_managed",
        _gated,
        requires_approval=True,
        description="gated write",
        input_schema={"type": "object", "additionalProperties": True},
    )
    try:
        monkeypatch.delenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", raising=False)
        monkeypatch.delenv("AIENG_AGENTIC_PERMISSION_TOOL", raising=False)
        monkeypatch.setenv("AIENG_MCP_MANAGED_APPROVAL", "1")
        monkeypatch.setattr(ms, "_BACKEND_URL", "")

        # Approve path: broker says allow → tool executes.
        monkeypatch.setattr(ms, "_agentic_permission_decision", lambda name, args: {"behavior": "allow", "updatedInput": args})
        mcp = ms._build_mcp_server()
        out = asyncio.run(mcp.call_tool("test_gated_managed", {"project_id": "p1"}))
        assert json.loads(_tool_text(out)) == {"status": "ok", "allowed": True}
        assert captured == {"project_id": "p1"}

        # Deny path: broker says deny → tool must NOT execute.
        captured.clear()
        monkeypatch.setattr(ms, "_agentic_permission_decision", lambda name, args: {"behavior": "deny", "message": "user denied"})
        mcp = ms._build_mcp_server()
        out = asyncio.run(mcp.call_tool("test_gated_managed", {"project_id": "p1"}))
        payload = json.loads(_tool_text(out))
        assert payload["code"] == "approval_denied"
        assert captured == {}
    finally:
        _rt._REGISTRY.pop("test.gated_managed", None)


# ── invoke_tool dispatch ──────────────────────────────────────────────────────

def test_invoke_tool_dispatches_to_handler() -> None:
    captured: dict[str, Any] = {}

    def _h(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        captured.update(inp)
        return {"echo": inp.get("project_id"), "status": "ok"}

    _rt.register_tool("test.echo", _h, description="test")
    try:
        result = _rt.invoke_tool("test.echo", {"project_id": "proj_xyz"})
        assert result == {"echo": "proj_xyz", "status": "ok"}
        assert captured == {"project_id": "proj_xyz"}
    finally:
        _rt._REGISTRY.pop("test.echo", None)


def test_invoke_tool_raises_keyerror_for_unknown_tool() -> None:
    with pytest.raises(KeyError):
        _rt.invoke_tool("no.such.tool", {})


def test_mcp_handler_catches_keyerror_and_returns_structured_error(mcp_server) -> None:
    """When the MCP layer encounters a missing tool, the handler should
    return a JSON-formatted error string rather than propagating."""
    # We can't easily call FastMCP's handler directly without a registered
    # name, so exercise the _coerce_result path that handles structured errors.
    err = {"status": "error", "code": "tool_not_found", "message": "tool not registered: x"}
    out = _coerce_result(err)
    parsed = json.loads(out)
    assert parsed["code"] == "tool_not_found"


# ── list_tools_for_mcp accessor ───────────────────────────────────────────────

def test_list_tools_for_mcp_returns_full_metadata(mcp_server) -> None:
    """Each entry carries approval, side-effect, description, and schema metadata."""
    entries = _rt.list_tools_for_mcp()
    assert len(entries) >= 10
    for entry in entries:
        assert "name" in entry
        assert "description" in entry
        assert "requires_approval" in entry
        assert "read_only" in entry
        assert "destructive" in entry
        assert "input_schema" in entry
        assert isinstance(entry["input_schema"], dict)
        assert entry["input_schema"].get("type") == "object"


def test_list_tools_for_mcp_marks_approval_tools() -> None:
    entries = {e["name"]: e for e in _rt.list_tools_for_mcp()}
    assert entries["cae.run_solver"]["requires_approval"] is True
    assert entries["cad.edit_parameter"]["requires_approval"] is False
    assert entries["cad.edit_parameter"]["read_only"] is False
    assert entries["aieng.inspect_package"]["requires_approval"] is False
    # Candidate generation/execution write only derived candidate artifacts and
    # never touch the baseline, so they stay inside the modeling-plan boundary
    # rather than carrying a per-call approval gate (the hard gate is acceptance).
    assert entries["opt.propose_candidates"]["requires_approval"] is False
    assert entries["opt.propose_candidates"]["read_only"] is False
    assert entries["opt.run_candidates"]["requires_approval"] is False
    assert entries["opt.run_candidates"]["read_only"] is False
    assert entries["opt.evaluate_candidates"]["requires_approval"] is False
    assert entries["opt.evaluate_candidates"]["read_only"] is False
    assert entries["opt.rank_candidates"]["requires_approval"] is False
    assert entries["opt.rank_candidates"]["read_only"] is False
    assert entries["opt.explain_recommendation"]["requires_approval"] is False
    assert entries["opt.explain_recommendation"]["read_only"] is False
    # Acceptance is the hard gate of the opt family — the only approval-gated one.
    assert entries["opt.accept_candidate"]["requires_approval"] is True
    assert entries["opt.accept_candidate"]["read_only"] is False
    assert entries["opt.write_report"]["requires_approval"] is False
    assert entries["opt.write_report"]["read_only"] is False
    assert entries["opt.propose_next"]["requires_approval"] is False
    assert entries["opt.propose_next"]["read_only"] is False
    assert entries["opt.check_convergence"]["requires_approval"] is False
    assert entries["opt.check_convergence"]["read_only"] is False
    assert entries["opt.design_study_summary"]["requires_approval"] is False
    assert entries["opt.design_study_summary"]["read_only"] is True
    assert "opt.sample_candidates" not in entries


# ── provider-compatible schema guards ─────────────────────────────────────────

_FORBIDDEN_TOP_LEVEL = {"oneOf", "anyOf", "allOf", "enum", "not"}


def test_cae_apply_setup_patch_schema_has_no_top_level_union(mcp_server) -> None:
    """Regression: Codex rejects schemas with oneOf/anyOf/allOf/enum/not at the top level."""
    tools = _tool_dict(mcp_server)
    params = tools[_mcp_name("cae.apply_setup_patch")].parameters
    assert params.get("type") == "object"
    forbidden = _FORBIDDEN_TOP_LEVEL & set(params.keys())
    assert not forbidden, f"cae.apply_setup_patch schema has forbidden top-level keys: {forbidden}"


def test_all_mcp_tool_schemas_are_provider_compatible(mcp_server) -> None:
    """Every registered MCP tool schema must be a plain object with no top-level unions.

    Providers such as OpenAI Codex and Kimi Code CLI require
    ``type == 'object'`` and reject ``oneOf`` / ``anyOf`` / ``allOf`` / ``enum`` / ``not``
    at the schema root.
    """
    tools = _tool_dict(mcp_server)
    failures: list[str] = []
    for name, tool in tools.items():
        params = tool.parameters
        if not isinstance(params, dict):
            failures.append(f"{name}: parameters is not a dict")
            continue
        if params.get("type") != "object":
            failures.append(f"{name}: top-level type is not 'object' ({params.get('type')})")
        forbidden = _FORBIDDEN_TOP_LEVEL & set(params.keys())
        if forbidden:
            failures.append(f"{name}: forbidden top-level keys {forbidden}")
    assert not failures, "Provider-incompatible schemas found:\n" + "\n".join(failures)


def test_mcp_first_prompts_are_registered(mcp_server) -> None:
    import asyncio

    prompts = asyncio.run(mcp_server.list_prompts())
    names = {prompt.name for prompt in prompts}
    assert {
        "aieng_mcp_first_onboarding",
        "aieng_cad_build_workflow",
        "aieng_cae_simulation_workflow",
    }.issubset(names)

    prompt = asyncio.run(mcp_server.get_prompt("aieng_cad_build_workflow"))
    rendered = "\n".join(str(message.content) for message in prompt.messages)
    assert "cad.execute_build123d" in rendered
    assert "cad.get_source" in rendered
    assert "4-view" in rendered


def test_mcp_first_resource_is_registered(mcp_server) -> None:
    import asyncio

    resources = asyncio.run(mcp_server.list_resources())
    uris = {str(resource.uri) for resource in resources}
    assert "aieng://guides/mcp-first-discipline" in uris

    chunks = list(asyncio.run(mcp_server.read_resource("aieng://guides/mcp-first-discipline")))
    text = "\n".join(str(getattr(chunk, "content", chunk)) for chunk in chunks)
    assert "AIENG_MCP_MANAGED_APPROVAL=1" in text
    assert "AIENG_MCP_BLOCK_APPROVAL_TOOLS=1" in text
    assert "aieng.agent_readme" in text
    assert "cae.prepare_solver_run" in text
    assert "cad.execute_build123d" in text
    assert "Pointer ergonomics" in text
    assert "@edge" in text
    assert "front/side/top/iso" in text
    assert "Industrial-design / manufacturability review" in text


# ── coerce_result serialisation ───────────────────────────────────────────────

def test_coerce_result_passes_through_strings() -> None:
    assert _coerce_result("hello") == "hello"


def test_coerce_result_json_serialises_dicts() -> None:
    value = {"label": "孔: A, B", "xyz": [1.25, -2, 0]}
    out = _coerce_result(value)
    assert out == '{"label":"孔: A, B","xyz":[1.25,-2,0]}'
    assert json.loads(out) == value


def test_coerce_result_handles_non_serialisable_via_default() -> None:
    class Opaque:
        def __repr__(self) -> str:
            return "<Opaque>"

    out = _coerce_result({"x": Opaque()})
    assert "Opaque" in out


# ── thumbnail → MCP image content ─────────────────────────────────────────────

def test_finalize_result_plain_dict_returns_string() -> None:
    from app.mcp_server import _finalize_result

    out = _finalize_result({"status": "ok", "face_count": 6})
    assert isinstance(out, str)
    assert json.loads(out)["face_count"] == 6


def test_finalize_result_with_thumbnail_returns_text_and_image() -> None:
    import base64

    from app.mcp_sdk_compat import Image

    from app.mcp_server import _finalize_result

    # 1x1 transparent PNG.
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    result = {"status": "ok", "thumbnail_png_base64": base64.b64encode(png).decode()}
    out = _finalize_result(result)
    assert isinstance(out, list) and len(out) == 2
    text, image = out
    assert isinstance(text, str)
    assert "thumbnail_png_base64" not in text  # stripped from text block
    assert isinstance(image, Image)


class _FakeResp:
    """Minimal urlopen response stand-in (context manager + read + status)."""

    def __init__(self, payload: bytes, status: int = 200) -> None:
        self._payload = payload
        self.status = status

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_forward_to_backend_posts_and_parses(monkeypatch) -> None:
    """When AIENG_BACKEND_URL is set, _forward_to_backend POSTs the tool call."""
    import json as _json
    from app import mcp_server as _ms

    captured: dict = {}
    urls: list[str] = []

    def _fake_urlopen(req, timeout=0):
        url = req if isinstance(req, str) else req.full_url
        urls.append(url)
        if url.endswith("/api/health"):
            return _FakeResp(b'{"status": "ok"}')
        captured["url"] = url
        captured["body"] = _json.loads(req.data.decode())
        return _FakeResp(_json.dumps({"status": "ok", "echo": captured["body"]}).encode())

    monkeypatch.setattr(_ms, "_BACKEND_URL", "http://127.0.0.1:8000")
    monkeypatch.setattr(_ms.urllib.request, "urlopen", _fake_urlopen)

    out = _ms._forward_to_backend("aieng.inspect_package", {"project_id": "p1"})
    assert out["status"] == "ok"
    assert captured["url"].endswith("/api/agent/invoke-tool")
    assert captured["body"] == {"tool": "aieng.inspect_package", "input": {"project_id": "p1"}}
    # health is probed before committing to the long forward timeout
    assert any(u.endswith("/api/health") for u in urls)


def test_forward_falls_back_fast_when_backend_hangs(monkeypatch) -> None:
    """A hung backend (holds the port, never replies) must not burn the 900s
    forward timeout before falling back to in-process execution.

    Regression: a dead backend already failed in ~2s (connection refused), but a
    hung one blocked the full read timeout, so the agent saw ~15 minutes of
    silence for what should be an instant fallback.
    """
    import urllib.error
    from app import mcp_server as _ms

    long_timeouts: list[int] = []

    def _hung_urlopen(req, timeout=0):
        url = req if isinstance(req, str) else req.full_url
        if url.endswith("/api/health"):
            # never answers within the probe window
            raise TimeoutError("timed out")
        long_timeouts.append(timeout)
        raise AssertionError("must not POST the tool call to a hung backend")

    monkeypatch.setattr(_ms, "_BACKEND_URL", "http://127.0.0.1:8000")
    monkeypatch.setattr(_ms.urllib.request, "urlopen", _hung_urlopen)

    with pytest.raises(urllib.error.URLError) as excinfo:
        _ms._forward_to_backend("aieng.inspect_package", {"project_id": "p1"})

    # URLError is exactly what _execute catches to run in-process instead
    assert "/api/health" in str(excinfo.value) or "health" in str(excinfo.value)
    assert not long_timeouts


def test_backend_is_responsive_reports_health_honestly(monkeypatch) -> None:
    """The probe says healthy only on a 2xx answer — never on an error status
    or an unreachable host."""
    from app import mcp_server as _ms

    monkeypatch.setattr(_ms, "_BACKEND_URL", "http://127.0.0.1:8000")

    monkeypatch.setattr(
        _ms.urllib.request, "urlopen", lambda *a, **k: _FakeResp(b"{}", status=200)
    )
    assert _ms._backend_is_responsive() is True

    monkeypatch.setattr(
        _ms.urllib.request, "urlopen", lambda *a, **k: _FakeResp(b"{}", status=503)
    )
    assert _ms._backend_is_responsive() is False

    def _refused(*_a, **_k):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(_ms.urllib.request, "urlopen", _refused)
    assert _ms._backend_is_responsive() is False


def test_mcp_hard_block_refuses_every_gated_registry_tool(monkeypatch) -> None:
    """A raw MCP client cannot bypass any requires_approval registry tool in hard-block mode."""
    import asyncio

    import app.mcp_server as ms

    monkeypatch.setenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", "1")
    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
    monkeypatch.setattr(ms, "_BACKEND_URL", "")

    def _should_not_invoke(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("hard-blocked gated tool must not invoke runtime")

    monkeypatch.setattr(_rt, "invoke_tool", _should_not_invoke)
    # Every gated tool, including the experimental ones an operator may list.
    mcp = ms._build_mcp_server(experimental_tools=True)
    gated = [entry["name"] for entry in _rt.list_tools_for_mcp() if entry.get("requires_approval")]
    assert gated, "registry should expose approval-gated tools"

    payload = {
        "project_id": "p1",
        "code": "result = None",
        "featureId": "feat",
        "parameterName": "radius_mm",
        "newValue": 1,
        "label": "part",
        "patch": {"operations": []},
        "patches": [],
        "summary": "Confirm test plan",
        "steps": ["Build test geometry"],
    }
    for tool_name in gated:
        out = asyncio.run(mcp.call_tool(_mcp_name(tool_name), payload))
        blocked = json.loads(_tool_text(out))
        assert blocked["code"] == "approval_blocked", tool_name
        assert blocked["tool"] == tool_name


def test_coerce_result_handles_completely_unserialisable() -> None:
    class Hostile:
        def __repr__(self) -> str:
            raise RuntimeError("nope")

    # Falls back to repr() of the outer value, which may also raise → returns
    # the bare repr() of value. Any non-crashing string is acceptable here.
    obj = Hostile()
    try:
        out = _coerce_result(obj)
        assert isinstance(out, str)
    except RuntimeError:
        # If repr itself raises, that's the documented edge case.
        pass


# ── server build is deterministic and idempotent-enough ───────────────────────

def test_build_mcp_server_idempotent() -> None:
    """Building twice should not crash. Tool count must not drop between
    builds (FastMCP's add_tool may dedupe by name, so equal-or-greater)."""
    m1 = _build_mcp_server()
    n1 = len(_tool_dict(m1))
    m2 = _build_mcp_server()
    n2 = len(_tool_dict(m2))
    assert n1 == n2


def test_cli_help_on_redirected_windows_stdout(monkeypatch) -> None:
    import io
    import sys

    from app import mcp_server as ms

    output = io.BytesIO()
    stream = io.TextIOWrapper(output, encoding="cp1252", write_through=True)
    monkeypatch.setattr(sys, "stdout", stream)
    with pytest.raises(SystemExit) as exc:
        ms.main(["--help"])
    assert exc.value.code == 0
    assert b"--compact-tool-surface" in output.getvalue()


def test_cad_tool_surface_cli(monkeypatch, mcp_server) -> None:
    from app import mcp_server as ms

    monkeypatch.setenv("AIENG_MCP_COMPACT_SURFACE", "1")
    monkeypatch.setenv("AIENG_MCP_EXPERIMENTAL_TOOLS", "1")
    servers = []
    monkeypatch.setattr(ms, "_run_doctor_cli", lambda server, *, cad_surface: servers.append(server) or 0)
    assert ms.main(["--cad-tool-surface", "--doctor"]) == 0
    server, = servers
    assert "CAD-only" in server.instructions
    assert "cae." not in server.instructions
    assert "AIENG_MCP_EXPERIMENTAL_TOOLS" not in server.instructions
    tools = _tool_dict(server)
    assert set(tools) == {
        "aieng_agent_readme", "aieng_guide", "aieng_list_projects", "aieng_agent_context",
        "aieng_create_project", "aieng_inspect_package", "aieng_convert", "aieng_open_workbench",
        "cad_confirm_modeling_plan", "cad_plan_build123d_skill", "cad_execute_build123d",
        "cad_get_source", "cad_list_editable_parameters", "cad_propose_edit_parameter",
        "cad_edit_parameter", "cad_edit_parameters", "cad_author_brief", "cad_get_brief",
        "cad_critique", "cad_design_review", "cad_diagnose", "cad_get_named_part_bbox",
        "cad_save_acceptance",
        "cad_validate_subpart", "cad_validate_targets", "cad_undo", "cad_export_step",
        "cad_generate_drawing", "aieng_compare_files", "report_generate", "aieng_export_handoff",
    }
    default = _tool_dict(mcp_server)
    for name, tool in tools.items():
        assert tool.parameters == default[name].parameters
        assert tool.description == default[name].description
        assert tool.annotations == default[name].annotations


@pytest.mark.parametrize("missing", [None, "build123d", "PIL"])
def test_cad_doctor_checks_cad_not_simulation(monkeypatch, mcp_server, capsys, missing) -> None:
    import importlib

    from app import mcp_server as ms, runtime_tool_registry

    def check_import(name):
        if name == "gmsh":
            pytest.fail("CAD-only doctor checked gmsh")
        if name == missing:
            raise OSError("native load failed")

    monkeypatch.setattr(ms, "_build_mcp_server", lambda **kwargs: mcp_server)
    monkeypatch.setattr(runtime_tool_registry, "resolve_ccx_command", lambda: pytest.fail("checked solver"))
    monkeypatch.setattr(importlib, "import_module", check_import)
    assert ms.main(["--cad-tool-surface", "--doctor"]) == (1 if missing == "build123d" else 0)
    output = capsys.readouterr().out
    if missing:
        assert f"{missing} (OSError: native load failed)" in output
    else:
        assert "[OK] analysis_stack: build123d and thumbnail renderer import" in output
    assert "[SKIP] solver: simulation unavailable in CAD-only mode" in output


@pytest.mark.parametrize("flag", ["--compact-tool-surface", "--experimental-tools"])
def test_cad_tool_surface_rejects_conflicting_flags(flag, capsys) -> None:
    from app import mcp_server as ms

    with pytest.raises(SystemExit) as exc:
        ms.main(["--cad-tool-surface", flag])
    assert exc.value.code == 2
    assert "--cad-tool-surface cannot be combined" in capsys.readouterr().err


@pytest.mark.parametrize("options", [{}, {"cad_surface": True}, {"compact_surface": True}])
def test_step_preview_route_matches_available_tools(options) -> None:
    server = _build_mcp_server(**options)
    tools = _tool_dict(server)
    assert ("cad_validate_subpart" in server.instructions) == ("cad_validate_subpart" in tools)
    if "cad_validate_subpart" in tools:
        assert "generated_step(sha256)" in server.instructions
        for name in ("aieng_convert", "aieng_inspect_package", "cad_get_source"):
            assert name in tools and name in server.instructions


def test_compact_tool_surface_reduces_tool_count() -> None:
    """Compact surface exposes only the curated subset of essential tools."""
    from app import mcp_tool_surface

    full = _build_mcp_server()
    compact = _build_mcp_server(compact_surface=True)
    full_tools = set(_tool_dict(full))
    compact_tools = set(_tool_dict(compact))

    assert len(compact_tools) <= 40, f"compact surface has {len(compact_tools)} tools"
    assert len(compact_tools) < len(full_tools)

    for name in mcp_tool_surface.ESSENTIAL_MCP_TOOLS:
        assert _mcp_name(name) in compact_tools, f"essential tool {name} missing from compact surface"


def test_compact_tool_surface_honours_env_var(monkeypatch: Any) -> None:
    """AIENG_MCP_COMPACT_SURFACE=1 triggers the compact surface when no explicit arg is passed."""
    monkeypatch.setenv("AIENG_MCP_COMPACT_SURFACE", "1")
    mcp = _build_mcp_server()
    compact_tools = set(_tool_dict(mcp))
    assert len(compact_tools) <= 40, f"env-triggered compact surface has {len(compact_tools)} tools"


def test_compact_tool_surface_keeps_onboarding_and_cad_cae_tools() -> None:
    """The compact surface keeps the tools needed for a full CAD→CAE demo."""
    compact = _build_mcp_server(compact_surface=True)
    tools = set(_tool_dict(compact))
    required = {
        "aieng_agent_readme",
        "aieng_guide",
        "aieng_list_projects",
        "aieng_agent_context",
        "aieng_value_demo_check",
        "cad_execute_build123d",
        "cad_critique",
        "cad_edit_parameter",
        "aieng_create_project",
        "cae_setup_static",
        "cae_apply_setup_patch",
        "cae_generate_mesh",
        "cae_mesh_diagnostics",
        "cae_prepare_solver_run",
        "cae_generate_solver_input",
        "cae_run_solver",
        "cae_extract_solver_results",
        "postprocess_refresh_cae_summary",
        "list_materials",
    }
    missing = required - tools
    assert not missing, f"compact surface missing required tools: {missing}"


def test_reading_the_quickstart_unlocks_the_cad_and_cae_tools(monkeypatch) -> None:
    """The readme carries both contracts, so no separate guide call is required."""
    import asyncio

    import app.mcp_server as ms

    def _probe(_inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        return {"status": "ok"}

    _rt.register_tool("cae.readme_probe", _probe, read_only=True, description="probe")
    try:
        monkeypatch.delenv("AIENG_MCP_REQUIRE_GUIDES", raising=False)
        monkeypatch.setattr(ms, "_BACKEND_URL", "")
        mcp = ms._build_mcp_server()
        blocked = json.loads(_tool_text(asyncio.run(mcp.call_tool("cae_readme_probe", {}))))
        assert blocked["code"] == "guide_required"

        asyncio.run(mcp.call_tool(_mcp_name("aieng.agent_readme"), {}))
        allowed = json.loads(_tool_text(asyncio.run(mcp.call_tool("cae_readme_probe", {}))))
        assert allowed == {"status": "ok"}
    finally:
        _rt._REGISTRY.pop("cae.readme_probe", None)


def test_cad_tools_default_to_compact_over_mcp(monkeypatch) -> None:
    """Concise by default for agents; an explicit choice is kept."""
    import asyncio

    import app.mcp_server as ms

    seen: list[Any] = []

    def _probe(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        seen.append(inp.get("response_detail"))
        return {"status": "ok"}

    assert {"cad.execute_build123d", "cad.edit_parameter", "cad.replace_part",
            "cad.remove_part", "cad.list_editable_parameters"} == set(ms._COMPACT_BY_DEFAULT_TOOLS)
    # A probe stands in for the CAD tools, which the modeling-plan gate would stop.
    _rt.register_tool("cae.compact_probe", _probe, description="probe")
    monkeypatch.setattr(ms, "_COMPACT_BY_DEFAULT_TOOLS", frozenset({"cae.compact_probe"}))
    try:
        monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
        monkeypatch.setattr(ms, "_BACKEND_URL", "")
        mcp = ms._build_mcp_server()
        asyncio.run(mcp.call_tool("cae_compact_probe", {"project_id": "p1"}))
        asyncio.run(mcp.call_tool("cae_compact_probe", {"project_id": "p1", "response_detail": "full"}))
        assert seen == ["compact", "full"]
    finally:
        _rt._REGISTRY.pop("cae.compact_probe", None)


@pytest.mark.parametrize("operator_value, seen", [(None, "4"), ("16", "16")])
def test_preload_caps_blas_memory_without_leaking_to_subprocesses(
    tmp_path, monkeypatch, operator_value, seen
) -> None:
    """Native libraries load under the cap; solver subprocesses never inherit it."""
    import os
    import sys

    from app import mcp_server

    (tmp_path / "blas_probe.py").write_text(
        "import os\nseen = os.environ.get('OPENBLAS_NUM_THREADS')\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "blas_probe", raising=False)
    monkeypatch.setenv("AIENG_MCP_PRELOAD_NATIVE", "blas_probe,not_an_installed_module")
    monkeypatch.delenv("OPENBLAS_NUM_THREADS", raising=False)
    if operator_value:
        monkeypatch.setenv("OPENBLAS_NUM_THREADS", operator_value)

    mcp_server._preload_native_runtime()

    assert sys.modules["blas_probe"].seen == seen
    assert os.environ.get("OPENBLAS_NUM_THREADS") == operator_value
