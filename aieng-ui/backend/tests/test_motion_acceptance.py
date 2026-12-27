import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from aieng.package import create_package
from app.cad_acceptance import MEMBER, inspect_acceptance, save_acceptance
from app.cad_generation import _replace_member, _validation_ids, _validation_model, validate_targets
from app.project_io import default_project, save_project


MOTION = {
    "axis_origin_mm": [1, 0, 0], "axis_direction": [0, -2, 0], "travel_deg": -360,
    "moving_body_ids": ["arm"], "fixed_body_ids": ["base", "pin"],
    "clearance_body_ids": ["base"], "min_clearance_mm": 0,
}


def _project(root, *extra, step=False, count=3):
    settings = SimpleNamespace(projects_root=root)
    project = save_project(settings, dict(default_project("hinge"), aieng_file="hinge.aieng"))
    active = root / project["id"] / project["aieng_file"]
    create_package("hinge", active)
    entities = [
        {"type": "solid", "id": "hinge", "assembly": True},
        {"type": "solid", "id": "arm", "name": "Lever"},
        {"type": "solid", "id": "base"}, {"type": "solid", "id": "pin"},
        {"type": "face", "id": "face_001"}, {"type": "face", "id": "face_002"}, *extra,
    ]
    for entity in entities:
        entity["bounding_box"] = [0, 0, 0, 1, 1, 1]
        if entity["type"] == "face":
            entity.update(surface_type="plane", area=1, normal=[0, 0, 1])
    targets = [{"kind": "part_count", "count": count}]
    with ZipFile(active, "a") as archive:
        if step:
            archive.writestr("geometry/generated.step", b"fixture")
        archive.writestr("geometry/topology_map.json", json.dumps({"format_version": "0.1.0", "entities": entities}))
        _, key = _validation_ids(*_validation_model(archive), targets)
    return settings, active, dict(project_id=project["id"], targets=targets, expected_acceptance_id=key)


def test_motion_integrity(tmp_path):
    settings, active, args = _project(tmp_path)
    saved = save_acceptance(settings, dict(args, motion_criteria=MOTION))
    key = args["expected_acceptance_id"]
    identity = {"motion_criteria": MOTION, "acceptance_id": key}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert saved["acceptance_id"] == key and saved["motion_id"] == digest
    record = dict(identity, version=3, targets=args["targets"], motion_id=digest)
    active.write_bytes(Path(saved["path"]).read_bytes())
    with ZipFile(active) as archive:
        assert json.loads(archive.read(MEMBER)) == record
    checks = inspect_acceptance(active)
    assert checks["status"] == "unverified" and checks["motion_criteria"] == MOTION
    assert checks["motion_id"] == digest and "starting pose only" in checks["guidance"]
    assert "expected_motion_id" in checks["guidance"]
    for bad in (
        dict(record, motion_criteria=dict(MOTION, travel_deg=90)), dict(record, motion_id="0" * 64),
        dict(record, version=1), dict(record, version=2),
        *({k: v for k, v in record.items() if k != field} for field in ("motion_id", "motion_criteria")),
    ):
        _replace_member(active, MEMBER, json.dumps(bad).encode())
        invalid = inspect_acceptance(active)
        assert invalid["status"] == "invalid" and "motion_criteria" not in invalid
        update = dict(args, replace_existing=True, motion_criteria=MOTION)
        assert save_acceptance(settings, update)["code"] == "invalid_previous_acceptance"


def test_motion_replacement_with_static(tmp_path):
    settings, active, args = _project(tmp_path)
    static = {
        "max_mass_g": 200,
        "isotropic_material": {"youngs_modulus_mpa": 69000, "poisson_ratio": 0.33, "density_kg_m3": 2700},
        "fully_fixed_faces": ["face_001"], "load_cases_n": [{"face_002": [0, 0, -60]}],
        "gravity": False, "loaded_whole_face_max_abs": {"component": "Uz", "limit_mm": 0.1},
        "target_mesh_sizes_mm": [4, 2], "max_relative_change": 0.05, "require_force_and_moment_balance": True,
    }
    original = dict(args, motion_criteria=MOTION, static_criteria=static)
    saved = save_acceptance(settings, original)
    active.write_bytes(Path(saved["path"]).read_bytes())
    assert save_acceptance(settings, original)["code"] == "acceptance_already_present"
    update = dict(args, replace_existing=True)
    assert save_acceptance(settings, dict(update, static_criteria=static))["code"] == "motion_criteria_required"
    assert save_acceptance(settings, dict(update, motion_criteria=MOTION))["code"] == "static_criteria_required"
    revised = dict(MOTION, travel_deg=360)
    copy = save_acceptance(settings, dict(update, motion_criteria=revised, static_criteria=static))
    checks = inspect_acceptance(Path(copy["path"]))
    assert checks["motion_criteria"] == revised and checks["static_criteria"] == static
    assert checks["motion_id"] != saved["motion_id"] and checks["acceptance_id"] == saved["acceptance_id"]
    assert inspect_acceptance(active)["motion_criteria"] == MOTION


