"""Exercise the published window plate handoff, never a locally regenerated export."""
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from app import cae_recipe, recipe_deck, runtime, simulation_runner
from app.app_factory import create_app
from app.config import Settings
from app.project_io import compute_topology_hash, default_project, project_dir, save_project

ROOT = Path(__file__).resolve().parents[3]
PLATES = ROOT / "scripts/bench/agent_ab/step_handover/window_plate"


@pytest.fixture(autouse=True)
def forbid_solve(monkeypatch):
    def unexpected_solve(*args, **kwargs):
        pytest.fail("Window plate inspection must not solve")

    monkeypatch.setattr(simulation_runner, "solve_package_static", unexpected_solve)
    monkeypatch.setattr(simulation_runner, "_run_calculix", unexpected_solve)


@pytest.mark.parametrize("plate", ["A", "B"])
def test_imported_plan_is_inspection_only(plate, tmp_path):
    pytest.importorskip("OCP", reason="Imported STEP validation requires Open CASCADE")
    settings = Settings(platform_root=tmp_path, workspace_root=tmp_path, data_root=tmp_path / "data",
                        aieng_root=ROOT / "aieng", sample_step=tmp_path / "unused.step")
    client = TestClient(create_app(settings))
    pid = save_project(settings, default_project("recipient"))["id"]
    package = PLATES / f"{plate}.aieng"
    contents = package.read_bytes()
    upload = client.post(f"/api/projects/{pid}/upload", files={"file": (package.name, contents)})
    assert upload.status_code == 200, upload.text
    base = project_dir(settings, pid)
    args = dict(project_id=pid, solver_budget=0)
    preview = runtime.invoke_tool("cae.preview_recipe", dict(args, imported=True))
    assert preview["status"] == "inspection_only", preview
    assert preview["imported"] and preview["solver_budget"] == preview["solver_calls"] == 0
    assert "token" not in preview and "mesh_sensitivity" not in preview
    assert preview["project_multi_load_slots_consumed"] == 0
    local = runtime.invoke_tool("cae.preview_recipe", args)
    assert local["status"] == "blocked" and "No saved recipe" in local["message"]
    assert not list(base.glob("*recipe*"))
    assert (base / upload.json()["aieng_file"]).read_bytes() == contents

    step = (PLATES / f"{plate}.step").read_bytes()
    published = {
        "A": "6c98736b1cf574cc100b933f7646f27c9251565469762d284607e70afdce95bf",
        "B": "22c2d4a217654f43b16d9896ff8e18c1274d6bcc492f498ff43eb53bb26d93c3",
    }
    assert preview["step_sha256"] == hashlib.sha256(step).hexdigest() == published[plate]
    assert preview["draft"] == dict(
        material="Al6082-T6", mesh_size_mm=4, max_mass_g=165,
        fix=dict(normal="-X", point_mm=[0, 0, -6]),
        loads=[
            dict(normal="+X", point_mm=[100, 0, -6], force_n=120, direction="-Z", component="Uz", limit_mm=0.2),
            dict(normal="+Y", point_mm=[50, 30, -6], force_n=60, direction="-Z", component="Uz", limit_mm=0.2),
        ],
    )
    assert preview["fixed_dofs"] == [1, 2, 3]
    for key, value in dict(youngs_modulus_mpa=70000, poisson_ratio=0.33, density_kg_m3=2700).items():
        assert preview["properties"][key] == value
    mass, = preview["checks"]
    assert mass["metric"] == "mass_g" and mass["passed"] and mass["limit"] == 165
    assert mass["actual"] == pytest.approx({"A": 130.248, "B": 119.556}[plate])
    for role, bbox in {
        "fix": [0, -30, -12, 0, 30, 0],
        "load_001": [100, -30, -12, 100, 30, 0],
        "load_002": [0, 30, -12, 100, 30, 0],
    }.items():
        assert preview["bindings"][role]["bbox"] == pytest.approx(bbox, abs=1e-6)


