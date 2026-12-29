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
import hashlib
import json
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager
from aieng.replace_file import replace_file
from aieng.zip_copy import copy_member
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
        restoring = tool_name in {"cad.restore_snapshot", "cad.undo"}
        if restoring and not filecmp.cmp(pkg_path, dest, shallow=False):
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
        if not restoring:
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
            f"Up to {_MAX_SNAPSHOTS} local checkpoints. One edit can record both before and after. "
            "Restore with cad.restore_snapshot { snapshot_id } (approval required)."
            if records
            else "No local checkpoints. Importing an .aieng file does not transfer snapshot history."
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


def _required_resources(archive: zipfile.ZipFile) -> set[str]:
    from aieng.validate import _resource_paths

    if "manifest.json" not in archive.namelist():
        return set()
    return set(_resource_paths(json.loads(archive.read("manifest.json")).get("resources", {})))


def _snapshot_cad_members(
    archive: zipfile.ZipFile,
) -> tuple[dict[str, bytes], dict[str, Any], dict[str, Any] | None]:
    from .part_materials import FEATURE_GRAPH_PATH

    members = _CAD_MEMBERS.intersection(archive.namelist())
    # A generated edit can coexist with the original import. Missing pieces
    # must not silently fall back to that older STEP pair.
    generated = "geometry/generated.step" in members or "geometry/source.py" in members
    if generated:
        members.difference_update({"geometry/normalized.step", "graph/aag.json"})
        # Even a fresh replacement can retain a required original import.
        needs_source = "geometry/source.step" in _required_resources(archive) or (
            "geometry/source.py" in members and b"imported_step(" in archive.read("geometry/source.py")
        )
        if not needs_source:
            members.discard("geometry/source.step")
    else:
        members.discard("geometry/shape_ir.json")
    changes = {name: archive.read(name) for name in members}
    if generated:
        if not (
            changes.get("geometry/source.py", b"").decode().strip()
            and (changes.get("geometry/preview.glb") or changes.get("geometry/preview.stl"))
        ):
            raise ValueError("Incomplete generated CAD snapshot")
        required = ("geometry/generated.step", "geometry/source.step") if needs_source else ("geometry/generated.step",)
    else:
        required = ("geometry/source.step", "geometry/normalized.step")
    for member in required:
        step = changes.get(member, b"").strip()
        if not (step.startswith(b"ISO-10303-21;") and step.endswith(b"END-ISO-10303-21;")):
            raise ValueError(f"Missing or invalid {member}")
    topology = json.loads(changes["geometry/topology_map.json"])
    if not (
        isinstance(topology.get("entities"), list) and topology["entities"]
        and all(isinstance(e, dict) and e.get("type") for e in topology["entities"])
    ):
        raise ValueError("Incomplete CAD snapshot")

    # A raw STEP import may have no graph. Keep absence distinct from an empty graph.
    if not generated and FEATURE_GRAPH_PATH not in changes:
        return changes, topology, None
    graph = json.loads(changes[FEATURE_GRAPH_PATH])
    if not isinstance(graph.get("features"), list):
        raise ValueError("Incomplete CAD snapshot")
    for feature in graph["features"]:
        params = feature.get("parameters") or {}
        params.pop("material", None)
        params.pop("material_properties", None)
    return changes, topology, graph


