"""The before/after comparison the promised task ends with.

Its whole reason to exist is that `results/computed_metrics.json` is one fixed
path: the re-solve's extraction replaces the baseline's numbers, so "the
comparison" was recoverable only by re-extracting an earlier run's FRD by hand.
These tests pin the two things that make the comparison worth trusting — each
side's numbers come from **that side's own FRD**, and the geometry revision the
two decks were built for is reported beside them.
"""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from aieng.cae_run_comparison import compare_runs, list_runs


def _frd_value(v: float) -> str:
    return f"{v:12.5E}"


def _node_line(node_id: int, values: list[float]) -> str:
    return "    -1" + f"{node_id:12d}" + "".join(_frd_value(v) for v in values)


def _make_frd(disp: dict[int, list[float]], stress: dict[int, list[float]]) -> str:
    lines = [
        "    1C                                                                         1",
        "    1UCUT.......................                                                2",
        "    -4  DISP        4    1",
        "    -5  D1          1    2    1    0",
        "    -5  D2          1    2    2    0",
        "    -5  D3          1    2    3    0",
        "    -5  ALL         1    2    0    1",
    ]
    lines += [_node_line(nid, vals) for nid, vals in disp.items()]
    lines.append("    -3")
    lines += [
        "    -4  S           6    1",
        "    -5  SXX         1    4    1    1",
        "    -5  SYY         1    4    2    1",
        "    -5  SZZ         1    4    3    1",
        "    -5  SXY         1    4    4    1",
        "    -5  SXZ         1    4    5    1",
        "    -5  SYZ         1    4    6    1",
    ]
    lines += [_node_line(nid, vals) for nid, vals in stress.items()]
    lines += ["    -3", " 9999"]
    return "\n".join(lines) + "\n"


def _run_members(
    zf: zipfile.ZipFile,
    run_id: str,
    *,
    displacement: float | None,
    stress: float,
    geometry_revision: int | None,
    completed: bool = True,
    finished_at: str | None = None,
    bindings: dict[str, list[str]] | None = None,
) -> None:
    if displacement is not None:
        frd = _make_frd(
            {1: [displacement, 0.0, 0.0, displacement]},
            {1: [stress, 0.0, 0.0, 0.0, 0.0, 0.0]},
        )
        zf.writestr(f"simulation/runs/{run_id}/outputs/result.frd", frd)
    zf.writestr(
        f"simulation/runs/{run_id}/solver_run.json",
        json.dumps(
            {
                "run_id": run_id,
                "solver": "CalculiX",
                "state": "completed" if completed else "failed",
                "solved": completed,
                "analysis_type": "static",
                "finished_at": finished_at,
            }
        ),
    )
    if geometry_revision is not None:
        provenance = {"run_id": run_id, "geometry_revision": geometry_revision}
        if bindings is not None:
            provenance["setup_bindings"] = bindings
        zf.writestr(
            f"simulation/runs/{run_id}/deck_provenance.json", json.dumps(provenance)
        )


def _bindings_package(
    path: Path, *, before: dict | None, after: dict | None
) -> Path:
    """Two solved runs whose decks recorded the given setup bindings."""
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "beam"}))
        _run_members(zf, "run_001", displacement=2.4, stress=140.0,
                     geometry_revision=0, bindings=before)
        _run_members(zf, "run_002", displacement=0.3, stress=34.0,
                     geometry_revision=1, bindings=after)
    return path


def _package(
    path: Path,
    *,
    baseline_disp: float | None = 2.4,
    baseline_stress: float = 140.0,
    current_disp: float | None = 0.3,
    current_stress: float = 34.0,
    baseline_revision: int | None = 0,
    current_revision: int | None = 1,
    current_completed: bool = True,
) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "beam"}))
        _run_members(
            zf,
            "run_001",
            displacement=baseline_disp,
            stress=baseline_stress,
            geometry_revision=baseline_revision,
        )
        _run_members(
            zf,
            "run_002",
            displacement=current_disp,
            stress=current_stress,
            geometry_revision=current_revision,
            completed=current_completed,
        )
    return path


def _row(result: dict, metric: str) -> dict:
    return next(row for row in result["comparison"] if row["metric"] == metric)


def test_an_unchanged_run_is_read_once_and_a_changed_record_is_read_again(tmp_path, monkeypatch) -> None:
    from aieng import cae_run_comparison as comparison

    read = []
    extract = comparison._extract_run_metrics
    monkeypatch.setattr(comparison, "_kept_metrics", {})
    monkeypatch.setattr(comparison, "_extract_run_metrics",
                        lambda package, run, staged: read.append(run["run_id"]) or extract(package, run, staged))
    pkg = _package(tmp_path / "beam.aieng")
    first = compare_runs(pkg)
    assert read == ["run_001", "run_002"]
    first["baseline"]["force_balance"]["status"] = "changed by the caller"

    # Files outside the runs do not affect them.
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("simulation/setup.yaml", "loads: []")
    second = compare_runs(pkg)
    assert read == ["run_001", "run_002"]
    assert second["baseline"]["force_balance"]["status"] == "unknown"
    assert second["comparison"] == first["comparison"]

    # A new result and a changed deck record each count as a change.
    _package(pkg, current_disp=0.6)
    assert _row(compare_runs(pkg), "max_displacement")["after"] == pytest.approx(0.6)
    read.clear()
    _package(pkg, current_disp=0.6, current_revision=2)
    compare_runs(pkg)
    assert read == ["run_002"]
    read.clear()
    with zipfile.ZipFile(pkg, "a") as zf:
        _run_members(zf, "run_003", displacement=0.1, stress=1.0, geometry_revision=3)
    compare_runs(pkg, baseline_run="run_002", current_run="run_003")
    assert read == ["run_003"]