@pytest.mark.parametrize("plate", ["A", "B"])
def test_archived_4mm_results(plate, tmp_path, solver_archive):
    _check_archive(plate, solver_archive("results.zip"), tmp_path, {"A": 0.157178, "B": 0.199234}[plate])


@pytest.mark.parametrize("plate", ["A", "B"])
def test_archived_2_3mm_results(plate, tmp_path, solver_archive):
    _check_archive(plate, solver_archive(f"{plate}-refined.zip"), tmp_path, {"A": 0.157829, "B": 0.200026}[plate])


def _check_archive(plate, filename, tmp_path, expected_mm):
    # Stored topology lets the offline reader run even without the CAD kernel.
    with ZipFile(PLATES / f"{plate}.aieng") as package:
        draft = json.loads(package.read("engineering_context/multi_load.json"))["draft"]
        topology = json.loads(package.read("geometry/topology_map.json"))
    bindings, _ = cae_recipe._bind(topology, cae_recipe._MultiDraft(**draft))
    with ZipFile(filename) as archive:
        deck = archive.read(f"{plate}.inp").decode().replace("\r\n", "\n")
        frd = Path(archive.extract(f"{plate}.frd", tmp_path))
        dat = Path(archive.extract(f"{plate}.dat", tmp_path))
    assert "*MATERIAL, NAME=AL6082-T6\n*ELASTIC\n70000, 0.33\n*DENSITY\n2.7e-09" in deck
    assert "*BOUNDARY\nBC_001, 1, 3, 0" in deck
    surfaces = recipe_deck._LoadSurfaces(deck)
    for role, face in bindings.items():
        recipe_deck._verify_face(surfaces, "BC_001" if role == "fix" else role.upper(), face)

    # Check each emitted traction separately before shared edge nodes are summed.
    rows = iter(deck.split("*CLOAD\n")[1].split("*NODE FILE")[0].splitlines())
    for target, force_n in (("LOAD_001", -120), ("LOAD_002", -60)):
        total = 0.0
        for node in sorted(surfaces.nodal_shares(target)):
            number, dof, value = next(rows).split(",")
            assert (int(number), int(dof)) == (node, 3)
            total += float(value)
        assert total == pytest.approx(force_n, abs=1e-4)
    assert next(rows, None) is None

    evidence = {"resultant_n": [0, 0, -180]}
    intent = dict(draft=draft, bindings=bindings, evidence=evidence)
    recipe_deck.read_results(intent, deck, frd, dat)
    for role, load in zip(("load_001", "load_002"), draft["loads"], strict=True):
        sample = evidence["loads"][role]
        assert sample["component"] == "Uz" and sample["unit"] == "mm"
        assert sample["sampled_max"] == pytest.approx(expected_mm, abs=5e-7)
        assert load["limit_mm"] == 0.20
        assert (sample["sampled_max"] > load["limit_mm"]) == (expected_mm > 0.20)
        if filename.name.endswith("-refined.zip"):
            # The static reader rejects non-C3D10 elements before sampling.
            assert sample["element_count"] == {"A": 29165, "B": 26649}[plate]
            assert sample["deck_sha256"] == {
                "A": "6b16d95079084a8d8a10e5c5e9e815f22e780bfaca0d4977382da91fb1d15fd3",
                "B": "3743bc5408b499db5c3cf7ea1316107e84c14aec2a57870043b01b0c7b05d1c3",
            }[plate]
        assert tuple(sample["sampled_location_mm"]) in ((100, 30, -12), (100, 30, 0))

    # DAT and FRD reactions must both exclude load applied directly to the clamp.
    assert evidence["reaction_n"] == pytest.approx([0, 0, 180], abs=1e-4)
    balance = evidence["nodal_balance"]
    assert balance["status"] == "balanced"
    assert balance["applied_n"] == pytest.approx([0, 0, -180], abs=1e-4)
    assert balance["reaction_n"] == pytest.approx([0, 0, 180], abs=0.01)
    # Face centroids give (-60*30, 120*100 + 60*50, 0) about the global origin.
    x, y, _ = balance["moment_origin_mm"]
    moment = [-1800 + 180*y, 15000 - 180*x, 0]
    assert balance["applied_moment_n_mm"] == pytest.approx(moment, abs=0.01)
    assert balance["reaction_moment_n_mm"] == pytest.approx([-m for m in moment], abs=1)
    assert balance["moment_residual_n_mm"] <= balance["moment_tolerance_n_mm"]


