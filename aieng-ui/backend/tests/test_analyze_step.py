"""cae.analyze_step: STEP in, verdict out (import -> setup -> mesh -> CalculiX -> results)."""
from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import pytest

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture()
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app import runtime as _runtime
    from app.app_factory import create_app
    from app.config import Settings

    monkeypatch.chdir(tmp_path)        # GeometryCache resolves .aieng_cache from the CWD
    workspace = tmp_path / "workspace"
    create_app(Settings(platform_root=tmp_path / "platform", workspace_root=workspace,
                        data_root=tmp_path / "data", aieng_root=_WORKSPACE_ROOT / "aieng",
                        sample_step=workspace / "sample.step"))
    return _runtime


def _handler(runtime):
    return runtime._REGISTRY["cae.analyze_step"]["handler"]


@pytest.mark.parametrize("step_path", ["", "relative/part.step", "C:/does/not/exist.step"])
def test_refuses_a_path_it_cannot_read(runtime, step_path: str) -> None:
    out = runtime.invoke_tool("cae.analyze_step", {"step_path": step_path, "material": "Al6061-T6",
                                                   "fix": "left", "load": {"at": "right", "force_n": 1}})
    assert out["status"] == "error" and out["code"] == "bad_input"


def _fake_chain(monkeypatch, runtime, results: dict[str, dict]) -> list[str]:
    calls: list[str] = []

    def fake_invoke(name, inp, ctx=None):
        calls.append(name)
        return results[name]

    monkeypatch.setattr(runtime, "invoke_tool", fake_invoke)
    return calls


def test_stops_at_the_setup_refusal_and_keeps_the_project(runtime, monkeypatch, tmp_path: Path) -> None:
    step = tmp_path / "part.step"
    step.write_text("ISO-10303-21;")
    refusal = {"status": "needs_user_input", "code": "fix_ambiguous", "candidates": ["@face:face_001"]}
    calls = _fake_chain(monkeypatch, runtime, {
        "aieng.create_project": {"id": "p1"},
        "aieng.convert": {"status": "completed", "step_enrichment": {
            "topology_backend": "occ", "generated_resources": ["geometry/topology_map.json"]}},
        "cae.setup_static": refusal,
    })
    out = _handler(runtime)({"step_path": str(step), "material": "Al6061-T6", "fix": "left",
                             "load": {"at": "right", "force_n": 1}}, {})
    assert calls == ["aieng.create_project", "aieng.convert", "cae.setup_static"]   # never solves
    assert out["status"] == "needs_user_input" and out["stopped_at"] == "setup"
    assert out["project_id"] == "p1" and out["candidates"] == ["@face:face_001"]


@pytest.mark.parametrize("enrichment", [
    {"topology_backend": "mock", "generated_resources": ["geometry/topology_map.json"], "warnings": ["OCP missing"]},
    # "occ" named, but OCC and its fallback both failed: no topology map was written.
    {"topology_backend": "occ", "generated_resources": ["graph/aag.json"], "warnings": ["extraction failed"]},
])
def test_refuses_an_import_without_real_topology(runtime, monkeypatch, tmp_path: Path, enrichment: dict) -> None:
    step = tmp_path / "part.step"
    step.write_text("ISO-10303-21;")
    calls = _fake_chain(monkeypatch, runtime, {
        "aieng.create_project": {"id": "p1"},
        "aieng.convert": {"ok": True, "status": "completed", "step_enrichment": enrichment},
    })
    out = _handler(runtime)({"step_path": str(step), "material": "Al6061-T6", "fix": "left",
                             "load": {"at": "right", "force_n": 1}}, {})
    assert calls == ["aieng.create_project", "aieng.convert"]   # no setup on invented faces
    assert out["status"] == "error" and out["code"] == "no_real_topology" and out["stopped_at"] == "import"
    assert out["ok"] is False                                   # not the import's own ok: true
    assert str(step) in out["message"] and "step_enrichment.warnings" in out["message"]
    assert "OCP" in out["next"]                                 # points at the runtime, not the file


def _case_input(tmp_path):
    step = tmp_path / "part.step"
    step.write_text("ISO-10303-21;")
    x = {"at": "right", "force_n": 10, "direction": "+X"}
    y = {**x, "direction": "+Y"}
    return {"step_path": str(step), "material": "Al6061-T6", "fix": "left", "project_id": "p1",
            "expected_cases": ["axial", "combined"], "allowable_mpa": 100, "displacement_limit_mm": 1,
            "load_cases": [{"name": "axial", "load": x}, {"name": "combined", "load": [x, y]}],
            "regions": [{"name": "root", "min_mm": [0, -1, -1], "max_mm": [1, 1, 1]},
                        {"name": "tip", "min_mm": [9, -1, -1], "max_mm": [10, 1, 1]}]}


@pytest.mark.parametrize("bad", ["mixed", "duplicate", "empty", "no_expected", "limit", "box"])
def test_case_validation_before_project_creation(runtime, tmp_path, monkeypatch, bad):
    inp = _case_input(tmp_path)
    if bad == "mixed":
        inp["load"] = inp["load_cases"][0]["load"]
    elif bad == "duplicate":
        inp["load_cases"][1]["name"] = "axial"
    elif bad == "empty":
        inp["load_cases"][0]["load"] = []
    elif bad == "no_expected":
        del inp["expected_cases"]
    elif bad == "limit":
        inp["allowable_mpa"] = float("nan")
    else:
        inp["regions"][0]["max_mm"][0] = -1
    calls = _fake_chain(monkeypatch, runtime, {})
    assert _handler(runtime)(inp, {})["code"] == "bad_input"
    assert not calls