@pytest.mark.parametrize("own, member, added, read_again", [
    ({}, "simulation/runs/run_003/solver_input.inp", "*HEADING\nTitle B\nGenerated at: x\n", False),
    ({}, "simulation/runs/run_003/solver_input.inp", "*HEADING\nTitle A\nGenerated at: x\n", True),
    ({"retry_from_run_id": "run_003"}, "simulation/runs/run_003/solver_run.json", "{}", True),
    ({}, "manifest.json", '{"units": {"force": "N"}, "resources": {"run_003": "added"}}', False),
    ({}, "manifest.json", '{"units": {"force": "kN"}}', True),
])
def test_another_file_counts_only_if_the_check_reads_it(tmp_path, monkeypatch, own, member, added, read_again) -> None:
    from aieng import cae_run_comparison as comparison

    read = []
    monkeypatch.setattr(comparison, "_kept_metrics", {})
    monkeypatch.setattr(comparison, "_extract_run_metrics",
                        lambda package, run, staged: read.append(run["run_id"]) or {"load_cases": []})
    pkg, staged = tmp_path / "beam.aieng", tmp_path / "result.frd"
    staged.write_text("result")
    files = {
        "manifest.json": '{"units": {"force": "N"}}',
        "simulation/runs/run_001/solver_input.inp": "*HEADING\nTitle A\nGenerated at: x\n",
        "simulation/runs/run_001/deck_provenance.json": json.dumps(own),
    }
    run = {"run_id": "run_001", "frd_member": "result.frd", "analysis_type": "static",
           "geometry_link": {"status": "unverified"}}
    for content in (files, {**files, member: added}):
        with zipfile.ZipFile(pkg, "w") as zf:
            for name, text in content.items():
                zf.writestr(name, text)
        comparison._run_metrics(pkg, run, staged)
    assert len(read) == 1 + read_again


def test_only_the_latest_runs_are_kept(tmp_path, monkeypatch) -> None:
    from aieng import cae_run_comparison as comparison

    monkeypatch.setattr(comparison, "_kept_metrics", {})
    for i in range(comparison._KEPT_RUNS):
        compare_runs(_package(tmp_path / f"{i}.aieng", current_disp=0.1 + i))
    assert len(comparison._kept_metrics) == comparison._KEPT_RUNS


def test_fold_holds_only_matching_run_and_case_on_either_side(tmp_path, monkeypatch):
    from aieng import cae_run_comparison as comparison

    monkeypatch.setattr(comparison, "_kept_metrics", {})
    pkg = tmp_path / "fold.aieng"
    coords = "    2C\n" + _node_line(1, [5, 0, 0]) + "\n" + _node_line(2, [1, 0, 0]) + "\n    -3\n"
    with zipfile.ZipFile(pkg, "w") as zf:
        for run, mesh, stress in (("run_001", "a" * 64, 100), ("run_002", "b" * 64, 30)):
            prefix = f"simulation/runs/{run}/"
            zf.writestr(prefix + "solver_input.inp", "deck")
            zf.writestr(prefix + "solver_run.json", json.dumps({"analysis_type": "static"}))
            zf.writestr(prefix + "deck_provenance.json", json.dumps({
                "run_id": run, "element_size_mm": 1,
                "geometry_link": {"mesh_sha256": mesh, "step_sha256": "c" * 64,
                                  "solver_input_sha256": hashlib.sha256(b"deck").hexdigest()},
            }))
            tensor = [stress, 0, 0, 0, 0, 0]
            disp = {1: [stress, 0, 0]}
            # Only the second tied maximum is within one element size.
            first = _make_frd(disp, {1: tensor, 2: tensor})
            second = _make_frd(disp, {1: tensor})
            zf.writestr(prefix + "outputs/result.frd", coords + first + second)

    metric = "max_von_mises_stress"
    assert _row(compare_runs(pkg), metric)["percent_change"] == pytest.approx(-70)
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("simulation/mesh/mesh_metadata.json", json.dumps({
            "mesh_sha256": "a" * 64,
            "quality": {"jacobian": {"solver_points": {"folded_locations_mm": [[0, 0, 0]]}}},
        }))
    monkeypatch.setattr(comparison, "_extract_run_metrics", lambda *args: pytest.fail("cache miss"))
    for baseline, current, values in (("run_001", "run_002", (100, 30)), ("run_002", "run_001", (30, 100))):
        result = compare_runs(pkg, baseline_run=baseline, current_run=current)
        row = _row(result, metric)
        assert row["status"] == "unknown"
        assert row["delta"] is row["percent_change"] is None
        assert (row["before"], row["after"]) == values
        assert "run_001, load_case_001" in row["reason"] and "refine" in row["reason"]
        assert [w for w in result["warnings"] if "folded element" in w] == [row["reason"]]
        assert _row(result, "max_displacement")["delta"] == values[1] - values[0]
    control = compare_runs(pkg, load_case_id="load_case_002")
    assert _row(control, metric)["percent_change"] == pytest.approx(-70)
    assert not any("folded element" in w for w in control["warnings"])


def test_second_case_uses_unrounded_nodal_peaks(tmp_path: Path) -> None:
    pkg = tmp_path / "two_cases.aieng"
    first = _make_frd({1: [1, 0, 0]}, {1: [10, 0, 0, 0, 0, 0]})
    with zipfile.ZipFile(pkg, "w") as zf:
        for run, scale in (("run_001", 1), ("run_002", 2)):
            second = _make_frd(
                {1: [3e-8 * scale, 4e-8 * scale, 0]},
                {1: [0, 0, 0, 1e-5 * scale, 0, 0]},
            )
            zf.writestr(f"simulation/runs/{run}/outputs/result.frd", first + second)

    result = compare_runs(pkg, load_case_id="load_case_002")
    assert len(result["comparison"]) == 2
    for metric, unit, peak in (("max_displacement", "mm", 5e-8),
                               ("max_von_mises_stress", "MPa", 3**0.5 * 1e-5)):
        row = _row(result, metric)
        assert row["load_case_id"] == "load_case_002"
        assert row["unit"] == unit
        assert row["before"] == pytest.approx(peak)
        assert row["after"] == pytest.approx(2 * peak)
        assert row["delta"] == pytest.approx(peak)
        assert row["percent_change"] == pytest.approx(100)


def test_invalid_block_does_not_mix_precisions_or_prove_equality(tmp_path: Path) -> None:
    pkg = tmp_path / "duplicate.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        _run_members(zf, "run_001", displacement=0.0000121, stress=0.01231, geometry_revision=0)
        vector = [0.0000122, 0, 0]
        frd = _make_frd({1: vector}, {1: [0.01232, 0, 0, 0, 0, 0]})
        duplicate = _node_line(1, vector)
        zf.writestr("simulation/runs/run_002/outputs/result.frd",
                    frd.replace(duplicate, duplicate + "\n" + duplicate))

    result = compare_runs(pkg)
    disp = _row(result, "max_displacement")
    assert disp["before"] == disp["after"] == 0.000012
    assert disp["status"] == "unknown"
    assert disp["delta"] is disp["percent_change"] is None
    assert "rounded" in disp["reason"]
    assert _row(result, "max_von_mises_stress")["delta"] == pytest.approx(1e-5)


