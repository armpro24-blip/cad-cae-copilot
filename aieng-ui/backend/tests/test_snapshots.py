"""Tests for lightweight .aieng package snapshots (undo timeline)."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from app.config import Settings

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


def _make_settings(tmp_path: Path) -> Settings:
    workspace = tmp_path / "workspace"
    return Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )


def _make_project(settings: Settings, name: str) -> str:
    from app.main import default_project, save_project
    return save_project(settings, default_project(name))["id"]


def _topology_bbox_x(settings: Settings, project_id: str) -> float:
    from app.main import project_dir
    from app.project_io import get_project
    project = get_project(settings, project_id)
    pkg = project_dir(settings, project_id) / project["aieng_file"]
    with zipfile.ZipFile(pkg, "r") as zf:
        topo = json.loads(zf.read("geometry/topology_map.json"))
    solid = next(e for e in topo["entities"] if e.get("type") == "solid")
    bb = solid["bounding_box"]
    return bb[3] - bb[0]


# ── pure helpers ─────────────────────────────────────────────────────────────

def test_next_seq_is_monotonic_and_survives_pruning() -> None:
    from app import snapshots

    assert snapshots._next_seq([]) == 1
    assert snapshots._next_seq([{"snapshot_id": "snap_0003"}, {"snapshot_id": "snap_0007"}]) == 8


def test_prune_keeps_most_recent(tmp_path: Path, monkeypatch) -> None:
    from app import snapshots

    monkeypatch.setattr(snapshots, "_MAX_SNAPSHOTS", 3)
    manifest = tmp_path / "manifest.jsonl"
    records = []
    for i in range(1, 6):
        sid = f"snap_{i:04d}"
        (tmp_path / f"{sid}.aieng").write_bytes(b"pkg")
        records.append({"snapshot_id": sid})

    snapshots._prune(tmp_path, manifest, records)

    assert not (tmp_path / "snap_0001.aieng").exists()
    assert not (tmp_path / "snap_0002.aieng").exists()
    assert (tmp_path / "snap_0005.aieng").exists()
    kept = [r["snapshot_id"] for r in snapshots._read_manifest(manifest)]
    assert kept == ["snap_0003", "snap_0004", "snap_0005"]


def test_record_snapshot_without_package_is_noop(tmp_path: Path) -> None:
    from app import snapshots

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "no-geo")
    assert snapshots.record_snapshot(settings, pid, "cad.execute_build123d") is None


def test_list_snapshots_empty(tmp_path: Path) -> None:
    from app import snapshots

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "empty")
    out = snapshots.list_snapshots(settings, pid)
    assert out["status"] == "ok" and out["count"] == 0 and out["snapshots"] == []


def test_restore_validates_id_and_existence(tmp_path: Path) -> None:
    from app import snapshots

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "restore-validate")
    assert snapshots.restore_snapshot(settings, pid, "nope")["code"] == "invalid_snapshot_id"
    assert snapshots.restore_snapshot(settings, pid, "snap_0099")["code"] == "snapshot_not_found"


@pytest.fixture
def recovery_project(tmp_path: Path):
    from app import snapshots
    from app.project_io import default_project, project_dir, save_project

    settings = _make_settings(tmp_path)
    project = save_project(settings, {**default_project("restore"), "aieng_file": "part.aieng"})
    pid = project["id"]
    package = project_dir(settings, pid) / project["aieng_file"]
    for version, material in [(1, "steel"), (2, "aluminum")]:
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("manifest.json", "{}")
            archive.writestr("geometry/generated.step", f"ISO-10303-21;\nDATA;\n#{version};\nEND-ISO-10303-21;")
            archive.writestr("geometry/source.py", f"length = {version}")
            archive.writestr("geometry/preview.stl", f"preview {version}")
            archive.writestr("geometry/topology_map.json", json.dumps({
                "entities": [{"type": "face", "id": f"face_{version}"}],
            }))
            archive.writestr("graph/feature_graph.json", json.dumps({
                "features": [{"name": "base", "parameters": {"length": version, "material": material}}],
            }))
            archive.writestr("simulation/setup.yaml", (
                f"material: {material}\nloads: [{{target_face_ids: [face_{version}]}}]\n"
                "boundary_conditions: [{type: fixed}]"
            ))
            archive.writestr("simulation/cae_mapping.json", json.dumps({
                "mappings": [{"face_ids": [f"face_{version}"]}],
            }))
        if version == 1:
            assert snapshots.record_snapshot(settings, pid, "cad.execute_build123d")
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("geometry/preview.glb", "later preview")
        archive.writestr("graph/brep_graph.json", "{}")
        for rid, revision in [("run_001", 4), ("run_002", 5)]:
            prefix = f"simulation/runs/{rid}/"
            archive.writestr(prefix + "solver_run.json", json.dumps({
                "run_id": rid, "state": "completed", "solved": True,
            }))
            archive.writestr(prefix + "deck_provenance.json", json.dumps({"geometry_revision": revision}))
            archive.writestr(prefix + "outputs/result.frd", rid)
        archive.writestr("results/computed_metrics.json", '{"metrics_source":{"run_id":"run_002"}}')
    return settings, pid, package


@pytest.mark.parametrize("attributed", [True, False])
def test_undo_marks_stored_and_live_results_historical(recovery_project, attributed):
    from app import snapshots
    from app.cad_generation import _replace_member
    from aieng.cae_result_summary import (
        compare_design_targets_for_package, generate_cae_result_summary,
        generate_postprocessing_markdown, write_design_target_comparisons_package,
    )

    settings, pid, package = recovery_project
    metrics = {
        "metrics_source": {"run_id": "run_002"} if attributed else {},
        "load_cases": [{"id": "lc1", "metrics": {"max_displacement": {"value": 0.25, "unit": "mm"}}}],
    }
    _replace_member(package, "results/computed_metrics.json", json.dumps(metrics).encode())
    with zipfile.ZipFile(package, "a") as archive:
        # A fresh solve can refresh summaries before clearing the previous undo marker.
        archive.writestr("state/revalidation_status.json", json.dumps({
            "current_geometry_revision": 5, "requires_revalidation": attributed, "triggering_tool": "cad.undo",
        }))
        archive.writestr("task/design_targets.yaml", json.dumps({"targets": [{
            "target_id": "limit", "target_type": "maximum_displacement", "unit": "mm",
            "comparator": "<=", "threshold": 1,
        }]}))
    current = generate_cae_result_summary(package)
    assert current["result_contract"]["claim_tier"] == "executed_solver_result"
    assert current["targets"]["items"][0]["met"] is True
    assert current["design_target_comparisons"]["items"][0]["status"] == "pass"
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("results/result_summary.json", json.dumps(current))
        archive.writestr("results/postprocessing_summary.md", generate_postprocessing_markdown(current, {}))
    assert compare_design_targets_for_package(package)["summary"]["pass"] == 1
    write_design_target_comparisons_package(package)
    with zipfile.ZipFile(package) as archive:
        written = json.loads(archive.read("results/result_summary.json"))
        assert written["design_target_comparisons"]["summary"]["pass"] == 1
    snapshots.record_undo(settings, pid, snapshots.list_snapshots(settings, pid)["snapshots"][0])
    result = snapshots.undo(settings, pid, {"expected_revision_id": "5"})
    assert result["status"] == "ok", result
    with zipfile.ZipFile(package) as archive:
        stored = json.loads(archive.read("results/result_summary.json"))
        markdown = archive.read("results/postprocessing_summary.md").decode()
        assert json.loads(archive.read("results/computed_metrics.json")) == metrics
        assert archive.read("simulation/runs/run_002/outputs/result.frd") == b"run_002"
    live = generate_cae_result_summary(package)
    comparison = compare_design_targets_for_package(package)
    assert comparison["summary"]["unknown"] == 1
    assert "stale" in comparison["items"][0]["notes"].lower()
    write_design_target_comparisons_package(package)
    with zipfile.ZipFile(package) as archive:
        rewritten = json.loads(archive.read("results/result_summary.json"))
    for summary in (live, stored, rewritten):
        assert summary["result_contract"]["claim_tier"] == "stale_geometry"
        assert summary["status"]["solved"] is True
        assert "historical" in summary["llm_summary"]["one_line"].lower()
        assert "stale" in summary["status"]["warnings"][0].lower()
        assert summary["targets"]["items"][0]["met"] == "unknown"
        assert summary["design_target_comparisons"]["items"][0]["status"] == "unknown"
    for text in (markdown, generate_postprocessing_markdown(live, {})):
        assert text.lower().index("historical") < text.index("0.25")
        assert "met=True" not in text


def test_restore_preserves_current_analysis(recovery_project) -> None:
    from app import snapshots
    from app.project_io import validate_cae_topology_references
    from aieng.cae_result_summary import generate_cae_result_summary
    from aieng.cae_simulation_run_summary import generate_simulation_run_summary

    settings, pid, package = recovery_project
    with zipfile.ZipFile(package) as archive:
        evidence = {name: archive.read(name) for name in archive.namelist()
                    if name.startswith(("simulation/runs/", "results/", "simulation/setup.yaml"))}
    for revision in (6, 7):
        original = package.read_bytes()
        result = snapshots.restore_snapshot(settings, pid, "snap_0001")
        assert result["status"] == "ok", result
        summary = generate_simulation_run_summary(package)
        assert summary["status"]["latest_run_id"] == "run_002"
        with zipfile.ZipFile(package) as archive:
            assert {name: archive.read(name) for name in evidence} == evidence
            assert archive.read("geometry/source.py") == b"length = 1"
            assert "geometry/preview.glb" not in archive.namelist()
            assert "graph/brep_graph.json" not in archive.namelist()
            graph = json.loads(archive.read("graph/feature_graph.json"))
            assert graph["features"][0]["parameters"] == {"length": 1, "material": "aluminum"}
            state = json.loads(archive.read("state/revalidation_status.json"))
            assert state["current_geometry_revision"] == revision and state["requires_revalidation"]
        validation = validate_cae_topology_references(package)
        assert validation["cae_mapping_stale"] and not validation["valid"]
        assert validation["missing_face_ids"] == ["face_2"]
        assert generate_cae_result_summary(package)["result_contract"]["claim_tier"] == "stale_geometry"
        backup = package.parent / "snapshots" / f"{result['backup_snapshot_id']}.aieng"
        assert backup.read_bytes() == original


_EMPTY_GRAPH = b'{"features":[]}'


def _imported_snapshot(package: Path, extra: dict[str, bytes], *, graph: bytes | None = _EMPTY_GRAPH) -> bytes:
    step = b"ISO-10303-21;\nDATA;\n#1;\nEND-ISO-10303-21;"
    with zipfile.ZipFile(package.parent / "snapshots/snap_0001.aieng", "w") as archive:
        archive.writestr("geometry/source.step", step)
        archive.writestr("geometry/normalized.step", step)
        archive.writestr("geometry/topology_map.json", '{"entities":[{"type":"face","id":"imported"}]}')
        if graph is not None:
            archive.writestr("graph/feature_graph.json", graph)
        archive.writestr("graph/aag.json", '{"arcs":[]}')
        for name, data in extra.items():
            archive.writestr(name, data)
    return step


@pytest.mark.parametrize("graph", [None, _EMPTY_GRAPH])
def test_restore_import_after_generated_edit(recovery_project, tmp_path, graph) -> None:
    from app import snapshots
    from app.project_io import ensure_step_source, get_project, save_project
    from app.simulation_runner import _extract_step

    settings, pid, package = recovery_project
    step = _imported_snapshot(package, {}, graph=graph)
    project = get_project(settings, pid)
    project.update(status="viewer_ready_glb", source_step="source/old.step", web_asset="viewer/model.glb",
                   web_asset_format="glb", preview_info={"format": "glb"})
    save_project(settings, project)
    with zipfile.ZipFile(package, "a") as archive:
        for path in ("geometry/source.step", "geometry/normalized.step", "geometry/model.step",
                     "geometry/part.step", "preview.glb", "state/last_edit_diff.json", "geometry/shape_ir.json"):
            archive.writestr(path, b"old")
    result = snapshots.restore_snapshot(settings, pid, "snap_0001")
    assert result["status"] == "ok", result
    assert _extract_step(package, tmp_path).read_bytes() == step
    with zipfile.ZipFile(package) as archive:
        assert archive.read("geometry/source.step") == archive.read("geometry/normalized.step") == step
        assert json.loads(archive.read("graph/aag.json")) == {"arcs": []}
        assert ("graph/feature_graph.json" in archive.namelist()) == (graph is not None)
        assert not set(archive.namelist()).intersection({
            "geometry/source.py", "geometry/generated.step", "geometry/shape_ir.json",
            "geometry/preview.stl", "geometry/preview.glb", "preview.glb", "state/last_edit_diff.json",
        })
    restored = get_project(settings, pid)
    assert restored["status"] == "converted"
    assert all(restored[key] is None for key in ("source_step", "web_asset", "web_asset_format", "preview_info"))
    assert ensure_step_source(settings, pid, restored).read_bytes() == step

    # The generated edit's package still contained its original import. Do not
    # expose that older STEP as a second source when restoring the edit.
    edited = snapshots.restore_snapshot(settings, pid, result["backup_snapshot_id"])
    assert edited["status"] == "ok", edited
    with zipfile.ZipFile(package) as archive:
        assert archive.read("geometry/source.py") == b"length = 2"
        assert _extract_step(package, tmp_path).read_bytes() == archive.read("geometry/generated.step")
        assert "geometry/source.step" not in archive.namelist()
        assert "geometry/normalized.step" not in archive.namelist()


@pytest.mark.parametrize("undo", [False, True])
def test_generated_restore_keeps_required_baseline(recovery_project, tmp_path, undo):
    from app import snapshots
    from app.cad_generation import _replace_member
    from app.simulation_runner import _extract_step

    settings, pid, package = recovery_project
    source = "geometry/source.step"
    manifest = json.dumps({"resources": {"geometry": {"source": source}}}).encode()
    imported = _imported_snapshot(package, {"manifest.json": manifest})
    baseline = imported.replace(b"#1;", b"#3;")
    _replace_member(package, "manifest.json", manifest)
    _replace_member(package, source, baseline)
    if undo:
        snapshots.record_undo(settings, pid, snapshots.list_snapshots(settings, pid)["snapshots"][0])
        result = snapshots.undo(settings, pid, {"expected_revision_id": "0"})
        assert result["status"] == "ok", result
        restored = snapshots.undo(settings, pid, {"expected_revision_id": result["revision_id"], "redo": True})
    else:
        result = snapshots.restore_snapshot(settings, pid, "snap_0001")
        assert result["status"] == "ok", result
        restored = snapshots.restore_snapshot(settings, pid, result["backup_snapshot_id"])
    assert restored["status"] == "ok", restored
    with zipfile.ZipFile(package) as archive:
        assert archive.read("manifest.json") == manifest
        assert archive.read(source) == baseline
        assert "geometry/normalized.step" not in archive.namelist()
        assert _extract_step(package, tmp_path).read_bytes() == archive.read("geometry/generated.step")


@pytest.mark.parametrize("live", [False, True])
def test_missing_required_source_cannot_use_outgoing_step(recovery_project, live):
    from app import snapshots
    from app.cad_generation import _replace_member

    settings, pid, package = recovery_project
    target = package.parent / "snapshots/snap_0001.aieng"
    _replace_member(package if live else target, "manifest.json", b'{"resources":{"aliases":[{"base":"geometry/source.step"}]}}')
    _replace_member(package, "geometry/source.step", b"ISO-10303-21; END-ISO-10303-21;")
    original = package.read_bytes()
    assert snapshots.restore_snapshot(settings, pid, "snap_0001")["status"] == "error"
    assert package.read_bytes() == original


@pytest.mark.parametrize("extra, graph", [
    ({}, b'{"features":{}}'),
    ({"geometry/generated.step": b"ISO-10303-21;\nEND-ISO-10303-21;",
      "geometry/source.py": b"result = 1", "geometry/preview.stl": b"preview"}, None),
    ({"geometry/source.py": b"result = 1", "geometry/preview.stl": b"preview"}, _EMPTY_GRAPH),
    ({"geometry/generated.step": b"bad", "geometry/source.py": b"result = 1",
      "geometry/preview.stl": b"preview"}, _EMPTY_GRAPH),
    ({"geometry/generated.step": b"ISO-10303-21;\nEND-ISO-10303-21;", "geometry/source.py": b"result = 1"}, _EMPTY_GRAPH),
    ({"geometry/generated.step": b"ISO-10303-21;\nEND-ISO-10303-21;", "geometry/preview.stl": b"preview"}, _EMPTY_GRAPH),
])
def test_invalid_snapshot_cannot_fall_back_to_import(recovery_project, extra, graph) -> None:
    from app import snapshots

    settings, pid, package = recovery_project
    original = package.read_bytes()
    _imported_snapshot(package, extra, graph=graph)
    assert snapshots.restore_snapshot(settings, pid, "snap_0001")["status"] == "error"
    assert package.read_bytes() == original


@pytest.mark.parametrize("failure", ["corrupt", "missing_cad", "backup", "short_copy", "replace"])
def test_restore_failure_preserves_package(recovery_project, monkeypatch, failure) -> None:
    from app import snapshots

    settings, pid, package = recovery_project
    original = package.read_bytes()
    target = package.parent / "snapshots/snap_0001.aieng"
    if failure == "corrupt":
        target.write_bytes(b"not a zip")
    elif failure == "missing_cad":
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr("manifest.json", "{}")
    elif failure == "backup":
        monkeypatch.setattr(snapshots, "record_snapshot", lambda *args: None)
    elif failure == "short_copy":
        monkeypatch.setattr(snapshots.shutil, "copyfileobj", lambda src, dst: dst.write(src.read(1)))
    else:
        replace = Path.replace

        def fail_commit(self, dest):
            if dest == package:
                raise OSError("cannot commit")
            return replace(self, dest)

        monkeypatch.setattr(Path, "replace", fail_commit)
    assert snapshots.restore_snapshot(settings, pid, "snap_0001")["status"] == "error"
    assert package.read_bytes() == original


# ── end-to-end roundtrip (needs build123d) ───────────────────────────────────

def test_snapshot_record_list_restore_roundtrip(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code
    from app import snapshots

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "snap-roundtrip")

    # Build v1 (100mm long), snapshot it.
    execute_build123d_code(settings, pid, {
        "code": "from build123d import *\nbody = Box(100, 40, 10); body.label='base'\nresult = Compound(children=[body])\n",
        "thumbnail": False,
    })
    snap1 = snapshots.record_snapshot(settings, pid, "cad.execute_build123d")
    assert snap1 and snap1["snapshot_id"] == "snap_0001"
    assert "base" in snap1["named_parts"] and snap1["part_count"] == 1
    assert abs(_topology_bbox_x(settings, pid) - 100) < 1.0

    # Build v2 (200mm long), snapshot it.
    execute_build123d_code(settings, pid, {
        "code": "from build123d import *\nbody = Box(200, 40, 10); body.label='base'\nresult = Compound(children=[body])\n",
        "thumbnail": False,
    })
    snap2 = snapshots.record_snapshot(settings, pid, "cad.execute_build123d")
    assert snap2 and snap2["snapshot_id"] == "snap_0002"
    assert abs(_topology_bbox_x(settings, pid) - 200) < 1.0

    listed = snapshots.list_snapshots(settings, pid)
    assert listed["count"] == 2
    assert [s["snapshot_id"] for s in listed["snapshots"]] == ["snap_0002", "snap_0001"]  # newest first

    # Restore v1 → package geometry reverts to the 100mm box.
    restored = snapshots.restore_snapshot(settings, pid, "snap_0001")
    assert restored["status"] == "ok" and restored["restored_from"] == "snap_0001"
    assert abs(_topology_bbox_x(settings, pid) - 100) < 1.0


def test_an_edit_after_undo_does_not_give_a_loaded_face_id_to_another_face(tmp_path: Path) -> None:
    """The load sat on boss A. After undo, boss B's top took the same id and the load with it."""
    pytest.importorskip("build123d")
    from app import runtime, snapshots
    from app.cad_generation import execute_build123d_code
    from app.main import create_app
    from app.project_io import get_project, resolve_project_path
    from app.simulation_runner import normalize_cae_bindings

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid = _make_project(settings, "undo-ids")
    plate = "from build123d import *\nplate = Box(100, 40, 10)\n"

    def build(code: str) -> dict[tuple[float, float], str]:
        """Build, then return the id of each boss top by position."""
        assert execute_build123d_code(settings, pid, {"code": plate + code, "thumbnail": False})["status"] == "ok"
        package = resolve_project_path(settings, pid, get_project(settings, pid)["aieng_file"])
        with zipfile.ZipFile(package) as archive:
            faces = json.loads(archive.read("geometry/topology_map.json"))["entities"]
        return {
            (round(box[0]), round(box[3])): face["id"] for face in faces
            if face["type"] == "face" and (box := face["bounding_box"])[2] > 14.9
        }

    build("result = plate")
    snapshots.record_snapshot(settings, pid, "cad.execute_build123d")
    boss_a = build("result = plate + Pos(-30, 0, 10) * Box(10, 10, 10)")[(-35, -25)]
    setup = runtime.invoke_tool("cae.setup_static", {
        "project_id": pid, "material": "Al6061-T6", "fix": "bottom",
        "load": {"at": f"@face:{boss_a}", "force_n": 100, "direction": "-Z"},
    })
    assert setup["status"] == "ok"
    assert snapshots.restore_snapshot(settings, pid, "snap_0001")["status"] == "ok"

    assert boss_a not in build("result = plate + Pos(30, 0, 10) * Box(10, 10, 10)").values()
    package = resolve_project_path(settings, pid, get_project(settings, pid)["aieng_file"])
    # Moving the load to the matching face is allowed, but never without a report.
    assert normalize_cae_bindings(package)["rebound_from_selector"]