def _stage_cad_restore(package: Path, snapshot: Path, staged: Path, tool: str = "cad.restore_snapshot") -> int:
    """Build a CAD-only replacement without changing either input."""
    from .core_dependencies import _core_record_geometry_edit_status
    from .part_materials import FEATURE_GRAPH_PATH, assigned_materials
    from .project_io import compute_topology_hash

    state_path = "state/revalidation_status.json"
    mapping_path = "simulation/cae_mapping.json"
    with zipfile.ZipFile(snapshot) as old, zipfile.ZipFile(package) as live:
        if len(set(old.namelist())) != len(old.namelist()) or old.testzip() is not None:
            raise ValueError("Invalid snapshot archive")
        changes, topology, graph = _snapshot_cad_members(old)

        # Material assignments share the feature graph with CAD parameters.
        names = set(live.namelist())
        if graph is not None:
            current = assigned_materials(json.loads(live.read(FEATURE_GRAPH_PATH))) if FEATURE_GRAPH_PATH in names else {}
            for feature in graph["features"]:
                if feature.get("name") in current:
                    params = feature.get("parameters") or {}
                    feature["parameters"] = {**params, **current[feature["name"]]}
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
            state, triggering_tool=tool,
            affected_artifacts=["results/*", "simulation/mesh/*", "simulation/runs/*", "cae/*", "analysis/field_regions.json"],
        )
        changes[state_path] = json.dumps(state, indent=2).encode()
        from aieng.cae_result_summary import (
            POSTPROCESSING_SUMMARY_PATH, RESULT_SUMMARY_PATH,
            generate_cae_result_summary, generate_postprocessing_markdown,
        )

        views = names & {RESULT_SUMMARY_PATH, POSTPROCESSING_SUMMARY_PATH}
        replaced = _CAD_MEMBERS | _INVALIDATED | changes.keys() | views
        with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as out:
            for item in live.infolist():
                if item.filename not in replaced:
                    copy_member(out, item, live)
            for name, data in changes.items():
                out.writestr(name, data)
        # Refresh only existing derived views, not solver evidence or the catalog.
        if views:
            summary = generate_cae_result_summary(staged)
            summary["source"]["package_path"] = "."
            with zipfile.ZipFile(staged, "a", zipfile.ZIP_DEFLATED) as out:
                if RESULT_SUMMARY_PATH in views:
                    out.writestr(RESULT_SUMMARY_PATH, json.dumps(summary, indent=2))
                if POSTPROCESSING_SUMMARY_PATH in views:
                    out.writestr(POSTPROCESSING_SUMMARY_PATH, generate_postprocessing_markdown(summary, {}))
        return state["current_geometry_revision"]


def _revision(package: Path) -> str:
    with zipfile.ZipFile(package) as archive:
        member = "state/revalidation_status.json"
        state = json.loads(archive.read(member)) if member in archive.namelist() else {}
        revision = state.get("current_geometry_revision", 0)
        if type(revision) is not int or revision < 0:
            raise ValueError("Invalid geometry revision")
        return str(revision)


def _cad_digest(package: Path) -> str:
    # Bind the live CAD, not analysis, preview caches or material assignments.
    with zipfile.ZipFile(package) as archive:
        if len(set(archive.namelist())) != len(archive.namelist()):
            raise ValueError("Duplicate package members")
        members, _, graph = _snapshot_cad_members(archive)
        parts = {name: hashlib.sha256(data).hexdigest() for name, data in members.items()
                 if name.endswith((".step", ".py", "topology_map.json", "shape_ir.json"))}
        return hashlib.sha256(json.dumps([graph, parts], sort_keys=True).encode()).hexdigest()


def _backup_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write_history(directory: Path, project_id: str, current: Path, before: dict[str, Any], redo: bool) -> None:
    # Project-local, never read an undo pointer out of an uploaded package.
    sid = before["snapshot_id"]
    target = directory / f"{sid}.aieng"
    record = {
        "project_id": project_id, "revision_id": _revision(current), "redo": redo,
        "cad": _cad_digest(current), "snapshot_id": sid, "sha256": _backup_digest(target),
    }
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        staged = Path(tmp) / "undo.json"
        staged.write_text(json.dumps(record), encoding="utf-8")
        staged.replace(directory / "undo.json")


def before_edit(settings: Any, project_id: str, tool: str) -> dict[str, Any] | None:
    """Reuse the last post-edit snapshot only when it is the exact current package."""
    from .project_io import require_project_package

    try:
        directory = _snapshots_dir(settings, project_id)
        package = require_project_package(settings, project_id)
        rows = _read_manifest(directory / _MANIFEST_NAME)
        if rows:
            sid = rows[-1].get("snapshot_id", "")
            path = directory / f"{sid}.aieng"
            if (_SNAPSHOT_ID_RE.fullmatch(sid) and path.is_file() and not path.is_symlink()
                    and filecmp.cmp(package, path, shallow=False)):
                return rows[-1]
    except Exception:
        return None
    return record_snapshot(settings, project_id, tool)


