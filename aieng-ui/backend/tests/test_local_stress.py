"""Automatic stress sensitivity via the production evaluator, without solver launches."""
import json
from zipfile import ZipFile

import pytest

from app import project_io, simulation_runner
from app.local_stress import LocalGrid
from app.mesh_convergence_runner import STRESS, run_mesh_convergence


@pytest.fixture
def study(tmp_path, monkeypatch):
    pkg = tmp_path / "model.aieng"
    with ZipFile(pkg, "w") as archive:
        archive.writestr("manifest.json", "{}")
    monkeypatch.setattr(project_io, "get_project", lambda *_: {})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *_: pkg)

    def run(causes=(), case="", levels=3, auto_local=True):
        calls = []
        sizes = [2**i for i in reversed(range(levels))]

        def solve(path, *, mesh_size_mm, **options):
            calls.append(options)
            grid = options.get("local_grid")
            count = int(16384 / mesh_size_mm**3)
            value = (10 + mesh_size_mm**2 / 16 if case == "resolved"
                     else {1: 65, 2: 50}.get(mesh_size_mm, 55))
            location = [10., 20., 30.]
            edge = {}
            if case.startswith("edge"):
                edge["concave_segment_mm"] = [[7., 16., 30.], [13., 24., 30.]]
                if grid and not grid.previous_corners:
                    location = [11.2, 21.6, 30.]
                    if case == "edge_outside":
                        location = [11.8, 22.4, 30.]
                    if case == "edge_missing":
                        edge = {}
                    if case == "edge_ambiguous":
                        edge = {"ambiguous_edge": True}
                    if case == "edge_adjacent":
                        location = [10., 20., 30.2]
                        edge["concave_segment_mm"] = [[10., 20., 30.2], [13., 24., 30.2]]
            extra = {}
            if grid:
                if case == "failed":
                    return dict(status="solver_error", solver_executed=False)
                fine = bool(grid.previous_corners)
                grid.corners = 200 if fine and case != "same_mesh" else 80
                grid.targets = [[10+i, 20, 30] for i in (1, 2, 3)]
                if causes:
                    value = 96 if fine else 80
                else:
                    value = 65 if fine else 64
                samples = [dict(target_mm=p, error_mm=0, vm_mpa=20, node=i+1)
                           for i, p in enumerate(grid.targets)]
                if fine:
                    if case == "moved":
                        location[1] += 3
                    if case == "wrong_point":
                        samples[1]["target_mm"] = [0, 0, 0]
                    if case == "unstable":
                        samples[2]["vm_mpa"] = 25
                extra["local_samples"] = samples
            return dict(
                status="success", solver_executed=True, mesh_size_mm=mesh_size_mm,
                metrics={STRESS: value}, element_order=2, element_count=count,
                mesh_accuracy=dict(band="reliable", element_type="C3D10", element_order=2,
                                   jacobian=dict(element_count=count, inverted_element_count=0,
                                                 min_scaled_jacobian=.9)),
                stress_peak=dict(location_mm=location, causes=list(causes), value_mpa=value,
                                 examined=case != "unexamined", **edge), **extra,
            )

        monkeypatch.setattr(simulation_runner, "solve_package_static", solve)
        report = run_mesh_convergence(None, "p", mesh_sizes=sizes, metrics=[STRESS], auto_local=auto_local)
        if auto_local is True:
            assert all(call["allow_crash_retry"] is False for call in calls)
            with ZipFile(pkg) as archive:
                assert json.loads(archive.read(report["artifact_path"]))["local_probe"] == report["local_probe"]
        return report, calls

    return run