def test_incomplete_stress_node_uses_two_rounded_peaks(tmp_path: Path) -> None:
    pkg = tmp_path / "partial.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        _run_members(zf, "run_001", displacement=1, stress=0.01231, geometry_revision=0)
        frd = _make_frd({1: [1, 0, 0]}, {1: [0.01242, 0, 0, 0, 0, 0], 2: [1]})
        zf.writestr("simulation/runs/run_002/outputs/result.frd", frd)

    row = _row(compare_runs(pkg), "max_von_mises_stress")
    assert (row["before"], row["after"]) == (0.0123, 0.0124)
    assert row["delta"] == pytest.approx(0.0001)
    assert "rounded" in row["reason"]


@pytest.mark.parametrize("key, value", [("unit", "m"), ("basis", "cycle envelope")])
def test_incompatible_nodal_peaks_are_not_subtracted(tmp_path, monkeypatch, key, value):
    from aieng import cae_run_comparison as comparison

    extract = comparison.extract_computed_metrics

    def changed_metadata(*args, **kwargs):
        metrics = extract(*args, **kwargs)
        if kwargs["run_id"] == "run_002":
            metrics["load_cases"][0]["metrics"]["max_displacement"][key] = value
        return metrics

    monkeypatch.setattr(comparison, "_kept_metrics", {})
    monkeypatch.setattr(comparison, "extract_computed_metrics", changed_metadata)
    row = _row(compare_runs(_package(tmp_path / "mixed.aieng")), "max_displacement")
    assert row["status"] == "incomparable"
    assert row["delta"] is row["percent_change"] is None


def test_each_side_comes_from_its_own_run(tmp_path: Path) -> None:
    """The point of the module: not one shared computed_metrics.json.

    The package deliberately carries a `results/computed_metrics.json` holding
    the CURRENT run's numbers — which is what a real package looks like after
    the re-solve. If the comparison read that file, the baseline column would
    equal the current one and every change would read as 0%.
    """
    pkg = _package(tmp_path / "beam.aieng")
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr(
            "results/computed_metrics.json",
            json.dumps(
                {
                    "metrics_source": {"run_id": "run_002"},
                    "load_cases": [
                        {
                            "id": "load_case_001",
                            "metrics": {
                                "max_displacement": {"value": 0.3, "unit": "mm"},
                                "max_von_mises_stress": {"value": 34.0, "unit": "MPa"},
                            },
                        }
                    ],
                }
            ),
        )

    result = compare_runs(pkg)

    assert result["status"] == "ok"
    disp = _row(result, "max_displacement")
    assert disp["before"] == pytest.approx(2.4)
    assert disp["after"] == pytest.approx(0.3)
    assert disp["percent_change"] == pytest.approx(-87.5)
    assert disp["unit"] == "mm"
    assert result["baseline"]["result_file"] == "simulation/runs/run_001/outputs/result.frd"
    assert result["current"]["result_file"] == "simulation/runs/run_002/outputs/result.frd"


def test_the_geometry_revision_of_each_deck_is_reported(tmp_path: Path) -> None:
    result = compare_runs(_package(tmp_path / "beam.aieng"))

    assert result["baseline"]["geometry_revision"] == 0
    assert result["current"]["geometry_revision"] == 1
    assert result["geometry_changed"] is True


def test_two_solves_of_the_same_geometry_say_so(tmp_path: Path) -> None:
    """The exact failure P0-2 measured, reported instead of left to be noticed.

    Re-running the pre-edit deck gave 0.0% change on a beam whose thickness had
    doubled, with `status: completed` and nothing flagged. A comparison of two
    decks built for the same revision is a legitimate thing to ask for, but the
    reader must not mistake its near-zero delta for evidence about an edit.
    """
    pkg = _package(
        tmp_path / "same.aieng",
        current_disp=2.4,
        current_stress=140.0,
        current_revision=0,
    )
    result = compare_runs(pkg)

    assert result["geometry_changed"] is False
    assert any("SAME geometry" in w for w in result["warnings"]), result["warnings"]
    assert _row(result, "max_displacement")["percent_change"] == pytest.approx(0.0)


def test_same_geometry_with_doubled_load_does_not_predict_small_change(tmp_path: Path) -> None:
    pkg = _package(tmp_path / "load.aieng", current_revision=0,
                   current_disp=4.8, current_stress=280.0)
    with zipfile.ZipFile(pkg, "a") as zf:
        for run, force in (("run_001", 100), ("run_002", 200)):
            zf.writestr(f"simulation/runs/{run}/solver_input.inp", f"*CLOAD\n1,1,{force}\n")

    result = compare_runs(pkg)
    assert result["geometry_changed"] is False
    assert _row(result, "max_displacement")["percent_change"] == pytest.approx(100)
    warning = next(w for w in result["warnings"] if "SAME geometry" in w)
    assert "near-zero" not in warning and "loads" in warning


def test_a_deck_with_no_recorded_revision_is_unknown_not_zero(tmp_path: Path) -> None:
    """`None` is "nothing recorded"; 0 is "recorded, and it is the first revision".

    A deck written before `deck_provenance.json` existed cannot say what geometry
    it was built for. Calling that revision 0 would invent the one fact the
    comparison is supposed to make traceable.
    """
    pkg = _package(tmp_path / "old.aieng", baseline_revision=None)
    result = compare_runs(pkg)

    assert result["baseline"]["geometry_revision"] is None
    assert result["geometry_changed"] is None
    assert any("cannot be established" in w for w in result["warnings"])


def test_a_named_run_without_a_result_is_refused_not_substituted(tmp_path: Path) -> None:
    pkg = _package(tmp_path / "one.aieng", current_disp=None)

    result = compare_runs(pkg, current_run="run_002")

    assert result["status"] == "error"
    assert result["code"] == "run_has_no_result"
    assert "run_002" in result["message"]


def test_a_run_that_is_not_there_is_named(tmp_path: Path) -> None:
    result = compare_runs(_package(tmp_path / "beam.aieng"), baseline_run="run_009")

    assert result["code"] == "run_not_found"
    assert "run_001" in result["message"] and "run_002" in result["message"]