def record_undo(settings: Any, project_id: str, before: dict[str, Any] | None) -> None:
    """Bind the immediately preceding snapshot to the committed edit under its package lock."""
    from .project_io import require_project_package

    if not before:
        return
    try:
        directory = _snapshots_dir(settings, project_id)
        package = require_project_package(settings, project_id)
        target = directory / f"{before['snapshot_id']}.aieng"
        if int(_revision(target)) < int(_revision(package)) or _revision(package) == "0":
            _cad_digest(target)
            _write_history(directory, project_id, package, before, False)
    except Exception:
        # Like record_snapshot, never fail a committed edit. Older history is
        # revision-bound, so it cannot be applied to this newer edit.
        return


def _history_target(directory: Path, project_id: str, package: Path) -> tuple[Path, bool, str]:
    try:
        entry = json.loads((directory / "undo.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(
            "No local undo or redo record. For a received project, open the previous .aieng "
            "in a separate project. The original STEP may predate several edits."
        ) from exc
    sid = entry["snapshot_id"]
    if not (_SNAPSHOT_ID_RE.fullmatch(sid) and entry["project_id"] == project_id
            and type(entry["redo"]) is bool and entry["revision_id"] == _revision(package)
            and entry["cad"] == _cad_digest(package)):
        raise ValueError("No matching reversible edit")
    target = directory / f"{sid}.aieng"
    rows = _read_manifest(directory / _MANIFEST_NAME)
    if sum(row.get("snapshot_id") == sid for row in rows) != 1 or target.is_symlink():
        raise ValueError("Missing or damaged undo snapshot")
    return target, entry["redo"], entry["sha256"]


def _history(directory: Path, project_id: str, package: Path) -> tuple[Path, bool]:
    target, redo, digest = _history_target(directory, project_id, package)
    if digest != _backup_digest(target):
        raise ValueError("Missing or damaged undo snapshot")
    return target, redo


def _local_history_file(path: Path) -> None:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Expected a project-local history file")


@contextmanager
def undo_geometry(settings: Any, project_id: str, expected: str):
    """Keep the live package locked through export of a verified one-undo CAD member."""
    from .project_io import get_project, require_project_package
    from .runtime_registry.aieng import _copy_valid_package

    package = require_project_package(settings, project_id)
    directory = _snapshots_dir(settings, project_id)
    with FileLock(str(package) + ".lock", timeout=30), tempfile.TemporaryDirectory() as work:
        original = package.stat()
        if expected != _revision(package):
            raise ValueError("Refresh the current revision")
        if directory.resolve() != directory.parent.resolve() / directory.name:
            raise ValueError("Expected project-local snapshots")
        _local_history_file(directory / "undo.json")
        _local_history_file(directory / _MANIFEST_NAME)
        target, redo, digest = _history_target(directory, project_id, package)
        if redo:
            raise ValueError("Only redo is available")
        _local_history_file(target)
        # Verify the exact private copy we read, not a path subsequently reopened.
        snapshot = Path(work) / "undo.aieng"
        if _copy_valid_package(target, snapshot, hash_package=True) != digest:
            raise ValueError("Damaged undo snapshot")
        with zipfile.ZipFile(snapshot) as archive:
            changes, topology, _ = _snapshot_cad_members(archive)
            member = "geometry/generated.step" if "geometry/generated.step" in changes else "geometry/normalized.step"
            current = package.stat()
            if (get_project(settings, project_id)["id"] != project_id
                    or require_project_package(settings, project_id) != package
                    or current.st_ino != original.st_ino or current.st_mtime_ns != original.st_mtime_ns):
                raise ValueError("Project changed during export")
            yield archive, member, topology


def history_flags(settings: Any, project_id: str) -> dict[str, bool]:
    """Return only the operation currently available for the project's live CAD."""
    from .project_io import require_project_package

    try:
        package = require_project_package(settings, project_id)
        _, redo = _history(_snapshots_dir(settings, project_id), project_id, package)
        return {"can_undo": not redo, "can_redo": redo}
    except Exception:
        return {"can_undo": False, "can_redo": False}


def _stage_change(package: Path, staged: Path, revision: int, redo: bool) -> dict[str, Any]:
    """Include the change record in the same commit as the restored geometry."""
    from .cad_generation import _LAST_EDIT_DIFF_MEMBER
    from .last_edit_diff import compute_last_edit_diff

    with zipfile.ZipFile(package) as live, zipfile.ZipFile(staged, "a") as out:
        key = "geometry/topology_map.json"
        change = compute_last_edit_diff(
            json.loads(live.read(key)), json.loads(out.read(key)),
            tool="cad.redo" if redo else "cad.undo",
            from_revision_id=int(_revision(package)), to_revision_id=revision,
        )
        out.writestr(_LAST_EDIT_DIFF_MEMBER, json.dumps(change).encode())
    return change


def undo(settings: Any, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Reverse only the server-bound latest edit; callers cannot select a snapshot."""
    expected = payload.get("expected_revision_id")
    redo = payload.get("redo", False)
    if (not isinstance(project_id, str) or not project_id or type(redo) is not bool
            or not isinstance(expected, str) or not re.fullmatch(r"0|[1-9][0-9]*", expected)
            or payload.keys() - {"expected_revision_id", "redo"}):
        return {"status": "error", "code": "invalid_request",
                "message": "Provide project_id, canonical decimal expected_revision_id and optional boolean redo."}
    return _restore(settings, project_id, expected=expected, redo=redo)


def restore_snapshot(settings: Any, project_id: str, snapshot_id: str) -> dict[str, Any]:
    """Save current state, atomically restore CAD and republish the preview."""
    if not snapshot_id or not _SNAPSHOT_ID_RE.match(str(snapshot_id)):
        return {"status": "error", "code": "invalid_snapshot_id",
                "message": "snapshot_id must look like 'snap_0001'."}

    return _restore(settings, project_id, snapshot_id=snapshot_id)


def _unbound(archive: zipfile.ZipFile, validation: dict[str, Any]) -> list[str]:
    """Name known broken bindings; an empty list does not clear revalidation."""
    import yaml
    from aieng.simulation.cae_mapping_writer import mapping_target_id

    failed = set(validation["missing_face_ids"])
    failed.update(row["face_id"] for row in validation.get("face_character_mismatches", []))
    if not failed:
        return []

    # Setup can bind faces directly or by target_feature through a mapping.
    by_target: dict[str, set[str]] = {}
    if "simulation/cae_mapping.json" in archive.namelist():
        mapping = json.loads(archive.read("simulation/cae_mapping.json"))
        for row in mapping.get("mappings") or []:
            if not isinstance(row, dict):
                continue
            target = mapping_target_id(row) or row.get("cae_entity")
            if target:
                by_target.setdefault(str(target), set()).update(map(str, row.get("face_ids") or []))

    try:
        setup = yaml.safe_load(archive.read("simulation/setup.yaml"))
    except (KeyError, yaml.YAMLError, UnicodeError):
        setup = None
    names: list[str] = []
    covered: set[str] = set()
    if isinstance(setup, dict):
        for section, kind in (("loads", "Load"), ("boundary_conditions", "Support")):
            items = setup.get(section)
            if not isinstance(items, list):
                continue
            for index, item in enumerate(items, 1):
                if not isinstance(item, dict):
                    continue
                target = item.get("target_feature") or item.get("id")
                ids = item.get("target_face_ids")
                faces = set(map(str, ids)) if isinstance(ids, list) else set()
                faces.update(by_target.get(str(target), ()))
                if failed.intersection(faces):
                    names.append(str(item.get("name") or item.get("id") or target or f"{kind} {index}"))
                    covered.update(faces)
    # Legacy mappings and load-case pointers may have no corresponding setup row.
    remaining = failed - covered
    for target, faces in by_target.items():
        if remaining.intersection(faces):
            names.append(target)
            covered.update(faces)
    return list(dict.fromkeys(names + sorted(failed - covered)))


def _restore(settings: Any, project_id: str, *, snapshot_id: str | None = None,
             expected: str | None = None, redo: bool = False) -> dict[str, Any]:
    from . import agent_activity, cad_generation as _cg
    from .project_io import get_project, resolve_project_path, save_project, validate_cae_topology_references

    tool = "cad.undo" if expected is not None else "cad.restore_snapshot"
    try:
        project = get_project(settings, project_id)
        if project["id"] != project_id:
            raise ValueError("Project identity mismatch")
        pkg_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    except Exception as exc:
        return {"status": "error", "code": "project_not_found", "message": f"{exc}"}

    directory = _snapshots_dir(settings, project_id)
    snap_path = directory / f"{snapshot_id}.aieng"
    if snapshot_id is not None and not snap_path.exists():
        return {"status": "error", "code": "snapshot_not_found",
                "message": f"No snapshot '{snapshot_id}' for this project."}

    if pkg_path is None or not pkg_path.is_file():
        return {"status": "error", "code": "cannot_save_current" if expected else "restore_failed",
                "message": "No current package to back up."}

    try:
        with FileLock(str(pkg_path) + ".lock", timeout=30), tempfile.TemporaryDirectory(dir=pkg_path.parent) as tmp:
            original = pkg_path.stat()
            if expected is not None:
                if expected != _revision(pkg_path):
                    return {"status": "error", "code": "revision_changed", "message": "Refresh the current revision."}
                snap_path, available_redo = _history(directory, project_id, pkg_path)
                if redo != available_redo:
                    return {"status": "error", "code": "wrong_direction", "message": "Operation not available."}
            staged = Path(tmp) / "restore.aieng"
            revision = _stage_cad_restore(pkg_path, snap_path, staged, "cad.redo" if redo else tool)
            handoff_warnings = _cg._refresh_cad_handoff(staged, settings.aieng_root)
            if expected is not None:
                change = _stage_change(pkg_path, staged, revision, redo)
                validation = validate_cae_topology_references(staged)
            with zipfile.ZipFile(staged) as archive:
                missing = _required_resources(archive).difference(archive.namelist())
                if missing:
                    raise ValueError(f"Missing required resource {min(missing)}")
                if archive.testzip() is not None:
                    raise ValueError("Corrupt staged package")
                if expected is not None:
                    unbound = _unbound(archive, validation)
                glb_bytes = archive.read("geometry/preview.glb") if "geometry/preview.glb" in archive.namelist() else None
                stl_bytes = archive.read("geometry/preview.stl") if "geometry/preview.stl" in archive.namelist() else None
            backup = record_snapshot(settings, project_id, tool)
            if not backup:
                if expected is not None:
                    return {"status": "error", "code": "cannot_save_current", "message": "Could not back up current CAD."}
                raise OSError("Could not save current package before restoring")
            if expected is not None:
                previous = (directory / "undo.json").read_bytes()
                _write_history(directory, project_id, staged, backup, not redo)
            try:
                if expected is not None:
                    project = get_project(settings, project_id)
                    if (project["id"] != project_id
                            or resolve_project_path(settings, project_id, project.get("aieng_file")) != pkg_path):
                        raise OSError("Project package changed during undo; retry")
                current = pkg_path.stat()
                if current.st_ino != original.st_ino or current.st_mtime_ns != original.st_mtime_ns:
                    raise OSError("Package changed during restore; retry")
                replace_file(staged, pkg_path)
            except Exception:
                if expected is not None:
                    (directory / "undo.json").write_bytes(previous)
                raise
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
        if expected is not None:
            agent_activity.publish({"type": "project_changed", "project_id": project_id,
                                    "source": tool, "status": "ok"})
    if expected is not None:
        return {
            "status": "ok", "project_id": project_id, "geometry_id": validation["topology_hash_current"],
            "revision_id": str(revision), "undone": not redo, "can_undo": redo, "can_redo": not redo,
            **({"warnings": handoff_warnings} if handoff_warnings else {}),
            "change": change, "requires_revalidation": True, "unbound": unbound,
            "missing_face_ids": validation.get("missing_face_ids", []),
            "face_character_mismatches": validation.get("face_character_mismatches", []),
        }
    return {
        "status": "ok",
        "project_id": project_id,
        **({"warnings": handoff_warnings} if handoff_warnings else {}),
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
