"""Regression controls for default cad.design_review assembly evidence."""
import json
import zipfile

import pytest

from app import cad_generation as cad, project_io


@pytest.fixture
def assembly(tmp_path, monkeypatch):
    package = tmp_path / "insert.aieng"
    monkeypatch.setattr(project_io, "get_project", lambda *_: {"aieng_file": package.name})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *_: package)

    def write(radius=4, *, missing=False, extra_leaf=False, detached=False):
        entities = [
            {"type": "solid", "name": "sleeve", "bounding_box": [-10, -10, -5, 10, 10, 5]},
            {"type": "solid", "name": "shaft", "bounding_box": [-4, -4, -8, 4, 4, 8]},
        ]
        if extra_leaf or detached:
            entities.append({"type": "solid", "name": "other", "bounding_box": [95, -5, -5, 105, 5, 5]})
        for entity in entities:
            entity["id"] = entity["name"]
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("geometry/topology_map.json", json.dumps({"entities": entities}))
            if not missing:
                b = pytest.importorskip("build123d")
                sleeve = b.Cylinder(10, 10) - b.Cylinder(radius, 12)
                step = tmp_path / "insert.step"
                parts = [sleeve, b.Cylinder(4, 16)]
                if detached:
                    parts.append(b.Box(10, 10, 10).moved(b.Location((100, 0, 0))))
                b.export_step(b.Compound(children=parts), step)
                archive.write(step, "geometry/generated.step")

    monkeypatch.setattr(cad, "_resolve_package_for_assembly", lambda *_: (package, None))
    monkeypatch.setattr(cad, "load_cad_brief", lambda *_: None)
    return write


@pytest.mark.parametrize("payload", [{}, {"response_detail": "compact"}])
def test_nominal_fit_then_interference_with_unchanged_bounds(assembly, payload):
    assembly()
    fit = cad.design_review(None, "insert", payload)
    assert fit["summary"]["spatial_summary"]["deep_overlaps"] == 1
    assert fit["verdict"] != "fails_audit"
    assert fit["summary"]["interference"]["status"] == "no_interference"
    assert not fit["summary"]["spatial_issues"]

    assembly(3)
    collision = cad.design_review(None, "insert", payload)
    assert collision["verdict"] == "fails_audit"
    assert collision["summary"]["interference"]["collision_count"] == 1
    assert collision["summary"]["interference"]["status"] == "collision"
    if payload:
        assert "findings" not in collision
    else:
        assert any(f["rule"] == "brep_interference" for f in collision["findings"])


def test_fit_does_not_clear_unrelated_warnings(assembly):
    assembly(detached=True)
    review = cad.design_review(None, "insert", {"response_detail": "compact"})
    assert review["summary"]["interference"]["status"] == "no_interference"
    assert review["summary"]["floating_parts"] == ["other"]
    assert not review["summary"]["spatial_issues"]


def test_diagnose_runs_one_sweep(assembly, monkeypatch):
    from app import brep_geometry_checks as brep

    assembly()
    run = brep.run_brep_checks
    calls = []

    def counted(*args, **kwargs):
        calls.append(kwargs["assembly_pair_limit"])
        return run(*args, **kwargs)

    monkeypatch.setattr(brep, "run_brep_checks", counted)
    result = cad.diagnose(None, "insert")
    assert result["snapshot"]["interference"]["status"] == "no_interference"
    assert calls == ["auto"]


@pytest.mark.parametrize("x,minimum,status", [(0, 0.5, "pass"), (0, 0.6, "fail"), (7, 0, "unknown")])
def test_local_fit_brief_independent_of_interference(assembly, monkeypatch, x, minimum, status):
    assembly(4.5)
    pair = {"part_a": "shaft", "part_b": "sleeve"}
    brief = {"validation_targets": [
        {"kind": "no_interference", **pair},
        {"kind": "radial_fit_within", **pair, "fit_point_mm": [x, 0, 0], "min_clearance_mm": minimum},
    ]}
    monkeypatch.setattr(cad, "load_cad_brief", lambda *_: brief)
    report = cad.validate_targets(None, "insert", {})
    assert [t["status"] for t in report["targets"]] == ["pass", status]
    diagnosis = cad.diagnose(None, "insert")
    snapshot = diagnosis["snapshot"]
    assert snapshot["brief_targets"] == report["summary"]
    assert snapshot["interference"]["status"] == "no_interference"
    assert snapshot["brep_pair_coverage"]["checked_pairs"] == 1
    if status != "pass":
        assert diagnosis["verdict"] == "needs_repair"
        assert any("brief" in issue for issue in diagnosis["blocking_issues"])


def test_concurrent_rebuild_invalidates_clean_result(assembly, monkeypatch):
    from app import brep_geometry_checks as brep

    assembly()
    run = brep.run_brep_checks

    def changed(*args, **kwargs):
        result = run(*args, **kwargs)
        assembly(3)
        return result

    monkeypatch.setattr(brep, "run_brep_checks", changed)
    review = cad.design_review(None, "insert", {})
    assert review["summary"]["interference"]["status"] == "incomplete"
    assert review["summary"]["spatial_issues"]


@pytest.mark.parametrize("missing", [True, False])
def test_unavailable_or_stale_step_is_not_clear(assembly, missing):
    assembly(missing=missing, extra_leaf=not missing)
    review = cad.design_review(None, "insert", {"response_detail": "compact"})
    assert review["summary"]["interference"]["status"] == "incomplete"
    assert review["summary"]["brep_honesty"]
    assert review["summary"]["spatial_issues"]
    if not missing:
        assert review["summary"]["floating_parts"]


def test_unchecked_pair_is_not_clear(assembly, monkeypatch):
    from app import brep_geometry_checks as brep

    assembly()
    run = brep.run_brep_checks

    def capped(*args, **kwargs):
        kwargs["assembly_pair_limit"] = 0
        return run(*args, **kwargs)

    monkeypatch.setattr(brep, "run_brep_checks", capped)
    review = cad.design_review(None, "insert", {})
    assert review["summary"]["brep_pair_coverage"]["unchecked_pairs"] == 1
    assert review["summary"]["interference"]["status"] == "incomplete"
    assert review["summary"]["spatial_issues"]
    assert not review["actions"]