@pytest.mark.parametrize("with_fields", [False, True])
def test_imported_plan_is_not_a_project_run(tmp_path: Path, with_fields: bool) -> None:
    pkg = tmp_path / "imported.aieng"
    with zipfile.ZipFile(pkg, "w") as archive:
        archive.writestr("engineering_context/multi_load.json", "{}")
        if with_fields:
            archive.writestr("engineering_context/evidence/manifest.json", "{}")

    result = compare_runs(pkg)
    assert result["code"] == "not_enough_runs" and result["runs"] == []
    assert "cae_preview_recipe" in result["message"] and "solver_budget=0" in result["message"]
    assert "Re-solve" not in result["message"]
    assert ("evidence manifest" in result["message"]) == with_fields


def test_one_run_cannot_be_compared(tmp_path: Path) -> None:
    pkg = _package(tmp_path / "single.aieng", current_disp=None)

    result = compare_runs(pkg)

    assert result["code"] == "not_enough_runs"
    assert result["runs"] == ["run_001", "run_002"]


def test_a_run_compared_with_itself_is_refused(tmp_path: Path) -> None:
    result = compare_runs(
        _package(tmp_path / "beam.aieng"), baseline_run="run_001", current_run="run_001"
    )

    assert result["code"] == "same_run"


def test_an_incomplete_run_is_flagged_rather_than_dropped(tmp_path: Path) -> None:
    pkg = _package(tmp_path / "failed.aieng", current_completed=False)

    result = compare_runs(pkg)

    assert result["status"] == "ok"
    assert result["current"]["solver_executed"] is False
    assert any("did not complete" in w for w in result["warnings"])


def test_a_zero_baseline_reports_a_delta_and_no_percentage(tmp_path: Path) -> None:
    """Percent change against zero is undefined, not infinite and not 0."""
    pkg = _package(tmp_path / "zero.aieng", baseline_disp=0.0, baseline_stress=0.0)

    disp = _row(compare_runs(pkg), "max_displacement")

    assert disp["status"] == "compared"
    assert disp["delta"] == pytest.approx(0.3)
    assert disp["percent_change"] is None
    assert "undefined" in disp["reason"]


def test_runs_are_ordered_numerically_not_lexically(tmp_path: Path) -> None:
    """`run_10` is after `run_2`, so a default baseline must not sort by text."""
    pkg = tmp_path / "many.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", "{}")
        for run_id, disp, rev in (("run_2", 2.0, 0), ("run_10", 0.5, 1)):
            _run_members(zf, run_id, displacement=disp, stress=100.0, geometry_revision=rev)

    assert [run["run_id"] for run in list_runs(pkg)] == ["run_2", "run_10"]
    result = compare_runs(pkg)
    assert result["baseline"]["run_id"] == "run_2"
    assert result["current"]["run_id"] == "run_10"


@pytest.mark.parametrize("finish, newest", [
    ("2026-09-06T09:30:00Z", "run_001"),
    (None, "run_002"),
])
def test_numeric_gap_uses_finish_times_only_when_comparable(tmp_path, finish, newest):
    pkg = tmp_path / "gap.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        _run_members(zf, "run_002", displacement=2, stress=100, geometry_revision=2,
                     finished_at="2026-09-06T10:00:00+01:00")
        _run_members(zf, "run_001", displacement=1, stress=100, geometry_revision=3,
                     finished_at=finish)
        zf.writestr("state/revalidation_status.json", json.dumps({
            "current_geometry_revision": 3, "requires_revalidation": False,
            "validated_by_run_id": "run_001",
        }))

    result = compare_runs(pkg)
    assert result["current"]["run_id"] == newest
    assert result["baseline"]["run_id"] != newest
    explicit = compare_runs(pkg, baseline_run="run_001", current_run="run_002")
    assert explicit["current"]["run_id"] == "run_002"


@pytest.mark.parametrize("pending", [False, True])
def test_imported_history_uses_deck_revisions_not_id_suffixes(tmp_path, pending):
    pkg = tmp_path / "imported.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        _run_members(zf, "local_1", displacement=0.3, stress=34, geometry_revision=5)
        _run_members(zf, "source_99", displacement=2.4, stress=140, geometry_revision=1)
        zf.writestr("state/revalidation_status.json", json.dumps({
            "current_geometry_revision": 6 if pending else 5,
            "requires_revalidation": pending,
            "last_validated_geometry_revision": 5,
            "validated_by_run_id": None if pending else "local_1",
        }))

    result = compare_runs(pkg)
    assert result["baseline"]["run_id"] == "source_99"
    assert result["current"]["run_id"] == "local_1"
    assert _row(result, "max_displacement")["percent_change"] == pytest.approx(-87.5)
    assert result["current"]["geometry_relation"] == ("older" if pending else "same_revision")
    if pending:
        assert any("requires revalidation" in w for w in result["warnings"])

    reverse = compare_runs(pkg, baseline_run="local_1", current_run="source_99")
    assert _row(reverse, "max_displacement")["before"] == pytest.approx(0.3)


def test_same_revision_uses_finish_instant_not_name_or_local_clock(tmp_path):
    pkg = tmp_path / "rerun.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        _run_members(zf, "alpha", displacement=1, stress=100, geometry_revision=3,
                     finished_at="2026-09-06T09:30:00Z")
        _run_members(zf, "zulu", displacement=2, stress=100, geometry_revision=3,
                     finished_at="2026-09-06T10:00:00+01:00")

    result = compare_runs(pkg, baseline_run="zulu")
    assert result["current"]["run_id"] == "alpha"


def test_active_validation_breaks_a_same_revision_tie(tmp_path):
    pkg = tmp_path / "validated.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        for name in ("local", "remote"):
            _run_members(zf, name, displacement=1, stress=100, geometry_revision=3)
        zf.writestr("state/revalidation_status.json", json.dumps({
            "current_geometry_revision": 3, "requires_revalidation": False,
            "validated_by_run_id": "local",
        }))

    assert compare_runs(pkg)["current"]["run_id"] == "local"


def test_selection_says_whether_it_was_asked_for(tmp_path: Path) -> None:
    result = compare_runs(_package(tmp_path / "beam.aieng"), current_run="run_002")

    assert result["baseline"]["selected"] == "default"
    assert result["current"]["selected"] == "explicit"


