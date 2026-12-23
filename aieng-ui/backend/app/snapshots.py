"""Lightweight .aieng package snapshots for reversible CAD iteration.

After a successful CAD mutation (``cad.execute_build123d`` / ``cad.edit_parameter``
/ ``cad.replace_part`` / ``cad.remove_part``) the current package is copied to
``data/projects/<id>/snapshots/<snapshot_id>.aieng`` and a one-line metadata
record is appended to ``snapshots/manifest.jsonl``. This gives the agent and the
user an undo timeline without growing the package itself.

- ``record_snapshot`` is best-effort and never raises — a snapshot failure must
  not fail the CAD tool that triggered it.
- ``list_snapshots`` returns only the tiny manifest metadata (never package
  bytes into agent context).
- ``restore_snapshot`` saves the current package, restores CAD only and marks
  downstream analysis stale (approval-gated at the tool layer).
- Snapshots are bounded to the most recent ``_MAX_SNAPSHOTS`` to cap disk use;
  older ones are pruned (files + manifest rows).
"""
from __future__ import annotations

import filecmp
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from filelock import FileLock

from .config import now_iso

_MAX_SNAPSHOTS = 20
_SNAPSHOT_DIRNAME = "snapshots"
_MANIFEST_NAME = "manifest.jsonl"
_SNAPSHOT_ID_RE = re.compile(r"^snap_\d{4,}$")


def _snapshots_dir(settings: Any, project_id: str) -> Path:
    from .project_io import project_dir

    return project_dir(settings, project_id) / _SNAPSHOT_DIRNAME


def _manifest_path(settings: Any, project_id: str) -> Path:
    return _snapshots_dir(settings, project_id) / _MANIFEST_NAME