@pytest.mark.parametrize("causes, expected", [
    (["concave_edge"], "suspected_singularity"), ([], "stable_hotspot_candidate"),
])
def test_probe_is_only_local_sensitivity(study, causes, expected):
    report, calls = study(causes, levels=4)
    baseline, requested = study(causes, levels=4, auto_local=False)
    assert len(requested) == 4 and "local_probe" not in baseline
    assert all(c["allow_crash_retry"] is False for c in requested)
    assert len(calls) == 6 and all(c["refinement_counts"] == (None, 30000) for c in calls[-2:])
    assert report["convergence"] == baseline["convergence"]
    assert report["solves"] == baseline["solves"]
    assert report["stress_diagnosis"]["withhold_reinforcement"]
    probe = report["local_probe"]
    assert probe["classification"] == expected
    assert probe["summary"] in report["next_step"]
    assert probe["peak_change_percent"] == pytest.approx(20 if causes else 1.5625)
    assert probe["sample_changes_percent"] == [0, 0, 0]


@pytest.mark.parametrize("kwargs", [
    dict(levels=5), dict(levels=2), dict(case="unexamined"), dict(case="resolved"),
    dict(causes=["concentrated_load"]),
])
def test_skip_without_extra_calls(study, kwargs):
    report, calls = study(**kwargs)
    assert report["local_probe"]["status"] == "skipped"
    assert len(calls) == len(report["mesh_sizes"])


@pytest.mark.parametrize("case", ["failed", "same_mesh", "wrong_point", "moved", "unstable"])
def test_failed_or_ambiguous_pair_never_classified(study, case):
    report, calls = study(["concave_edge"], case)
    assert len(calls) == (4 if case == "failed" else 5)
    assert report["local_probe"]["classification"] == "unknown"
    assert report["local_probe"]["status"] == ("completed" if case == "unstable" else "incomplete")
    assert report["stress_diagnosis"]["withhold_reinforcement"]


def test_reject_non_boolean(study):
    report, calls = study(auto_local=1)
    assert report["code"] == "bad_input" and not calls


def test_track_migrating_edge_maximum_only(study):
    report, calls = study(["concave_edge"], "edge")
    probe = report["local_probe"]
    assert len(calls) == 5 and probe["classification"] == "suspected_singularity"
    assert probe["peak_tracking"] == "edge_maximum"
    assert probe["grids"][0]["distance_from_center_mm"] == pytest.approx(2)
    assert "not a fixed point" in report["next_step"]
    assert report["stress_diagnosis"]["withhold_reinforcement"]
    assert len(report["convergence"][STRESS]["levels"]) == 3


@pytest.mark.parametrize("case", ["edge_adjacent", "edge_outside", "edge_missing", "edge_ambiguous"])
def test_reject_unmatched_edge_before_second_solve(study, case):
    report, calls = study(["concave_edge"], case)
    assert len(calls) == 4
    assert report["local_probe"]["classification"] == "unknown"


def test_rotated_step_segment_and_ambiguous_junction(tmp_path):
    from app.stress_peak_check import concave_edge_evidence

    cq = pytest.importorskip("cadquery")
    plate = cq.Workplane("XY").rect(50, 40).extrude(5).faces(">Z").workplane().rect(12, 10).extrude(6)
    path = tmp_path / "rotated.step"
    plate.rotate((0, 0, 0), (0, 0, 1), 45).val().exportStep(str(path))

    def evidence(x, y):
        point = [(x-y)/2**.5, (x+y)/2**.5, 5]
        return concave_edge_evidence(path, .25, point, 1)[1]

    segment = evidence(0, 5)["concave_segment_mm"]
    assert evidence(4, 5)["concave_segment_mm"] == segment
    assert evidence(0, -5)["concave_segment_mm"] != segment
    assert evidence(6, 5) == {"ambiguous_edge": True}


def test_curved_concave_edge_cannot_identify_a_segment(tmp_path):
    from app.stress_peak_check import concave_edge_evidence

    cq = pytest.importorskip("cadquery")
    plate = cq.Workplane("XY").rect(50, 40).extrude(5).faces(">Z").workplane().circle(5).extrude(6)
    path = tmp_path / "boss.step"
    plate.val().exportStep(str(path))
    samples, evidence = concave_edge_evidence(path, .25, [0, 5, 5], 1)
    assert samples and "concave_segment_mm" not in evidence


def test_local_element_cap():
    grid = LocalGrid([0, 0, 0], 4, 1)
    grid.check_count(30000)
    with pytest.raises(ValueError, match="elements"):
        grid.check_count(30001)