def test_a_missing_package_is_named(tmp_path: Path) -> None:
    result = compare_runs(tmp_path / "nope.aieng")

    assert result["code"] == "package_not_found"


# ── did the two runs bind the same number of faces? ─────────────────────────


def test_a_rebound_face_id_is_not_treated_as_a_different_setup(tmp_path: Path) -> None:
    """The regression guard for a wrong diagnosis I made and had to walk back.

    An edit that MOVES a bound face retires its id, so the deterministic
    re-resolution correctly assigns a new one. Comparing ids therefore fires on
    every legitimate rebind — the very shapes the rebind exists to support.
    Measured on a thin-wall housing: the load went from `face_011` (3996 mm² =
    74x54) to `face_013` (3264 mm² = 68x48), which is the SAME inner floor
    face resized exactly as a wall going 3 mm to 6 mm dictates. An id test
    called that a different setup and would have declared a correct comparison
    invalid, on the canonical bracket too.
    """
    pkg = _bindings_package(
        tmp_path / "rebound.aieng",
        before={"load_001": ["face_011"], "bc_001": ["face_005"]},
        after={"load_001": ["face_013"], "bc_001": ["face_005"]},
    )

    result = compare_runs(pkg)

    assert result["status"] == "ok"
    assert result["binding_count_changed"] is False
    # Missing revision status and balance evidence warn in either case.
    unchanged = _bindings_package(
        tmp_path / "unchanged.aieng",
        before={"load_001": ["face_011"], "bc_001": ["face_005"]},
        after={"load_001": ["face_011"], "bc_001": ["face_005"]},
    )
    assert result["warnings"] == compare_runs(unchanged)["warnings"]


def test_losing_bolt_holes_between_runs_is_flagged(tmp_path: Path) -> None:
    """No resize turns four faces into two. A different restraint is a different problem."""
    pkg = _bindings_package(
        tmp_path / "holes.aieng",
        before={"bc_001": ["face_007", "face_008", "face_009", "face_010"]},
        after={"bc_001": ["face_011", "face_012"]},
    )

    result = compare_runs(pkg)

    assert result["binding_count_changed"] is True
    blob = " ".join(result["warnings"])
    assert "4 face(s) in run_001 but 2 in run_002" in blob, blob
    assert "may compare different restraints" in blob


def test_a_binding_present_in_only_one_run_is_flagged(tmp_path: Path) -> None:
    pkg = _bindings_package(
        tmp_path / "dropped.aieng",
        before={"load_001": ["face_011"], "bc_001": ["face_005"]},
        after={"load_001": ["face_013"]},
    )

    result = compare_runs(pkg)

    assert result["binding_count_changed"] is True
    assert any("bc_001 is bound in run_001 only" in w for w in result["warnings"])


def test_a_deck_that_recorded_no_bindings_is_unknown_not_false(tmp_path: Path) -> None:
    """`None` = the package cannot say. A deck written before this field existed."""
    pkg = _bindings_package(
        tmp_path / "legacy.aieng",
        before=None,
        after={"load_001": ["face_013"]},
    )

    result = compare_runs(pkg)

    assert result["binding_count_changed"] is None
    assert any("cannot be established" in w for w in result["warnings"])


def test_each_side_reports_the_faces_its_run_bound(tmp_path: Path) -> None:
    """Traceability: the deliverable should say what each run actually held."""
    pkg = _bindings_package(
        tmp_path / "traceable.aieng",
        before={"load_001": ["face_011"]},
        after={"load_001": ["face_013"]},
    )

    result = compare_runs(pkg)

    assert result["baseline"]["setup_bindings"] == {"load_001": ["face_011"]}
    assert result["current"]["setup_bindings"] == {"load_001": ["face_013"]}


_CCX = Path(__file__).parent / "fixtures" / "frd_ccx_2_23"


@pytest.mark.parametrize(
    "analysis, metric, value",
    [("modal", "first_natural_frequency_hz", 1566.868114),
     ("buckling", "lowest_buckling_factor", 155.889809)],
)
def test_eigen_runs_compare_eigenvalues_not_mode_shape_amplitudes(
    tmp_path: Path, analysis: str, metric: str, value: float
) -> None:
    # Real CalculiX 2.23 output. Comparing two modal runs used to produce rows
    # of max_displacement "mm" / max_von_mises_stress "MPa" per mode — the
    # amplitude of a normalised eigenvector — and no frequency at all.
    pkg = tmp_path / f"{analysis}.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "beam"}))
        for rev, run_id in enumerate(("run_001", "run_002")):
            zf.writestr(f"simulation/runs/{run_id}/outputs/result.frd",
                        (_CCX / f"{analysis}.frd").read_bytes())
            zf.writestr(f"simulation/runs/{run_id}/solver_run.json", json.dumps(
                {"run_id": run_id, "state": "completed", "solved": True,
                 "analysis_type": analysis}))
            zf.writestr(f"simulation/runs/{run_id}/deck_provenance.json",
                        json.dumps({"run_id": run_id, "geometry_revision": rev}))

    result = compare_runs(pkg)

    rows = {(r["load_case_id"], r["metric"]): r for r in result["comparison"]}
    case = f"{analysis}_001"
    assert rows[(case, metric)]["status"] == "compared"
    assert rows[(case, metric)]["before"] == pytest.approx(value, rel=1e-9)
    assert rows[(case, metric)]["percent_change"] == pytest.approx(0.0)
    mode_shape_rows = [k for k in rows if k[1] in ("max_displacement", "max_von_mises_stress")
                       and k[0] != "load_case_001"]
    assert mode_shape_rows == []