def test_invalid_motion(tmp_path):
    settings, active, args = _project(tmp_path)
    for bad in (
        dict(extra=True), dict(axis_direction=[0, 0, 0]), dict(axis_direction=[1, 0]),
        dict(axis_origin_mm=[0, False, 0]), dict(axis_direction=[1, float("inf"), 0]),
        dict(min_clearance_mm=float("nan")), dict(min_clearance_mm=-1),
        *(dict(travel_deg=x) for x in (0, 361, -361, True, "90", float("nan"))),
        dict(moving_body_ids=["arm", "pin"]), dict(clearance_body_ids=["arm"]),
        dict(moving_body_ids=[]), dict(fixed_body_ids=[]), dict(clearance_body_ids=[]),
        dict(moving_body_ids=["arm", "arm"]), dict(fixed_body_ids=["base", "pin", "pin"]),
        dict(clearance_body_ids=["base", "base"]),
    ):
        result = save_acceptance(settings, dict(args, motion_criteria=dict(MOTION, **bad)))
        assert result["code"] == "invalid_acceptance", bad
    for field in MOTION:
        partial = {k: v for k, v in MOTION.items() if k != field}
        assert save_acceptance(settings, dict(args, motion_criteria=partial))["code"] == "invalid_acceptance"
    for fixed in (["base"], *[["base", "pin", ref] for ref in ("hinge", "face_001", "unknown", "Lever")]):
        result = save_acceptance(settings, dict(args, motion_criteria=dict(MOTION, fixed_body_ids=fixed)))
        assert result["code"] == "acceptance_mismatch", fixed
    assert not (active.parent / "exports").exists()


@pytest.mark.parametrize("kind", ["solid", "face"])
def test_ambiguous_leaf_id(tmp_path, kind):
    _, active, args = _project(tmp_path, {"type": kind, "id": "arm"})
    identity = {"motion_criteria": MOTION, "acceptance_id": args["expected_acceptance_id"]}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with ZipFile(active, "a") as archive:
        archive.writestr(MEMBER, json.dumps(dict(identity, version=3, targets=args["targets"], motion_id=digest)))
    assert inspect_acceptance(active)["status"] == "invalid"


def _replay(tmp_path, **kwargs):
    settings, active, args = _project(tmp_path, **kwargs)
    saved = save_acceptance(settings, dict(args, motion_criteria=MOTION))
    active.write_bytes(Path(saved["path"]).read_bytes())
    return settings, active, dict(args, expected_motion_id=saved["motion_id"])


def test_motion_requires_matching_saved_inputs(tmp_path, monkeypatch):
    settings, active, args = _replay(tmp_path, step=True)
    monkeypatch.setattr("app.brep_geometry_checks.run_brep_checks", lambda *a, **kw: pytest.fail("unexpected worker"))
    for bad in (
        dict(args, expected_motion_id=None), dict(args, expected_motion_id="0" * 64),
        dict(args, expected_acceptance_id="0" * 64), dict(args, targets=[{"kind": "part_count", "count": 5}]),
        *({k: v for k, v in args.items() if k != field} for field in ("targets", "expected_acceptance_id")),
    ):
        assert validate_targets(settings, args["project_id"], bad)["status"] == "error"
    _replace_member(active, "geometry/generated.step", b"edited")
    assert validate_targets(settings, args["project_id"], args)["status"] == "error"
    _replace_member(active, "geometry/generated.step", b"fixture")
    with ZipFile(active) as archive:
        record = json.loads(archive.read(MEMBER))
    record["motion_criteria"]["travel_deg"] = 90
    _replace_member(active, MEMBER, json.dumps(record).encode())
    assert validate_targets(settings, args["project_id"], args)["status"] == "error"