def _static_frd(stresses, displacements):
    def row(node, *values):
        return f" -1{node:10}" + "".join(f"{v:12.5E}" for v in values)

    header = "  100CL  101 1.000000000           2                     0    1           1"
    return "\n".join(["    2C                             2                                     1",
                      row(1, 0, 0, 0), row(2, 10, 0, 0), " -3",
                      header, " -4  STRESS      6    1",
                      *(f" -5  {c}" for c in "SXX SYY SZZ SXY SYZ SZX".split()),
                      *(row(i, s, 0, 0, 0, 0, 0) for i, s in enumerate(stresses, 1)), " -3",
                      header, " -4  DISP        3    1", " -5  D1", " -5  D2", " -5  D3",
                      *(row(i, 0, -d, 0) for i, d in enumerate(displacements, 1)), " -3"])


@pytest.mark.parametrize("scenario", ["complete", "outside", "missing", "failed", "stale", "empty_box", "legacy",
                                      "no_frd", "changed", "wrong_deck"])
def test_step_case_screen(runtime, tmp_path, monkeypatch, scenario):
    import hashlib
    import json
    import zipfile
    from app import project_io

    inp = _case_input(tmp_path)
    package = tmp_path / "part.aieng"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"resources": {"results": {"other": "results/other.txt"}}}))
        zf.writestr("results/other.txt", "original")
        zf.writestr("geometry/source.step", Path(inp["step_path"]).read_bytes())
        zf.writestr("geometry/topology_map.json", json.dumps({
            "metadata": {"topology_backend": "occ", "extraction_backend": "occ", "real_step_parsing": True}}))
    monkeypatch.setattr(project_io, "get_project", lambda *args: {"aieng_file": str(package)})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *args: package)
    loads = []

    def invoke(tool, payload, ctx=None):
        if tool == "cae.setup_static":
            loads.append(payload["load"])
            if scenario == "retry":
                return {"status": "error", "message": str(tmp_path)}
            return {"status": "ok", "resolved": {"fix": {"face_pointers": ["@face:base"]},
                                                 "material": {"elastic": {"youngs_modulus": 69000}}}}
        assert tool == "cae.run_simulation_pipeline"
        if scenario == "legacy":
            return {"status": "ok", "run_id": "legacy"}
        run = payload["run_id"]
        second = run == "run_002"
        if scenario == "failed" and second:
            return {"status": "error", "solver_execution_performed": True, "code": "solver_failed"}
        stress, disp = ([30, 50], [0.2, 0.9]) if second else ([110, 75], [0, 0.4])
        prefix = f"simulation/runs/{run}/"
        with zipfile.ZipFile(package, "a") as zf:
            zf.writestr(prefix + "solver_input.inp", "*NODE\n1,0,0,0\n2,10,0,0\n")
            if not (scenario == "no_frd" and second):
                zf.writestr(prefix + "outputs/result.frd", _static_frd(stress, disp))
            if scenario == "changed" and second:
                zf.writestr("state/revalidation_status.json", '{"current_geometry_revision":1}')
            zf.writestr(prefix + "deck_provenance.json", json.dumps({
                "solver_input": prefix + "solver_input.inp",
                "run_id": run, "geometry_revision": 1 if scenario == "stale" and second else 0}))
            deck = "other.inp" if scenario == "wrong_deck" and second else prefix + "solver_input.inp"
            zf.writestr(prefix + "solver_run.json", json.dumps({
                "run_id": run, "state": "completed", "solved": True,
                "input_files": [deck], "output_files": [prefix + "outputs/result.frd"]}))
        return {"status": "ok", "ok": True, "project_id": "p1", "run_id": run, "solver_execution_performed": True,
                "metrics": {"load_case_001": {"max_displacement": {"value": max(disp), "unit": "mm"},
                                              "max_von_mises_stress": {"value": max(stress), "unit": "MPa"}}}}

    monkeypatch.setattr(runtime, "invoke_tool", invoke)
    axial, combined = [case["load"] for case in inp["load_cases"]]
    if scenario == "legacy":
        del inp["load_cases"]
        out = _handler(runtime)({**inp, "load": combined}, {})
        assert loads == [combined] and out["run_id"] == "legacy"
        with zipfile.ZipFile(package) as zf:
            assert "step_load_cases" not in json.loads(zf.read("manifest.json"))["resources"]["results"]
        return
    if scenario == "complete":
        inp["load_cases"].append({"name": "alias", "load": axial})
    if scenario == "missing":
        inp["load_cases"].pop()
    if scenario == "empty_box":
        inp["regions"][1]["max_mm"][0] = 9.5
    if scenario == "outside":
        inp["regions"].pop(0)
    out = _handler(runtime)(inp, {})
    with zipfile.ZipFile(package) as zf:
        results = json.loads(zf.read("manifest.json"))["resources"]["results"]
        assert zf.read(results["other"]) == b"original"
        assert results["step_load_cases"] == out["evidence_path"]
        record = json.loads(zf.read(out["evidence_path"]))
        assert record["verdict"] == out["verdict"] and record["thinning_allowed"] is False
        assert record["regions"] == out["regions"] and record["whole_part"] == out["whole_part"]
        assert record["expected_cases"] == inp["expected_cases"]
        assert record["geometry_revision"] == 0
        source_hash = hashlib.sha256(Path(inp["step_path"]).read_bytes()).hexdigest()
        assert record["geometry_sha256"] == {"geometry/source.step": source_hash}
        for row in record["cases"].values():
            if row["status"] == "ok":
                prefix = "simulation/runs/" + row["run_id"] + "/"
                assert row["evidence_sha256"] == {prefix + f: hashlib.sha256(zf.read(prefix + f)).hexdigest()
                                                  for f in ("solver_input.inp", "outputs/result.frd",
                                                            "solver_run.json", "deck_provenance.json")}
            else:
                assert "whole_part" not in row and "evidence_sha256" not in row
        if scenario == "changed":
            assert record["cases"]["axial"]["status"] == "error"
        if scenario == "failed":
            assert record["cases"]["combined"]["attempted_run_id"] == "run_002"
            assert "run_id" not in record["cases"]["combined"]
    assert loads == ([axial] if scenario == "missing" else [axial, combined])
    assert out["solve_count"] == len(loads)
    assert not out["thinning_allowed"] and out["convergence"] == "unverified_single_mesh"
    if scenario == "outside":
        assert out["regions"][0]["verdict"] == "unverified"
        assert out["whole_part"]["verdict"] == out["verdict"] == "exceeds_limit"
        assert out["whole_part"]["stress_margin_mpa"] == -10
        return
    root, tip = out["regions"]
    if scenario != "complete":
        assert out["verdict"] == "incomplete" and out["status"] == "error"
        assert tip["governing_case"] is None and not tip["thinning_allowed"]
        assert "combined" in tip["missing_evidence"]
        return
    assert out["cases"]["alias"]["reused_from"] == "axial"
    assert out["verdict"] == root["verdict"] == "exceeds_limit"
    assert root["governing_case"] == "axial" and root["stress_margin_mpa"] == -10
    assert tip["governing_case"] == "combined" and tip["stress_case"] == "axial"
    assert tip["stress_margin_mpa"] == 25 and tip["displacement_margin_mm"] == pytest.approx(0.1)
    assert tip["verdict"] == "unverified" and not tip["thinning_allowed"]
    assert record["last_run_id"] == "run_002" and record["last_setup_case"] == "combined"
    assert record["cases"]["alias"]["run_id"] == record["cases"]["axial"]["run_id"] == "run_001"
    assert record["cases"]["combined"]["simultaneous_loads"] == combined
    assert record["cases"]["axial"]["simultaneous_loads"] == [axial]
    resolved = record["cases"]["axial"]["setup"]["resolved"]
    assert resolved["fix"]["face_pointers"] == ["@face:base"]
    assert resolved["material"]["elastic"]["youngs_modulus"] == 69000

    scenario = "retry"
    retry = _handler(runtime)(inp, {})
    with zipfile.ZipFile(package) as zf:
        latest = json.loads(zf.read("manifest.json"))["resources"]["results"]["step_load_cases"]
        assert latest == retry["evidence_path"] != out["evidence_path"]
        failed = json.loads(zf.read(latest))
        assert failed["verdict"] == "incomplete" and failed["last_run_id"] is None
        assert failed["whole_part"]["governing_case"] is None and not failed["thinning_allowed"]
        assert str(tmp_path) not in json.dumps(failed).replace("\\\\", "\\")
        assert json.loads(zf.read(out["evidence_path"])) == record
        assert zf.read("simulation/runs/run_001/outputs/result.frd").decode() == _static_frd([110, 75], [0, 0.4])