def test_a_higher_mode_change_is_reported(tmp_path: Path) -> None:
    # The eigenvalue LISTS used to be rows of "no extracted value" although both
    # runs had them, so only mode 1 was compared and a change in mode 3 vanished.
    base = (_CCX / "modal.frd").read_text()
    assert base.count("8070.768289") == 3  # mode 3 header, on DISP/STRESS/ERROR blocks
    edited = base.replace("8070.768289", "8100.000000")
    pkg = tmp_path / "modal.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "beam"}))
        for rev, (run_id, text) in enumerate((("run_001", base), ("run_002", edited))):
            zf.writestr(f"simulation/runs/{run_id}/outputs/result.frd", text)
            zf.writestr(f"simulation/runs/{run_id}/solver_run.json", json.dumps(
                {"run_id": run_id, "state": "completed", "solved": True,
                 "analysis_type": "modal"}))
            zf.writestr(f"simulation/runs/{run_id}/deck_provenance.json",
                        json.dumps({"run_id": run_id, "geometry_revision": rev}))

    rows = {r["metric"]: r for r in compare_runs(pkg)["comparison"]}

    mode3 = rows["natural_frequencies_hz[mode_3]"]
    assert mode3["status"] == "compared"
    assert mode3["percent_change"] == pytest.approx(
        (8100.0 - 8070.768289) / 8070.768289 * 100.0, rel=1e-6
    )
    assert rows["natural_frequencies_hz[mode_1]"]["percent_change"] == pytest.approx(0.0)
    assert "natural_frequencies_hz" not in rows  # no "no extracted value" row any more


def test_a_target_only_a_pre_upgrade_deck_lists_is_not_a_change(tmp_path: Path) -> None:
    """A deck recorded before `setup_nsets` listed every mapping entry, stale ones
    included; a later deck lists only what it applied. Comparing the two must not
    report the stale entry as a dropped restraint (independent review of #557)."""
    pkg = _bindings_package(
        tmp_path / "mixed.aieng",
        before={"load_001": ["face_011"], "bc_stale": ["face_099"]},
        after={"load_001": ["face_013"]},
    )
    with zipfile.ZipFile(pkg) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    member = "simulation/runs/run_002/deck_provenance.json"
    provenance = json.loads(members[member])
    provenance["setup_nsets"] = {"LOAD_001": ["load_001"]}
    members[member] = json.dumps(provenance).encode()
    with zipfile.ZipFile(pkg, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)

    result = compare_runs(pkg)

    # Not True (a stale entry is no dropped restraint), and not False either:
    # four bolt holes re-authored to two look exactly like this, so the old
    # record cannot say which it was.
    assert result["binding_count_changed"] is None, result["warnings"]
    assert any("predates per-deck NSET records" in w for w in result["warnings"])
    assert any("bc_stale" in w and "cannot be told" in w for w in result["warnings"])


@pytest.mark.parametrize("active, pending, last, expected", [
    (4, True, 1, ("older", "older")),
    (1, False, 1, ("older", "same_revision")),
    (True, False, 1, None),
    (1, False, True, None),
    (1, False, 0, None),
    (1, 0, 1, None),
])
def test_active_revision_is_separate_from_selected_runs(tmp_path, active, pending, last, expected):
    pkg = _package(tmp_path / "edited.aieng")
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("state/revalidation_status.json", json.dumps({
            "current_geometry_revision": active, "requires_revalidation": pending,
            "last_validated_geometry_revision": last,
        }))
    result = compare_runs(pkg)
    assert result["active_geometry_revision"] == (active if expected else None)
    assert result["requires_revalidation"] is (pending if expected else None)
    assert tuple(result[k]["geometry_relation"] for k in ("baseline", "current")) == (
        expected or ("unknown", "unknown")
    )
    if pending:
        assert any("Active geometry revision" in w and "requires revalidation" in w
                   for w in result["warnings"])
        assert not any("setup changed" in w for w in result["warnings"])


@pytest.mark.parametrize("invalid", [{}, {"reason": "geometry_changed"},
                                     {"geometry_modified": True},
                                     {"requires_revalidation": False},
                                     {"stale_since_geometry_revision": 1},
                                     {"last_validated_geometry_revision": 0},
                                     {"validated_by_run_id": "run_001"}])
def test_setup_pending_on_same_geometry(tmp_path, invalid):
    pkg = _package(tmp_path / "setup.aieng")
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("state/revalidation_status.json", json.dumps({
            "current_geometry_revision": 1, "last_validated_geometry_revision": 1,
            "requires_revalidation": True, "geometry_modified": False,
            "reason": "setup_changed", **invalid,
        }))
    result = compare_runs(pkg)
    assert result["active_geometry_revision"] == (None if invalid else 1)
    assert result["requires_revalidation"] is (None if invalid else True)
    warnings = result["warnings"]
    assert not any("Active geometry revision" in w for w in warnings)
    if invalid:
        assert any("unknown or inconsistent" in w for w in warnings)
        assert not any("setup changed" in w for w in warnings)
    else:
        assert any("setup changed and requires revalidation" in w
                   and "Archived results do not validate the active setup" in w for w in warnings)


def test_boolean_deck_revision_and_missing_status_are_unknown(tmp_path):
    result = compare_runs(_package(tmp_path / "old.aieng", baseline_revision=False))
    assert result["baseline"]["geometry_revision"] is None
    assert result["geometry_changed"] is None
    assert result["active_geometry_revision"] is result["requires_revalidation"] is None
    assert result["current"]["geometry_relation"] == "unknown"


def test_single_static_run_evidence(tmp_path):
    from aieng.simulation.displacement_peak import archived_displacement_peak

    pkg = tmp_path / "single.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm","force":"N"}}')
        _static_run(zf, "run_001", 30, first_set="1,2,3", second_set="1,2,4",
                    cload_rows="1,1,10\n2,1,10\n3,1,10\n1,1,20\n2,1,20\n4,1,20",
                    provenance={"element_size_mm": 2.5})
    original = pkg.read_bytes()
    peak = archived_displacement_peak(pkg, "run_001")
    assert pkg.read_bytes() == original
    assert peak["max_magnitude"] == 1
    assert peak["geometry_link"]["status"] == "unverified"
    assert peak["recorded_target_element_size_mm"] == 2.5
    assert peak["static_model"]["mesh"]["bounds_mm"] == {"min": [0, 0, 0], "max": [1, 2, 3]}
    assert peak["force_balance"]["uniform_face_loads_n"] == {"LOAD_001": [30, 0, 0], "LOAD_002": [60, 0, 0]}
    assert set(peak["load_set_displacements"]["sets"]) == {"LOAD_001", "LOAD_002"}
    with zipfile.ZipFile(pkg, "a") as zf:
        _static_run(zf, "run_002", 100)
    side = compare_runs(pkg)["baseline"]
    for key in ("force_balance", "load_set_displacements", "static_model", "geometry_link"):
        assert peak[key] == side[key]