@pytest.fixture(scope="module")
def plate_run(tmp_path_factory, solver_archive):
    """Package the published 4 mm deck and fields as a standard static run, without solving."""
    from aieng.simulation import deck_generator as dg
    from aieng.simulation.frd_result_extractor import write_computed_metrics_package

    root = tmp_path_factory.mktemp("plate")
    package = root / "plate.aieng"
    package.write_bytes((PLATES / "A.aieng").read_bytes())
    settings = Settings(platform_root=root, workspace_root=root, data_root=root / "data",
                        aieng_root=ROOT / "aieng", sample_step=root / "unused.step")
    create_app(settings)
    result = runtime.invoke_tool("cae.setup_static", dict(
        package_path=str(package), mesh_size_mm=4, material="Al6082-T6", fix="@face:face_001",
        load=[dict(at="@face:face_006", force_n=120, direction="-Z"),
              dict(at="@face:face_004", force_n=60, direction="-Z")]))
    assert result["status"] == "ok", result
    simulation_runner.normalize_cae_bindings(package)
    with ZipFile(solver_archive("results.zip")) as archive:
        deck = archive.read("A.inp").replace(b"\r\n", b"\n")
        # Restore the two heading records omitted from the bench FRD export.
        _, title, stamp, _ = deck.split(b"\n", 3)
        frd = archive.read("A.frd").replace(b"    1UPGM", b"    1U" + title + b"\n    1U" + stamp + b"\n    1UPGM")
    run = "sizing_solve"
    prefix = f"simulation/runs/{run}/"
    inp, output = prefix + "solver_input.inp", prefix + "outputs/result.frd"
    mesh = deck[deck.index(b"*NODE"):deck.index(b"** --- Material")]
    digest = hashlib.sha256(mesh).hexdigest()
    date = stamp.decode().split(": ", 1)[1]
    bindings = {"bc_001": ["face_001"], "load_001": ["face_006"], "load_002": ["face_004"]}
    with ZipFile(package) as z:
        mapping = json.loads(z.read(dg.CAE_MAPPING_PATH))
        mapping["topology_hash"] = compute_topology_hash(json.loads(z.read("geometry/topology_map.json")))
        manifest = json.loads(z.read("manifest.json"))
    manifest["resources"]["simulation"]["runs"] = {
        run: dict(solver_input=inp, deck_provenance=prefix + "deck_provenance.json")}
    simulation_runner._write_members_to_package(package, {
        dg.CAE_MAPPING_PATH: json.dumps(mapping).encode(), "manifest.json": json.dumps(manifest).encode()})
    with ZipFile(package, "a") as z:
        z.writestr("simulation/mesh/mesh.inp", mesh)
        z.writestr(dg.SOURCE_DECK_PATH, mesh)
        z.writestr(dg.MESH_METADATA_PATH, json.dumps(dict(
            geometry_revision=2, generator="gmsh", target_size_mm=4, mesh_sha256=digest,
            step_sha256=hashlib.sha256(z.read("geometry/source.step")).hexdigest())))
        files = {name: z.read(name) for name in z.namelist()}
        files[dg.SYNTH_MARKER_PATH] = json.dumps(dict(
            auto=True, mesh_sha256=digest, source_deck_sha256=digest,
            input_hash=dg.source_deck_input_hash(files.get))).encode()
        z.writestr(dg.SYNTH_MARKER_PATH, files[dg.SYNTH_MARKER_PATH])
        z.writestr(inp, deck)
        z.writestr(output, frd)
        z.writestr(prefix + "deck_provenance.json", json.dumps(dict(
            run_id=run, solver_input=inp, generated_at_utc=date, geometry_revision=2, element_size_mm=4,
            geometry_link=dg._geometry_link(files, deck.decode()), setup_sha256=dg._setup_sha256(z),
            setup_bindings=bindings, setup_nsets={key.upper(): [key] for key in bindings},
            restraint_dofs={"bc_001": [1, 3]})))
        z.writestr(prefix + "solver_run.json", json.dumps(dict(
            run_id=run, solver="CalculiX", analysis_type="static", state="completed", solved=True,
            return_code=0, started_at=date, input_files=[inp], output_files=[output],
            artifact_sha256={"solver_input.inp": hashlib.sha256(deck).hexdigest(),
                             "outputs/result.frd": hashlib.sha256(frd).hexdigest()})))
        z.writestr(dg.REVALIDATION_STATUS_PATH, json.dumps(dict(
            schema_version="0.2", claim_advancement="none",
            current_geometry_revision=2, last_validated_geometry_revision=2,
            geometry_modified=False, requires_revalidation=False, validated_by_run_id=run)))
    path = root / "result.frd"
    path.write_bytes(frd)
    metrics = write_computed_metrics_package(package, path, run_id=run, load_case_id="static_dual",
                                             source_files=[output])
    assert metrics["force_balance"]["status"] == "balanced"
    assert len(metrics["load_set_displacements"]["sets"]) == 2
    with ZipFile(package) as z:
        files = {name: z.read(name) for name in z.namelist()}
    return settings, files