def _ccx_available() -> bool:
    from app.simulation_runner import _find_ccx

    try:
        return bool(_find_ccx())
    except Exception:  # noqa: BLE001
        return False


def test_a_step_cantilever_matches_beam_theory(runtime, tmp_path: Path) -> None:
    """One call on an imported STEP: the end faces resolve and the tip deflection is right."""
    pytest.importorskip("build123d")
    pytest.importorskip("gmsh")
    if not _ccx_available():
        pytest.skip("CalculiX is not runnable here")
    from build123d import Align, Box, export_step

    step = tmp_path / "beam.step"
    export_step(Box(200, 20, 10, align=(Align.MIN, Align.MIN, Align.MIN)), str(step))
    out = runtime.invoke_tool("cae.analyze_step", {
        "step_path": str(step), "material": "Al6061-T6", "fix": "left",
        "load": {"at": "right", "force_n": 100, "direction": "-Z"}, "mesh_size_mm": 3})
    assert out["status"] == "ok", out
    # It states what it imported, so a unit mix-up would be visible.
    assert out["imported"]["size_mm"] == pytest.approx([200.0, 20.0, 10.0], abs=1e-3)
    assert out["imported"]["declared_length_unit"] == "millimetre" and out["imported"]["bodies"] == 1
    assert out["setup"]["resolved"]["fix"]["face_pointers"] != out["setup"]["resolved"]["load"]["face_pointers"]
    # Timoshenko (bending + shear) for 200 x 20 x 10 mm, E = 69 GPa, 100 N: 2.3235 mm.
    tip = out["metrics"]["load_case_001"]["max_displacement"]["value"]
    assert tip == pytest.approx(2.3235, rel=0.05)
    # The peak von Mises sits at the clamp, within one element of the fully fixed face:
    # a singularity, so it must not be offered as a converged stress.
    assert out["stress_peak"]["singular"] is True and "restrained_face" in out["stress_peak"]["causes"]
    assert out["stress_peak"]["distance_basis"] == "face_bounding_box"   # the clamp's faces were found

    # The verdict is the producing run's, from its deck provenance, not today's setup.
    import json
    import zipfile

    package = next((tmp_path / "data" / "projects" / out["project_id"]).rglob("*.aieng"))

    def rewrite(edit) -> list[dict]:
        moved = package.with_suffix(".moved")
        with zipfile.ZipFile(package) as src, zipfile.ZipFile(moved, "w", zipfile.ZIP_DEFLATED) as dst:
            for info in src.infolist():
                data = src.read(info.filename)
                if info.filename.endswith(".json") or info.filename.endswith(".yaml"):
                    data = edit(info.filename, data)
                dst.writestr(info, data)
        moved.replace(package)
        regions = runtime.invoke_tool("cae.extract_field_regions", {
            "project_id": out["project_id"], "field": "stress", "overwrite": True})
        return [c["peak_singularity"] for c in regions["clusters"] if "peak_singularity" in c], regions

    def json_edit(member, change):
        def edit(name, data):
            if name != member and not (member.startswith("*") and name.endswith(member[1:])):
                return data
            doc = json.loads(data)
            change(doc)
            return json.dumps(doc).encode()
        return edit

    # 1. The clamp becomes a roller in today's setup, same geometry: run_001 still had a clamp.
    def to_roller(doc):
        for bc in doc.get("boundary_conditions") or []:
            bc["dof_end"] = 1
    verdicts, _ = rewrite(json_edit("simulation/cae_imports/parsed_boundary_conditions.json", to_roller))
    assert any("restrained_face" in v["causes"] and v.get("distance_basis") for v in verdicts)

    # 2. The clamp's face has no geometry to measure against: not examined, though a
    #    peak on the clamp's own node set is still attributed to it.
    def drop_boxes(doc):
        for entity in doc.get("entities") or []:
            entity.pop("bounding_box", None)
    verdicts, regions = rewrite(json_edit("geometry/topology_map.json", drop_boxes))
    assert all("distance_basis" not in v for v in verdicts)
    assert any("face geometry missing" in w for w in regions["warnings"])
    assert all("could not be examined" in v["note"] for v in verdicts if not v["singular"])

    # 3. After an edit the faces are no longer that run's: proximity is not examined,
    #    while a peak on the run's own clamp node set is still attributed to it.
    def bump(doc):
        doc["current_geometry_revision"] = int(doc.get("current_geometry_revision") or 0) + 1
    verdicts, regions = rewrite(json_edit("state/revalidation_status.json", bump))
    assert verdicts and all("distance_basis" not in v for v in verdicts)
    assert any("proximity and sharp-edge checks not examined" in w for w in regions["warnings"])

    # 4. A run that recorded no restraint DOFs: the fixed-face check is unknown, not clean.
    verdicts, regions = rewrite(json_edit("*deck_provenance.json", lambda d: d.pop("restraint_dofs", None)))
    assert all("restrained_face" not in v["causes"] for v in verdicts)
    assert all("could not be examined" in v["note"] for v in verdicts if not v["singular"])
    assert any("records no restraint DOFs" in w for w in regions["warnings"])


