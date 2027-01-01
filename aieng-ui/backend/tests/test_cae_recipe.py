"""Exercise recipe authoring through the agent registry without launching a solver."""
import json
import zipfile
from pathlib import Path

import pytest

from app import cae_recipe, runtime, simulation_runner
from app.app_factory import create_app
from app.config import Settings
from app.project_io import default_project, project_dir, save_project


@pytest.fixture
def recipe(tmp_path, monkeypatch):
    settings = Settings(platform_root=tmp_path, workspace_root=tmp_path, data_root=tmp_path / "data",
                        aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=tmp_path / "x.step")
    create_app(settings)
    project = save_project(settings, {**default_project("press_fixture"), "aieng_file": "part.aieng"})
    pid = project["id"]
    package = project_dir(settings, pid) / "part.aieng"
    topology = {"metadata": {"extraction_backend": "occ", "real_step_parsing": True},
                "entities": [{"type": "solid", "id": "beam"}] + [
                    {"type": "face", "id": name, "normal": [x, 0, 0], "area": 144,
                     "body_id": "beam", "surface_type": "plane", "edge_ids": [name + "_rim"]}
                    for name, x in (("clamp", -1), ("tip", 1))]
                + [{"type": "edge", "id": name + "_rim"} for name in ("clamp", "tip")]}
    monkeypatch.setattr(cae_recipe, "_step_topology", lambda step: topology)

    def revision(length, unit=".MILLI."):
        if length is not None:
            topology["entities"][0]["bounding_box"] = [0, 0, 0, length, 12, 12]
            for i, x in enumerate((0, length), 1):
                topology["entities"][i]["bounding_box"] = [x, 0, 0, x, 12, 12]
                topology["entities"][i + 2]["bounding_box"] = [x, 0, 0, x, 12, 12]
        with zipfile.ZipFile(package, "w") as z:
            z.writestr("geometry/generated.step", f"{length} LENGTH_UNIT()SI_UNIT({unit},.METRE.)")
            z.writestr("geometry/topology_map.json", json.dumps(topology))
            z.writestr("results/old.json", '{"passed":true}')

    revision(40)
    draft = dict(material="Al6061-T6", fix="left", load_at="right", force_n=100, direction="-Z",
                 mesh_size_mm=2, checks=[dict(metric="fix_area_mm2", limit=144),
                                         dict(metric="max_displacement_mm", limit=0.1)])
    monkeypatch.setattr(simulation_runner, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(simulation_runner, "solve_package_static", lambda *a, **k: pytest.fail("unexpected solve"))
    return dict(project_id=pid, draft=draft, solver_budget=1), package, topology, revision


@pytest.mark.parametrize("tool,fields", [
    ("cae.preview_recipe", dict(solver_budget=1)),
    ("cae.run_recipe", dict(action="replay", solver_budget=1, token="stale")),
    ("cae.export_recipe", dict(token="stale")),
])
def test_project_refusal_precedes_recipe_validation(recipe, tool, fields):
    args, package, _, _ = recipe
    unknown = package.parent.parent / "123456abcdef"
    unknown.mkdir()
    for params in ({}, fields):
        for project, code in [({}, "missing_project_id"), ({"project_id": "../bad"}, "not_found"),
                              ({"project_id": unknown.name}, "not_found")]:
            result = runtime.invoke_tool(tool, {**project, **params})
            assert result["status"] == "error" and result["code"] == code and result["solver_calls"] == 0
    assert not list(unknown.iterdir())
    invalid = runtime.invoke_tool(tool, {"project_id": args["project_id"]})
    assert invalid["status"] == "blocked" and invalid["code"] == "unsupported_recipe"


def preview(**args):
    return runtime.invoke_tool("cae.preview_recipe", args)


def run(action, token, **args):
    return runtime.invoke_tool("cae.run_recipe", dict(action=action, token=token, **args))


FORK = Path(__file__).resolve().parents[3] / "scripts/bench/agent_ab/transfer_fork"
RUN_CALCULIX = simulation_runner._run_calculix


@pytest.fixture
def fork(tmp_path, monkeypatch):
    pytest.importorskip("OCP")
    from aieng.geometry.step_importer import import_step_package
    from aieng.geometry.topology_extractor import extract_topology_package

    settings = Settings(platform_root=tmp_path, workspace_root=tmp_path, data_root=tmp_path / "data",
                        aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=tmp_path / "x.step")
    create_app(settings)
    pid = save_project(settings, {**default_project("fork"), "aieng_file": "part.aieng"})["id"]
    package = project_dir(settings, pid) / "part.aieng"

    def revision(step):
        import_step_package(step, package, overwrite=True)
        extract_topology_package(package, backend="occ")

    revision(FORK / "fork.step")
    monkeypatch.setattr(simulation_runner, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(simulation_runner, "_run_calculix", lambda *a, **k: pytest.fail("unexpected solve"))
    loads = [dict(normal="+X", point_mm=[120, y, -2], force_n=f, direction="-Z", component="Uz", limit_mm=limit)
             for y, f, limit in [(20, 55, 0.12), (-20, 35, 0.09)]]
    draft = dict(material="Al6082-T6", fix="left", mesh_size_mm=3, loads=loads)
    return dict(project_id=pid, draft=draft, solver_budget=1), package, revision


def test_zero_budget_inspection(fork, monkeypatch):
    args, package, _ = fork
    args["draft"]["max_mass_g"] = 165
    ready = preview(**args)
    assert ready["status"] == "ready" and ready["token"]
    monkeypatch.setattr(simulation_runner, "check_simulation_tools", lambda: pytest.fail("solver probe"))
    args["solver_budget"] = 0
    original = package.read_bytes()
    inspection = preview(**args)
    assert inspection["status"] == "inspection_only", inspection
    assert inspection["solver_calls"] == inspection["solver_budget"] == 0
    assert inspection["project_multi_load_slots_consumed"] == 0
    assert not {"token", "tested_token", "passed", "budget", "tools"} & inspection.keys()
    for key in ("draft", "bindings", "properties", "step_sha256", "checks", "units", "frame", "fixed_dofs"):
        assert inspection[key] == ready[key]
    assert not inspection["checks"][0]["passed"]
    for total in (0, 1):
        refused = preview(**args, total_solver_budget=total)
        assert refused["status"] == "blocked" and "total_solver_budget" in refused["message"]
    assert package.read_bytes() == original and not list(package.parent.glob("*recipe*"))
    assert not list(package.parent.glob("multi_load_attempt_*"))


def test_zero_budget_requires_multi_load(recipe):
    args, _, _, _ = recipe
    args["solver_budget"] = 0
    assert "budget exhausted" in preview(**args)["message"]
    args["draft"]["checks"] = [dict(metric="loaded_face_abs_uz_bound_mm", limit=1),
                               dict(metric="peak_ip_mises_mpa", exclusion_mm=2, limit=100)]
    assert "budget exhausted" in preview(**args, total_solver_budget=1)["message"]


@pytest.mark.parametrize("fix", ["left", dict(normal="-X", point_mm=[0, 0, -2])])
def test_multi_load_handoff(fork, monkeypatch, tmp_path, fix):
    from fastapi.testclient import TestClient

    args, package, _ = fork
    args["draft"]["fix"] = fix
    if isinstance(fix, dict):
        args["draft"]["max_mass_g"] = 165
    pid = args["project_id"]
    monkeypatch.setattr(simulation_runner, "solve_package_static", lambda *a, **k: pytest.fail("unexpected solve"))
    # Seed the local tested-record format without running a solver.
    _, record, step, _, _ = cae_recipe._prepare(package, pid, cae_recipe._MultiDraft(**args["draft"]))
    saved = package.parent / "static_recipe.json"
    saved.write_text(json.dumps(record))
    with zipfile.ZipFile(package, "a") as source:
        source.writestr("ai/private.py", "private local history")
    original = package.read_bytes()
    before = preview(project_id=pid, solver_budget=1)
    tools = {t["name"]: t for t in runtime.list_tools_for_mcp()}
    assert tools["cae.export_recipe"]["requires_approval"]
    assert "imported" in tools["cae.preview_recipe"]["input_schema"]["properties"]
    assert "cae.export_recipe" in runtime.invoke_tool("aieng.agent_readme", {})["content"]

    def export(**changes):
        return runtime.invoke_tool("cae.export_recipe", dict(dict(project_id=pid, token=before["token"]), **changes))

    for edit in (dict(token="stale"), dict(replay_thickness_mm=5), dict(filename="../bad.aieng")):
        assert export(**edit)["status"] == "blocked"
    result = export()
    assert result["status"] == "exported" and not result["solver_calls"], result
    output = Path(result["path"])
    assert output.parent == package.parent / "exports"
    contents = output.read_bytes()
    assert export()["path"] != str(output) and output.read_bytes() == contents
    assert original == package.read_bytes() and json.loads(saved.read_bytes()) == record
    member = "engineering_context/multi_load.json"
    with zipfile.ZipFile(output) as out:
        files = {n: out.read(n) for n in out.namelist() if not n.endswith("/")}
    assert files["geometry/source.step"] == files["geometry/normalized.step"] == step
    assert set(files) == {member, "manifest.json", "geometry/source.step", "geometry/normalized.step",
                          "geometry/topology_map.json"}
    intent = json.loads(files[member])
    assert set(intent) == {"format", "step_sha256", "properties_sha256", "draft"}
    assert intent["draft"] == args["draft"] and intent["step_sha256"] == before["step_sha256"]
    for private in (pid, before["token"], record["intent_digest"], str(tmp_path), "private local history"):
        assert private.encode() not in b"".join(files.values())

    settings = Settings(platform_root=tmp_path, workspace_root=tmp_path, data_root=tmp_path / "recipient",
                        aieng_root=FORK.parents[3] / "aieng", sample_step=tmp_path / "x.step")
    client = TestClient(create_app(settings))
    fresh = save_project(settings, default_project("fresh"))["id"]
    upload = client.post(f"/api/projects/{fresh}/upload", files={"file": (output.name, contents)})
    assert upload.status_code == 200
    base = project_dir(settings, fresh)
    uploaded = base / upload.json()["aieng_file"]
    local = dict(project_id=fresh, solver_budget=1)
    missing = preview(**local)
    assert missing["status"] == "blocked"
    assert "imported=true" in missing["message"] and "solver_budget=0" in missing["message"]
    inspection = preview(**local, imported=True)
    assert inspection["status"] == "ready" and not inspection["solver_calls"], inspection
    assert "token" not in inspection
    zero = preview(project_id=fresh, solver_budget=0, imported=True)
    assert zero["status"] == "inspection_only" and zero["imported"] and "token" not in zero
    for key in ("draft", "bindings", "properties", "step_sha256", "checks"):
        assert inspection[key] == before[key]
    if isinstance(fix, dict):
        assert inspection["checks"] == [dict(metric="mass_g", volume_mm3=64800, density_kg_m3=2700,
                                             actual=174.96, limit=165, passed=False)]
    else:
        assert inspection["checks"] == []
    assert uploaded.read_bytes() == contents and not list(base.glob("*recipe*"))
    draft = inspection["draft"]
    assert preview(**local, draft=draft)["token"] != before["token"]
    assert run("trial", before["token"], **local, draft=draft)["status"] == "blocked"
    assert run("replay", before["token"], **local)["status"] == "blocked"
    assert preview(**local, imported=True, draft=draft)["status"] == "blocked"

    def replace(name, value):
        with zipfile.ZipFile(uploaded, "w") as archive:
            for path, data in files.items():
                archive.writestr(path, value if path == name else data)
        assert preview(**local, imported=True)["status"] == "blocked"
        assert preview(project_id=fresh, solver_budget=0, imported=True)["status"] == "blocked"

    replace(member, b'{"draft":{},' + files[member][1:])
    replace(member, b" " * 32768 + files[member])
    replace("geometry/source.step", step + b" ")
    replace("geometry/topology_map.json", b"{}")
    replace(member, json.dumps(dict(intent, draft=dict(draft, max_mass_g=-1))))
    replace(member, json.dumps(dict(intent, draft=dict(draft, fix=dict(normal="+X", point_mm=[0, 0, -2])))))
    for edit in (dict(format="unknown"), dict(step_sha256="0"*64), dict(properties_sha256="0"*64),
                 dict(token="bad"), dict(draft=dict(draft, script="bad")), dict(draft=dict(draft, material="missing")),
                 dict(draft=dict(draft, loads=draft["loads"] * 17))):
        replace(member, json.dumps(dict(intent, **edit)))


@pytest.fixture
def archived_fork(fork, monkeypatch, tmp_path, solver_archive):
    from app.recipe_deck import read_results, verify_authored_setup

    _, package, _ = fork
    with zipfile.ZipFile(solver_archive("fork.aieng")) as archive:
        prefix = "simulation/runs/run_003/"
        deck = archive.read(prefix + "solver_input.inp").decode()
        frd = tmp_path / "result.frd"
        frd.write_bytes(archive.read(prefix + "outputs/result.frd"))
    dat = tmp_path / "reaction.dat"
    dat.write_text("total force (fx,fy,fz) for set BC_001 and time 1.0\n0 0 90\n")

    def archived(path, recipe_intent, **options):
        assert path != package and not options["allow_crash_retry"] and options["element_order"] == 2
        verify_authored_setup(path, recipe_intent)
        recipe_intent["reserve_multi"]([__file__])
        recipe_intent["evidence"].update(resultant_n=[0, 0, -90], deck_verified=True,
                                         units="mm-N-MPa-tonne", frame="global")
        read_results(recipe_intent, deck, frd, dat)
        return dict(status="success", solver_executed=True, mesh_accuracy={"band": "reliable"})

    monkeypatch.setattr(simulation_runner, "solve_package_static", archived)
    return archived, frd


@pytest.mark.parametrize("launched, fine", [(False, 0.12), (True, 0.13)])
def test_mesh_history(fork, archived_fork, monkeypatch, launched, fine):
    pytest.importorskip("gmsh")
    archived, _ = archived_fork
    args, package, _ = fork
    monkeypatch.setattr(simulation_runner, "_find_ccx", lambda: [__file__])
    ready = preview(**args)
    export = cae_recipe._export(package.parent, ready, (FORK / "fork.step").read_bytes())
    base = package.parent
    package = Path(export["path"])
    metadata = base / "metadata.json"
    metadata.write_text(json.dumps(dict(json.loads(metadata.read_bytes()), aieng_file=str(package.relative_to(base)))))

    def simulated(path, recipe_intent, **options):
        size = options["mesh_size_mm"]
        if size == 2:
            recipe_intent["evidence"].update(deck_verified=False, reaction_n=None)
            if launched:
                recipe_intent["reserve_multi"]([__file__])
            return dict(status="error", error="private message", solver_executed=launched)
        result = archived(path, recipe_intent, **options)
        if size <= 1.5:
            samples = recipe_intent["evidence"]["loads"]
            samples["load_001"]["sampled_max"] = fine
            for sample in samples.values():
                sample["deck_sha256"] = "a" * 64
                sample["element_count"] = 6400
            result["mesh_accuracy"].update(element_type="C3D10", jacobian={"element_count": 6400})
            result["warnings"] = ["The mesh records no geometry revision, private details"] * 2 + ["private path"]
        else:
            result["mesh_accuracy"]["element_type"] = "C3D4 private"
        return result

    monkeypatch.setattr(simulation_runner, "solve_package_static", simulated)
    study = [(3, "completed"), (2, "blocked"), (1.5, "completed")]
    if not launched:
        study.append((1.25, "completed"))  # Only the oldest attempt fails the displacement limit.
    if launched:
        # A blocked trial with another setup must not join the latest three.
        other = dict(args, draft=dict(args["draft"], mesh_size_mm=2, max_mass_g=200), total_solver_budget=4)
        assert run("trial", preview(**other)["token"], **other)["status"] == "blocked"
    for size, status in study:
        request = dict(args, draft=dict(args["draft"], mesh_size_mm=size), total_solver_budget=3 + launched)
        result = run("trial", preview(**request)["token"], **request)
        assert result["status"] == status, result
    assert "mesh_sensitivity" not in preview(**args)
    monkeypatch.setattr(simulation_runner, "check_simulation_tools", lambda: pytest.fail("solver probe"))
    monkeypatch.setattr(simulation_runner, "solve_package_static", lambda *a, **k: pytest.fail("solve"))
    log = base / "recipe_runs.jsonl"
    original = log.read_bytes()
    before = package.read_bytes()
    request = dict(project_id=args["project_id"], solver_budget=0)
    inspection = preview(**request, imported=True)
    assert inspection["solver_calls"] == 0 and inspection["project_multi_load_slots_consumed"] == 3 + launched
    history = inspection["mesh_sensitivity"]
    assert history == preview(**request, draft=args["draft"])["mesh_sensitivity"]
    assert history["status"] == "historical_unverified"
    assert history["earlier_events_excluded"] is launched
    assert history["verdict_flip"] is (fine <= 0.12)
    assert history["limit_crossings"] == (["load_001"] if fine <= 0.12 else [])
    assert [row["mesh_size_mm"] for row in history["attempts"]] == [size for size, _ in study]
    coarse, blocked, last = history["attempts"][:3]
    archived_sample = json.loads(original.splitlines()[-len(study)])["evidence"]["loads"]["load_001"]
    assert coarse["deck_sha256"] == archived_sample["deck_sha256"] != last["deck_sha256"] == "a" * 64
    assert coarse["element_count"] == archived_sample["element_count"]
    assert "element_type" not in coarse and coarse["warnings"] == "none recorded"
    assert last["element_count"] == 6400 and last["element_type"] == "C3D10"
    assert last["warnings"] == "mesh revision missing (2), unclassified (1)"
    assert "private" not in json.dumps(history)
    assert [coarse["mesh_size_mm"], last["mesh_size_mm"]] == [3, 1.5]
    assert [c["actual"] for c in coarse["checks"]] == pytest.approx([0.126543, 0.0861338])
    assert [c["limit"] for c in last["checks"]] == [0.12, 0.09]
    assert last["checks"][0]["actual"] == fine and not coarse["passed"]
    assert blocked == dict(mesh_size_mm=2, solver_calls=int(launched),
                           outcome="failed_after_launch" if launched else "blocked_before_solve")
    assert all(key not in json.dumps(inspection) for key in ("token", "private message", "launcher_sha256"))
    assert log.read_bytes() == original and package.read_bytes() == before
    changed = dict(args["draft"], max_mass_g=200)
    assert "mesh_sensitivity" not in preview(**request, draft=changed)
    if not launched:
        rows = list(map(json.loads, original.splitlines()))
        del rows[1]["evidence"]["deck_verified"]
        log.write_text("".join(json.dumps(row) + "\n" for row in rows))
        assert preview(**request, imported=True)["mesh_sensitivity"] == history

    def conflicting_readings(rows):
        for sample in rows[0]["evidence"]["loads"].values():
            sample.update(deck_sha256="A" * 64, element_count=6400)

    for edit in (
        conflicting_readings,
        lambda rows: rows[2]["mesh_accuracy"].update(element_count=6401),
        lambda rows: rows[2]["mesh_accuracy"]["jacobian"].update(min_scaled_jacobian=0),
        lambda rows: rows[0]["evidence"]["nodal_balance"].update(residual_n=1),
        lambda rows: rows[1].update(solver_calls=1 - launched),
        lambda rows: rows[1]["evidence"].update(deck_verified=not launched),
        lambda rows: rows[2]["tools"].update(gmsh="other"),
        lambda rows: rows[0]["checks"][0].update(actual=0),
        lambda rows: rows[0]["bindings"]["fix"].update(id="other"),
    ):
        rows = list(map(json.loads, original.splitlines()))
        edit(rows[-len(study):])
        log.write_text("".join(json.dumps(row) + "\n" for row in rows))
        invalid = preview(**request, imported=True)
        assert invalid["status"] == "inspection_only" and "mesh_sensitivity" not in invalid


def test_unsaved_multi_load_inspection(fork, archived_fork, monkeypatch, tmp_path):
    args, package, revision = fork
    trial = run("trial", preview(**args)["token"], **args)
    assert trial["status"] == "completed"
    monkeypatch.setattr(simulation_runner, "check_simulation_tools", lambda: pytest.fail("solver probe"))
    base, pid = package.parent, args["project_id"]
    request = dict(project_id=pid, solver_budget=0)
    log = base / "recipe_runs.jsonl"
    pending = base / "tested_recipe.json"
    saved = base / "static_recipe.json"
    original = log.read_bytes(), pending.read_bytes()
    assert cae_recipe.has_pending_multi_load(base, pid)
    assert not cae_recipe.has_pending_multi_load(base, "123456abcdef")
    result = preview(**request)
    assert result["status"] == "inspection_only" and result["pending_trial"]
    assert result["solver_calls"] == 0 and "unsaved" in result["scope"].lower()
    assert result["previous_trial"] == dict(status="historical_unverified", checks=trial["checks"], passed=False)
    assert not {"token", "tested_token", "passed"} & result.keys()
    assert not saved.exists() and (log.read_bytes(), pending.read_bytes()) == original
    assert "pending_trial" not in preview(**request, draft=args["draft"])
    for extra in (dict(solver_budget=1), dict(imported=True), dict(total_solver_budget=1),
                  dict(replay_thickness_mm=5)):
        assert preview(**{**request, **extra})["status"] == "blocked"
    assert runtime.invoke_tool("cae.export_recipe", dict(project_id=pid, token="wrong"))["status"] == "blocked"

    def blocked():
        result = preview(**request)
        assert result["status"] == "blocked" and result["solver_calls"] == 0
        assert not {"pending_trial", "previous_trial", "passed", "token", "tested_token"} & result.keys()

    saved.write_bytes(b"{")
    assert not cae_recipe.has_pending_multi_load(base, pid)
    blocked()
    saved.unlink()
    event = json.loads(original[0])
    event["checks"][0]["actual"] = 0
    log.write_text(json.dumps(event) + "\n")
    assert cae_recipe.has_pending_multi_load(base, pid)
    blocked()
    log.write_bytes(original[0])
    changed = tmp_path / "changed.step"
    changed.write_bytes((FORK / "fork.step").read_bytes() + b"\n")
    revision(changed)
    blocked()
    assert run("replay", trial["token"], project_id=pid, solver_budget=1)["status"] == "blocked"


@pytest.mark.parametrize("budgeted", [False, True])
def test_fork_archived_measurements_and_replay(fork, archived_fork, monkeypatch, budgeted):
    _, frd = archived_fork
    args, package, _ = fork
    if budgeted:
        pytest.importorskip("gmsh")
        monkeypatch.setattr(simulation_runner, "_find_ccx", lambda: [__file__])
        args["total_solver_budget"] = 1
    result = preview(**args)
    assert result["status"] == "ready", result
    assert result["bindings"]["load_001"]["bbox"][1] > 0 > result["bindings"]["load_002"]["bbox"][4]
    trial = run("trial", result["token"], **args)
    assert trial["status"] == "completed" and not trial["passed"], trial
    assert [c["actual"] for c in trial["checks"]] == pytest.approx([0.126543, 0.0861338])
    assert [c["passed"] for c in trial["checks"]] == [False, True]
    assert trial["evidence"]["loads"]["load_002"]["sampled_location_mm"][1] < 0
    assert run("save", trial["tested_token"], project_id=args["project_id"], solver_budget=0)["status"] == "saved"
    draft = args.pop("draft")
    if budgeted:
        assert trial["budget"] == dict(total_solver_budget=1, consumed=1, remaining=0)
        args.pop("total_solver_budget")
    log = package.parent / "recipe_runs.jsonl"
    original = log.read_bytes()
    saved = preview(**args)
    inspection = preview(**dict(args, solver_budget=0))
    assert inspection["status"] == "inspection_only" and "token" not in inspection
    for key in ("previous_trial", "revalidation"):
        assert inspection[key] == saved[key]
    assert log.read_bytes() == original
    assert saved.pop("previous_trial") == dict(status="historical_unverified", passed=False,
                                                checks=trial["checks"])
    assert saved["checks"] == [] and saved["solver_calls"] == 0 and "passed" not in saved
    assert "previous_trial" not in preview(**args, draft=draft)
    event, save = original.splitlines()

    def corrupted(change):
        obj = json.loads(event)
        change(obj)
        return json.dumps(obj).encode() + b"\n" + save + b"\n"

    for bad in (
        b"", original[:-1], original + b"{\n", b" " * (1024 * 1024) + original,
        original + b'{"action":"trial","status":"blocked"}\n',
        corrupted(lambda e: e.update(token="wrong")),
        corrupted(lambda e: e.update(tested_token="wrong")),
        corrupted(lambda e: e.update(passed=True)),
        corrupted(lambda e: e["evidence"].update(reaction_n=[0, 0, 0])),
        corrupted(lambda e: e["checks"].reverse()),
        corrupted(lambda e: e["checks"][0].update(actual=True)),
        corrupted(lambda e: e["checks"][0].update(limit=1)),
        corrupted(lambda e: e["evidence"]["loads"]["load_001"].update(sampled_max=0)),
        corrupted(lambda e: e["evidence"]["loads"]["load_001"].update(
            face_ids=e["evidence"]["loads"]["load_002"]["face_ids"])),
    ):
        log.write_bytes(bad)
        assert preview(**args) == saved
    log.write_bytes(original)
    if budgeted:
        assert preview(**args, total_solver_budget=1)["status"] == "blocked"
        assert runtime.invoke_tool("cae.export_recipe", dict(project_id=args["project_id"],
                                                            token=saved["token"]))["status"] == "exported"
        assert run("replay", saved["token"], **args)["solver_calls"] == 0
        args["total_solver_budget"] = 2
        assert run("replay", saved["token"], **args)["solver_calls"] == 0
    replay = run("replay", preview(**args)["token"], **args)
    assert replay["solver_calls"] == 1 and replay["draft"] == draft and replay["checks"] == trial["checks"]
    inspect = dict(project_id=args["project_id"], solver_budget=1)
    recorded = log.read_bytes()
    current = preview(**inspect)
    assert current.pop("previous_replay") == dict(status="historical_unverified", passed=False,
                                                   checks=replay["checks"])
    assert current == saved and log.read_bytes() == recorded
    explicit = preview(**inspect, replay_thickness_mm=12)
    assert explicit["status"] == "ready" and "previous_replay" not in explicit
    for edit in (
        lambda e: e.update(token=saved["token"] if budgeted else result["token"]),
        lambda e: e.update(revalidation={}),
        lambda e: e["bindings"]["load_001"].update(id="wrong"),
        lambda e: e["evidence"]["loads"]["load_001"].update(sampled_max=0),
        lambda e: e["evidence"]["loads"]["load_001"].update(deck_sha256="0" * 64),
        lambda e: e.update(passed=True),
    ):
        changed = json.loads(recorded.splitlines()[-1])
        edit(changed)
        log.write_bytes(recorded + json.dumps(changed).encode() + b"\n")
        assert preview(**inspect) == saved
    log.write_bytes(recorded + b'{"action":"replay","status":"blocked"}\n')
    assert preview(**inspect) == saved
    log.write_bytes(recorded)
    if budgeted:
        assert replay["budget"] == dict(total_solver_budget=2, consumed=2, remaining=0)
        assert run("replay", replay["token"], **args)["solver_calls"] == 0
        return
    frd.write_bytes(frd.read_bytes().rstrip()[:-4])
    blocked = run("trial", result["token"], **args, draft=draft)
    assert blocked["status"] == "blocked" and "incomplete displacement" in blocked["message"]
    assert "tested_token" not in blocked


def test_fork_controls_before_solve(fork, monkeypatch):
    args, package, _ = fork
    monkeypatch.setattr(simulation_runner, "solve_package_static", lambda *a, **k: pytest.fail("unexpected solve"))
    token = preview(**args)["token"]
    draft = args["draft"]
    first, second = draft["loads"]
    for edit in (dict(point_mm=first["point_mm"]), dict(point_mm=[120, 0, -2]), dict(point_mm=[120, -10, -2]),
                 dict(normal="-X"), dict(limit_mm=0), dict(component="magnitude"), dict(force_n=-1)):
        changed = dict(draft, loads=[first, dict(second, **edit)])
        assert preview(**dict(args, draft=changed))["status"] == "blocked", edit
        assert preview(**dict(args, draft=changed, solver_budget=0))["status"] == "blocked", edit
        out = run("trial", token, **dict(args, draft=changed))
        assert out["status"] == "blocked" and not out["solver_calls"], edit
    for edit in (dict(force_n=40), dict(limit_mm=0.1)):
        changed = dict(draft, loads=[first, dict(second, **edit)])
        assert "Preview changed" in run("trial", token, **dict(args, draft=changed))["message"]
    for edit in (dict(solver_budget=0), dict(solver_budget=2), dict(total_solver_budget=1),
                 dict(replay_thickness_mm=12), dict(draft=dict(draft, load_at="right"))):
        assert run("trial", token, **dict(args, **edit))["status"] == "blocked"
    topology = cae_recipe._step_topology((FORK / "fork.step").read_bytes())
    entities = topology["entities"]
    tip = next(e for e in entities if e.get("area") == 240 and e["bounding_box"][1] > 0)
    entities.append(dict(tip, id="ambiguous"))
    monkeypatch.setattr(cae_recipe, "_step_topology", lambda step: topology)
    assert "matched 2 faces" in preview(**args)["message"]
    with zipfile.ZipFile(package, "a") as z:
        z.writestr("simulation/setup.yaml", "loads: []")
    assert "geometry-only" in preview(**args)["message"]


def generated_members(package):
    from aieng.package import build_manifest

    with zipfile.ZipFile(package) as z:
        step = z.read("geometry/normalized.step")
        topology = json.loads(z.read("geometry/topology_map.json"))
    # CAD stores rounded geometry and stabilized IDs, not OCC trim references.
    topology.pop("metadata")
    for e in topology["entities"]:
        e["bounding_box"] = [round(x, 4) for x in e["bounding_box"]]
        if e["type"] != "solid":
            e["body_id"] = "body_001"
            e["id"] = "old_" + e["id"]
        for field in ("edge_ids", "adjacent_entity_ids", "face_ids"):
            e.pop(field, None)
    return {"manifest.json": json.dumps(build_manifest("fork").to_dict()),
            "geometry/generated.step": step, "geometry/source.py": "# inert CAD source",
            "geometry/topology_map.json": json.dumps(topology)}


def test_generated_multi_load_uses_isolated_occ(fork, monkeypatch):
    from app.recipe_deck import verify_authored_setup

    args, package, _ = fork
    args["draft"]["max_mass_g"] = 165
    imported = preview(**args)
    files = generated_members(package)
    step = files["geometry/generated.step"]
    topology = json.loads(files["geometry/topology_map.json"])

    def write(members):
        with zipfile.ZipFile(package, "w") as out:
            for name, data in members.items():
                if data is not None:
                    out.writestr(name, data)

    write(files)
    before = package.read_bytes()
    result = preview(**args)
    assert result["status"] == "ready" and not result["solver_calls"]
    assert package.read_bytes() == before and "Isolated OCC" in result["binding_scope"]
    for field in ("bindings", "checks", "step_sha256"):
        assert result[field] == imported[field]

    def check_setup(path, recipe_intent, **options):
        verify_authored_setup(path, recipe_intent)
        with zipfile.ZipFile(path) as z:
            assert z.read("geometry/generated.step") == step
            assert json.loads(z.read("geometry/topology_map.json"))["metadata"]["real_step_parsing"]
        raise ValueError("verified setup")

    monkeypatch.setattr(simulation_runner, "solve_package_static", check_setup)
    assert run("trial", result["token"], **args)["message"] == "verified setup"
    write({**files, "geometry/topology_map.json": json.dumps(topology, indent=2)})
    assert "Preview changed" in run("trial", result["token"], **args)["message"]
    del args["draft"]["max_mass_g"]
    assert preview(**args)["status"] == "ready"
    next(e for e in topology["entities"] if e["type"] == "solid")["volume"] += 1
    for changes in ({"geometry/topology_map.json": json.dumps(topology)},
                    {"geometry/model.step": step}, {"geometry/GENERATED.step": step},
                    {"manifest.json": None}, {"manifest.json": "{}"},
                    {"simulation/setup.yaml": "loads: []"}):
        write({**files, **changes})
        blocked = preview(**args)
        assert blocked["status"] == "blocked" and not blocked["solver_calls"], changes.keys()


def test_explicit_fork_support(fork, monkeypatch):
    from app.recipe_deck import verify_authored_setup

    args, _, _ = fork
    draft = args["draft"]
    upper, lower = draft["loads"]
    draft["loads"] = [dict(upper, normal="-X", point_mm=[0, 0, -2]), lower]
    draft["fix"] = "right"
    assert "unambiguous fix" in preview(**args)["message"]
    fix = dict(normal="+X", point_mm=[120, 20, -2])
    draft["fix"] = fix
    result = preview(**args)
    assert result["bindings"]["fix"]["bbox"][1] > 0

    def check_setup(path, recipe_intent, **options):
        verify_authored_setup(path, recipe_intent)
        raise ValueError("verified setup")

    monkeypatch.setattr(simulation_runner, "solve_package_static", check_setup)
    assert run("trial", result["token"], **args)["message"] == "verified setup"
    for edit in (dict(normal="-X"), dict(point_mm=[120, 10, -2]), dict(point_mm=[120, 0, -2]),
                 dict(point_mm=lower["point_mm"]), dict(point_mm=[120, 20])):
        draft["fix"] = dict(fix, **edit)
        assert preview(**args)["status"] == "blocked", edit
    draft["fix"] = dict(fix, point_mm=[120, 21, -2])
    assert "Preview changed" in run("trial", result["token"], **args)["message"]
    topology = cae_recipe._step_topology((FORK / "fork.step").read_bytes())
    tip = next(e for e in topology["entities"] if e["id"] == result["bindings"]["fix"]["id"])
    topology["entities"].append(dict(tip, id="duplicate"))
    monkeypatch.setattr(cae_recipe, "_step_topology", lambda step: topology)
    assert "matched 2 faces" in preview(**args)["message"]


def test_cross_drilled_volume_and_exact_archive_matching(tmp_path):
    pytest.importorskip("OCP")
    from build123d import Cylinder, Pos, export_step
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from aieng.geometry.backend import _extract_topology_ocp

    part = Cylinder(20, 40) - Pos(0, 4, 0) * Cylinder(12, 60, rotation=(0, 90, 0))
    path = tmp_path / "drilled.step"
    export_step(part, path)
    step = path.read_bytes()
    solid = cae_recipe._validated_solid(step)
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, props, 1e-10, True)
    adaptive = round(props.Mass(), 4)
    BRepGProp.VolumeProperties_s(solid, props)
    default = round(props.Mass(), 4)
    assert adaptive != default
    current = cae_recipe._step_topology(step)
    assert current["entities"][0]["volume"] == adaptive
    for legacy_bounds in (False, True):
        stored = _extract_topology_ocp(step, legacy_bounds=legacy_bounds, legacy_volume=True)
        assert stored["entities"][0]["volume"] == default
        assert cae_recipe._project_topology(step, stored) == stored
        stored["entities"][0]["area"] += 0.0001
        assert cae_recipe._project_topology(step, stored) == current

    for recorded, expected in [({"volume_mm3": default}, default), ({"volume_mm3": adaptive}, adaptive),
                               ({"volume_mm3": default + 0.0001}, adaptive), ({"metric": "displacement"}, adaptive)]:
        comparison = cae_recipe._volume_comparison(
            None, "geometry/normalized.step", step, step, [], "trial", [recorded])
        assert comparison.get("recorded_volume_mm3", comparison["volume_mm3"]) == expected

    for action, old, new in [("trial", default, adaptive), ("replay", adaptive, default)]:
        comparison = cae_recipe._volume_comparison(
            None, "geometry/normalized.step", step, step, [{"volume_mm3": new}], action, [{"volume_mm3": old}])
        assert comparison["volume_mm3"] == adaptive
        assert comparison["volume_change_mm3"] == 0
        assert "adaptive STEP volumes" in comparison["message"]

    export_step(Cylinder(20, 40), path)
    full = path.read_bytes()
    comparison = cae_recipe._volume_comparison(
        None, "geometry/normalized.step", step, full, [], "trial", [{"volume_mm3": default}])
    assert comparison["volume_change_mm3"] == round(50265.4825 - adaptive, 4)


def test_mass_requires_current_volume_units_and_density(fork, monkeypatch):
    args, package, _ = fork
    draft = args["draft"]
    draft["max_mass_g"] = 174.96
    ready = preview(**args)
    assert ready["checks"][0]["passed"] and not ready["solver_calls"] and "passed" not in ready
    draft["max_mass_g"] = 165
    assert "Preview changed" in run("trial", ready["token"], **args)["message"]
    for value in (0, -1, "165", True, float("inf")):
        assert preview(**dict(args, draft=dict(draft, max_mass_g=value)))["status"] == "blocked"
    with monkeypatch.context() as m:
        props = {}
        m.setattr(cae_recipe.materials_bridge, "get_material_details", lambda _: dict(status="ok", properties=props))
        for value in (None, 0, -1, True, "2700", float("nan")):
            props["density_kg_m3"] = value
            assert preview(**args)["status"] == "blocked"
    with zipfile.ZipFile(package) as source:
        topology = json.loads(source.read("geometry/topology_map.json"))
        step = source.read("geometry/normalized.step")
    body = next(e for e in topology["entities"] if e["type"] == "solid")
    for value in (None, 1, 0, "64800"):
        body["volume"] = value
        with zipfile.ZipFile(package, "w") as out:
            out.writestr("geometry/normalized.step", step)
            out.writestr("geometry/topology_map.json", json.dumps(topology))
        assert "volume" in preview(**args)["message"]
    with zipfile.ZipFile(package, "w") as out:
        out.writestr("geometry/normalized.step", step.replace(b".MILLI.", b"$"))
        out.writestr("geometry/topology_map.json", json.dumps(topology))
    assert "millimetres" in preview(**args)["message"]


def check_rollback(package, revision, original_step, trial, replay, compare, pid):
    snapshots = package.parent / "snapshots"
    snapshots.mkdir(exist_ok=True)
    reference = snapshots / "snap_0002.aieng"
    reference.write_bytes(package.read_bytes())
    revision(original_step)
    active = package.read_bytes()
    log = package.parent / "recipe_runs.jsonl"
    original = log.read_bytes()
    inspect = dict(project_id=pid, solver_budget=0)

    def rejected():
        assert compare()["code"] == "not_enough_runs"
        assert not {"previous_trial", "previous_replay"}.intersection(preview(**inspect))

    rejected()  # Unindexed replay snapshot.
    manifest = snapshots / "manifest.jsonl"
    manifest.write_text('{"snapshot_id":"snap_0002"}\n')
    pair = compare()
    assert pair["status"] == "historical_unverified" and pair["solver_calls"] == 0, pair
    assert "active STEP" in pair["comparison_direction"]
    assert pair["current"]["action"] == "trial" and pair["baseline"]["action"] == "replay"
    for key, event in (("current", trial), ("baseline", replay)):
        for field in ("step_sha256", "checks", "passed"):
            assert pair[key][field] == event[field]
    geometry = pair["baseline_geometry"]
    assert geometry["snapshot_id"] == reference.stem
    assert geometry["volume_change_mm3"] == geometry["trial_volume_mm3"] - geometry["volume_mm3"] < 0
    face = pair["face_mapping"]["load_001"]
    assert (face["from_area_mm2"], face["to_area_mm2"]) == pytest.approx((240, 100))
    assert "not live" in pair["face_id_scope"]
    page = pair["decision_markdown"]
    assert "historical replay (Baseline) → active STEP (Current, original trial)" in page
    assert "Current replay" not in page and "No current validation or approval" in page
    if not replay["passed"]:
        assert "Baseline over limit: mass. Current within recorded limits. Nominal mass change: -102.06 g." in page
    view = preview(**inspect)
    assert view["previous_trial"] == dict(status="historical_unverified", checks=trial["checks"], passed=True)
    assert not {"previous_replay", "token", "passed"}.intersection(view)
    assert view["solver_calls"] == 0 and view["status"] == "inspection_only"
    assert log.read_bytes() == original and package.read_bytes() == active

    for index, field in ((0, "token"), (0, "step_sha256"), (-1, "token")):
        rows = list(map(json.loads, original.splitlines()))
        rows[index][field] = "a" * 64
        log.write_text("".join(json.dumps(row) + "\n" for row in rows))
        rejected()
    log.write_bytes(original)
    original_step.write_bytes(original_step.read_bytes() + b" ")
    revision(original_step)
    rejected()  # Identical shape and recipe, different active STEP bytes.
    package.write_bytes(reference.read_bytes())
    manifest.write_bytes(b"")


def simulated_fork(path, recipe_intent, **options):
    recipe_intent["reserve_multi"]([__file__])
    balance = dict(status="balanced", applied_n=[0, 0, -90], reaction_n=[0, 0, 90],
                   supports_n={"BC_001": [0, 0, 90]}, residual_n=0, tolerance_n=0.09,
                   moment_origin_mm=[0, 0, -2], applied_moment_n_mm=[-400, 10800, 0],
                   reaction_moment_n_mm=[400, -10800, 0], moment_residual_n_mm=0,
                   moment_tolerance_n_mm=11)
    recipe_intent["evidence"].update(units="mm-N-MPa-tonne", frame="global",
                                     resultant_n=[0, 0, -90], reaction_n=[0, 0, 90],
                                     residual_n=0, balance_tolerance_n=90 * 1e-5, nodal_balance=balance)
    recipe_intent["evidence"]["loads"] = {
        k: dict(sampled_max=0.01, component="Uz", face_ids=[v["id"]], target=k, deck_sha256="0" * 64,
                frame="global", load_case="static:step=1,time=1", unit="mm", reduction="max_abs", sampling="nodes")
        for k, v in recipe_intent["bindings"].items() if k.startswith("load")}
    return dict(status="success", solver_executed=True, mesh_accuracy={"band": "reliable"})


def test_compare_previous_import(fork, tmp_path, monkeypatch):
    cq = pytest.importorskip("cadquery")
    args, package, _ = fork
    pid = args["project_id"]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(simulation_runner, "solve_package_static", simulated_fork)
    step = tmp_path / "private.step"
    points = [(0, -30), (120, -30), (120, -10), (30, -10), (30, 10), (120, 10), (120, 30), (0, 30)]
    cq.Workplane("XY").polyline(points).close().extrude(-5).val().exportStep(str(step))
    first = runtime.invoke_tool("aieng.convert", dict(project_id=pid, sourcePath=str(step)))
    assert first["status"] == "completed", first
    previous = Path(first["out_path"])
    args["draft"]["max_mass_g"] = 165
    trial = run("trial", preview(**args)["token"], **args)
    assert run("save", trial["tested_token"], project_id=pid, solver_budget=0)["status"] == "saved"
    second = runtime.invoke_tool("aieng.convert", dict(project_id=pid, sourcePath=str(FORK / "fork.step"),
                                                      newRevision=True))
    assert second["status"] == "completed", second
    request = dict(project_id=pid, solver_budget=1, replay_thickness_mm=12)
    assert run("replay", preview(**request)["token"], **request)["status"] == "completed"
    monkeypatch.setattr(simulation_runner, "solve_package_static", lambda *a, **k: pytest.fail("unexpected solve"))

    def compare():
        result = runtime.invoke_tool("cae.compare_runs", dict(project_id=pid))
        assert result["solver_calls"] == 0 and "private" not in str(result)
        return result

    base = package.parent
    assert not (base / "snapshots" / "manifest.jsonl").exists()
    log = base / "recipe_runs.jsonl"
    metadata = base / "metadata.json"
    files = (log, metadata, previous, Path(second["out_path"]))
    before = [f.read_bytes() for f in files]
    pair = compare()
    assert [f.read_bytes() for f in files] == before
    assert pair["status"] == "historical_unverified"
    geometry = pair["baseline_geometry"]
    assert geometry["status"] == "matched" and geometry["source"] == "previous_import", geometry
    assert "snapshot_id" not in geometry and geometry["member"] == "geometry/normalized.step"
    assert geometry["volume_mm3"] == 27000 and geometry["volume_change_mm3"] == 37800
    assert geometry["mass_g"] == 72.9 and "previous import" in pair["decision_markdown"]
    assert "Nominal mass change: +102.06 g." in pair["decision_markdown"]
    rows = list(map(json.loads, before[0].splitlines()))
    # Historical mass checks retain their original readings; the decision compares STEP volumes.
    draft = cae_recipe._MultiDraft.model_validate(args["draft"])
    for baseline, current in [(rows[0], rows[-1]), (rows[-1], rows[0])]:
        for event in (baseline, current):
            event["sampled_peaks"] = cae_recipe._sampled_peaks(event)
        page = cae_recipe._decision_markdown(draft, baseline, current, dict(geometry, volume_change_mm3=0), 0, [])
        assert "Nominal mass change: +0 g." in page
    rows = list(map(json.loads, before[0].splitlines()))
    rows[0]["checks"][0].update(volume_mm3=28000.0, actual=75.6)
    log.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert compare()["code"] == "inconsistent_recipe_geometry"
    log.write_bytes(before[0])

    def unverified():
        result = compare()
        assert result["status"] == "historical_unverified" and result["baseline_geometry"]["status"] == "unverified"

    project = json.loads(before[1])
    project.pop("previous_aieng_file")
    metadata.write_text(json.dumps(project))
    unverified()
    for ref in ("packages/../packages/private.aieng", "packages//private.aieng", str(previous), 42):
        metadata.write_text(json.dumps(dict(project, previous_aieng_file=ref)))
        unverified()
    metadata.write_bytes(before[1])
    alias = previous.with_name("alias.aieng")
    alias.hardlink_to(previous)
    unverified()
    alias.unlink()
    previous.write_bytes(before[3])
    unverified()
    for member in ("geometry/generated.step", "geometry/generated.step.", "geometry/Normalized.step"):
        previous.write_bytes(before[2])
        with zipfile.ZipFile(previous, "a") as archive:
            archive.writestr(member, step.read_bytes())
        unverified()


@pytest.mark.parametrize("fix,budgeted,reimport", [
    ("left", False, False), ("left", True, False),
    (dict(normal="-X", point_mm=[0, 0, -4]), False, False),
    pytest.param("left", True, True, id="generated-reimport"),
])
def test_fork_thickness_must_be_explicit_and_anchored(fork, tmp_path, monkeypatch, fix, budgeted, reimport):
    cq = pytest.importorskip("cadquery")
    args, package, revision = fork
    if budgeted:
        pytest.importorskip("gmsh")
        monkeypatch.setattr(simulation_runner, "_find_ccx", lambda: [__file__])
        args["total_solver_budget"] = 2
    args["draft"]["fix"] = fix
    if isinstance(fix, dict):
        args["draft"]["max_mass_g"] = 165

    def change(height, top=0, width=30):
        step = tmp_path / "revision.step"
        points = [(0, -30), (120, -30), (120, -10), (30, -10), (30, 10), (120, 10), (120, width), (0, width)]
        cq.Workplane("XY", origin=(0, 0, top)).polyline(points).close().extrude(-height).val().exportStep(str(step))
        revision(step)

    monkeypatch.setattr(simulation_runner, "solve_package_static", simulated_fork)
    change(5)
    with zipfile.ZipFile(package) as archive:
        original_step = archive.read("geometry/normalized.step")
    trial = run("trial", preview(**args)["token"], **args)
    assert trial["passed"] and trial["solver_calls"] == 1
    if isinstance(fix, dict):
        assert trial["checks"][0]["actual"] == 72.9
    assert run("save", trial["tested_token"], project_id=args["project_id"], solver_budget=0)["status"] == "saved"
    args.pop("draft")
    revision(FORK / "fork.step")
    if reimport:
        members = generated_members(package)
        with zipfile.ZipFile(package, "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)
    assert preview(**args)["status"] == "blocked"
    assert preview(**args, replay_thickness_mm=6)["status"] == "blocked"
    args["replay_thickness_mm"] = 12
    result = preview(**args)
    assert result["status"] == "ready", result
    load = result["revalidation"]["load_001"]
    assert (load["from_area_mm2"], load["to_area_mm2"]) == pytest.approx((100, 240))
    assert result["bindings"]["load_001"]["bbox"][1] > 0
    replay = run("replay", result["token"], **args)
    assert replay["solver_calls"] == 1 and replay["status"] == "completed"
    history = preview(project_id=args["project_id"], solver_budget=1, replay_thickness_mm=12)
    assert history["previous_replay"] == dict(status="historical_unverified", checks=replay["checks"],
                                              passed=replay["passed"])
    if budgeted:
        assert result["budget"]["remaining"] == 1
        assert replay["budget"] == dict(total_solver_budget=2, consumed=2, remaining=0)
    if isinstance(fix, dict):
        assert result["checks"][0]["actual"] == 174.96 and not result["checks"][0]["passed"]
        assert not replay["passed"] and all(c["passed"] for c in replay["checks"][1:])
    else:
        assert replay["passed"]

    def compare(**selectors):
        return runtime.invoke_tool("cae.compare_runs", dict(project_id=args["project_id"], **selectors))

    monkeypatch.setattr(simulation_runner, "solve_package_static", lambda *a, **k: pytest.fail("unexpected solve"))
    log = package.parent / "recipe_runs.jsonl"
    original = log.read_bytes()
    pair = compare()
    assert pair["status"] == "historical_unverified" and pair["solver_calls"] == 0, pair
    assert pair["matched"]["draft"] == trial["draft"]
    assert pair["baseline"]["step_sha256"] != pair["current"]["step_sha256"]
    assert pair["baseline_geometry"]["status"] == "unverified"
    assert "Baseline geometry unverified" in pair["decision_markdown"]
    page = pair["decision_markdown"]
    assert "No current validation or approval" in page and "mesh refinement" in page
    assert "force and moment balance checked for consistency" in page
    assert "original fields" in page and "strength" in page and "convergence" in page
    assert "Al6082-T6, 3.0 mm mesh target" in page
    assert "Recorded E: 70000 MPa, Poisson ratio: 0.33, density: 2700 kg/m³" in page
    assert page.count("Recorded element type: unknown. Warnings: none recorded.") == 2
    assert "simultaneously" in page and "fixed linear stiffness" in page
    assert "load_001: normal +X at (120.0, 20.0, -2.0), Uz (mm) | 55.0 N -Z | 0.12" in page
    assert "load_002: normal +X at (120.0, -20.0, -2.0), Uz (mm) | 35.0 N -Z | 0.09" in page
    assert page.count("Governing: load_002") == page.count("Multiplier: 9×") == 2
    if isinstance(fix, dict):
        assert "Fixed face: normal -X at (0.0, 0.0, -4.0)" in page
        assert "Baseline within recorded limits. Current over limit: mass. Nominal mass change withheld:" in page
        assert "Nominal mass (g) | — | 165.0 | 72.9 within limit | 174.96 **over limit**" in page
    else:
        assert "Fixed face: left" in page and "No limit | Unchecked | Unchecked" in page
        assert "Nominal mass unchecked in both revisions." in page
    for key, event in (("baseline", trial), ("current", replay)):
        assert pair[key]["step_sha256"] == event["step_sha256"]
        assert event["step_sha256"] in page
        assert pair[key]["checks"] == event["checks"]
        assert pair[key]["sampled_peaks"] == {"load_001": None, "load_002": None}
        assert page.count("| unavailable | unavailable |") == 2
        equilibrium = pair[key]["equilibrium"]
        assert equilibrium["reaction_n"] == [0, 0, 90]
        assert equilibrium["nodal_balance"]["applied_moment_n_mm"] == [-400, 10800, 0]
    assert log.read_bytes() == original
    if reimport or isinstance(fix, dict):
        step = tmp_path / "rollback.step"
        step.write_bytes(original_step)
        check_rollback(package, revision, step, trial, replay, compare, args["project_id"])
    if reimport:
        inspect = dict(project_id=args["project_id"], solver_budget=0, replay_thickness_mm=12)
        expected = preview(**inspect)
        assert expected.pop("binding_scope") == replay["binding_scope"]
        assert expected["previous_replay"] == history["previous_replay"]
        assert expected["status"] == "inspection_only" and "token" not in expected and "passed" not in expected
        snapshots = package.parent / "snapshots"
        snapshots.mkdir(exist_ok=True)
        (snapshots / "snap_0001.aieng").write_bytes(package.read_bytes())
        revision(FORK / "fork.step")
        imported = package.read_bytes()
        assert "previous_replay" not in preview(**inspect)  # No indexed generated inputs yet.
        (snapshots / "manifest.jsonl").write_text('{"snapshot_id":"snap_0001"}\n')
        assert preview(**inspect) == expected
        assert compare() == pair and "not live" in pair["face_id_scope"]
        assert package.read_bytes() == imported and log.read_bytes() == original
        for edit in (
            lambda e: e.update(binding_scope="live"),
            lambda e: e.update(token="a" * 64),
            lambda e: e.update(step_sha256=trial["step_sha256"]),
            lambda e: e["properties"].update(density_kg_m3=1),
            lambda e: e["bindings"]["load_001"].update(id="wrong"),
            lambda e: e["checks"][0].update(actual=0),
        ):
            rows = list(map(json.loads, original.splitlines()))
            edit(rows[-1])
            log.write_text("".join(json.dumps(row) + "\n" for row in rows))
            assert "previous_replay" not in preview(**inspect)
            assert compare()["code"] == "not_enough_runs"
        return
    if budgeted:
        first, save, final = map(json.loads, original.splitlines())
        blocked = dict(result, action="replay", status="blocked", message="private", intervention="private",
                       mesh_accuracy={"jacobian": {"inverted_element_count": 1}}, warnings=["private"],
                       evidence=dict(solver_calls=0, budget=result["budget"], reaction_n=None, deck_verified=False))

        def attempts(*events):
            log.write_text("".join(json.dumps(row) + "\n" for row in (first, save, *events, final)))
            return compare()

        for count in (1, 2):
            recovered = attempts(*([blocked] * count))
            assert recovered["baseline"] == pair["baseline"] and recovered["current"] == pair["current"]
            assert recovered["solver_calls"] == 0 and "private" not in json.dumps(recovered)
            assert f"blocked before solver launch: {count}." in recovered["decision_markdown"]
        for mutation in (
            dict(action="trial"), dict(status="completed"), dict(token="wrong"), dict(intervention="other"),
            dict(step_sha256=first["step_sha256"]), dict(draft=first["draft"] | {"mesh_size_mm": 4}),
            dict(bindings={}), dict(revalidation={}), dict(replay_thickness_mm=10),
            dict(tools=dict(result["tools"], gmsh="other")), dict(solver_calls=False),
            dict(budget=dict(result["budget"], consumed=True)), dict(checks=final["checks"]),
            *(dict(evidence=dict(blocked["evidence"], **extra)) for extra in (
                dict(solver_calls=1), dict(deck_verified=True), dict(run_id="a" * 32),
                dict(failure_kind="solver_reported_error"), dict(reaction_n=[0, 0, 0]),
                dict(loads={}), dict(nodal_balance={}), dict(budget=final["budget"]),
            )),
        ):
            assert attempts(dict(blocked, **mutation), blocked)["code"] == "not_enough_runs", mutation
        log.write_bytes(original)

        def refined(path, recipe_intent, **options):
            if options["mesh_size_mm"] == 2:
                recipe_intent["reserve_multi"]([__file__])
                return dict(status="error", error="private failure", solver_executed=True)
            output = simulated_fork(path, recipe_intent, **options)
            samples = recipe_intent["evidence"]["loads"]
            for sample in samples.values():
                sample["deck_sha256"] = "1" * 64
            samples["load_001"]["sampled_max"] = 0.13
            return output

        request = dict(project_id=args["project_id"], solver_budget=1, total_solver_budget=3,
                       draft=dict(trial["draft"], mesh_size_mm=1.5))
        with monkeypatch.context() as patch:
            patch.setattr(simulation_runner, "solve_package_static", refined)
            later = run("trial", preview(**request)["token"], **request)
        assert later["status"] == "completed" and not later["passed"]
        recovered = compare()
        assert recovered["status"] == "historical_unverified", recovered
        assert recovered["baseline"] == pair["baseline"] and recovered["current"] == pair["current"]
        page = recovered["decision_markdown"]
        assert "Later mesh" in page and "1.5 mm" in page and "verdict changed" in page
        assert "exceeded a limit" in page.split("Recorded nominal loads")[0]
        assert "load_001" in page and "0.13 **over limit**" in page and "not convergence or approval" in page
        assert recovered["solver_calls"] == 0
        assert page.split("Recorded nominal loads", 1)[1].startswith(pair["decision_markdown"].split("Recorded nominal loads", 1)[1])
        request.update(total_solver_budget=4, draft=dict(trial["draft"], mesh_size_mm=2))
        with monkeypatch.context() as patch:
            patch.setattr(simulation_runner, "solve_package_static", refined)
            assert run("trial", preview(**request)["token"], **request)["status"] == "blocked"
        recorded = log.read_bytes()
        page = compare()["decision_markdown"]
        assert "returned no result" in page.split("Recorded nominal loads")[0]
        assert "failed after launch" in page and "private" not in page and "verdict changed" in page
        assert log.read_bytes() == recorded
        for edit in (
            lambda rows: rows[0]["evidence"].update(run_id="a" * 32),
            lambda rows: rows[2]["evidence"].update(run_id="b" * 32),
            lambda rows: rows[3].update(token=rows[2]["token"]),
            lambda rows: rows[3]["draft"].update(max_mass_g=200),
            lambda rows: rows[3]["tools"].update(gmsh="other"),
            lambda rows: rows[3]["evidence"].update(run_id="c" * 32),
            lambda rows: [sample.update(deck_sha256="0" * 64) for sample in rows[3]["evidence"]["loads"].values()],
            lambda rows: rows[4]["evidence"]["budget"].update(consumed=3),
            lambda rows: rows.insert(3, rows[1]),
            lambda rows: rows.pop(),
        ):
            rows = list(map(json.loads, recorded.splitlines()))
            edit(rows)
            log.write_text("".join(json.dumps(row) + "\n" for row in rows))
            assert compare()["code"] == "not_enough_runs"
        log.write_bytes(original)
    if budgeted or isinstance(fix, dict):
        snapshots = package.parent / "snapshots"
        snapshots.mkdir(exist_ok=True)
        manifest = snapshots / "manifest.jsonl"
        with zipfile.ZipFile(snapshots / "snap_0002.aieng", "w") as archive:
            archive.writestr("geometry/source.step", original_step)
            archive.writestr("geometry/normalized.step", original_step)
            archive.writestr("geometry/generated.step", (FORK / "fork.step").read_bytes())
        manifest.write_text('{"snapshot_id":"snap_0002"}\n')
        with monkeypatch.context() as patch:
            patch.setattr(cae_recipe, "_solid_volume", lambda step: pytest.fail("unrelated STEP parsed"))
            assert compare()["baseline_geometry"]["status"] == "unverified"
        with zipfile.ZipFile(snapshots / "snap_0001.aieng", "w") as archive:
            if budgeted:
                archive.writestr("geometry/source.step", (FORK / "fork.step").read_bytes())
                archive.writestr("geometry/generated.step", original_step)
            else:
                archive.writestr("geometry/source.step", original_step)
                archive.writestr("geometry/normalized.step", original_step)
        assert compare()["baseline_geometry"]["status"] == "unverified"
        manifest.write_text('{"snapshot_id":"snap_0001"}\n{"snapshot_id":"snap_0002"}\n')
        matched = compare()
        geometry = matched["baseline_geometry"]
        assert matched["status"] == "historical_unverified" and matched["solver_calls"] == 0
        assert geometry["status"] == "matched" and geometry["snapshot_id"] == "snap_0001"
        assert geometry["member"] == ("geometry/generated.step" if budgeted else "geometry/normalized.step")
        assert geometry["volume_mm3"] == 27000 and geometry["volume_change_mm3"] == 37800
        assert "+37800.0 mm³" in matched["decision_markdown"]
        if budgeted:
            assert "mass_g" not in geometry
        else:
            assert geometry["mass_g"] == 72.9
            rows = list(map(json.loads, original.splitlines()))
            rows[0]["checks"][0].update(volume_mm3=28000.0, actual=75.6)
            log.write_text("".join(json.dumps(row) + "\n" for row in rows))
            error = compare()
            assert error["code"] == "inconsistent_recipe_geometry" and error["solver_calls"] == 0
            assert "snap_0001" in error["message"] and "decision_markdown" not in error
            log.write_bytes(original)
    if fix == "left" and not budgeted:
        def counted_history():
            log.write_text("".join(json.dumps(row) + "\n" for row in rows))
            return compare()

        rows = list(map(json.loads, original.splitlines()))
        for index, z in ((0, -5), (2, -12)):
            samples = rows[index]["evidence"]["loads"]
            samples["load_001"].update(node=11, sampled_location_mm=[120, 25.5, z])
            samples["load_002"].update(node=22, sampled_location_mm=[120, -30, z])
        located = counted_history()
        for side, z in (("baseline", -5), ("current", -12)):
            assert located[side]["checks"] == pair[side]["checks"]
            assert located[side]["sampled_peaks"] == {
                "load_001": dict(node=11, sampled_location_mm=[120, 25.5, z]),
                "load_002": dict(node=22, sampled_location_mm=[120, -30, z]),
            }
        report = located["decision_markdown"]
        assert "| node 11 at (120, 25.5, -5) | node 11 at (120, 25.5, -12) |" in report
        assert "| node 22 at (120, -30, -5) | node 22 at (120, -30, -12) |" in report
        trial_loads = rows[0]["evidence"]["loads"]
        good = trial_loads["load_001"]
        for invalid in (
            *(dict(node=n) for n in (False, 0, -1, 11.0, "11", None)),
            *(dict(sampled_location_mm=p) for p in (None, [120, 20], [120, 20, False], [120, "20", -5],
                                                   [120, -20, -5], [120, 20, -12])),
        ):
            trial_loads["load_001"] = dict(good, **invalid)
            partial = counted_history()
            assert partial["baseline"]["sampled_peaks"] == dict(located["baseline"]["sampled_peaks"], load_001=None)
            assert "| unavailable | node 11 at (120, 25.5, -12) |" in partial["decision_markdown"]
        trial_loads["load_001"] = dict(good, node=22)
        conflict = counted_history()
        assert conflict["baseline"]["sampled_peaks"] == {"load_001": None, "load_002": None}
        assert conflict["current"] == located["current"]

        rows = list(map(json.loads, original.splitlines()))
        rows[0]["mesh_accuracy"]["element_type"] = "C3D10"
        rows[0]["warnings"] = [
            "The mesh records no geometry revision, so whether it was built for the current geometry cannot be checked.",
            *(f"Load 'secret' target_feature 'face_{i}' has no CAE mapping; falling back to parsed loads."
              for i in range(2)),
            "BC 'secret' target_feature 'base' has no CAE mapping; falling back to parsed boundary conditions.",
        ]
        rows[2]["mesh_accuracy"]["element_type"] = "[secret](file:///private)"
        rows[2]["warnings"] = [
            "Renaming setup material 'secret' to 'X' so it matches the *SOLID SECTION reference in the source deck.",
            "[secret](file:///private)", {"detail": "secret"},
        ]
        report = counted_history()["decision_markdown"]
        assert "secret" not in report and "private" not in report
        baseline, current = [line for line in report.splitlines() if "STEP SHA-256" in line]
        assert "C3D10. Warnings: mesh revision missing (1), load mapping fallback (2), BC mapping fallback (1)." in baseline
        assert "unknown. Warnings: material rename (1), unclassified (2)." in current
        rows[2]["warnings"] = None
        assert "Warnings: unknown (invalid record)" in counted_history()["decision_markdown"]

        rows = list(map(json.loads, original.splitlines()))
        for event, count in ((rows[0], 5066), (rows[2], 4805)):
            event["mesh_accuracy"]["jacobian"] = dict(element_count=count)
            for sample in event["evidence"]["loads"].values():
                sample["element_count"] = count
        assert counted_history()["decision_markdown"] == page
        mesh = rows[2]["mesh_accuracy"]
        final = dict(element_count=4805, inverted_element_count=0, min_scaled_jacobian=0.04)
        retry = dict(final, status="positive", initial_min_scaled_jacobian=-0.01,
                     initial_inverted_element_count=1, initial_element_count=4700)
        repaired = dict(final, curvature_retry={"status": "inverted"}, netgen_retry=retry)
        mesh["jacobian"] = repaired
        assert counted_history()["decision_markdown"] == page
        assert preview(**args)["previous_replay"]["passed"]
        for invalid in (
            *(dict(inverted_element_count=v) for v in (1, -1, False, 0.0, None)),
            *(dict(min_scaled_jacobian=v) for v in (0, -0.01, True, "1", None, float("inf"), float("nan"))),
            dict(curvature_retry={"status": "inverted"}), dict(netgen_retry=None),
            *(dict(netgen_retry={k: v for k, v in retry.items() if k != missing})
              for missing in ("status", "element_count", "inverted_element_count", "min_scaled_jacobian")),
            *(dict(netgen_retry=dict(retry, **change)) for change in (
                dict(status="failed"), dict(status="inverted"), dict(inverted_element_count=1),
                dict(min_scaled_jacobian=0), dict(min_scaled_jacobian=0.05), dict(element_count=4700),
            )),
        ):
            mesh["jacobian"] = dict(final, **invalid)
            error = counted_history()
            assert error.get("code") == "inconsistent_recipe_mesh" and "decision_markdown" not in error, invalid
        assert "previous_replay" not in preview(**args)
        mesh["jacobian"] = repaired
        replay_loads = rows[2]["evidence"]["loads"]
        for sample in replay_loads.values():
            sample["element_count"] = 5066
        mismatch = counted_history()
        assert mismatch["code"] == "inconsistent_recipe_mesh" and "replay" in mismatch["message"]
        assert "previous_replay" not in preview(**args)
        del rows[2]["mesh_accuracy"]["jacobian"]
        assert counted_history()["decision_markdown"] == page
        for count in (4805, True, 5066.0, None, 0, 30001):
            replay_loads["load_002"]["element_count"] = count
            error = counted_history()
            assert error.get("code") == "inconsistent_recipe_mesh" and "decision_markdown" not in error, count

        def review(baseline, current):
            rows = list(map(json.loads, original.splitlines()))
            for event, readings in zip((rows[0], rows[2]), (baseline, current)):
                event["warnings"] = ["[secret](file:///private)"]
                for check, value in zip(event["checks"], readings, strict=True):
                    event["evidence"]["loads"][check["target"]]["sampled_max"] = value
                    check.update(actual=value, passed=value <= check["limit"])
                event["passed"] = all(c["passed"] for c in event["checks"])
            log.write_text("".join(json.dumps(row) + "\n" for row in rows))
            page = compare()["decision_markdown"]
            assert "secret" not in page and "private" not in page
            return page

        page = review((0.12, 0.09), (0, 0))
        assert "Baseline: Governing: load_001, load_002 at 100% utilization. Multiplier: 1×" in page
        assert "Current: All readings zero" in page and "unbounded by these readings alone" in page
        page = review((0.1, 0.09), (0.12000000000000001, 0))
        assert "Baseline: Governing: load_002" in page
        assert "0.1 within limit | 0.12000000000000001 **over limit**" in page
        assert "Current: Governing: load_001 at >100% utilization. Multiplier: ≈0.999999×" in page
        page = review((0, 5e-324), (0.24, 0.18))
        assert "Current over limit: load_001, load_002." in page
        assert "E+322×" in page and "unbounded" not in page
        assert "Current: Governing: load_001, load_002 at 200% utilization. Multiplier: 0.5×" in page
        for side, edit in (
            (2, lambda e: e.update(reaction_n=[0, 0, 0])),
            (2, lambda e: e.update(reaction_n=[0, 0, 0], residual_n=90, balance_tolerance_n=100)),
            (0, lambda e: e.update(residual_n=0.0001)),
            (0, lambda e: e.pop("reaction_n")),
            (2, lambda e: e.update(resultant_n=[0, 0, -89], reaction_n=[0, 0, 89])),
            (0, lambda e: e["nodal_balance"].update(applied_n=[0, 0, -89], reaction_n=[0, 0, 89],
                                                    supports_n={"BC_001": [0, 0, 89]})),
            (2, lambda e: e["nodal_balance"].update(applied_n=[0, False, -90])),
            (2, lambda e: e["nodal_balance"].update(supports_n={"BC_001": [0, 0, 0]})),
            (2, lambda e: e["nodal_balance"].update(residual_n=0.01)),
            (2, lambda e: e["nodal_balance"].update(reaction_n=[0, 0, 0], residual_n=90,
                                                    supports_n={"BC_001": [0, 0, 0]}, tolerance_n=100)),
            (0, lambda e: e["nodal_balance"].update(moment_residual_n_mm=1)),
            (2, lambda e: e["nodal_balance"].update(moment_origin_mm=[120, 0, 0])),
            (2, lambda e: e["nodal_balance"].update(reaction_moment_n_mm=[400, 0, 0],
                                                    moment_residual_n_mm=10800)),
        ):
            rows = list(map(json.loads, original.splitlines()))
            edit(rows[side]["evidence"])
            log.write_text("".join(json.dumps(row) + "\n" for row in rows))
            error = compare()
            assert "decision_markdown" not in error
            assert error["status"] == "error" and "current" not in error, rows[side]["evidence"]
            assert error["code"] == "inconsistent_recipe_balance"
            assert rows[side]["action"] in error["message"]
            if side == 2:
                assert "previous_replay" not in preview(**args)
        # The independently supported allowance is ~10.92 N mm, not the
        # whole recorded 11 N mm. More would require missing nodal terms.
        for residual, tolerance in ((10.875, 11), (10.9375, 11), (10800, 20000)):
            rows = list(map(json.loads, original.splitlines()))
            rows[2]["evidence"]["nodal_balance"].update(
                reaction_moment_n_mm=[400, -10800 + residual, 0],
                moment_residual_n_mm=residual, moment_tolerance_n_mm=tolerance)
            log.write_text("".join(json.dumps(row) + "\n" for row in rows))
            result = compare()
            if residual == 10.875:
                assert result["status"] == "historical_unverified" and result["current"]["passed"]
            else:
                assert result["code"] == "insufficient_recipe_balance" and "current" not in result
                assert "insufficient historical evidence" in result["message"]
                assert "previous_replay" not in preview(**args)
        log.write_bytes(original)
    if isinstance(fix, dict):
        for selector in (dict(package_path=str(package)), dict(baseline_run="run_001"),
                         dict(currentRun="run_002"), dict(load_case_id="static")):
            assert compare(**selector)["status"] == "error"
        for edit in (
            lambda rows: rows[0]["draft"]["loads"][0].update(force_n=10),
            lambda rows: rows[0]["checks"][0].update(actual=0),
            lambda rows: rows[0]["evidence"]["loads"].pop("load_002"),
            lambda rows: rows[0].update(step_sha256=replay["step_sha256"]),
            lambda rows: rows[2].update(token="wrong"),
            lambda rows: rows[2]["evidence"]["loads"]["load_001"].update(sampled_max=True),
            lambda rows: rows.append(dict(action="replay", status="blocked")),
            lambda rows: rows.insert(2, dict(action="replay", status="blocked")),
        ):
            rows = list(map(json.loads, original.splitlines()))
            edit(rows)
            log.write_text("".join(json.dumps(row) + "\n" for row in rows))
            assert compare()["code"] == "not_enough_runs"
        log.write_bytes(original)
        stale = tmp_path / "same_shape.step"
        stale.write_bytes((FORK / "fork.step").read_bytes() + b" ")
        revision(stale)
        assert compare()["code"] == "not_enough_runs"
    change(12, top=1)
    assert compare()["code"] == "not_enough_runs"
    assert preview(**args)["status"] == "blocked"
    change(12, width=31)
    assert preview(**args)["status"] == "blocked"


@pytest.mark.parametrize("budgeted", [False, True])
def test_fork_verifies_both_loads_before_single_launch(fork, monkeypatch, budgeted):
    pytest.importorskip("gmsh")
    args, package, _ = fork
    calls = []

    def stop(command, **kwargs):
        calls.append(command)
        raise OSError("simulated failure")

    monkeypatch.setattr(simulation_runner, "_find_ccx", lambda: [__file__])
    monkeypatch.setattr(simulation_runner, "_run_calculix", RUN_CALCULIX)
    monkeypatch.setattr(simulation_runner.subprocess, "run", stop)
    args["draft"]["loads"][1]["direction"] = "+Y"
    plain = preview(**args)["token"]
    request = dict(args, total_solver_budget=2) if budgeted else args
    token = preview(**request)["token"]
    if budgeted:
        assert not list(package.parent.glob("multi_load_attempt_*"))
        assert "Preview changed" in run("trial", token, **args, total_solver_budget=3)["message"]
        monkeypatch.setattr(simulation_runner, "_find_ccx", lambda: [__file__, "changed"])
        assert "Preview changed" in run("trial", token, **request)["message"]
        commands = iter([[__file__], [__file__, "changed"]])
        monkeypatch.setattr(simulation_runner, "_find_ccx", lambda: next(commands))
        refused = run("trial", token, **request)
        assert "tools changed" in refused["message"], refused
        assert refused["budget"]["consumed"] == refused["solver_calls"] == len(calls) == 0
        monkeypatch.setattr(simulation_runner, "_find_ccx", lambda: [__file__])
    trial = run("trial", token, **request)
    assert trial["status"] == "blocked" and trial["solver_calls"] == len(calls) == 1, trial
    assert "simulated failure" in trial["message"]
    assert trial["evidence"]["deck_verified"] and "tested_token" not in trial
    assert trial["evidence"]["resultant_n"] == pytest.approx([0, 35, -55])
    inspection = preview(**dict(args, solver_budget=0))
    assert inspection["project_multi_load_slots_consumed"] == (1 if budgeted else 0)
    assert inspection["solver_calls"] == 0 and "token" not in inspection
    if budgeted:
        assert trial["budget"] == dict(total_solver_budget=2, consumed=1, remaining=1)
        assert "Preview changed" in run("trial", token, **request)["message"]
        assert "total_solver_budget" in run("trial", plain, **args)["message"]
        args["draft"]["loads"][0]["force_n"] = 56
        assert "total_solver_budget" in run("trial", preview(**args)["token"], **args)["message"]
        assert preview(**request)["budget"] == trial["budget"]
        assert len(calls) == 1
    else:
        assert preview(**args, total_solver_budget=1)["budget"]["consumed"] == 0


def test_press_fixture_and_invalid_inputs_stop_before_compute(recipe):
    args, package, _, _ = recipe
    draft = args["draft"]
    metrics = ["loaded_face_vertical_displacement_mm", "near_load_pad_stress_mpa"]
    unsupported = dict(draft, targeted_refinement="load pad", checks=[dict(metric=m, limit=1) for m in metrics])
    out = preview(**{**args, "draft": unsupported})
    assert out["status"] == "blocked"
    assert all(name in str(out["errors"]) for name in metrics + ["targeted_refinement"])
    assert "budget exhausted" in preview(**{**args, "solver_budget": 0})["message"]
    for bad in ({"force_n": "100"}, {"mesh_size_mm": float("nan")}, {"code": "anything"},
                {"checks": [{"limit": 1}, draft["checks"][1]]}):
        assert preview(**{**args, "draft": {**draft, **bad}})["status"] == "blocked"
    draft["checks"][0]["limit"] = 145
    assert preview(**args)["checks"] == [dict(metric="fix_area_mm2", limit=145, actual=144, passed=False)]
    assert not (package.parent / "tested_recipe.json").exists()


def test_trial_save_revalidate_and_replay(recipe, monkeypatch):
    args, package, topology, revision = recipe
    initial = {p: p.read_bytes() for p in package.parent.iterdir() if p.is_file()}
    assert runtime._REGISTRY["cae.preview_recipe"]["read_only"]
    assert runtime._REGISTRY["cae.run_recipe"]["requires_approval"]
    token = preview(**args)["token"]
    assert initial == {p: p.read_bytes() for p in package.parent.iterdir() if p.is_file()}
    calls = []

    def solve(path, **kw):
        assert path != package and not kw["allow_crash_retry"]
        with zipfile.ZipFile(path) as z:
            assert "results/old.json" not in z.namelist()
            assert "simulation/cae_imports/parsed_loads.json" in z.namelist()
            calls.append(z.read("geometry/generated.step").split()[0])
        return {"solver_executed": True, "status": "success", "mesh_accuracy": {"band": "reliable"},
                "metrics": {"max_displacement": 0.1 * len(calls)}}

    monkeypatch.setattr(simulation_runner, "solve_package_static", solve)
    trial = run("trial", token, **args)
    assert trial["passed"] and package.read_bytes() == initial[package]
    assert run("save", trial["tested_token"], project_id=args["project_id"], solver_budget=0)["status"] == "saved"
    args.pop("draft")
    unchanged = preview(**args)["revalidation"]
    assert unchanged["fix"]["from"] == unchanged["fix"]["to"] == "clamp"
    assert unchanged["load"]["axial_shift_mm"] == 0
    topology["entities"][1]["id"] = "new_fix"
    topology["entities"][2]["id"] = "new_load"
    revision(50)
    assert "Preview changed" in run("replay", token, **args)["message"]
    token = preview(**args)["token"]
    replay = run("replay", token, **args)
    assert not replay["passed"] and replay["checks"][-1]["actual"] == 0.2
    rebound = replay["revalidation"]["load"]
    assert (rebound["from"], rebound["to"], rebound["axial_shift_mm"]) == ("tip", "new_load", 10)
    assert "boundary" in rebound["reason"]
    monkeypatch.setattr(simulation_runner, "check_simulation_tools", lambda: {"ready": False, "missing": ["ccx"]})
    assert "ccx" in run("replay", token, **args)["message"]
    topology["entities"][1]["edge_ids"] = ["new"]
    revision(60)
    assert "Topology" in run("replay", token, **args)["message"]
    assert calls == [b"40", b"50"]


@pytest.fixture
def approved(recipe, monkeypatch):
    args, package, topology, revision = recipe
    with monkeypatch.context() as m:
        m.setattr(simulation_runner, "solve_package_static", lambda *a, **k: {
            "solver_executed": True, "status": "success", "mesh_accuracy": {"band": "reliable"},
            "metrics": {"max_displacement": 0.02}})
        token = preview(**args)["token"]
        trial = run("trial", token, **args)
        saved = run("save", trial["tested_token"], project_id=args["project_id"], solver_budget=0)
        assert saved["status"] == "saved"
    args.pop("draft")
    return args, package, topology["entities"], revision


@pytest.mark.parametrize(("change", "affected"), [
    ("split", "load"), ("equal", "load"), ("reversed", "fix"), ("missing", "fix"),
    ("units", "units"), ("moved", "load"), ("boundary", "fix"), ("interior", "load"),
])
def test_changed_region_blocks_before_solve(approved, change, affected):
    args, package, entities, revision = approved
    token = preview(**args)["token"]
    _, fix, load, rim, _ = entities
    if change == "split":
        load["area"] = 100
        entities.append(dict(load, id="split", area=44))
    elif change == "equal":
        entities.append(dict(load, id="replacement"))
    elif change == "reversed":
        fix["normal"] = [1, 0, 0]
    elif change == "missing":
        entities.remove(fix)
    elif change == "moved":
        load["bounding_box"][1] += 2
        load["bounding_box"][4] += 2
    elif change == "boundary":
        rim["bounding_box"][1] += 2
    elif change == "interior":
        for i in (2, 4):
            entities[i]["bounding_box"] = [36, 0, 0, 36, 12, 12]
    revision(None, "$" if change == "units" else ".MILLI.")
    out = run("replay", token, **args)
    assert out["status"] == "blocked" and affected in out["message"], out
    event = json.loads((package.parent / "recipe_runs.jsonl").read_text().splitlines()[-1])
    assert event["intervention"] == out["message"]
    assert event["solver_calls"] == out["solver_calls"] == 0


def test_midpoint_anchor_not_rigid_translation(approved):
    args, _, entities, revision = approved
    entities[0]["bounding_box"] = [-5, 0, 0, 45, 12, 12]
    for face, edge, x in ((1, 3, -5), (2, 4, 45)):
        for i in (face, edge):
            entities[i]["bounding_box"] = [x, 0, 0, x, 12, 12]
    revision(None)
    result = preview(**args)
    assert result["revalidation"]["fix"]["axial_shift_mm"] == -5
    entities[0]["bounding_box"][0] = 5
    for i in (1, 3):
        entities[i]["bounding_box"] = [5, 0, 0, 5, 12, 12]
    revision(None)
    assert "anchored" in run("replay", result["token"], **args)["message"]


def test_v1_and_changed_approval_need_new_trial(approved):
    args, package, _, _ = approved
    path = package.parent / "static_recipe.json"
    saved = json.loads(path.read_bytes())
    for changed in ({"version": 1, "draft": saved["draft"]},
                    {**saved, "draft": dict(saved["draft"], direction="+Z")}):
        path.write_text(json.dumps(changed))
        out = preview(**args)
        assert out["status"] == "blocked" and "fresh trial and save" in out["message"]
        assert json.loads(path.read_bytes()) == changed