def test_preview_requires_reviewed_inputs(tmp_path, monkeypatch):
    settings, active, args = _project(tmp_path, step=True, count=4)
    pid = args["project_id"]
    targets = [*args["targets"], {"kind": "named_part_present", "part": "Lever"}]
    (active.parent / "cad_brief.json").write_text(json.dumps({"validation_targets": targets}))
    initial = validate_targets(settings, pid, {"targets": targets})
    preview = dict(targets=targets, expected_acceptance_id=initial["acceptance_id"], preview_motion=MOTION)
    monkeypatch.setattr("app.brep_geometry_checks.run_brep_checks", lambda *a, **kw: {})
    assert validate_targets(settings, pid, preview)["status"] == "ok"
    monkeypatch.setattr("app.brep_geometry_checks.run_brep_checks", lambda *a, **kw: pytest.fail("unexpected worker"))
    for bad in (
        {k: v for k, v in preview.items() if k != "targets"},
        dict(preview, targets=targets[::-1]), dict(preview, targets=[]),
        dict(targets=targets, preview_motion=MOTION), dict(preview, expected_motion_id="0" * 64),
        dict(preview, preview_motion=None), dict(preview, preview_motion=dict(MOTION, travel_deg=0)),
        dict(preview, preview_motion=dict(MOTION, fixed_body_ids=["base"])),
        dict(preview, preview_motion=dict(MOTION, moving_body_ids=["arm", "pin"])),
    ):
        assert validate_targets(settings, pid, bad)["status"] == "error", bad
    _replace_member(active, "geometry/generated.step", b"edited")
    assert validate_targets(settings, pid, preview)["status"] == "error"


def test_preview_cannot_bypass_saved_checks(tmp_path, monkeypatch):
    settings, active, args = _replay(tmp_path, step=True)
    pid = args["project_id"]
    preview = dict(args, preview_motion=MOTION)
    monkeypatch.setattr("app.brep_geometry_checks.run_brep_checks", lambda *a, **kw: pytest.fail("unexpected worker"))
    assert validate_targets(settings, pid, preview)["status"] == "error"
    del preview["expected_motion_id"]
    assert validate_targets(settings, pid, preview)["status"] == "error"
    _replace_member(active, MEMBER, b"{}")
    assert validate_targets(settings, pid, preview)["status"] == "error"


@pytest.mark.parametrize("mode", ["saved", "preview"])
def test_motion_opt_in_and_verdict(tmp_path, monkeypatch, mode):
    setup = _replay if mode == "saved" else _project
    settings, active, args = setup(tmp_path, step=True, count=4)
    pid = args["project_id"]
    calls = []
    response = {}

    def worker(path, targets, **kwargs):
        calls.append((path.read_bytes(), targets, kwargs["motion_criteria"]))
        return response

    monkeypatch.setattr("app.brep_geometry_checks.run_brep_checks", worker)
    default = validate_targets(settings, pid, {k: v for k, v in args.items() if k != "expected_motion_id"})
    assert not calls and default["verdict"] == "pass" and "travel_clearance" not in default
    if mode == "preview":
        original = active.read_bytes()
        args.update(preview_motion=MOTION, expected_acceptance_id=default["acceptance_id"])
    for verdict in ("fail", "unknown", "pass"):
        result = dict(verdict=verdict, evaluations=2, detail="checked")
        if verdict == "fail":
            result.update(moving_body_id="arm", clearance_body_id="base", angle_deg=-15, distance_mm=0)
        response["travel_clearance"] = result
        report = validate_targets(settings, pid, args)
        assert calls.pop() == (b"fixture", args["targets"], MOTION)
        assert report["verdict"] == verdict
        assert report["targets"] == default["targets"] and report["summary"] == default["summary"]
        assert "Starting pose" in report["summary_scope"]
        travel = report["travel_clearance"]
        assert travel.items() >= result.items()
        if mode == "saved":
            assert travel["motion_id"] == args["expected_motion_id"]
        else:
            assert report["motion_source"] == "preview"
            assert "motion_id" not in report and "motion_id" not in travel
        assert "moving vs clearance bodies only" in travel["scope"]
    for response in (dict(response, error="timeout"), {}, None, {"travel_clearance": {"verdict": "pass"}}):
        report = validate_targets(settings, pid, args)
        assert report["verdict"] == report["travel_clearance"]["verdict"] == "unknown"
    if mode == "preview":
        assert active.read_bytes() == original and not (active.parent / "exports").exists()


def test_motion_without_step(tmp_path):
    settings, _, args = _replay(tmp_path, count=4)
    report = validate_targets(settings, args["project_id"], args)
    assert report["verdict"] == report["travel_clearance"]["verdict"] == "unknown"
    assert "STEP" in report["travel_clearance"]["detail"]