def test_a_retry_reuses_the_import_and_a_bad_material_stops_before_meshing(
        runtime, monkeypatch, tmp_path: Path) -> None:
    """H-CCX round 6, kit 038: a material given as {E_mpa, nu} was refused only after
    meshing, and the retry in the same project was refused because the STEP was
    already imported."""
    pytest.importorskip("build123d")
    import zipfile

    from build123d import Align, Box, export_step

    step = tmp_path / "beam.step"
    export_step(Box(200, 20, 10, align=(Align.MIN, Align.MIN, Align.MIN)), str(step))
    calls: list[str] = []
    real_invoke = runtime.invoke_tool
    monkeypatch.setattr(runtime, "invoke_tool",
                        lambda name, inp, ctx=None: (calls.append(name), real_invoke(name, inp, ctx))[1])
    words = {"step_path": str(step), "fix": "left", "load": {"at": "right", "force_n": 100, "direction": "-Z"}}

    first = _handler(runtime)({**words, "material": {"name": "A992", "E_mpa": 200000, "nu": 0.3}}, {})
    assert first["code"] == "material_incomplete" and first["stopped_at"] == "setup"
    assert "youngs_modulus_mpa" in first["message"] and "E_mpa" in first["message"]
    package = next((tmp_path / "data" / "projects" / first["project_id"]).rglob("*.aieng"))
    with zipfile.ZipFile(package) as zf:
        names = zf.namelist()
        assert not any(n.startswith("simulation/mesh/") for n in names)                  # not meshed
        assert "simulation/cae_imports/parsed_materials.json" not in names              # nothing set up

    calls.clear()
    retry = _handler(runtime)({**words, "project_id": first["project_id"],
                               "material": {"name": "A992", "youngs_modulus_mpa": 200000, "poisson_ratio": 0.3},
                               "fix": "somewhere"}, {})   # unreadable on purpose: stops at setup, no solver
    assert "aieng.convert" not in calls and calls[0] == "cae.setup_static"
    assert retry["stopped_at"] == "setup" and retry["code"] != "material_incomplete"

    other = tmp_path / "other.step"
    export_step(Box(100, 20, 10), str(other))
    refused = _handler(runtime)({**words, "step_path": str(other), "project_id": first["project_id"],
                                 "material": "Al6061-T6"}, {})
    assert refused["code"] == "project_has_other_geometry" and refused["stopped_at"] == "import"

    # The same file is NOT reused when the package no longer is that import.
    import json

    def rewrite(change) -> None:
        moved = package.with_suffix(".moved")
        with zipfile.ZipFile(package) as src, zipfile.ZipFile(moved, "w", zipfile.ZIP_DEFLATED) as dst:
            for info in src.infolist():
                dst.writestr(info, change(info.filename, src.read(info.filename)))
            if change("geometry/generated.step", None) is not None:
                dst.writestr("geometry/generated.step", change("geometry/generated.step", None))
        moved.replace(package)
    original = package.read_bytes()

    # 1. A CAD change since the import: the mesher would read generated.step, not this file.
    rewrite(lambda name, data: b"ISO-10303-21; edited" if name == "geometry/generated.step" else data)
    edited = _handler(runtime)({**words, "project_id": first["project_id"], "material": "Al6061-T6"}, {})
    assert edited["code"] == "project_has_other_geometry"

    # 2. A placeholder topology left by a refused import: refused like the import guard.
    package.write_bytes(original)

    def to_mock(name, data):
        if name != "geometry/topology_map.json":
            return data
        doc = json.loads(data)
        doc["metadata"] = {**doc.get("metadata", {}), "extraction_backend": "mock", "real_step_parsing": False}
        return json.dumps(doc).encode()
    rewrite(lambda name, data: None if data is None else to_mock(name, data))
    mock = _handler(runtime)({**words, "project_id": first["project_id"], "material": "Al6061-T6"}, {})
    assert mock["code"] == "no_real_topology" and mock["stopped_at"] == "import"

    # 3. A setup.yaml written since the import (e.g. AI preprocessing) no longer blocks
    #    the reuse: cae.setup_static replaces it (tests/test_setup_static_is_authoritative.py).
    package.write_bytes(original)
    with zipfile.ZipFile(package, "a") as zf:
        zf.writestr("simulation/setup.yaml", "loads:\n  - {id: load_001, target_feature: tip, value_n: 100}\n")
    calls.clear()
    foreign = _handler(runtime)({**words, "project_id": first["project_id"], "material": "Al6061-T6",
                                 "fix": "somewhere"}, {})   # stops at setup, no solver
    assert "aieng.convert" not in calls and calls[0] == "cae.setup_static"
    assert foreign["stopped_at"] == "setup"