def _read_manifest(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if isinstance(rec, dict):
                out.append(rec)
    except Exception:
        return []
    return out


def _write_manifest(path: Path, records: list[dict[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(r) + "\n" for r in records),
        encoding="utf-8",
    )


def _package_metadata(pkg_path: Path) -> dict[str, Any]:
    """Best-effort part_count + named_parts from a package (for manifest rows)."""
    from .cad_generation import _named_parts_from_feature_graph

    named: list[str] = []
    part_count = 0
    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            names = zf.namelist()
            if "graph/feature_graph.json" in names:
                fg = json.loads(zf.read("graph/feature_graph.json").decode("utf-8"))
                named = _named_parts_from_feature_graph(fg)
            if "geometry/topology_map.json" in names:
                topo = json.loads(zf.read("geometry/topology_map.json").decode("utf-8"))
                part_count = sum(
                    1 for e in topo.get("entities", []) if e.get("type") == "solid"
                )
    except Exception:
        pass
    return {"part_count": part_count, "named_parts": named}


def _next_seq(records: list[dict[str, Any]]) -> int:
    """Monotonic next sequence — survives pruning so ids never collide."""
    seq = 0
    for rec in records:
        m = re.search(r"(\d+)$", str(rec.get("snapshot_id") or ""))
        if m:
            seq = max(seq, int(m.group(1)))
    return seq + 1


def _prune(snap_dir: Path, manifest_path: Path, records: list[dict[str, Any]]) -> None:
    """Keep only the most recent _MAX_SNAPSHOTS; delete older files + rows."""
    if len(records) <= _MAX_SNAPSHOTS:
        return
    drop = records[: len(records) - _MAX_SNAPSHOTS]
    keep = records[len(records) - _MAX_SNAPSHOTS :]
    for rec in drop:
        sid = rec.get("snapshot_id")
        if isinstance(sid, str) and _SNAPSHOT_ID_RE.fullmatch(sid):
            try:
                (snap_dir / f"{sid}.aieng").unlink(missing_ok=True)
            except Exception:
                pass
    _write_manifest(manifest_path, keep)


def record_snapshot(settings: Any, project_id: str, tool_name: str) -> dict[str, Any] | None:
    """Copy the current package to a new snapshot + append the manifest.

    Best-effort: returns the snapshot metadata, or ``None`` when there is no
    package yet or anything fails. Never raises — a snapshot failure must not
    fail the CAD tool that triggered it.
    """
    try:
        from .project_io import get_project, resolve_project_path

        project = get_project(settings, project_id)
        pkg_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
        if pkg_path is None or not pkg_path.exists():
            return None

        snap_dir = _snapshots_dir(settings, project_id)
        snap_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = _manifest_path(settings, project_id)
        records = _read_manifest(manifest_path)

        seq = _next_seq(records)
        while (snap_dir / f"snap_{seq:04d}.aieng").exists():
            seq += 1
        snapshot_id = f"snap_{seq:04d}"
        dest = snap_dir / f"{snapshot_id}.aieng"
        # A damaged manifest must never cause us to overwrite an existing backup.
        with pkg_path.open("rb") as src, dest.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        if tool_name == "cad.restore_snapshot" and not filecmp.cmp(pkg_path, dest, shallow=False):
            return None

        meta = _package_metadata(dest)
        record = {
            "snapshot_id": snapshot_id,
            "created_at": now_iso(),
            "tool_name": tool_name,
            "part_count": meta["part_count"],
            "named_parts": meta["named_parts"],
        }
        with manifest_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
        # Restore must not prune its own input before the commit succeeds.
        if tool_name != "cad.restore_snapshot":
            _prune(snap_dir, manifest_path, records + [record])
        return record
    except Exception:
        return None


def list_snapshots(settings: Any, project_id: str, limit: int = _MAX_SNAPSHOTS) -> dict[str, Any]:
    """Return the most-recent snapshot metadata (newest first). Read-only, tiny."""
    try:
        from .project_io import get_project

        get_project(settings, project_id)  # 404s on unknown project
    except Exception as exc:
        return {"status": "error", "code": "project_not_found", "message": f"{exc}"}

    records = _read_manifest(_manifest_path(settings, project_id))
    try:
        n = max(1, int(limit))
    except (TypeError, ValueError):
        n = _MAX_SNAPSHOTS
    newest_first = list(reversed(records))[:n]
    return {
        "status": "ok",
        "project_id": project_id,
        "count": len(records),
        "snapshots": newest_first,
        "message": (
            "Restore any of these with cad.restore_snapshot { snapshot_id } "
            "(approval-gated). Snapshots are the most recent "
            f"{_MAX_SNAPSHOTS} successful CAD mutations."
            if records
            else "No snapshots yet — they are recorded after each successful CAD mutation."
        ),
    }


# Restore each CAD source family as a unit. Never inherit a higher-priority
# STEP, cached preview or last-edit verdict from the outgoing package.
_CAD_MEMBERS = {
    "geometry/generated.step", "geometry/source.py", "geometry/topology_map.json",
    "geometry/source.step", "geometry/normalized.step", "graph/aag.json",
    "geometry/shape_ir.json",
    "geometry/preview.glb", "geometry/preview.stl", "graph/feature_graph.json",
    "graph/brep_graph.json", "graph/entity_index.json", "ai/brep_digest.md",
    "diagnostics/topology_id_stability.json",
}
_INVALIDATED = {
    "geometry/model.step", "geometry/part.step", "state/last_edit_diff.json",
    "preview.glb", "preview.stl", "viewer/model.glb", "viewer/model.stl",
}


def _snapshot_cad_members(archive: zipfile.ZipFile) -> dict[str, bytes]:
    members = _CAD_MEMBERS.intersection(archive.namelist())
    # A generated edit can coexist with the original import. Missing pieces
    # must not silently fall back to that older STEP pair.
    generated = "geometry/generated.step" in members or "geometry/source.py" in members
    if generated:
        members.difference_update({"geometry/source.step", "geometry/normalized.step", "graph/aag.json"})
    else:
        members.discard("geometry/shape_ir.json")
    changes = {name: archive.read(name) for name in members}
    if generated:
        if not (
            changes.get("geometry/source.py", b"").decode().strip()
            and (changes.get("geometry/preview.glb") or changes.get("geometry/preview.stl"))
        ):
            raise ValueError("Incomplete generated CAD snapshot")
        required = ("geometry/generated.step",)
    else:
        required = ("geometry/source.step", "geometry/normalized.step")
    for member in required:
        step = changes.get(member, b"").strip()
        if not (step.startswith(b"ISO-10303-21;") and step.endswith(b"END-ISO-10303-21;")):
            raise ValueError(f"Missing or invalid {member}")
    return changes


def _stage_cad_restore(package: Path, snapshot: Path, staged: Path) -> int:
    """Build a CAD-only replacement without changing either input."""
    from .core_dependencies import _core_record_geometry_edit_status
    from .part_materials import FEATURE_GRAPH_PATH, assigned_materials
    from .project_io import compute_topology_hash

    state_path = "state/revalidation_status.json"
    mapping_path = "simulation/cae_mapping.json"
    with zipfile.ZipFile(snapshot) as old, zipfile.ZipFile(package) as live:
        if len(set(old.namelist())) != len(old.namelist()) or old.testzip() is not None:
            raise ValueError("Invalid snapshot archive")
        changes = _snapshot_cad_members(old)
        topology = json.loads(changes["geometry/topology_map.json"])
        graph = json.loads(changes[FEATURE_GRAPH_PATH])
        if not (
            isinstance(topology.get("entities"), list) and topology["entities"]
            and all(isinstance(e, dict) and e.get("type") for e in topology["entities"])
            and isinstance(graph.get("features"), list)
        ):
            raise ValueError("Incomplete CAD snapshot")

        # Material assignments share the feature graph with CAD parameters.
        names = set(live.namelist())
        current = assigned_materials(json.loads(live.read(FEATURE_GRAPH_PATH))) if FEATURE_GRAPH_PATH in names else {}
        for feature in graph["features"]:
            params = feature.get("parameters")
            if isinstance(params, dict):
                params.pop("material", None)
                params.pop("material_properties", None)
            if feature.get("name") in current:
                feature["parameters"] = {**(params or {}), **current[feature["name"]]}
        changes[FEATURE_GRAPH_PATH] = json.dumps(graph, indent=2).encode()

        if mapping_path in names or "simulation/setup.yaml" in names or any(
            name.startswith("simulation/load_cases/") for name in names
        ):
            mapping = json.loads(live.read(mapping_path)) if mapping_path in names else {"mappings": []}
            mapping.update(
                stale=True, stale_at=now_iso(), stale_reason="CAD snapshot restored; revalidate face bindings",
                topology_hash_at_stale=compute_topology_hash(topology),
            )
            changes[mapping_path] = json.dumps(mapping, indent=2).encode()

        state = json.loads(live.read(state_path)) if state_path in names else {}
        # Some CAD rebuilds clear the status. Never reuse a retained deck or mesh revision.
        revision = state.get("current_geometry_revision", 0)
        for name in names:
            if name == "simulation/mesh/mesh_metadata.json" or (
                name.startswith("simulation/runs/") and name.endswith("/deck_provenance.json")
            ):
                saved = json.loads(live.read(name)).get("geometry_revision")
                if isinstance(saved, int):
                    revision = max(revision, saved)
        state["current_geometry_revision"] = revision
        state = _core_record_geometry_edit_status(
            state, triggering_tool="cad.restore_snapshot",
            affected_artifacts=["results/*", "simulation/mesh/*", "simulation/runs/*", "cae/*", "analysis/field_regions.json"],
        )
        changes[state_path] = json.dumps(state, indent=2).encode()
        replaced = _CAD_MEMBERS | _INVALIDATED | changes.keys()
        with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as out:
            for item in live.infolist():
                if item.filename not in replaced:
                    out.writestr(item, live.read(item))
            for name, data in changes.items():
                out.writestr(name, data)
        return state["current_geometry_revision"]


def restore_snapshot(settings: Any, project_id: str, snapshot_id: str) -> dict[str, Any]:
    """Save current state, atomically restore CAD and republish the preview."""
    from . import cad_generation as _cg
    from .project_io import get_project, resolve_project_path, save_project

    if not snapshot_id or not _SNAPSHOT_ID_RE.match(str(snapshot_id)):
        return {"status": "error", "code": "invalid_snapshot_id",
                "message": "snapshot_id must look like 'snap_0001'."}

    try:
        project = get_project(settings, project_id)
    except Exception as exc:
        return {"status": "error", "code": "project_not_found", "message": f"{exc}"}

    snap_path = _snapshots_dir(settings, project_id) / f"{snapshot_id}.aieng"
    if not snap_path.exists():
        return {"status": "error", "code": "snapshot_not_found",
                "message": f"No snapshot '{snapshot_id}' for this project."}

    pkg_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if pkg_path is None or not pkg_path.is_file():
        return {"status": "error", "code": "restore_failed", "message": "No current package to back up."}

    try:
        with FileLock(str(pkg_path) + ".lock", timeout=30), tempfile.TemporaryDirectory(dir=pkg_path.parent) as tmp:
            original = pkg_path.stat()
            staged = Path(tmp) / "restore.aieng"
            revision = _stage_cad_restore(pkg_path, snap_path, staged)
            with zipfile.ZipFile(staged) as archive:
                if archive.testzip() is not None:
                    raise ValueError("Corrupt staged package")
                glb_bytes = archive.read("geometry/preview.glb") if "geometry/preview.glb" in archive.namelist() else None
                stl_bytes = archive.read("geometry/preview.stl") if "geometry/preview.stl" in archive.namelist() else None
            backup = record_snapshot(settings, project_id, "cad.restore_snapshot")
            if not backup:
                raise OSError("Could not save current package before restoring")
            current = pkg_path.stat()
            if current.st_ino != original.st_ino or current.st_mtime_ns != original.st_mtime_ns:
                raise OSError("Package changed during restore; retry")
            staged.replace(pkg_path)
    except Exception as exc:
        return {"status": "error", "code": "restore_failed", "message": f"{exc}"}

    try:
        manifest = _manifest_path(settings, project_id)
        _prune(snap_path.parent, manifest, _read_manifest(manifest))
    except Exception:
        pass

    meta = _package_metadata(pkg_path)
    project.update(
        **meta, source_step=None, web_asset=None, web_asset_format=None,
        preview_info=None, last_validation_ok=None, status="converted",
    )
    if glb_bytes or stl_bytes:
        project["status"] = "viewer_ready_glb" if glb_bytes else "viewer_ready_stl"
        _cg._publish_preview_to_viewer(settings, project_id, project, glb_bytes, stl_bytes)
    else:
        save_project(settings, project)
    return {
        "status": "ok",
        "project_id": project_id,
        "restored_from": snapshot_id,
        "backup_snapshot_id": backup["snapshot_id"],
        "current_geometry_revision": revision,
        "requires_revalidation": True,
        "part_count": meta["part_count"],
        "named_parts": meta["named_parts"],
        "message": (
            f"Restored CAD from '{snapshot_id}'. Current CAE setup and runs retained; "
            "revalidate face bindings and rerun before using results."
        ),
    }