def test_flat_mesh_warning_belongs_to_archived_run(tmp_path):
    from aieng.simulation.displacement_peak import archived_displacement_peak

    pkg = tmp_path / "mixed.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm","force":"N"}}')
        _static_run(zf, "run_001", 30, height=0.0001)
        _static_run(zf, "run_002", 30)
    original = pkg.read_bytes()
    peak = archived_displacement_peak(pkg, "run_001")
    control = archived_displacement_peak(pkg, "run_002")
    result = compare_runs(pkg)
    assert pkg.read_bytes() == original
    assert result["status"] == "ok"
    assert _row(result, "max_displacement")["before"] == peak["max_magnitude"] == 1
    assert peak["static_model"] == result["baseline"]["static_model"]
    assert peak["static_model"]["mesh"]["warning"] == {
        "code": "degenerate_tetrahedra", "count": 1, "element_ids": [1], "threshold": 1e-4,
    }
    warning, = peak["warnings"]
    assert warning.startswith("run_001:") and "diagnostic only" in warning
    assert [w for w in result["warnings"] if "diagnostic only" in w] == [warning]
    assert "warnings" not in control
    assert "warning" not in result["current"]["static_model"]["mesh"]


def _static_run(zf, run_id, force, fault="", *, height=3, density_card=None, second_set=None,
                first_set="2", cload_rows=None, provenance=None):
    prefix = f"simulation/runs/{run_id}/"
    inp, frd = prefix + "solver_input.inp", prefix + "outputs/result.frd"
    stamp = "2026-01-01T10:00:00Z"
    title = f"AIENG run_id={run_id}"
    zf.writestr(prefix + "solver_run.json", json.dumps({
        "run_id": run_id, "solver": "CalculiX", "state": "completed", "analysis_type": "static",
        "solved": fault != "failed", "return_code": 0, "started_at": stamp,
        "input_files": [inp], "output_files": [frd],
    }))
    setup = {"LOAD_001": ["load_001"]}
    extra_set = ""
    loads = f"*CLOAD\nLOAD_001,1,{force}\n"
    if second_set is not None:
        setup["LOAD_002"] = ["load_002"]
        extra_set = f"*NSET,NSET=LOAD_002\n{second_set}\n"
        loads = f"*CLOAD\n2,1,{force}\n1,1,{100 - force}\n"
    if cload_rows is not None:
        loads = f"*CLOAD\n{cload_rows}\n"
    zf.writestr(prefix + "deck_provenance.json", json.dumps({
        "run_id": run_id, "solver_input": inp, "generated_at_utc": stamp,
        "geometry_revision": 0, "setup_nsets": setup,
        **(provenance or {}),
    }))
    material = ("*SOLID SECTION, ELSET=EALL, MATERIAL=TEST\n*MATERIAL, NAME=TEST\n"
                f"*ELASTIC\n70000,0.3\n{density_card}") if density_card is not None else ""
    zf.writestr(inp, f"*HEADING\n{title}\nGenerated at: {stamp}\n*NODE\n1,0,0,0\n2,1,0,0\n"
                f"3,0,2,0\n4,0,0,{height}\n*ELEMENT,TYPE=C3D4,ELSET=EALL\n1,1,2,3,4\n"
                f"{material}*NSET,NSET=BC_001\n1,3,4\n*NSET,NSET=LOAD_001\n{first_set}\n"
                f"{extra_set}*BOUNDARY\nBC_001,1,3,0\n*STEP\n*STATIC\n"
                f"{loads}*NODE FILE\nU,RF\n*END STEP\n")

    def row(node, x, y=0, z=0):
        return f" -1{node:10d}{x:12.5E}{y:12.5E}{z:12.5E}\n"

    if fault == "foreign":
        title = "AIENG run_id=run_001"
    reaction = 0 if fault == "unbalanced" else -force
    header = "  100CL  101 1.000000000           4                     0    1           1\n"
    zf.writestr(frd, f"    1C\n    1U{title}\n    1UGenerated at: {stamp}\n"
                "    2C                         4                                     1\n"
                + row(1, 0) + row(2, 1) + row(3, 0, 2) + row(4, 0, 0, height) + " -3\n"
                + header + " -4  DISP        3    1\n -5  D1\n -5  D2\n -5  D3\n"
                + row(1, 0) + row(2, 1) + row(3, 0) + row(4, 0) + " -3\n"
                + header + " -4  FORC        3    1\n -5  F1\n -5  F2\n -5  F3\n"
                + row(1, reaction) + ("" if fault == "partial" else row(2, force))
                + row(3, 0) + row(4, 0)
                + " -3\n 9999\n")


@pytest.mark.parametrize("invalid", [
    {}, {"element_size_mm": True}, {"element_size_mm": 0}, {"element_size_mm": -1},
    {"element_size_mm": "2"}, {"element_size_mm": float("inf")},
    {"element_size_mm": 3, "solver_input": "other.inp"},
    {"element_size_mm": 3, "run_id": "run_001"},
])
def test_target_size_only_from_matching_provenance(tmp_path, invalid):
    pkg = tmp_path / "sizes.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        _static_run(zf, "run_001", 50, provenance={"element_size_mm": 2.5})
        _static_run(zf, "run_002", 50, provenance=invalid)
    result = compare_runs(pkg)
    assert result["baseline"]["recorded_target_element_size_mm"] == 2.5
    assert "recorded_target_element_size_mm" not in result["current"]