def _contact():
    return {
        "type": "frictionless", "max_gap_mm": .1, "penalty_n_mm3": 200000,
        "materials": [{"young_mpa": 1000, "nu": 0}, {"young_mpa": 2000, "nu": 0}],
        "motions": [
            {"part": 1, "normal": [0, 0, -1], "point_mm": [2, 2, 0], "u_mm": [0, 0, 0]},
            {"part": 2, "normal": [0, 0, 1], "point_mm": [2, 2, 4.04], "u_mm": [0, 0, -.06]},
        ],
    }


def test_contact_rejects_mixed_and_unsupported_setups(runtime, tmp_path):
    step = tmp_path / "pair.step"
    step.touch()
    request = {"step_path": str(step), "mesh_size_mm": 1, "contact": _contact()}
    for inp in (dict(request, contact=dict(_contact(), type="bonded")),
                dict(request, contact=dict(_contact(), bolt_preload={"part": 1, "shrink_strain": 0})),
                dict(request, contact=dict(_contact(), bonded_pairs=[[1]])),
                dict(request, load={"at": "top", "force_n": 10})):
        out = runtime.invoke_tool("cae.analyze_step", inp)
        assert out["code"] == "bad_input" and "project_id" not in out


def test_step_contact_reactions_and_refusal(runtime, tmp_path):
    import hashlib
    import json
    import zipfile

    cq = pytest.importorskip("cadquery")
    pytest.importorskip("gmsh")
    if not _ccx_available():
        pytest.skip("CalculiX is not runnable here")
    step = tmp_path / "pair.step"
    blocks = [cq.Solid.makeBox(4, 4, 2, cq.Vector(0, 0, z)) for z in (0, 2.04)]
    cq.Compound.makeCompound(blocks).exportStep(str(step))
    contact = _contact()
    request = {"step_path": str(step), "mesh_size_mm": 1, "contact": contact}
    for travel in (.06, .01):
        contact["motions"][1]["u_mm"][2] = -travel
        out = runtime.invoke_tool("cae.analyze_step", request)
        assert out["status"] == "ok", out
        assert out["reused_import"] == ("project_id" in request)
        request["project_id"] = out["project_id"]
        report = out["contact"]
        assert report["source_sha256"] == hashlib.sha256(step.read_bytes()).hexdigest()
        assert report["load_fraction"] == 1
        pair, = report["pairs"]
        assert (pair["a"]["part"], pair["b"]["part"]) == (1, 2)
        assert pair["engaged"] == (travel > .04)
        # Uniform compression: series compliance of both blocks plus the penalty layer.
        pressure = max(0, travel - .04) / (2/1000 + 2/2000 + 1/200000)
        assert pair["peak_pressure_MPa"] == pytest.approx(pressure, rel=.05)
        for reaction, sign in zip(report["part_reactions_N"], (1, -1)):
            assert reaction[2] == pytest.approx(sign * 16 * pressure, rel=.05, abs=1e-5)
        assert report["residual_N"] == pytest.approx([0, 0, 0], abs=1e-3)
        package = next((tmp_path / "data" / "projects" / out["project_id"]).rglob("*.aieng"))
        with zipfile.ZipFile(package) as zf:
            assert json.loads(zf.read(out["evidence_path"])) == report

    contact["max_gap_mm"] = .01
    refused = runtime.invoke_tool("cae.analyze_step", request)
    assert refused["status"] == "error" and refused["stopped_at"] == "contact"
    assert "No planar contact candidates" in refused["message"]
    with zipfile.ZipFile(package) as zf:
        assert not any(name.startswith("simulation/runs/") for name in zf.namelist())


