"""A load case is a requirement, and the tools must keep that honest.

`cae.author_load_case` / `cae.apply_load_case` record the physics intent before
analysing — in engineering words, plus what the part must survive. Neither tool
was named by any test, which is what put them in this dogfood round.

Dogfooding found them **sound**: every documented claim held when measured. So
these tests pin the claims rather than a fix. That is worth doing precisely
because the claims are honesty contracts — the kind that erode silently, with no
failing test to notice.

The strongest one is the last: `apply_load_case` must write the same setup
`cae.setup_static` would, or the recorded requirement and the analysis that
actually ran can drift apart. Measured byte-identical across all four members.

Needs the real CAD stack (the resolver reads geometry), so it skips without it
and runs in the `Real CCX Verification` lane.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("build123d", reason="the load-case resolver reads real geometry")

from app.app_factory import create_app  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import default_project, save_project  # noqa: E402
from app.project_io import get_project, project_dir, resolve_project_path  # noqa: E402

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]

_CODE = (
    "from build123d import *\n"
    "PLATE_LENGTH = 120.0\n"
    "base = Box(PLATE_LENGTH, 80, 8)\n"
    "base.label = 'base_plate'\n"
    "rib = Box(60, 5, 25).moved(Location((0, 0, 16.5)))\n"
    "rib.label = 'rib_main'\n"
    "result = Compound(children=[base, rib])\n"
)
_PHYSICS = {
    "material": "Al6061-T6",
    "fix": "bottom",
    "load": {"at": "rib_main top", "force_n": 500, "direction": "-Z"},
}
_SETUP_MEMBERS = (
    "simulation/solver_settings.json",
    "simulation/cae_imports/parsed_materials.json",
    "simulation/cae_imports/parsed_boundary_conditions.json",
    "simulation/cae_imports/parsed_loads.json",
)


@pytest.fixture(scope="module")
def workbench(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("load_case")
    workspace = root / "workspace"
    settings = Settings(
        platform_root=root / "platform",
        workspace_root=workspace,
        data_root=root / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )
    create_app(settings)  # binds the tool registry to these settings
    return settings


def _tool(name: str, payload: dict) -> dict:
    from app import runtime

    return runtime.invoke_tool(name, payload)


def _project(settings, label: str, *, with_geometry: bool = True) -> str:
    from app import cad_generation

    project_id = save_project(settings, default_project(label))["id"]
    if with_geometry:
        built = cad_generation.execute_build123d_code(
            settings, project_id, {"code": _CODE, "timeout": 180}
        )
        assert built.get("status") == "ok", built
    return project_id


def _members(settings, project_id: str, names=_SETUP_MEMBERS) -> dict[str, bytes]:
    """Raw member bytes.

    Comparing parsed values would let two different serialisations of the same
    setup pass a test whose whole claim is that the bytes match — and they do,
    measured across all four members.
    """
    package = resolve_project_path(settings, project_id, get_project(settings, project_id)["aieng_file"])
    assert package is not None
    out: dict[str, bytes] = {}
    with zipfile.ZipFile(package) as zf:
        present = set(zf.namelist())
        for member in names:
            if member in present:
                out[member] = zf.read(member)
    return out


def test_authoring_records_which_face_it_resolved_and_how_sure_it_is(workbench) -> None:
    """A "checked when written" claim is worth nothing unless the check is recorded."""
    project_id = _project(workbench, "resolved")

    result = _tool("cae.author_load_case", {
        "project_id": project_id, "name": "motor_thrust",
        "description": "motor thrust down on the rib; bolted at the base",
        "acceptance": {"min_safety_factor": 2.0, "max_displacement_mm": 0.5},
        **_PHYSICS,
    })
    assert result["status"] == "ok", result

    resolved = result["load_case"]["resolved_when_authored"]
    for side in ("fix", "load"):
        assert resolved[side]["face_pointers"], side
        assert resolved[side]["face_pointers"][0].startswith("@face:"), side
        assert resolved[side]["why"], "a pointer without a reason is not a check"
        assert resolved[side]["confidence"] in {"low", "medium", "high"}, side


def test_wording_it_cannot_pin_records_nothing_and_says_what_it_could(workbench) -> None:
    """Ambiguity is caught while rewording is still cheap."""
    project_id = _project(workbench, "vague")

    result = _tool("cae.author_load_case", {
        "project_id": project_id, "name": "vague",
        "description": "push it somewhere near the middle bit",
        "material": "Al6061-T6", "fix": "the wobbly face",
        "load": {"at": "somewhere near the middle bit", "force_n": 100,
                 "direction": "-Y"},
    })

    assert result["status"] == "needs_user_input"
    assert result["code"] == "load_case_unresolved"
    assert "Recorded nothing" in result["message"]
    assert result["candidates"], "a refusal without candidates is not actionable"
    assert any("@face:" in c for c in result["candidates"])

    store = project_dir(workbench, project_id) / "cae_load_cases.json"
    assert not store.exists(), "nothing may be stored for wording it could not pin"


def test_authoring_without_geometry_does_not_claim_a_check_it_did_not_run(workbench) -> None:
    """A case may be recorded before the part exists — but not as verified."""
    project_id = _project(workbench, "no geometry", with_geometry=False)

    result = _tool("cae.author_load_case", {
        "project_id": project_id, "name": "early",
        "description": "authored before any geometry", **_PHYSICS,
    })

    assert result["status"] == "ok"
    assert result["resolution"]["checked_against_geometry"] is False
    assert result["design_targets_written"] is None
    assert "resolved_when_authored" not in result["load_case"], (
        "recording a resolution it never performed would be the whole defect"
    )


def test_acceptance_criteria_land_in_the_existing_design_targets(workbench) -> None:
    """No parallel verdict system: the normal comparison must pick them up."""
    from aieng.validate import validate_package

    project_id = _project(workbench, "targets")
    _tool("cae.author_load_case", {
        "project_id": project_id, "name": "motor_thrust",
        "description": "thrust", "acceptance": {"min_safety_factor": 2.0}, **_PHYSICS,
    })

    package = project_dir(workbench, project_id) / f"{project_id}.aieng"
    report = validate_package(package)
    assert report.ok, report.render()
    with zipfile.ZipFile(package) as zf:
        raw = zf.read("task/design_targets.yaml").decode("utf-8")
    assert "motor_thrust__minimum_safety_factor" in raw, raw[:400]
    assert "load case 'motor_thrust' (cae.author_load_case)" in raw, (
        "a target must name where it came from"
    )
    # YAML wraps the note, so match a fragment that cannot straddle a break.
    assert "asserts nothing about the" in raw, (
        "recording a requirement must not read as a compliance claim"
    )
    assert "compliance_requires_evidence: true" in raw

    context = _tool("aieng.agent_context", {"project_id": project_id})
    comparison = context["target_comparison"]
    assert comparison["available"] is True
    assert comparison["summary"]["unknown"] >= 1, (
        "before a solve every criterion is unknown — never a silent pass"
    )
    assert comparison["summary"]["pass"] == 0


@pytest.mark.parametrize("fixture", ["legacy", "legacy_swapped_step", "linked"])
def test_fork_displacement_requires_matching_load_case(workbench, fixture) -> None:
    from hashlib import sha256
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    from aieng import cae_run_comparison
    from aieng.cae_result_summary import compare_design_targets_for_package
    from app.simulation_runner import _write_members_to_package

    fork = _WORKSPACE_ROOT / "scripts/bench/agent_ab/transfer_fork/fork.aieng"
    project_id = _tool("aieng.create_project", {"name": "fork"})["id"]
    project = {"project_id": project_id}
    received = _tool("aieng.convert", {**project, "source_path": str(fork)})
    assert received["ok"], received
    package = resolve_project_path(workbench, project_id, get_project(workbench, project_id)["aieng_file"])
    assert package is not None

    def author(name, first_force, second_force=35):
        result = _tool("cae.author_load_case", {
            **project, "name": name, "fix": "-X", "mesh_size_mm": 3,
            "material": {"name": "Al", "youngs_modulus_mpa": 70000,
                         "poisson_ratio": 0.33, "density_kg_m3": 2700},
            "load": [
                {"at": "@face:face_014", "direction": "-Z", "force_n": first_force},
                {"at": "@face:face_013", "direction": "-Z", "force_n": second_force},
            ],
            "acceptance": {"max_displacement_mm": 0.2},
        })
        assert result["status"] == "ok", result
        return result["design_targets_written"][0]

    def check_mapping(metrics, passing, unknown):
        rows = {row["target_id"]: row for row in metrics["target_mapping"]}
        for key in passing:
            assert rows[key]["status"] == "mapped"
            assert rows[key]["matched_metric"] == "max_displacement"
            assert rows[key]["load_case_id"] == "load_case_001"
        for key in unknown:
            assert rows[key]["status"] != "mapped"
            assert rows[key]["matched_metric"] is None
            assert rows[key]["load_case_id"] is None

    def check(passing, unknown):
        core = compare_design_targets_for_package(package)
        with patch.object(cae_run_comparison, "_run_metrics", wraps=cae_run_comparison._run_metrics) as metrics:
            response = _tool("aieng.agent_context", project)
        assert metrics.call_count == 0  # the comparison above already read this run
        historical, = response["computed_metrics"]["load_cases"]
        assert historical["metrics"]["max_displacement"]["value"] == pytest.approx(0.126941)
        check_mapping(response["computed_metrics"], passing, unknown)
        context = response["target_comparison"]
        cases = response["agent_brief"]["load_case_requirements"]
        impact = response["edit_impact"]
        assert impact["stale"] is False and impact["validated_by_run_id"] == "run_003"
        focus = " ".join(response["agent_brief"]["next_decision_focus"])
        if unknown:
            assert "revision" in impact["guidance"] and "target_comparison" in impact["guidance"]
            assert all(term in focus for term in ("run_003", "historical", "STEP", "loads", "supports", *unknown))
            assert all(key not in focus for key in passing)
        else:
            assert "guidance" not in impact and "run_003" not in focus
        if passing and unknown:
            client = TestClient(create_app(workbench))
            result = client.get(f"/api/projects/{project_id}/computed-metrics")
            assert result.status_code == 200
            check_mapping(result.json(), passing, unknown)
            assert _tool("aieng.inspect_package", project)["load_case_requirements"] == cases
        for item in context["unknown_targets"]:
            index = next(i for i, case in enumerate(cases) if item["target_id"] == case["name"] + "__max_displacement")
            assert f"load_case_requirements[{index}]" in item["notes"]
        for comparison in (core, context):
            items = {item["target_id"]: item for item in comparison["items"]}
            for key in passing:
                assert items[key]["status"] == "pass"
                assert items[key]["actual"]["value"] == pytest.approx(0.126941)
            for key in unknown:
                assert items[key]["status"] == "unknown"
                assert items[key]["actual"]["value"] is None
                assert items[key]["reason_code"] == "load_case_evidence_required"

    original = author("load_case_001", 55)
    step = "geometry/generated.step"
    if fixture != "linked":
        if fixture == "legacy_swapped_step":
            _write_members_to_package(package, {step: fork.with_name("ribbed.step").read_bytes()})
        check([], [original])
        return

    # Synthetic links only on this disposable copy of the pre-hash fixture.
    prefix = "simulation/runs/run_003/"
    deck_path = prefix + "deck_provenance.json"
    solver_path = prefix + "solver_run.json"
    with zipfile.ZipFile(package) as zf:
        deck = json.loads(zf.read(deck_path))
        solver = json.loads(zf.read(solver_path))
        hashes = {path: sha256(zf.read(prefix + path)).hexdigest()
                  for path in ("solver_input.inp", "outputs/result.frd", "outputs/result.dat")}
        deck["geometry_link"] = {
            "step_sha256": sha256(zf.read(step)).hexdigest(),
            "mesh_sha256": sha256(zf.read("simulation/mesh/mesh.inp")).hexdigest(),
            "solver_input_sha256": hashes["solver_input.inp"],
        }
        solver["artifact_sha256"] = hashes
    _write_members_to_package(package, {
        deck_path: json.dumps(deck).encode(), solver_path: json.dumps(solver).encode(),
    })
    check([original], [])
    peak = author("Peak", 100)
    check([original], [peak])
    assert author("load_case_001", 35, 55) == original
    check([], [original, peak])
    assert author("load_case_001", 150) == original
    check([], [original, peak])


def test_loaded_face_requirement_survives_readback_not_global_evidence(workbench) -> None:
    from aieng.cae_result_summary import compare_design_targets_for_package
    from aieng.validate import validate_package
    from app.simulation_runner import _write_members_to_package

    project_id = _project(workbench, "nodal")
    root = project_dir(workbench, project_id)
    package = root / f"{project_id}.aieng"
    case = {"project_id": project_id, "name": "push", **_PHYSICS,
            "load": [_PHYSICS["load"], {"at": "right", "force_n": 50}]}
    tool = "cae.author_load_case"
    criterion = {"component": "Uz", "max_abs_mm": 0.25}
    key = "loaded_face_nodal_displacement"
    result = _tool(tool, {**case, "acceptance": {key: criterion, "max_displacement_mm": 1}})
    assert result["status"] == "ok", result
    report = validate_package(package)
    assert report.ok, report.render()
    store = root / "cae_load_cases.json"
    assert json.loads(store.read_bytes())["load_cases"][0]["acceptance"][key] == criterion

    def context():
        return _tool("aieng.agent_context", {"project_id": project_id})

    before = context()
    targets = {t["metric"]: t for t in before["design_targets"]["targets"]}
    metric = "each_loaded_face_max_abs_global_nodal_uz"
    target = targets[metric]
    assert "load case 'push'" in target["scope"]
    assert "each loaded face" in target["scope"]
    assert "global nodal Uz" in target["description"]
    assert (target["operator"], target["value"], target["unit"]) == ("<=", 0.25, "mm")
    assert len(before["target_comparison"]["unknown_targets"]) == 2

    receiver = _tool("aieng.create_project", {"name": "received"})["id"]
    received = _tool("aieng.convert", {"project_id": receiver, "source_path": str(package)})
    assert received["ok"], received
    reopened = _tool("aieng.agent_context", {"project_id": receiver})
    assert reopened["design_targets"]["targets"] == before["design_targets"]["targets"]
    assert len(reopened["target_comparison"]["unknown_targets"]) == 2

    scalar = {"value": 0.1, "unit": "mm"}
    metrics = {"global_metrics": {"max_displacement": scalar, metric: scalar},
               "load_cases": [{"id": "other", "metrics": {"max_displacement": scalar, metric: scalar}}]}
    _write_members_to_package(package, {"results/computed_metrics.json": json.dumps(metrics).encode()})
    core = compare_design_targets_for_package(package)
    assert {i["target_type"]: i["status"] for i in core["items"]} == {
        "max_displacement": "unknown", metric: "not_evaluated",
    }
    after = context()
    assert after["computed_metrics"]["global_metrics"][metric]["value"] == 0.1
    verdicts = {i["metric"]: i["status"] for i in after["target_comparison"]["items"]}
    assert verdicts == {"max_displacement": "unknown", metric: "not_evaluated"}
    assert {i["metric"] for i in after["target_comparison"]["unknown_targets"]} == {
        "max_displacement", metric,
    }

    old = store.read_bytes()
    assert _tool(tool, {**case, "load": None, "acceptance": {key: criterion}})["status"] == "error"
    assert store.read_bytes() == old
    assert context()["design_targets"] == before["design_targets"]

    other = _tool(tool, {**case, "name": "push__other", "acceptance": {"max_mass_kg": 3}})
    revision = _tool(tool, {**case, "acceptance": {key: {"component": "Uy", "max_abs_mm": 2}}})
    assert revision["design_targets_written"] == ["push__each_loaded_face_max_abs_global_nodal_uy"]
    assert {t["metric"]: t["value"] for t in context()["design_targets"]["targets"]} == {
        "total_mass": 3, "each_loaded_face_max_abs_global_nodal_uy": 2,
    }
    assert _tool(tool, case)["design_targets_written"] is None
    assert [t["id"] for t in context()["design_targets"]["targets"]] == (
        other["design_targets_written"] + revision["design_targets_written"]
    )


def test_re_authoring_revises_its_own_targets_and_leaves_the_others(workbench) -> None:
    project_id = _project(workbench, "revision")
    _tool("cae.author_load_case", {
        "project_id": project_id, "name": "motor_thrust", "description": "500 N",
        "acceptance": {"min_safety_factor": 2.0, "max_displacement_mm": 0.5}, **_PHYSICS,
    })
    _tool("cae.author_load_case", {
        "project_id": project_id, "name": "second_case", "description": "lighter",
        "acceptance": {"max_stress_mpa": 120.0}, **_PHYSICS,
    })
    _tool("cae.author_load_case", {
        "project_id": project_id, "name": "motor_thrust", "description": "revised: 800 N",
        "acceptance": {"min_safety_factor": 3.0},
        "material": "Al6061-T6", "fix": "bottom",
        "load": {"at": "rib_main top", "force_n": 800, "direction": "-Z"},
    })

    package = project_dir(workbench, project_id) / f"{project_id}.aieng"
    with zipfile.ZipFile(package) as zf:
        raw = zf.read("task/design_targets.yaml").decode("utf-8")

    assert "second_case__max_von_mises_stress" in raw, "another case's target was lost"
    assert "motor_thrust__minimum_safety_factor" in raw
    assert "max_displacement" not in raw, (
        "the revision dropped that criterion; a stale one would be judged forever"
    )


def test_delivered_requirements_need_explicit_apply_even_after_revision(workbench) -> None:
    sender = _project(workbench, "sender")
    root = project_dir(workbench, sender)
    service = {**_PHYSICS, "name": "service", "acceptance": {"min_safety_factor": 2}}
    peak = {**service, "name": "peak", "load": {**service["load"], "force_n": 800},
            "acceptance": {"max_displacement_mm": 0.5}}
    for case in (service, peak):
        result = _tool("cae.author_load_case", {"project_id": sender, **case})
        assert result["status"] == "ok", result

    package = root / f"{sender}.aieng"
    with zipfile.ZipFile(package) as zf:
        assert json.loads(zf.read("task/cae_load_cases.json")) == json.loads(
            (root / "cae_load_cases.json").read_bytes())

    receiver = _tool("aieng.create_project", {"name": "receiver"})["id"]
    project = {"project_id": receiver}
    received = _tool("aieng.convert", {**project, "source_path": str(package)})
    assert received["ok"], received
    assert not (project_dir(workbench, receiver) / "cae_load_cases.json").exists()

    def check_requirements(expected_peak):
        context = _tool("aieng.agent_context", project)
        cases = context["agent_brief"]["load_case_requirements"]
        assert isinstance(cases, list) and len(cases) == 2
        by_name = {case["name"]: case for case in cases}
        for expected in (service, expected_peak):
            actual = by_name[expected["name"]]
            assert {key: actual[key] for key in expected} == expected
        assert len(context["target_comparison"]["unknown_targets"]) == 2

    check_requirements(peak)
    before = _members(workbench, receiver)
    assert _tool("cae.apply_load_case", project)["status"] == "needs_user_input"
    assert _members(workbench, receiver) == before

    def apply_peak(force_n):
        applied = _tool("cae.apply_load_case", {**project, "name": "peak"})
        assert applied["status"] == "ok", applied
        setup = _members(workbench, receiver)
        loads = json.loads(setup["simulation/cae_imports/parsed_loads.json"])["loads"]
        assert [load["value_n"] for load in loads] == [force_n]
        return setup

    setup = apply_peak(800)
    revised = {**peak, "load": {**peak["load"], "force_n": 900}}
    assert _tool("cae.author_load_case", {**project, **revised})["status"] == "ok"
    check_requirements(revised)
    assert _members(workbench, receiver) == setup
    apply_peak(900)


def test_applying_a_case_writes_exactly_what_setup_static_would(workbench) -> None:
    """The claim that makes a load case executable rather than decorative.

    If these two paths can diverge, the recorded requirement and the analysis
    that actually ran drift apart — and the requirement stops being evidence of
    anything. Measured byte-identical across all four setup members.
    """
    direct = _project(workbench, "via setup_static")
    assert _tool("cae.setup_static", {"project_id": direct, **_PHYSICS})["status"] == "ok"

    via_case = _project(workbench, "via load case")
    _tool("cae.author_load_case", {
        "project_id": via_case, "name": "same", "description": "same physics", **_PHYSICS})
    assert _tool("cae.apply_load_case",
                 {"project_id": via_case, "name": "same"})["status"] == "ok"

    from_static = _members(workbench, direct)
    from_case = _members(workbench, via_case)

    assert set(from_static) == set(_SETUP_MEMBERS), sorted(from_static)
    assert from_case == from_static, {
        m: (from_static.get(m), from_case.get(m))
        for m in _SETUP_MEMBERS if from_static.get(m) != from_case.get(m)
    }


def test_a_case_authored_before_the_geometry_still_applies_after_it(workbench) -> None:
    """The point of storing it outside the package."""
    project_id = _project(workbench, "authored first", with_geometry=False)
    _tool("cae.author_load_case", {
        "project_id": project_id, "name": "early", "description": "first", **_PHYSICS})

    from app import cad_generation

    built = cad_generation.execute_build123d_code(
        workbench, project_id, {"code": _CODE, "timeout": 180})
    assert built.get("status") == "ok"

    assert _tool("cae.apply_load_case",
                 {"project_id": project_id, "name": "early"})["status"] == "ok"
    assert set(_members(workbench, project_id)) == set(_SETUP_MEMBERS)