@pytest.mark.parametrize("case", [
    "current", "tight", "old", "draft", "global_only", "wrong_case", "geometry", "material", "binding",
])
def test_reopened_plate_targets(plate_run, case, monkeypatch):
    pytest.importorskip("OCP")
    from app.agent_context import build_agent_context
    from app.cae_load_cases import acceptance_to_design_targets
    from app.target_comparison import compare_package_targets

    settings, original = plate_run
    files = original.copy()
    tight = case == "tight"
    targets = acceptance_to_design_targets(dict(name="static_dual", acceptance=dict(
        loaded_face_nodal_displacement=dict(component="Uz", max_abs_mm=0.15 if tight else 0.2),
        max_mass_kg=0.13 if tight else 0.165)))
    files["task/design_targets.yaml"] = json.dumps(targets)
    if case == "old":
        key = "state/revalidation_status.json"
        files[key] = json.dumps(dict(json.loads(files[key]), current_geometry_revision=3))
    if case == "geometry":
        files["geometry/source.step"] = (PLATES / "B.step").read_bytes()
    if case == "binding":
        key = "simulation/runs/sizing_solve/deck_provenance.json"
        provenance = json.loads(files[key])
        provenance["setup_bindings"]["load_002"] = ["face_006"]
        files[key] = json.dumps(provenance)
    if case == "material":
        key = "simulation/cae_imports/parsed_materials.json"
        parsed = json.loads(files[key])
        parsed["materials"][0]["density"] = 7.85e-9
        files[key] = json.dumps(parsed)
    if case in ("draft", "tight"):
        key = "engineering_context/multi_load.json"
        plan = json.loads(files[key])
        if tight:
            plan["draft"]["max_mass_g"] = 130
            for load in plan["draft"]["loads"]:
                load["limit_mm"] = 0.15
        else:
            plan["draft"]["loads"][1]["force_n"] = 80
        files[key] = json.dumps(plan)
    if case in ("global_only", "wrong_case"):
        key = "results/computed_metrics.json"
        metrics = json.loads(files[key])
        if case == "global_only":
            del metrics["load_set_displacements"]
            del files["simulation/runs/sizing_solve/outputs/result.frd"]
        else:
            metrics["load_cases"][0]["id"] = "other"
        files[key] = json.dumps(metrics)

    project = default_project("recipient")
    project["aieng_file"] = "plate.aieng"
    pid = save_project(settings, project)["id"]
    package = project_dir(settings, pid) / "plate.aieng"
    with ZipFile(package, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    before = package.read_bytes()
    report = compare_package_targets(settings, pid)
    if case in ("current", "tight", "old", "draft"):
        from unittest.mock import patch
        from app import target_comparison

        with patch.object(target_comparison, "static_target_evidence",
                          wraps=target_comparison.static_target_evidence) as reads:
            agent = build_agent_context(settings, pid)
            assert reads.call_count == 1
        client = TestClient(create_app(settings))
        url = f"/api/projects/{pid}"
        workbench = client.get(url).json()
        live = {key: report[key] for key in ("summary", "items")}
        for key in live:
            assert agent["target_comparison"][key] == live[key]
        for surface in (agent, workbench):
            result = surface["cae"]["result_summary"]
            assert result["current_target_comparison"] == live
            assert result["revalidation_status"]["requires_revalidation"] == (case == "old")
            assert "Archived" in result["design_target_comparisons_scope"]
            assert result["design_target_comparisons"]["summary"]["pass"] == 0
        assert "Archived" in agent["computed_metrics"]["target_mapping_scope"]
        assert agent["edit_impact"]["stale"] == (case == "old")
        assert workbench["validation"]["revalidation_status"]["requires_revalidation"] == (case == "old")
        if case == "current":
            def unavailable(*args, **kwargs):
                raise RuntimeError("comparison unavailable")

            monkeypatch.setattr(target_comparison, "compare_package_targets", unavailable)
            for path in ("", "/agent-context"):
                assert client.get(url + path).json()["cae"]["result_summary"]["current_target_comparison"] is None
    assert package.read_bytes() == before
    items = {item["target_id"]: item for item in report["items"]}
    nodal = items["static_dual__each_loaded_face_max_abs_global_nodal_uz"]
    mass = items["static_dual__total_mass"]
    if case == "draft":
        assert nodal["reason_code"] == "load_intent_conflict"
        focus = " ".join(agent["agent_brief"]["next_decision_focus"])
        assert all(term in focus for term in ("face_004", "80", "60"))
    if case not in ("current", "tight"):
        assert nodal["status"] not in ("pass", "fail")
        if case != "global_only":
            assert mass["status"] not in ("pass", "fail")
        return
    for item, value, unit in ((nodal, 0.157178, "mm"), (mass, 0.130248, "kg")):
        assert item["status"] == ("fail" if tight else "pass"), item
        assert item["actual"]["value"] == pytest.approx(value)
        assert item["actual"]["unit"] == unit
        assert item["evidence"]["run_id"] == "sizing_solve"
    evidence = nodal["evidence"]
    assert evidence["per_face_mm"] == pytest.approx({"face_004": 0.157178, "face_006": 0.157178})
    assert sorted(evidence["governing_face_ids"]) == ["face_004", "face_006"]


def test_review_does_not_replace_unavailable_comparison_with_archived_pass(tmp_path):
    from app.package_inspection import build_cae_review_report

    package = tmp_path / "report.aieng"
    with ZipFile(package, "w"):
        pass
    result = {"design_target_comparisons": {"present": True, "summary": {"pass": 1}}}

    def targets():
        return build_cae_review_report(
            package_path=package, project_id="review", preprocessing_summary=None,
            simulation_run_summary=None, result_summary=result, revalidation_status=None,
        )["sections"]["design_targets"]

    assert targets()["summary"] == {"pass": 1}
    result["current_target_comparison"] = None
    assert not targets()["present"] and targets()["summary"] == {}