def test_requested_gap_bond(runtime, tmp_path):
    cq = pytest.importorskip("cadquery")
    pytest.importorskip("gmsh")
    if not _ccx_available():
        pytest.skip("CalculiX is not runnable here")
    step = tmp_path / "bond.step"
    cq.Compound.makeCompound([cq.Solid.makeBox(4, 4, 2, cq.Vector(0, 0, z))
                              for z in (0, 2.04)]).exportStep(str(step))
    contact = dict(_contact(), bonded_pairs=[[1, 2]])
    contact["motions"][1]["u_mm"][2] = .003
    request = {"step_path": str(step), "mesh_size_mm": 1, "contact": contact}
    out = runtime.invoke_tool("cae.analyze_step", request)
    assert out["status"] == "ok", out
    report = out["contact"]
    assert report["pairs"][0]["state"] == "bonded"
    # Tensile motion opens a frictionless gap. The tied blocks stretch in series.
    for reaction, sign in zip(report["part_reactions_N"], (-1, 1)):
        assert reaction[2] == pytest.approx(sign * 16 * .003 / (2/1000 + 2/2000), rel=.01)


def test_z_bolt(runtime, tmp_path):
    import math
    cq = pytest.importorskip("cadquery")
    pytest.importorskip("gmsh")
    if not _ccx_available():
        pytest.skip("CalculiX is not runnable here")

    def cylinder(r, z, h):
        return cq.Solid.makeCylinder(r, h, cq.Vector(0, 0, z))

    step = tmp_path / "through.step"
    bolt = cylinder(1, -10, 20).fuse(cylinder(2, -12, 2), cylinder(2, 10, 2))
    sleeves = [cylinder(2.5, z, 9.9).cut(cylinder(1.2, z, 9.9)) for z in (-10, .1)]
    cq.Compound.makeCompound([*sleeves, bolt]).exportStep(str(step))
    contact = dict(_contact(), bolt_preload={"part": 3, "shrink_strain": .001})
    contact["materials"] = [{"young_mpa": e, "nu": 0} for e in (5000, 5000, 1000)]
    contact["motions"] = [
        {"part": 1, "normal": [0, 0, 1], "point_mm": [0, 0, -.1], "u_mm": [0, 0, 0]},
        {"part": 2, "normal": [0, 0, -1], "point_mm": [0, 0, .1], "u_mm": [0, 0, 0]},
        *[{"part": 3, "normal": [0, 0, sign], "point_mm": [0, 0, 12*sign], "u_mm": [0, 0, None]}
          for sign in (-1, 1)],
    ]
    request = {"step_path": str(step), "mesh_size_mm": .6, "contact": contact}
    out = runtime.invoke_tool("cae.analyze_step", request)
    assert out["status"] == "ok", out.get("message", out)
    report = out["contact"]
    assert len(report["pairs"]) == 2
    # Locked free shortening divided by shank + sleeve compliance (rigid heads).
    reference = .001*20 / (20/(1000*math.pi) + 19.8/(5000*math.pi*(2.5**2-1.2**2)))
    force = report["bolt_preload"]["retained_force_N"]
    assert force == pytest.approx(reference, rel=.10)
    for reaction, sign in zip(report["part_reactions_N"], (-1, 1)):
        assert reaction[2] == pytest.approx(sign*force, rel=.001)
    assert all(p["state"] == "in_contact" and p["preloaded_by"] == 3 for p in report["pairs"])


def test_rebuilding_an_imported_assembly_keeps_every_face_where_it_is(runtime, tmp_path: Path) -> None:
    """The sleeve sits under a placed parent; its faces used to come back at the origin with new ids."""
    pytest.importorskip("build123d")
    step = _WORKSPACE_ROOT / "scripts/bench/agent_ab/everyday_commands/sleeve/assembly.step"
    project = {"project_id": runtime.invoke_tool("aieng.create_project", {"name": "sleeve"})["id"]}
    runtime.invoke_tool("aieng.convert", {**project, "source_path": str(step)})

    def faces() -> dict[str, list[float]]:
        [package] = (tmp_path / "data").rglob("packages/*.aieng")
        with zipfile.ZipFile(package) as archive:
            topology = json.loads(archive.read("geometry/topology_map.json"))
        return {e["id"]: e["bounding_box"] for e in topology["entities"] if e["type"] == "face"}

    imported = faces()
    out = runtime.invoke_tool("cad.execute_build123d", {
        **project, "mode": "append", "thumbnail": False,
        "code": "from build123d import *\nresult = previous_result"})
    assert out["status"] == "ok"
    rebuilt = faces()
    assert rebuilt.keys() == imported.keys()
    for face, box in imported.items():
        assert rebuilt[face] == pytest.approx(box, abs=1e-3), face


def test_an_edit_that_merges_separate_parts_says_so(runtime) -> None:
    pytest.importorskip("build123d")
    step = _WORKSPACE_ROOT / "scripts/bench/agent_ab/everyday_commands/bushes/A.step"
    project = {"project_id": runtime.invoke_tool("aieng.create_project", {"name": "bushes"})["id"]}
    runtime.invoke_tool("aieng.convert", {**project, "source_path": str(step)})
    # A 2 mm boss on the free corner of the plate, whose top is at Z = 13.
    code = """from build123d import *
boss = Pos(42, 17, 13.9) * Cylinder(5, 2.2)
"""
    one_part = """parts = list(previous_result.solids())
plate = max(range(3), key=lambda i: parts[i].volume)
parts[plate] += boss
result = Compound(children=parts)
"""

    def warnings_for(change: str) -> str:
        out = runtime.invoke_tool("cad.execute_build123d", {
            **project, "mode": "append", "thumbnail": False, "code": code + change})
        assert out["status"] == "ok"
        return " ".join(out.get("warnings") or [])

    assert "merged" not in warnings_for(one_part)
    warnings = warnings_for("result = previous_result + boss\n")
    assert "merged 3 separate parts into one" in warnings
    assert "sleeve_left, sleeve_right" in warnings