@pytest.mark.parametrize("rows, second", [
    ("1,1,30\n2,1,30\n3,1,10\n4,1,20", "1,2,4"),  # merged
    ("1,1,11\n2,1,9\n3,1,10\n1,1,19\n2,1,21\n4,1,20", "1,2,4"),  # same nodal sums
    ("1,1,10\n2,1,10\n3,1,10\n1,1,20\n2,1,20\n3,1,20", "1,2,3"),  # identical
    ("1,1,20\n2,1,20\n4,1,20\n1,1,10\n2,1,10\n3,1,10", "1,2,4"),  # swapped
    ("2,1,10\n1,1,10\n3,1,10\n1,1,20\n2,1,20\n4,1,20", "1,2,4"),  # node order
    ("1,1,10\n2,2,10\n3,1,10\n1,1,20\n2,1,20\n4,1,20", "1,2,4"),  # mixed DOF
    ("1,1,10\n2,1,10\n3,1,10\n1,1,20\n2,1,20", "1,2,4"),  # missing
    ("1,1,10\n2,1,10\n3,1,10\n1,1,20\n2,1,20", "1,2"),  # line
    ("1,1,10\n2,1,10\n3,1,10\n*CLOAD\n1,1,20\n2,1,20\n4,1,20", "1,2,4"),
])
def test_shared_face_evidence_requires_separate_uniform_blocks(tmp_path, rows, second):
    pkg = tmp_path / "shared.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm","force":"N"}}')
        _static_run(zf, "run_001", 30, first_set="1,2,3", second_set="1,2,4",
                    cload_rows="1,1,10\n2,1,10\n3,1,10\n1,1,20\n2,1,20\n4,1,20")
        _static_run(zf, "run_002", 30, first_set="1,2,3", second_set=second, cload_rows=rows)
    result = compare_runs(pkg)
    before, after = (result[role]["force_balance"] for role in ("baseline", "current"))
    assert before["uniform_face_loads_n"] == {"LOAD_001": [30, 0, 0], "LOAD_002": [60, 0, 0]}
    assert "uniform_face_loads_n" not in after
    for balance in (before, after):
        assert "shared" in balance["load_sets_reason"]
        assert "load_sets_n" not in balance


@pytest.mark.parametrize("invalid", ["*DENSITY\n", "*DENSITY\n0\n", "*ELASTIC\n500,0\n"])
def test_static_elasticity_only_for_absent_density_and_supported_cards(tmp_path, invalid):
    pkg = tmp_path / "elastic.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm","force":"N"}}')
        _static_run(zf, "run_001", 50, density_card="")
        _static_run(zf, "run_002", 50, density_card=invalid)
    result = compare_runs(pkg)
    before, after = (result[role]["static_model"] for role in ("baseline", "current"))
    assert before["elasticity"] == {
        "status": "reported", "unit_convention": "N-mm-s",
        "youngs_modulus_mpa": 70000, "poisson_ratio": 0.3, "density_status": "unavailable",
    }
    assert "elasticity" not in after
    for model in (before, after):
        assert model["material"]["status"] == "unknown"
        assert "mesh_mass_g" not in model


def test_comparison_uses_each_runs_material_and_supports(tmp_path):
    pkg = tmp_path / "materials.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm","force":"N","mass":"kg"}}')
        _static_run(zf, "run_001", 50, density_card="*DENSITY\n2.7e-9\n")
        _static_run(zf, "run_002", 50, density_card="*DENSITY\n7.8e-9\n")
    result = compare_runs(pkg)
    for role, grams in (("baseline", 0.0027), ("current", 0.0078)):
        model = result[role]["static_model"]
        assert model["mesh"]["volume_mm3"] == pytest.approx(1)
        assert model["mesh_mass_g"] == pytest.approx(grams)
        assert "elasticity" not in model
        assert model["setup"]["sets"]["BC_001"]["max_mm"] == [0, 2, 3]
        assert model["setup"]["concentrated_force"]["total_n"] == [50, 0, 0]


@pytest.mark.parametrize("fault, status", [
    ("", "balanced"), ("unbalanced", "unbalanced"), ("failed", "unknown"),
    ("foreign", "unknown"), ("partial", "unknown"),
])
def test_static_balance_requires_own_verified_run(tmp_path, fault, status):
    pkg = tmp_path / "forces.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm","force":"N"}}')
        _static_run(zf, "run_001", 100)
        _static_run(zf, "run_002", -200, fault)
    original = pkg.read_bytes()
    result = compare_runs(pkg, load_case_id="load_case_001")
    assert result["baseline"]["force_balance"]["applied_n"] == [100, 0, 0]
    current = result["current"]["force_balance"]
    assert current["status"] == status
    assert not any("Equal resultant" in w for w in result["warnings"])
    assert any("vectors differ" in w for w in result["warnings"]) == (status != "unknown")
    if status == "unknown":
        assert "applied_n" not in current
        assert "static_model" not in result["current"]
    else:
        assert current["applied_n"] == [-200, 0, 0]
    if status != "balanced":
        assert any(f"run_002: Static force balance: {status}" in w for w in result["warnings"])
    missing = compare_runs(pkg, load_case_id="other")
    assert all("force_balance" not in missing[k] for k in ("baseline", "current"))
    assert pkg.read_bytes() == original


@pytest.mark.parametrize("second_set, reason", [("1", None), ("1,2", "shared"), ("3", "outside")])
def test_same_net_force_with_swapped_or_uncertain_load_sets(tmp_path, second_set, reason):
    pkg = tmp_path / "split.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm","force":"N"}}')
        _static_run(zf, "run_001", 25, second_set="1")
        _static_run(zf, "run_002", 75, second_set=second_set)
    result = compare_runs(pkg)
    before, after = (result[role]["force_balance"] for role in ("baseline", "current"))
    assert before["status"] == after["status"] == "balanced"
    assert before["applied_n"] == after["applied_n"] == [100, 0, 0]
    assert before["load_sets_n"] == {"LOAD_001": [25, 0, 0], "LOAD_002": [75, 0, 0]}
    if reason:
        assert reason in after["load_sets_reason"]
        assert "load_sets_n" not in after
    else:
        assert after["load_sets_n"] == {"LOAD_001": [75, 0, 0], "LOAD_002": [25, 0, 0]}
        assert "load_sets_reason" not in after


def test_equal_resultants_do_not_establish_setup_equivalence(tmp_path):
    pkg = tmp_path / "equal.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm","force":"N"}}')
        for run in ("run_001", "run_002"):
            _static_run(zf, run, 100)
    warnings = compare_runs(pkg)["warnings"]
    assert any("Equal resultant forces do not establish" in w for w in warnings)
    assert not any("vectors differ" in w for w in warnings)


def test_force_comparison_preserves_differences_below_report_precision(tmp_path):
    pkg = tmp_path / "rounded.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm","force":"N"}}')
        _static_run(zf, "run_001", 25)
        _static_run(zf, "run_002", 25.000001)
    result = compare_runs(pkg)
    assert result["current"]["force_balance"]["applied_n"] == [25.000001, 0, 0]
    assert "mesh_mass_g" not in result["current"]["static_model"]
    assert any("six significant digits" in w and "1e-06 N" in w for w in result["warnings"])
    assert not any("vectors differ" in w for w in result["warnings"])