def test_parts_keep_their_names_and_ids_through_several_steps(runtime, tmp_path: Path) -> None:
    """Names were recovered for one step only: the second one listed the whole assembly as one part."""
    pytest.importorskip("build123d")
    step = _WORKSPACE_ROOT / "scripts/bench/agent_ab/everyday_commands/bushes/A.step"
    project = {"project_id": runtime.invoke_tool("aieng.create_project", {"name": "bushes"})["id"]}
    runtime.invoke_tool("aieng.convert", {**project, "source_path": str(step)})
    for side in ("max", "min"):
        out = runtime.invoke_tool("cad.execute_build123d", {
            **project, "mode": "append", "thumbnail": False, "code": f"""from build123d import *
parts = list(previous_result.solids())
plate = max(range(3), key=lambda i: parts[i].volume)
parts[plate] -= Pos(parts[plate].bounding_box().{side}.X, 0, 0) * Box(2, 400, 400)
result = Compound(children=parts)
"""})
        assert out["status"] == "ok" and not out.get("warnings")
        [package] = (tmp_path / "data").rglob("packages/*.aieng")
        with zipfile.ZipFile(package) as archive:
            topology = json.loads(archive.read("geometry/topology_map.json"))
        assert {e["id"]: e.get("name") for e in topology["entities"] if e["type"] == "solid"} == {
            "body_001": "base_plate", "body_002": "sleeve_left", "body_003": "sleeve_right"}


def test_unnamed_parts_are_listed_one_by_one(runtime, tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    project = {"project_id": runtime.invoke_tool("aieng.create_project", {"name": "plain"})["id"]}
    out = runtime.invoke_tool("cad.execute_build123d", {
        **project, "thumbnail": False,
        "code": "from build123d import *\nresult = Compound(children=[Box(4, 4, 4), Pos(9, 0, 0) * Box(2, 2, 2)])"})
    assert out["status"] == "ok"
    [package] = [p for p in (tmp_path / "data").rglob("*.aieng") if "snapshots" not in p.parts]
    with zipfile.ZipFile(package) as archive:
        topology = json.loads(archive.read("geometry/topology_map.json"))
    assert sorted(e["volume"] for e in topology["entities"] if e["type"] == "solid") == [8, 64]


@pytest.mark.parametrize("change, volume", [
    ("part -= Box(4, 40, 4)", 1000 - 160),
    ("part += Pos(0, 0, 3.5) * Box(4, 4, 2)", 1000 + 32),
    ("part = part.moved(Location((3, 0, 0)))", 1000),
    ("part.position = (3, 0, 0)", 1000),
])
@pytest.mark.parametrize("operation, removed", [("chamfer", 0.5), ("fillet", 1 - 3.14159265 / 4)])
def test_an_edge_is_broken_on_the_body_as_it_is_now(change, volume, operation, removed) -> None:
    """After a cut in a body taken from an import, `fillet` returned the body without the cut."""
    pytest.importorskip("build123d")
    from app.cad_generation import _execute_build123d_code

    topology = _execute_build123d_code(f"""from build123d import *
part = Box(20, 10, 5).solids()[0]
{change}
result = {operation}(part.edges().filter_by(Axis.Y).sort_by(Axis.X)[0], 1)
""")[3]
    [solid] = [e for e in topology["entities"] if e["type"] == "solid"]
    assert solid["volume"] == pytest.approx(volume - 10 * removed, abs=0.01)


@pytest.mark.parametrize("part", ["bushes/A.step", "slots/reference.step"])
def test_an_edit_that_changes_no_face_says_so(runtime, part) -> None:
    """A hole drilled beside the part reported success, and the next solve a change of 0 %."""
    pytest.importorskip("build123d")
    step = _WORKSPACE_ROOT / "scripts/bench/agent_ab/everyday_commands" / part
    project = {"project_id": runtime.invoke_tool("aieng.create_project", {"name": "missed"})["id"]}
    runtime.invoke_tool("aieng.convert", {**project, "source_path": str(step)})

    def warnings_for(x: float, name: str = "") -> str:
        out = runtime.invoke_tool("cad.execute_build123d", {
            **project, "mode": "append", "thumbnail": False, "code": f"""from build123d import *
parts = list(previous_result.solids())
big = max(range(len(parts)), key=lambda i: parts[i].volume)
label = parts[big].label
parts[big] -= Pos({x} + parts[big].bounding_box().min.X, 0, 0) * Box(2, 400, 400)
parts[big].label = {name!r} or label
result = Compound(children=parts) if len(parts) > 1 else parts[0]
"""})
        assert out["status"] == "ok"
        return " ".join(out.get("warnings") or [])

    assert "left every face as it was" in warnings_for(-50)
    assert "left every face as it was" not in warnings_for(0, "plate")
    assert "left every face as it was" in warnings_for(-50)
    assert "left every face as it was" not in warnings_for(-50, "renamed")


@pytest.mark.parametrize("parts", ["plate", "plate, pin"])
def test_adding_to_the_whole_model_keeps_the_part_names(runtime, parts) -> None:
    """`previous_result + boss` named the plate ASSEMBLY, and the next analysis refused the missing part."""
    pytest.importorskip("build123d")
    project = {"project_id": runtime.invoke_tool("aieng.create_project", {"name": "added"})["id"]}
    for mode, code in (("replace", f"""plate = Box(40, 30, 6)
plate.label = "base_plate"
pin = Pos(60, 0, 0) * Cylinder(3, 20)
pin.label = "pin"
result = Compound(label="ASSEMBLY", children=[{parts}])
"""), ("append", "model = previous_result\nresult = model + Pos(0, 0, 4) * Cylinder(4, 4)")):
        out = runtime.invoke_tool("cad.execute_build123d", {
            **project, "mode": mode, "thumbnail": False, "code": "from build123d import *\n" + code})
        assert out["status"] == "ok"
    assert set(out["named_parts"]) - {"ASSEMBLY"} == set(parts.replace("plate", "base_plate").split(", "))


@pytest.mark.parametrize("model, name", [
    ("Compound(label='ASSEMBLY', children=[plate, pin])", "base_plate"),
    ("plate", "base_plate"),
])
def test_a_part_keeps_its_name_when_it_grows(runtime, tmp_path: Path, model, name) -> None:
    """A plate with a boss added took the name of the whole assembly."""
    pytest.importorskip("build123d")
    project = {"project_id": runtime.invoke_tool("aieng.create_project", {"name": "grown"})["id"]}
    for mode, code in (("replace", f"""plate = Box(40, 30, 6)
plate.label = "base_plate"
pin = Pos(60, 0, 0) * Cylinder(3, 20)
pin.label = "pin"
result = {model}
"""), ("append", """parts = list(previous_result.solids())
big = max(range(len(parts)), key=lambda i: parts[i].volume)
parts[big] += Pos(0, 0, 4) * Cylinder(4, 4)
result = Compound(children=parts) if len(parts) > 1 else parts[0]
""")):
        out = runtime.invoke_tool("cad.execute_build123d", {
            **project, "mode": mode, "thumbnail": False, "code": "from build123d import *\n" + code})
        assert out["status"] == "ok"
    [package] = [p for p in (tmp_path / "data").rglob("*.aieng") if "snapshots" not in p.parts]
    with zipfile.ZipFile(package) as archive:
        topology = json.loads(archive.read("geometry/topology_map.json"))
    solids = sorted((e for e in topology["entities"] if e["type"] == "solid"), key=lambda e: -e["volume"])
    assert solids[0]["name"] == name and [e["name"] for e in solids[1:]] in ([], ["pin"])


def test_imported_parts_are_known_by_name_before_the_first_edit(runtime, tmp_path: Path) -> None:
    """The STEP names were dropped: "sleeve_left top" bound the left face of the plate."""
    pytest.importorskip("build123d")
    from app.cae_setup_intent import resolve_face_intent

    commands = _WORKSPACE_ROOT / "scripts/bench/agent_ab/everyday_commands"

    def imported(name: str) -> tuple[dict, dict]:
        project = {"project_id": runtime.invoke_tool("aieng.create_project", {"name": name})["id"]}
        runtime.invoke_tool("aieng.convert", {**project, "source_path": str(commands / name / "A.step")})
        [package] = (tmp_path / "data").rglob(f"{project['project_id']}/packages/*.aieng")
        with zipfile.ZipFile(package) as archive:
            return project, json.loads(archive.read("geometry/topology_map.json"))

    def solids(topology: dict) -> dict:
        return {e["id"]: e.get("name") for e in topology["entities"] if e["type"] == "solid"}

    # The carriage is a compound around a solid that Open CASCADE calls "SOLID".
    assert solids(imported("travel")[1]) == {"body_001": "Base", "body_002": "Carriage"}
    project, topology = imported("bushes")
    assert solids(topology) == {"body_001": "base_plate", "body_002": "sleeve_left", "body_003": "sleeve_right"}
    [face] = resolve_face_intent(topology, "sleeve_left top")["face_ids"]
    face = next(e for e in topology["entities"] if e["id"] == face)
    assert face["body_id"] == "body_002" and face["normal"][2] > 0.99
    assert runtime.invoke_tool("cad.get_source", project)["named_parts"] == ["base_plate", "sleeve_left", "sleeve_right"]

    edit = {**project, "thumbnail": False}
    moved = runtime.invoke_tool("cad.replace_part", {**edit, "label": "base_plate", "translation_mm": [0, 0, -1]})
    assert moved["status"] == "ok" and moved["regression_diff"]["verdict"] == "clean"
    # The model now lists its assembly too, which changes with every part.
    moved = runtime.invoke_tool("cad.replace_part", {**edit, "label": "base_plate", "translation_mm": [0, 0, 1]})
    assert moved["regression_diff"]["verdict"] == "clean"
    replaced = runtime.invoke_tool("cad.replace_part", {**edit, "label": "sleeve_left", "code": (
        "from build123d import *\nbox = previous_result.bounding_box()\n"
        "result = Pos(-20, 0, box.max.Z) * Box(10, 10, 10)\nresult.label = 'sleeve_left'\n")})
    assert replaced["status"] == "ok", replaced.get("message")
    removed = runtime.invoke_tool("cad.remove_part", {**edit, "label": "sleeve_right"})
    assert removed["status"] == "ok" and removed["named_parts"] == ["base_plate", "sleeve_left"]
