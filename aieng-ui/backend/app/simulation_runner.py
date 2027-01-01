"""Simulation trigger: Gmsh mesh + CalculiX solve from AI preprocessing output.

Reads simulation/setup.yaml and simulation/cae_mapping.json from the .aieng package,
meshes the STEP geometry with Gmsh, generates a CalculiX input deck, runs the solver,
parses FRD results, and writes everything back atomically.

Graceful degradation: if Gmsh or CalculiX are not installed, returns
{"status": "tools_unavailable", "missing_tools": [...]} without raising.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from aieng.replace_file import replace_file
from aieng.zip_copy import FAST_LEVEL, copy_member
import zipfile
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aieng.cae_setup_view import SOLVER_SETTINGS_PATH
from aieng.simulation.cae_mapping_writer import mapping_target_id
from aieng.simulation.static_mesh_summary import DEGENERATE_VOL_RATIO as _DEGENERATE_VOL_RATIO
from aieng.simulation import GEOMETRY_STEP_MEMBERS
from aieng.simulation.deck_generator import (
    SYNTH_MARKER_PATH as _SYNTH_MARKER_PATH,
    source_deck_input_hash,
)

import yaml

from .config import ensure_aieng_on_path
from .local_stress import LocalGrid
from .part_materials import PartMaterialError, block_materials, solids_with_materials  # noqa: F401
from .project_io import rebind_cae_faces, validate_cae_topology_references
from .solver_memory import note_solver, require_memory
from fastapi import HTTPException


# ── Tool availability ─────────────────────────────────────────────────────────

#: Windows: the solver yields to the programs the user is working in.
SOLVER_CREATION_FLAGS = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)


def _subprocess_env() -> dict[str, str]:
    """Environment for solver subprocesses.

    Passing this EXPLICITLY is required on Windows: importing and running gmsh
    in-process corrupts the native (Win32) environment block that child
    processes inherit — ``PATH`` loses even ``System32`` — while Python's
    ``os.environ`` stays intact. Without it, any flow that meshes and then
    solves in the SAME process (sizing sweep, DOE, mesh convergence,
    ``cae.run_simulation_pipeline``) fails to launch ccx with a bare
    ``[WinError 2] file not found``, or launches a conda shim that then cannot
    find ``chcp``. Handing CreateProcess this dict bypasses the corrupted block.
    """
    return dict(os.environ)


def _find_ccx() -> list[str] | None:
    """Resolve the CalculiX argv, honouring ``AIENG_CCX_CMD``.

    Delegates to the same resolver ``cae.run_solver`` uses so every solver path
    agrees on how ccx is launched. This must NOT be a bare ``shutil.which``:
    the documented Windows setup is ``AIENG_CCX_CMD="conda run -n calculix-env
    ccx"`` (a multi-token launcher), and a bare ``ccx.exe`` path crashes there
    on missing runtime DLLs. Reading only PATH made every sweep/DOE/convergence
    variant report ``required tools unavailable: ccx`` on a correctly
    configured machine.
    """
    from .runtime_tool_registry import resolve_ccx_command

    argv, _reason = resolve_ccx_command()
    return argv


def _gmsh_available() -> bool:
    try:
        import gmsh  # noqa: F401
        return True
    except ImportError:
        return False


def check_simulation_tools() -> dict[str, Any]:
    """Return availability status of Gmsh and CalculiX."""
    ccx = _find_ccx()
    gmsh_ok = _gmsh_available()
    missing = [t for t, ok in [("gmsh", gmsh_ok), ("ccx", ccx is not None)] if not ok]
    return {
        "gmsh": gmsh_ok,
        "calculix": ccx is not None,
        # Reported as a readable string (the launcher may be multi-token, e.g.
        # "conda run -n calculix-env ccx"); callers that execute it use _find_ccx.
        "calculix_cmd": " ".join(ccx) if ccx else None,
        "ready": len(missing) == 0,
        "missing": missing,
    }


# ── Package I/O helpers ───────────────────────────────────────────────────────

LOGGER = logging.getLogger("app.simulation_runner")


def _read_member(package_path: Path, member: str) -> bytes | None:
    try:
        with zipfile.ZipFile(package_path, "r") as zf:
            return zf.read(member)
    except (FileNotFoundError, KeyError):
        # Member or package simply does not exist — callers treat this as absent.
        return None
    except Exception as exc:
        # Corrupt or unreadable package should be visible; do not hide it.
        LOGGER.warning(
            "Could not read %s from %s: %s", member, package_path, exc
        )
        return None


CANONICAL_MESH_INP_PATH = "simulation/mesh/mesh.inp"
LEGACY_MESH_INP_PATH = "simulation/mesh.inp"
MESH_METADATA_PATH = "simulation/mesh/mesh_metadata.json"


def _read_mesh_inp_member(package_path: Path) -> tuple[bytes | None, str | None]:
    """Read the package mesh deck, preferring the canonical directory layout."""
    for member in (CANONICAL_MESH_INP_PATH, LEGACY_MESH_INP_PATH):
        raw = _read_member(package_path, member)
        if raw:
            return raw, member
    return None, None


def _step_bytes(package_path: Path) -> bytes | None:
    for candidate in GEOMETRY_STEP_MEMBERS:
        raw = _read_member(package_path, candidate)
        if raw:
            return raw
    return None


def _extract_step(package_path: Path, work_dir: Path) -> Path | None:
    """Extract the geometry STEP file to work_dir. Returns path or None."""
    raw = _step_bytes(package_path)
    if not raw:
        return None
    out = work_dir / "model.step"
    out.write_bytes(raw)
    return out


def _write_results_to_package(
    package_path: Path,
    solver_log: str,
    frd_bytes: bytes | None,
    summary: dict[str, Any],
    mesh_inp_bytes: bytes | None = None,
) -> None:
    """Atomically write solver_log, optional FRD/mesh, and results_summary into the package."""
    files: dict[str, bytes] = {
        "simulation/solver_log.txt": solver_log.encode(),
        "simulation/results_summary.json": json.dumps(summary, indent=2, ensure_ascii=False).encode(),
    }
    if frd_bytes:
        files["simulation/result.frd"] = frd_bytes
    if mesh_inp_bytes:
        files[CANONICAL_MESH_INP_PATH] = mesh_inp_bytes

    tmp = package_path.with_suffix(".tmp.aieng")
    try:
        with zipfile.ZipFile(package_path, "r") as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename not in files:
                    copy_member(dst, item, src)
            for archive_path, content_bytes in files.items():
                dst.writestr(archive_path, content_bytes)
        replace_file(tmp, package_path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


# ── Gmsh meshing ──────────────────────────────────────────────────────────────

class _suppress_offthread_signal:
    """Let gmsh run in a worker thread.

    ``gmsh.initialize()`` installs a SIGINT handler via ``signal.signal()``,
    which raises ``ValueError: signal only works in main thread of the main
    interpreter`` when gmsh is called off the main thread — e.g. from FastAPI's
    sync-endpoint threadpool or the MCP runtime. Temporarily no-op
    ``signal.signal`` (only when not on the main thread) so meshing succeeds;
    losing Ctrl-C interruptibility of the mesher is an acceptable trade for a
    background mesh.
    """

    def __enter__(self) -> "_suppress_offthread_signal":
        import signal
        import threading

        self._signal = signal
        self._orig = signal.signal
        if threading.current_thread() is not threading.main_thread():
            signal.signal = lambda *_args, **_kwargs: None  # type: ignore[assignment]
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._signal.signal = self._orig


#: Default FE element order. SECOND order (C3D10) on purpose.
#:
#: Linear tets (C3D4) shear-lock in bending and are far too stiff unless the mesh
#: is very fine through the thickness. Measured on the #368 cantilever at the
#: same 6 mm size (theory: 0.1451 mm tip / 15.0 MPa root):
#:     C3D4  -> 0.0786 mm (54% of theory), 7.20 MPa (48%)   <- ~2x NON-conservative
#:     C3D10 -> 0.1438 mm (99% of theory), 14.49 MPa (97%)
#: Reporting half the real stress as an `executed_solver_result` is the worst
#: failure mode this product can have, so accuracy wins over element count.
DEFAULT_ELEMENT_ORDER = 2


def _volume_element_count(gmsh: Any) -> int:
    """How many 3D elements the current gmsh model holds."""
    _types, tags, _nodes = gmsh.model.mesh.getElements(3)
    return sum(len(t) for t in tags)


@dataclass
class _SizingPatch:
    elements_per_circle: int = 12  # 0 refines round edges only when elements fold.
    report: dict[str, Any] = field(default_factory=dict)
    original_max_node: int | None = None


@dataclass
class _SolveMesh:
    topology: dict[str, Any]
    mapping: dict[str, Any]
    quality: dict[str, Any] = field(default_factory=dict)
    original_surfaces: dict[str, set[str]] | None = None
    scoped_recipe: bool = False
    recipe_local: dict | None = None
    multi_load_recipe: bool = False
    #: Accept folds outside the solver's points, as cae.generate_mesh does. Recipes stay strict.
    allow_folded: bool = False


def _quadratic_boundary(gmsh: Any) -> dict:
    """Compare oriented Tri6 connectivity by exact coordinates: promotion can renumber nodes."""
    mesh = gmsh.model.mesh
    if list(mesh.getElements(2)[0]) != [9] or list(mesh.getElements(3)[0]) != [11]:
        raise ValueError("Expected quadratic triangles and tetrahedra")
    boundary = {}
    owners = {}
    for _, tag in gmsh.model.getEntities(2):
        ids, xyz, _ = mesh.getNodes(2, tag, True)
        nodes = dict(zip(ids, map(tuple, xyz.reshape(-1, 3)), strict=True))
        for node, point in nodes.items():
            if owners.setdefault(point, node) != node:
                raise ValueError("Ambiguous coincident boundary nodes")
        _, conn = mesh.getElementsByType(9, tag)
        if not len(conn) or set(conn) != nodes.keys():
            raise ValueError(f"Incomplete quadratic boundary on surface {tag}")
        boundary[tag] = sorted(tuple(nodes[i] for i in tri) for tri in conn.reshape(-1, 6))
    if not boundary:
        raise ValueError("Missing surface mesh")
    return boundary


def _retry_netgen(gmsh: Any, volumes: list, quality: dict) -> None:
    """Only replace the rejected quality report after checking the new quadratic mesh."""
    report = {
        "status": "failed",
        "initial_min_scaled_jacobian": quality["min_scaled_jacobian"],
        "initial_inverted_element_count": quality["inverted_element_count"],
        "initial_element_count": quality["element_count"],
    }
    quality["netgen_retry"] = report
    try:
        if "Netgen" not in gmsh.option.getString("General.BuildOptions").split():
            raise RuntimeError("Gmsh was built without Netgen")
        boundary = _quadratic_boundary(gmsh)
        mesh = gmsh.model.mesh
        mesh.setOrder(1)
        mesh.optimize("Netgen")
        mesh.setOrder(2)
        candidate = _validate_element_jacobians(gmsh)
        report.update(candidate)
        if not candidate["element_count"]:
            raise ValueError("No solid elements after Netgen retry")
        _check_volume_coverage(gmsh, volumes)
        if _quadratic_boundary(gmsh) != boundary:
            raise ValueError("Netgen changed the quadratic boundary")
        quality.update(candidate)
        report["status"] = "inverted" if candidate["inverted_element_count"] else "positive"
    except Exception as exc:
        report["error"] = str(exc) or type(exc).__name__
        if _gmsh_crashed(exc):
            raise GmshCrashError(quality) from exc
        if not quality["inverted_element_count"]:  # Nothing else would refuse the changed mesh.
            raise RuntimeError(f"Could not repair a flat element: {report['error']}") from exc


def _unfold_in_place(gmsh: Any, step_path: Path, work_dir: Path, quality: dict[str, Any], heal: bool) -> None:
    """Move nodes along the CAD to unfold elements, keeping the mesh only when every one is valid."""
    from .mesh_fold_optimizer import optimized_nodes

    report = quality["fold_optimization"] = {
        "status": "failed",
        "initial_min_scaled_jacobian": quality["min_scaled_jacobian"],
        "initial_inverted_element_count": quality["inverted_element_count"],
    }
    mesh = gmsh.model.mesh
    before: dict[int, list[float]] = {}
    try:
        moved = optimized_nodes(gmsh, step_path, work_dir, heal)
        before = {tag: list(mesh.getNode(tag)[0]) for tag in moved}
        for tag, xyz in moved.items():
            mesh.setNode(tag, xyz, [])
        candidate = _validate_element_jacobians(gmsh)
        if candidate["inverted_element_count"] or _bad_corners(gmsh)[1]:
            raise ValueError("Folded or collapsed elements remain")
        quality.update(candidate)
        report.update(status="positive", moved_nodes=len(moved))
    except Exception as exc:  # noqa: BLE001 - the remeshing steps below take over
        for tag, xyz in before.items():
            mesh.setNode(tag, xyz, [])
        report["error"] = str(exc) or type(exc).__name__


#: Refining near the folds can multiply the element count.
_FOLD_RETRY_MAX_ELEMENTS = 100_000


def _c3d10_points(gmsh: Any) -> tuple[Any, Any]:
    """Node coordinates of every C3D10 element, and which elements gmsh calls folded."""
    import numpy as np

    mesh = gmsh.model.mesh
    tags, conn = mesh.getElementsByType(11)
    ids, xyz, _ = mesh.getNodes()
    order = np.argsort(ids)
    # Gmsh and CalculiX swap the last two midside nodes.
    rows = conn.reshape(-1, 10)[:, [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]]
    points = xyz.reshape(-1, 3)[order[np.searchsorted(ids[order], rows)]]
    return points, np.array(mesh.getElementQualities(tags, "minSJ")) <= 0


def _bad_corners(gmsh: Any) -> tuple[Any, bool]:
    """Corners of every folded or collapsed tetrahedron, and whether any is collapsed."""
    points, folded = _c3d10_points(gmsh)
    collapsed = _tet_aspects_and_volume_ratios(points[:, :4])[1] < _DEGENERATE_VOL_RATIO
    return points[folded | collapsed, :4], bool(collapsed.any())


def _solver_points(gmsh: Any) -> dict[str, Any]:
    """Judge folded C3D10 elements where CalculiX integrates them.

    Gmsh's minSJ covers the whole element, so a corner where the surface meets
    itself tangentially counts as folded however fine the mesh is. CalculiX
    evaluates four points and stops only when one of those is not positive.
    """
    import numpy as np

    points, folded = _c3d10_points(gmsh)
    ratios = np.concatenate([_c3d10_det_ratios(points[i:i + 4096])[:, _SOLVER_SAMPLES].min(axis=1)
                             for i in range(0, len(points), 4096)])
    return {
        "nonpositive_element_count": int((~(ratios > 0)).sum()),
        "min_det_ratio": float(ratios.min()),
        "folded_locations_mm": points[folded, :4].mean(axis=1).round(4).tolist(),
    }


def _refine_near(gmsh: Any, corners: Any, fields: list[int], mesh_size_mm: float) -> float:
    """Halve the element size within an edge length of each given tetrahedron. Keep it elsewhere."""
    import numpy as np

    field = gmsh.model.mesh.field
    edges = np.linalg.norm(corners[:, :, None] - corners[:, None], axis=3).max(axis=(1, 2))
    for center, edge in zip(corners.mean(axis=1), edges, strict=True):
        ball = field.add("Ball")
        for name, value in (("XCenter", center[0]), ("YCenter", center[1]), ("ZCenter", center[2]),
                            ("Radius", edge), ("Thickness", 2 * edge),
                            ("VIn", edge / 2), ("VOut", mesh_size_mm)):
            field.setNumber(ball, name, float(value))
        fields.append(ball)
    smallest = field.add("Min")
    field.setNumbers(smallest, "FieldsList", fields)
    field.setAsBackgroundMesh(smallest)
    return float(edges.min() / 2)


def _judge_folded(gmsh: Any, volumes: list, quality: dict, mesh_size_mm: float, *,
                  strict_jacobian: bool = False) -> None:
    """Only non-strict meshes may keep folds outside the solver's points.

    Otherwise refine near them, up to three times.
    """
    def judge() -> dict | None:
        # A failed Netgen pass leaves a mesh that `quality` does not describe.
        failed = quality.get("netgen_retry", {}).get("status") == "failed"
        return None if strict_jacobian or failed or not quality["inverted_element_count"] else _solver_points(gmsh)

    points = judge()
    corners, collapsed = _bad_corners(gmsh)
    fields: list[int] = []
    min_size = mesh_size_mm / 8
    for attempt in range(1, 4):
        usable = not quality["inverted_element_count"] or (points and not points["nonpositive_element_count"])
        if usable and not collapsed:
            break
        if quality["element_count"] > _FOLD_RETRY_MAX_ELEMENTS:
            if strict_jacobian:
                quality["local_repair_limit"] = _FOLD_RETRY_MAX_ELEMENTS
            break
        points = None
        report = quality["fold_retry"] = {"attempts": attempt, "status": "failed"}
        try:
            if not len(corners):
                raise ValueError("No folded or collapsed element to refine near")
            min_size = min(min_size, _refine_near(gmsh, corners, fields, mesh_size_mm))
            report.update(refined_places=len(fields), min_size_mm=min_size)
            gmsh.model.mesh.clear()
            gmsh.option.setNumber("Mesh.MeshSizeMin", min_size)
            gmsh.model.mesh.generate(3)
            gmsh.model.mesh.setOrder(2)
            candidate = _validate_element_jacobians(gmsh)
            if not candidate["element_count"]:
                raise ValueError("No solid elements after refining near folds")
            _check_volume_coverage(gmsh, volumes)
            quality.update(candidate)
            if quality["inverted_element_count"] or _bad_corners(gmsh)[1]:
                _retry_netgen(gmsh, volumes, quality)
                points = judge()
            corners, collapsed = _bad_corners(gmsh)
            report["status"] = ("inverted" if quality["inverted_element_count"]
                                else "collapsed" if collapsed else "positive")
        except Exception as exc:
            report["error"] = str(exc) or type(exc).__name__
            if _gmsh_crashed(exc):
                raise GmshCrashError(quality) from exc
            if not quality["inverted_element_count"]:
                raise  # Nothing else would refuse the incomplete mesh.
            break
    if strict_jacobian and collapsed and not quality["inverted_element_count"]:
        raise ValueError("Collapsed elements remain after strict Jacobian repair")
    if points is not None and quality["inverted_element_count"]:
        quality["solver_points"] = points


def jacobian_solvable(jacobian: dict[str, Any]) -> bool:
    """No folded element, or folds only outside the points CalculiX evaluates."""
    if not jacobian.get("inverted_element_count"):
        return True
    return (jacobian.get("solver_points") or {}).get("nonpositive_element_count") == 0


class _InvalidRefinement(ValueError):
    pass


def _refine_face_boundaries(gmsh, faces: list[dict], size: float) -> None:
    # Match the actual STEP faces after fragmentation, never a mesh ELSET or
    # a guessed Gmsh tag. Include trims: their chords determine planar area.
    model = gmsh.model

    def matches_identity(tag: int, face: dict) -> bool:
        area = model.occ.getMass(2, tag)
        bounds = model.getBoundingBox(2, tag)
        # cad_generation records the entire face identity at four decimals.
        # Round only OCC values so full-precision records retain their precision.
        return (
            math.isclose(area, face["area"], rel_tol=1e-6)
            and all(abs(x - y) <= 1e-5 for x, y in zip(bounds, face["bounding_box"], strict=True))
        ) or (
            round(area, 4) == face["area"]
            and [round(x, 4) for x in bounds] == face["bounding_box"]
        )

    tags = []
    for face in faces:
        matches = [
            tag for _, tag in model.getEntities(2)
            if model.getType(2, tag) == "Plane" and matches_identity(tag, face)
        ]
        if (len(matches) != 1 or matches[0] in tags
                or len(model.getAdjacencies(2, matches[0])[0]) != 1):
            raise _InvalidRefinement(f"No unique exterior STEP face for @face:{face['id']}.")
        tags.extend(matches)
    field = model.mesh.field
    local = field.add("Constant")
    field.setNumbers(local, "SurfacesList", tags)
    field.setNumber(local, "IncludeBoundary", 1)
    field.setNumber(local, "VIn", size / 4)
    field.setAsBackgroundMesh(local)


def _refine_clearances(gmsh) -> float:
    """Keep the chords of two cylinders from crossing in the clearance between them.

    Returns the smallest element size set. A chord of length h lies h^2/8r inside its
    arc. That is an eighth of the clearance here; at a third, elements still folded.
    """
    occ, field, sizes = gmsh.model.occ, gmsh.model.mesh.field, {}
    faces = [(tag, 1 / max(gmsh.model.getCurvature(2, tag, gmsh.model.getParametrization(
                  2, tag, occ.getCenterOfMass(2, tag)))), gmsh.model.getBoundingBox(2, tag))
             for _, tag in gmsh.model.getEntities(2) if gmsh.model.getType(2, tag) == "Cylinder"]
    for (a, radius, box), (b, other, box_b) in itertools.combinations(faces, 2):
        small = min(radius, other)
        if abs(radius - other) < 0.2 * small and all(
                box[i] < box_b[i + 3] and box_b[i] < box[i + 3] for i in range(3)):
            gap = occ.getDistance(2, a, 2, b)[0]
            if 1e-6 < gap < 0.2 * small:
                for tag in (a, b):
                    sizes[tag] = min(sizes.get(tag, math.inf), math.sqrt(small * gap))
    fields = []
    for tag, size in sizes.items():
        fields.append(field.add("Constant"))
        field.setNumbers(fields[-1], "SurfacesList", [tag])
        field.setNumber(fields[-1], "IncludeBoundary", 1)
        field.setNumber(fields[-1], "VIn", size)
    if fields:
        smallest = field.add("Min")
        field.setNumbers(smallest, "FieldsList", fields)
        field.setAsBackgroundMesh(smallest)
    return min(sizes.values(), default=math.inf)


_HXT, _DELAUNAY, _FRONTAL = 10, 1, 4  # Mesh.Algorithm3D


class _NoElementsError(ValueError):
    """The mesh has no solid elements."""


def _mesh_with_gmsh(step_path: Path, work_dir: Path, mesh_size_mm: float, **options: Any) -> Path:
    """Mesh in a process of its own, so that a hang ends at a time limit and a crash leaves the server running.

    Gmsh has no time limit and its crashes end the process. Requests that share live objects
    with the caller (sizing patches and bound solves) still run here.
    """
    if options.get("solve_mesh") or options.get("sizing_patch"):
        return _mesh_here(step_path, work_dir, mesh_size_mm, **options)
    deadline = time.monotonic() + MESH_TIME_LIMIT_S
    try:
        return _mesh_in_new_process(step_path, work_dir, mesh_size_mm, deadline, **options)
    except Exception as exc:
        if not _gmsh_crashed(exc):
            raise
        LOGGER.warning("Gmsh crashed at %g mm; meshing again with Delaunay: %s", mesh_size_mm, exc)
    quality = options.get("quality_out")
    mesh = _mesh_in_new_process(step_path, work_dir, mesh_size_mm, deadline, **{**options, "algorithm_3d": _DELAUNAY})
    if quality is not None:
        quality["new_process"] = "Delaunay"
    return mesh


def _mesh_here(step_path: Path, work_dir: Path, mesh_size_mm: float, **options: Any) -> Path:
    """Mesh with HXT, or with Frontal-Delaunay and its repairs unless every HXT element is good.

    Frontal overfills long parts: 263,990 elements for a 350 mm channel, where HXT
    made 123,040 on the same surface mesh. On 70 STEP parts HXT failed on 4 that
    Frontal meshed. HXT is not repaired: a part with one HXT fold went from 47,145
    elements to 92,309. Recipes, sizing and convergence studies, refined faces and
    strict repairs keep Frontal, because their recorded results depend on it.
    See :func:`_mesh_step` for the arguments.
    """
    quality = options.get("quality_out")
    if any(options.get(key) for key in ("algorithm_3d", "solve_mesh", "sizing_patch", "local_grid",
                                        "refine_faces", "strict_jacobian")):
        return _mesh_healed(step_path, work_dir, mesh_size_mm, **options)
    try:
        mesh = _mesh_healed(step_path, work_dir, mesh_size_mm, algorithm_3d=_HXT, **options)
        if quality is not None:
            quality["algorithm_3d"] = "hxt"
        return mesh
    except MemoryError:
        raise
    except Exception as exc:
        if _gmsh_crashed(exc):
            raise
        LOGGER.info("HXT did not give a good mesh of %s, using Frontal-Delaunay: %s", step_path, exc)
    if quality is not None:
        quality.clear()  # Forget the failed attempt.
    return _mesh_healed(step_path, work_dir, mesh_size_mm, **options)


def _mesh_healed(step_path: Path, work_dir: Path, mesh_size_mm: float, **options: Any) -> Path:
    """See :func:`_mesh_step`. A part that gives no elements is meshed again with fine narrow clearances.

    The coarse circles of a pin and its hole cross in a narrow clearance. With 0.05 to
    0.2 mm around a 16 mm pin, 6 of 9 meshes had no elements. A Gmsh session that has
    raised an error makes no further mesh, so the second attempt gets its own.
    """
    quality = options.get("quality_out")
    try:
        mesh = _mesh_or_heal(step_path, work_dir, mesh_size_mm, **options)
        if (quality is None or quality["element_count"]
                or options.get("local_grid") or options.get("refine_faces")):
            return mesh
    except _NoElementsError:
        pass
    for record in (quality, options.get("mesh_diagnosis")):
        if record is not None:
            record.clear()  # Forget the failed attempt.
    return _mesh_or_heal(step_path, work_dir, mesh_size_mm, refine_clearances=True, **options)


def _mesh_or_heal(step_path: Path, work_dir: Path, mesh_size_mm: float, **options: Any) -> Path:
    """See :func:`_mesh_step`. Geometry that holds one point twice is healed and meshed again.

    A round boss flush with a side face is an example: its circle and the straight
    edge touch in two vertices at the same place, and no mesh size avoids that.
    """
    try:
        return _mesh_step(step_path, work_dir, mesh_size_mm, **options)
    except Exception as exc:
        if "different curves share nodes" not in str(exc):
            raise
        LOGGER.warning("Healing the geometry of %s before meshing: %s", step_path, exc)
        return _mesh_step(step_path, work_dir, mesh_size_mm, heal=True, **options)


def _overlaps(gmsh: Any, solids: list, pieces: list) -> str:
    """Which solids occupy the same space, from the pieces that joining them made of each. Empty if none do.

    A public assembly with 18 such places had no mesh at any size, although each of its 38 solids meshed alone.
    """
    owners: dict[int, list[int]] = {}
    for (_, solid), made in zip(solids, pieces, strict=False):
        for dim, piece in made:
            if dim == 3:
                owners.setdefault(piece, []).append(solid)
    volumes: dict[tuple[int, ...], float] = {}
    places: dict[tuple[int, ...], tuple[float, ...]] = {}
    for piece, shared in owners.items():
        if len(shared) > 1:
            key = tuple(shared)
            volumes[key] = volumes.get(key, 0.0) + gmsh.model.occ.getMass(3, piece)
            places.setdefault(key, gmsh.model.occ.getCenterOfMass(3, piece))
    if not volumes:
        return ""

    def called(solid: int) -> str:
        # Gmsh gives a path such as Shapes/ASSEMBLY/=>[0:1:1:2]/plate/=>[0:1:1:3]/SOLID.
        names = [part for part in gmsh.model.getEntityName(3, solid).split("/")
                 if part not in ("", "Shapes", "ASSEMBLY", "COMPOUND", "SOLID")
                 and not part.startswith(("=>[", "Open CASCADE STEP translator"))]
        return f"{solid} ({names[-1]})" if names else str(solid)

    worst = sorted(volumes, key=volumes.__getitem__, reverse=True)
    listed = "; ".join(
        f"{' and '.join(map(called, key))} share {volumes[key]:.3g} mm3 near "
        f"({', '.join(f'{round(v, 2) + 0:g}' for v in places[key])})" for key in worst[:5])
    more = f"; and {len(worst) - 5} more" if len(worst) > 5 else ""
    return (f" Some solids overlap, which often prevents a mesh at every size. By their number in the file: {listed}{more}. "
            "Correct them in the CAD program, or analyse the parts separately.")


def _mesh_step(
    step_path: Path,
    work_dir: Path,
    mesh_size_mm: float,
    *,
    element_order: int = DEFAULT_ELEMENT_ORDER,
    quality_out: dict[str, Any] | None = None,
    mesh_diagnosis: dict[str, Any] | None = None,
    sizing_patch: _SizingPatch | None = None,
    solve_mesh: _SolveMesh | None = None,
    local_grid: LocalGrid | None = None,
    refine_faces: list[dict] | None = None,
    strict_jacobian: bool = False,
    algorithm_3d: int = _FRONTAL,
    heal: bool = False,
    refine_clearances: bool = False,
) -> Path:
    """Mesh the STEP file with Gmsh and export a CalculiX-format .inp mesh.

    ``element_order=2`` emits quadratic tets (C3D10); ``1`` keeps linear C3D4.
    ``quality_out``, when given, receives gmsh's own Jacobian-based element
    quality (see :func:`_validate_element_jacobians`).
    """
    import gmsh

    out_inp = work_dir / "mesh.inp"
    with _suppress_offthread_signal():
        gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("model")
        gmsh.merge(str(step_path))
        gmsh.model.occ.synchronize()

        # Glue touching-but-separate solids into a conformal, connected mesh.
        # A build123d Compound of labelled feature-solids (the modeling pattern the
        # CAD guide teaches) imports as N independent OCC volumes that share
        # coincident faces but no topology — Gmsh would otherwise mesh them as N
        # disconnected bodies, so a structural solve sees the parts as free bodies
        # (singular / invalid). OCC fragment imprints the shared faces so interface
        # nodes are merged and load transfers across the joints. (#377)
        # Glue touching-but-separate solids into a conformal, connected mesh.
        # A build123d Compound of labelled feature-solids (the modeling pattern the
        # CAD guide teaches) imports as N independent OCC volumes that share
        # coincident faces but no topology — Gmsh would otherwise mesh them as N
        # disconnected bodies, so a structural solve sees the parts as free bodies
        # (singular / invalid). OCC fragment imprints the shared faces so interface
        # nodes are merged and load transfers across the joints. (#377)
        occ_volumes = gmsh.model.occ.getEntities(3)
        if len(occ_volumes) > 1:
            try:
                # The names belong to the solids as imported, so they are read before the model is synchronized.
                _, pieces = gmsh.model.occ.fragment(occ_volumes, [])
                if mesh_diagnosis is not None and (overlaps := _overlaps(gmsh, occ_volumes, pieces)):
                    mesh_diagnosis["overlaps"] = overlaps
            except Exception as exc:
                # Fragment can fail on pathological geometry; fall back to meshing
                # the volumes as-is rather than aborting the whole mesh, but warn
                # so the operator knows the mesh may be non-conformal.
                LOGGER.warning(
                    "Gmsh OCC fragment failed on multi-volume geometry: %s. "
                    "Mesh may contain disconnected bodies.", exc
                )
            gmsh.model.occ.synchronize()

        if heal:
            from .mesh_fold_optimizer import heal_geometry

            heal_geometry(gmsh)

        gmsh.option.setNumber("Mesh.CharacteristicLengthMax", mesh_size_mm)
        gmsh.option.setNumber("Mesh.CharacteristicLengthMin", mesh_size_mm / 4.0)
        gmsh.option.setNumber("Mesh.SecondOrderLinear", 0)
        gmsh.option.setNumber("Mesh.Algorithm3D", algorithm_3d)
        per_circle = sizing_patch.elements_per_circle if sizing_patch else 0
        min_size = mesh_size_mm / 8
        if refine_clearances:
            min_size = min(min_size, _refine_clearances(gmsh))
        if algorithm_3d == _HXT or refine_clearances or (per_circle and not local_grid):
            # The curvature retry below refines small holes only where elements fold. Without
            # refinement, the stress at an M3 hole in a 6 mm plate came out 13 % lower with HXT,
            # and in a 4 mm plate a sizing sweep gave 67 MPa where one analysis gives 77.
            gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", per_circle or 12)
            gmsh.option.setNumber("Mesh.MeshSizeMin", min_size)
            if algorithm_3d == _HXT or refine_clearances:
                # Small elements at a hole stay at the hole. By default they spread over the whole
                # face: a 160 x 120 x 10 mm plate with 48 small holes had 307,939 elements, now 82,363.
                # With 0 instead of -3 the volume is coarser still, but HXT's optimizer once took 80 s.
                gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", -3)

        volumes = gmsh.model.getEntities(3)
        if not volumes:
            raise RuntimeError("No 3D volumes found in STEP — cannot mesh")
        gmsh.model.addPhysicalGroup(3, [v[1] for v in volumes], tag=1, name="EALL")

        # Surface physical groups needed for NSET construction later
        surfaces = gmsh.model.getEntities(2)
        for surf_dim, surf_tag in surfaces:
            gmsh.model.addPhysicalGroup(2, [surf_tag], tag=1000 + surf_tag, name=f"SURF{surf_tag}")

        # Resolve curved support trims on the first mesh rather than trying
        # to bind a folded, coarse hole mesh before the curvature retry.
        if solve_mesh and solve_mesh.scoped_recipe:
            gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 12)
            gmsh.option.setNumber("Mesh.MeshSizeMin", mesh_size_mm / 8)
            gmsh.option.setNumber("Mesh.Algorithm3D", 1)
            if solve_mesh.recipe_local is not None:
                from .recipe_mesh import install_field

                local = solve_mesh.recipe_local
                key = "extend_refined_boundary_sizes" if local["level"] else "extend_seed_boundary_sizes"
                if key in local["rules"]:
                    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", int(local["rules"][key]))
                install_field(gmsh.model.mesh.field, local, mesh_size_mm)
        if local_grid:
            local_grid.configure(gmsh, volumes, mesh_size_mm)
        if refine_faces:
            _refine_face_boundaries(gmsh, refine_faces, mesh_size_mm)
        gmsh.model.mesh.generate(3)
        if local_grid:
            local_grid.check_count(_volume_element_count(gmsh))
        elif not refine_faces and algorithm_3d != _HXT and not _volume_element_count(gmsh):
            # Frontal-Delaunay can return zero tetrahedra with no error at all
            # (measured on a 1018-face STEP part). Delaunay sometimes succeeds
            # where it fails, and when it does not, it names the bad surface.
            diagnosis = "the default 3D algorithm produced no tetrahedra"
            gmsh.model.mesh.clear()
            gmsh.option.setNumber("Mesh.Algorithm3D", 1)  # Delaunay
            try:
                gmsh.model.mesh.generate(3)
            except Exception as exc:  # noqa: BLE001 - gmsh reports geometry defects this way
                if _gmsh_crashed(exc):
                    raise  # Another attempt in this process could end it.
                diagnosis += f"; Delaunay: {str(exc).strip() or type(exc).__name__}"
            if mesh_diagnosis is not None:
                mesh_diagnosis["retried_with"] = "delaunay"
                mesh_diagnosis["diagnosis"] = diagnosis
        if int(element_order) >= 2:
            # Promote to quadratic AFTER generation (gmsh's documented order).
            gmsh.model.mesh.setOrder(2)
        quality = _validate_element_jacobians(gmsh)
        if algorithm_3d == _HXT and (
                not quality["element_count"] or quality["inverted_element_count"]
                or int(element_order) >= 2 and _bad_corners(gmsh)[1]):
            raise InvertedElementsError(quality)
        if quality["element_count"]:
            _check_volume_coverage(gmsh, volumes)
        elif solve_mesh is not None or quality_out is None or sizing_patch is not None:
            raise _NoElementsError("No solid elements in mesh")
        if (quality_out is not None and solve_mesh is None and not local_grid and not refine_faces
                and int(element_order) >= 2 and quality["element_count"] and not quality["inverted_element_count"]
                and _bad_corners(gmsh)[1]):
            # One flat element in 24,065 had the mesh of an ordinary ribbed plate refused at 2.5, 3 and 3.5 mm.
            _retry_netgen(gmsh, volumes, quality)
        if not local_grid and not refine_faces and int(element_order) >= 2 and quality["inverted_element_count"]:
            # Preserve the fragmented OCC model and physical tags, not the mesh.
            # Moving midsides to chords would change holes and shared interfaces.
            retry = {
                "initial_min_scaled_jacobian": quality["min_scaled_jacobian"],
                "initial_inverted_element_count": quality["inverted_element_count"],
                "initial_element_count": quality["element_count"],
                "elements_per_circle": per_circle or 12,
                "min_size_mm": min_size,
                "target_size_mm": mesh_size_mm,
                "status": "failed",
            }
            quality["curvature_retry"] = retry
            try:
                if solve_mesh is not None:
                    solve_mesh.original_surfaces = _mapped_surfaces(gmsh, solve_mesh)
                gmsh.model.mesh.clear()
                gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", retry["elements_per_circle"])
                gmsh.option.setNumber("Mesh.MeshSizeMin", retry["min_size_mm"])
                gmsh.model.mesh.generate(3)
                gmsh.model.mesh.setOrder(2)
                candidate = _validate_element_jacobians(gmsh)
                if not candidate["element_count"]:
                    raise ValueError("No solid elements after curvature retry")
                _check_volume_coverage(gmsh, volumes)
                quality.update(candidate)
                retry["status"] = "inverted" if quality["inverted_element_count"] else "positive"
            except Exception as exc:
                retry["error"] = str(exc) or type(exc).__name__
                if quality_out is not None:
                    quality_out.update(quality)
                raise (GmshCrashError if _gmsh_crashed(exc) else InvertedElementsError)(quality) from exc
            # Diagnostics-only callers (cae.generate_mesh) have no solve_mesh.
            allow_folded = quality_out is not None if solve_mesh is None else solve_mesh.allow_folded
            netgen_allowed = solve_mesh is None or solve_mesh.allow_folded or (
                solve_mesh.multi_load_recipe and not solve_mesh.scoped_recipe
                and solve_mesh.recipe_local is None)
            if netgen_allowed and (sizing_patch is None or allow_folded) and element_order == 2:
                if quality["inverted_element_count"] or (allow_folded and _bad_corners(gmsh)[1]):
                    _retry_netgen(gmsh, volumes, quality)
                # After the curvature retry, not instead of it: without its finer
                # hole edges, the stress at M3 holes in a plate came out 15 % lower.
                # After Netgen, which fixes a torus in 0.3 s where the optimizer ran for 50 s.
                if (allow_folded and quality["inverted_element_count"]
                        and quality.get("netgen_retry", {}).get("status") != "failed"):
                    _unfold_in_place(gmsh, Path(step_path), work_dir, quality, heal)
                if allow_folded:
                    _judge_folded(gmsh, volumes, quality, mesh_size_mm, strict_jacobian=strict_jacobian)
            if solve_mesh is not None and allow_folded and not all(solve_mesh.original_surfaces.values()):
                # The first mesh was too coarse to match a curved outline by area. Match it here instead.
                found = _mapped_surfaces(gmsh, solve_mesh)
                solve_mesh.original_surfaces = {
                    fid: names or found[fid] for fid, names in solve_mesh.original_surfaces.items()}
        minimum = quality["min_scaled_jacobian"]
        if quality_out is not None:
            quality_out.update(quality)
        if solve_mesh is not None:
            solve_mesh.quality.update(quality)
        if not jacobian_solvable(quality) and (
            quality_out is None or sizing_patch is not None or solve_mesh is not None
        ):
            raise InvertedElementsError(quality)
        if sizing_patch is not None and minimum is not None and 0 < minimum < 0.1:
            from .local_tet_patch import reconstruct

            sizing_patch.report.update(status="unresolved", min_scaled_jacobian_before=minimum)
            sizing_patch.original_max_node = int(max(gmsh.model.mesh.getNodes()[0]))
            sizing_patch.report.update(reconstruct(gmsh))
            if sizing_patch.report["status"] != "repaired":
                # The mesh is untouched. Solve it if CalculiX can, as cae.generate_mesh does.
                points = _solver_points(gmsh)
                if points["nonpositive_element_count"]:
                    raise RuntimeError("Local Tet10 reconstruction could not clear minSJ < 0.1")
                sizing_patch.report["min_det_ratio"] = points["min_det_ratio"]
                sizing_patch.original_max_node = None
            elif solve_mesh is not None:
                solve_mesh.quality.update(_validate_element_jacobians(gmsh))
                if solve_mesh.quality["inverted_element_count"]:
                    raise InvertedElementsError(solve_mesh.quality)
        gmsh.write(str(out_inp))
    finally:
        gmsh.finalize()

    return out_inp


class InvertedElementsError(RuntimeError):
    """The mesh still has non-positive-Jacobian elements after repair."""

    def __init__(self, quality: dict[str, Any], message: str = "") -> None:
        self.quality = quality
        super().__init__(
            message or f"{quality.get('inverted_element_count')} element(s) have a non-positive "
            "Jacobian; CalculiX would abort with "
            "'nonpositive jacobian'. Re-mesh with a different mesh size or check the "
            "geometry for slivers."
        )


class GmshCrashError(InvertedElementsError):
    """Gmsh crashed while repairing the mesh; using it again could end this process."""


def _gmsh_crashed(exc: BaseException) -> bool:
    # ctypes turns a native crash into an OSError on Windows; elsewhere it ends the process.
    return isinstance(exc, GmshCrashError) or (isinstance(exc, OSError) and "access violation" in str(exc))


#: Below the 900 s after which the MCP server gives up on the backend.
MESH_TIME_LIMIT_S = 600.0


class MeshTimeoutError(RuntimeError):
    """Gmsh did not finish within the time limit."""


def _mesh_in_new_process(step_path: Path, work_dir: Path, mesh_size_mm: float, deadline: float, *,
                         quality_out: dict[str, Any] | None = None, mesh_diagnosis: dict[str, Any] | None = None,
                         **options: Any) -> Path:
    """:func:`_mesh_here` in a process that may crash or be ended at ``deadline``."""
    request, reply = work_dir / "mesh_request.json", work_dir / "mesh_reply.json"
    reply.unlink(missing_ok=True)
    request.write_text(json.dumps([str(step_path), str(work_dir), mesh_size_mm, options]), encoding="utf-8")
    try:
        done = subprocess.run(
            [sys.executable, "-c", "from app.simulation_runner import _run_mesh_request as run; run()",
             str(request), str(reply)],
            env={**_subprocess_env(), "PYTHONPATH": os.pathsep.join(filter(None, sys.path))},
            stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
            timeout=max(1.0, deadline - time.monotonic()), creationflags=SOLVER_CREATION_FLAGS)
    except subprocess.TimeoutExpired as exc:
        raise MeshTimeoutError(f"Gmsh was stopped after {MESH_TIME_LIMIT_S / 60:g} minutes") from exc
    if not reply.exists():
        raise GmshCrashError({}, f"Gmsh crashed (exit code {done.returncode})")
    result = json.loads(reply.read_text(encoding="utf-8"))
    for record, found in ((quality_out, result["quality"]), (mesh_diagnosis, result["diagnosis"])):
        if record is not None:
            record.clear()
            record.update(found)
    if result["error"] is None:
        return work_dir / "mesh.inp"
    name, message = result["error"]
    if name in ("InvertedElementsError", "GmshCrashError"):
        raise globals()[name](result["error_quality"], message)
    raise {"MemoryError": MemoryError, "ValueError": ValueError, "_NoElementsError": _NoElementsError}.get(name, RuntimeError)(message)


def _run_mesh_request() -> None:
    request, reply = map(Path, sys.argv[1:3])
    step_path, work_dir, size, options = json.loads(request.read_text(encoding="utf-8"))
    quality: dict[str, Any] = {}
    diagnosis: dict[str, Any] = {}
    error, error_quality = None, None
    try:
        _mesh_here(Path(step_path), Path(work_dir), size, quality_out=quality, mesh_diagnosis=diagnosis, **options)
    except Exception as exc:  # noqa: BLE001 - the parent process reports it
        error = ["GmshCrashError" if _gmsh_crashed(exc) else type(exc).__name__, str(exc)]
        error_quality = getattr(exc, "quality", {})
    reply.write_text(json.dumps({"quality": quality, "diagnosis": diagnosis, "error": error,
                                 "error_quality": error_quality}), encoding="utf-8")


def _check_volume_coverage(gmsh, volumes) -> None:
    """A nonempty mesh may still omit a body from a multi-volume model."""
    if len(volumes) > 1:
        for _, tag in volumes:
            if not any(len(ids) for ids in gmsh.model.mesh.getElements(3, tag)[1]):
                raise ValueError(f"No solid elements in volume {tag}")


def _validate_element_jacobians(gmsh: Any) -> dict[str, Any]:
    """Measure raw minSJ without modifying any nodes, including CAD interfaces."""
    _types, tags, _node_tags = gmsh.model.mesh.getElements(3)
    flat = [int(t) for arr in tags for t in arr]
    q = list(gmsh.model.mesh.getElementQualities(flat, "minSJ")) if flat else []
    if len(q) != len(flat) or not all(math.isfinite(v) for v in q):
        raise ValueError("Missing or non-finite Gmsh minSJ")
    return {
        "metric": "gmsh minSJ (minimum scaled Jacobian over the element)",
        "element_count": len(flat),
        "min_scaled_jacobian": float(min(q)) if q else None,
        "inverted_element_count": sum(1 for v in q if v <= 0),
        "straightened_element_count": 0,
    }


# ── Node parsing ──────────────────────────────────────────────────────────────

def _parse_inp_nodes(inp_path: Path) -> dict[int, tuple[float, float, float]]:
    """Parse node coordinates from a Gmsh-generated CalculiX .inp file."""
    nodes: dict[int, tuple[float, float, float]] = {}
    in_node_section = False
    for line in inp_path.read_text(errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("**"):
            continue
        if stripped[0] == "*":
            in_node_section = stripped.split(",", 1)[0].strip().upper() == "*NODE"
        elif in_node_section:
            parts = stripped.split(",")
            if len(parts) >= 4:
                try:
                    nid = int(parts[0])
                    nodes[nid] = (float(parts[1]), float(parts[2]), float(parts[3]))
                except ValueError:
                    pass
    return nodes


# ── Mesh preview: surface wireframe + element stats ───────────────────────────

# Corner-node face indices for common CalculiX 3D solid elements.
# Only the corner nodes are used for wireframe extraction; mid-side nodes
# (quadratic elements) are ignored so the overlay stays lightweight.
_ELEMENT_FACE_CORNERS: dict[str, tuple[tuple[int, ...], ...]] = {
    "C3D4": ((0, 1, 2), (0, 3, 1), (1, 3, 2), (2, 3, 0)),
    "C3D10": ((0, 1, 2), (0, 3, 1), (1, 3, 2), (2, 3, 0)),
    "C3D8": ((0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)),
    "C3D8R": ((0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)),
    "C3D8I": ((0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)),
    "C3D20": ((0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)),
    "C3D6": ((0, 1, 2), (3, 5, 4), (0, 3, 4, 1), (1, 4, 5, 2), (2, 5, 3, 0)),
    "C3D15": ((0, 1, 2), (3, 5, 4), (0, 3, 4, 1), (1, 4, 5, 2), (2, 5, 3, 0)),
    "C3D5": ((0, 1, 2, 3), (0, 4, 1), (1, 4, 2), (2, 4, 3), (3, 4, 0)),
    "C3D13": ((0, 1, 2, 3), (0, 4, 1), (1, 4, 2), (2, 4, 3), (3, 4, 0)),
}


def _element_corner_count(element_type: str) -> int | None:
    """Return the number of corner nodes for a supported element type, or None."""
    mapping: dict[str, int] = {
        "C3D4": 4, "C3D10": 4,
        "C3D8": 8, "C3D8R": 8, "C3D8I": 8, "C3D20": 8,
        "C3D6": 6, "C3D15": 6,
        "C3D5": 5, "C3D13": 5,
    }
    return mapping.get(element_type.upper())


def _parse_inp_elements(inp_path: Path) -> list[dict[str, Any]]:
    """Parse solid-element connectivity from a Gmsh-generated CalculiX .inp file.

    Returns a list of ``{id, type, nodes}`` dicts.  Element types that are not
    3D solids (e.g. *SHELL, *BEAM) are skipped.
    """
    elements: list[dict[str, Any]] = []
    current_type: str | None = None
    pending = ""
    for line in inp_path.read_text(errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("**"):
            continue
        if stripped[0] == "*":
            pending = ""
            current_type = None
            if stripped.split(",", 1)[0].strip().upper() != "*ELEMENT":
                continue
            for token in stripped.split(","):
                key_value = token.strip().split("=", 1)
                if len(key_value) == 2 and key_value[0].strip().upper() == "TYPE":
                    current_type = key_value[1].strip().upper()
            continue
        if not current_type or not current_type.startswith("C3D"):
            continue
        if pending:
            stripped = pending + stripped
            elements.pop()  # replace the incomplete record with its continuation
        parts = stripped.removesuffix(",").split(",")
        try:
            eid = int(parts[0])
        except ValueError:
            continue
        width = _TET_TYPES.get(current_type)
        pending = stripped if stripped.endswith(",") and (not width or len(parts) <= width) else ""
        try:
            node_ids = [int(p) for p in parts[1:]]
        except ValueError:
            node_ids = []  # retain ID for broken-connectivity diagnostics
        elements.append({"id": eid, "type": current_type, "nodes": node_ids})
    return elements


def _extract_surface_wireframe(
    nodes: dict[int, tuple[float, float, float]],
    elements: list[dict[str, Any]],
) -> tuple[list[list[float]], list[list[int]]]:
    """Extract the surface wireframe of a solid mesh.

    Returns ``(coords, edges)`` where ``coords`` are ``[x, y, z]`` surface node
    coordinates in model frame (mm) and ``edges`` are zero-based ``[i, j]`` pairs.
    """
    if not nodes or not elements:
        return [], []

    face_counts: dict[tuple[int, ...], int] = {}
    for element in elements:
        element_type = element["type"].upper()
        face_defs = _ELEMENT_FACE_CORNERS.get(element_type)
        if not face_defs:
            continue
        corner_ids = element["nodes"]
        if len(corner_ids) < (_element_corner_count(element_type) or 0):
            continue
        for face in face_defs:
            face_node_ids = tuple(sorted(corner_ids[i] for i in face))
            face_counts[face_node_ids] = face_counts.get(face_node_ids, 0) + 1

    surface_faces = [face for face, count in face_counts.items() if count == 1]

    edge_set: set[tuple[int, int]] = set()
    for face in surface_faces:
        for k in range(len(face)):
            a, b = face[k], face[(k + 1) % len(face)]
            if a == b:
                continue
            edge_set.add((a, b) if a < b else (b, a))

    referenced_ids = {nid for edge in edge_set for nid in edge}
    if not referenced_ids:
        return [], []

    compact_map: dict[int, int] = {}
    coords: list[list[float]] = []
    for nid in sorted(referenced_ids):
        compact_map[nid] = len(coords)
        x, y, z = nodes[nid]
        coords.append([x, y, z])

    edges = [[compact_map[a], compact_map[b]] for a, b in sorted(edge_set)]
    return coords, edges


#: The default element size when nothing is configured, and the floor of the
#: automatic one: small parts mesh exactly as they always have.
DEFAULT_MESH_SIZE_MM = 2.5
#: Element count the automatic size aims at. A fixed 2.5 mm on a real 315 mm
#: part (3.06e6 mm^3) meant about 1.2 million quadratic tets and a 13.7 GB
#: CalculiX run; on a 5 m assembly the mesher spent 16 minutes and failed.
AUTO_MESH_TARGET_ELEMENTS = 60_000
#: Solid volume per gmsh tetrahedron of size h, measured: about 0.16 h^3
#: (a 120 x 80 x 8 mm plate with holes gave 30,202 elements at 2.5 mm).
_TET_VOLUME_FACTOR = 0.16
#: Above this estimate a mesh is refused before gmsh starts. 1.2 million quadratic
#: tets already took CalculiX 13.7 GB; a 3.3 m part at 6 mm (54 million) never returned.
MAX_ESTIMATED_ELEMENTS = 5_000_000


def _solid_volume_mm3(package_path: Path) -> float:
    try:
        topology = json.loads(_read_member(package_path, "geometry/topology_map.json") or b"{}")
        solids = [e for e in topology.get("entities") or []
                  if isinstance(e, dict) and e.get("type") == "solid"]
        return sum(float(e.get("volume") or 0.0) for e in solids)
    except (ValueError, TypeError, AttributeError):
        return 0.0


def _too_fine_message(package_path: Path, size: float) -> str | None:
    """Why a mesh of this size could not finish, or None. An unknown volume is not judged."""
    volume = _solid_volume_mm3(package_path)
    estimate = volume / (_TET_VOLUME_FACTOR * size ** 3)
    if estimate <= MAX_ESTIMATED_ELEMENTS:
        return None
    return (
        f"A {size:g} mm mesh would need about {estimate:,.0f} elements for {volume:.3g} mm^3 of solid; the limit is "
        f"{MAX_ESTIMATED_ELEMENTS:,}. Check that the part has the size you expect (a wrong length unit makes it "
        f"25.4 or 1000 times too large), or pass a larger mesh_size_mm, such as {_auto_mesh_size_mm(package_path)[0]:g}."
    )


def _auto_mesh_size_mm(package_path: Path) -> tuple[float, str]:
    """An element size scaled to the part, with the reason, from the recorded solid volume."""
    volume = _solid_volume_mm3(package_path)
    if volume <= 0:
        return DEFAULT_MESH_SIZE_MM, (
            f"default {DEFAULT_MESH_SIZE_MM} mm: the topology records no solid volume to scale it by")
    scaled = (volume / (_TET_VOLUME_FACTOR * AUTO_MESH_TARGET_ELEMENTS)) ** (1.0 / 3.0)
    if scaled <= DEFAULT_MESH_SIZE_MM:
        return DEFAULT_MESH_SIZE_MM, (
            f"default {DEFAULT_MESH_SIZE_MM} mm: {volume:.3g} mm^3 of solid stays under about "
            f"{AUTO_MESH_TARGET_ELEMENTS:,} elements at that size")
    size = float(f"{scaled:.2g}")
    return size, (
        f"scaled to the part: {size:g} mm aims at about {AUTO_MESH_TARGET_ELEMENTS:,} elements for "
        f"{volume:.3g} mm^3 of solid (a fixed {DEFAULT_MESH_SIZE_MM} mm would be about "
        f"{volume / (_TET_VOLUME_FACTOR * DEFAULT_MESH_SIZE_MM ** 3):,.0f}). Pass mesh_size_mm to override")


def _positive_mesh_size_mm(value: Any) -> float:
    size = float(value)
    if isinstance(value, bool) or not math.isfinite(size) or size <= 0:
        raise ValueError("mesh_size_mm must be a positive finite number")
    return size


def _setup_mesh_size_mm(package_path: Path) -> float | None:
    try:
        setup = yaml.safe_load(_read_member(package_path, "simulation/setup.yaml") or b"{}")
        size = (setup.get("mesh") or {}).get("target_size_mm")
    except (yaml.YAMLError, ValueError, TypeError, AttributeError):
        return None
    if size is None:
        return None
    try:
        return _positive_mesh_size_mm(size)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f"Invalid setup.yaml mesh.target_size_mm: {exc}") from exc


def _results_mesh_size_mm(package_path: Path) -> float | None:
    try:
        summary = json.loads(_read_member(package_path, "simulation/results_summary.json") or b"{}")
        size = summary.get("mesh_size_mm")
        return _positive_mesh_size_mm(size) if size is not None else None
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def _read_mesh_target_size_mm(package_path: Path) -> float | None:
    """Resolve the next mesh target, preferring active settings to past results."""
    size = _setup_mesh_size_mm(package_path)
    if size is not None:
        return size
    raw = _read_member(package_path, SOLVER_SETTINGS_PATH)
    if raw is not None:
        try:
            settings = json.loads(raw)
            if not isinstance(settings, dict):
                raise ValueError("expected a JSON object")
            if "mesh_size_mm" in settings:
                return _positive_mesh_size_mm(settings["mesh_size_mm"])
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"Invalid {SOLVER_SETTINGS_PATH}: {exc}") from exc
    return _results_mesh_size_mm(package_path)


def _preview_mesh_size_mm(package_path: Path, mesh: bytes) -> float | None:
    # Solver settings describe the next mesh, not the deck we are displaying.
    raw = _read_member(package_path, MESH_METADATA_PATH)
    if raw:
        try:
            meta = json.loads(raw)
            if meta.get("mesh_sha256") == hashlib.sha256(mesh).hexdigest():
                return _positive_mesh_size_mm(meta["target_size_mm"])
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
            pass
    try:
        return _results_mesh_size_mm(package_path) or _setup_mesh_size_mm(package_path)
    except ValueError:
        return None


def get_mesh_preview(package_path: Path) -> dict[str, Any]:
    """Read the package mesh deck and return surface wireframe + element stats.

    The result is intentionally compact: a list of surface vertex coordinates and
    zero-based edge index pairs.  When ``mesh.inp`` is absent the response is
    ``{"available": False}`` so the UI can degrade cleanly.
    """
    package_path = Path(package_path)
    inp_bytes, mesh_path = _read_mesh_inp_member(package_path)
    if not inp_bytes:
        return {"available": False}

    with tempfile.TemporaryDirectory(prefix="aieng_mesh_preview_", ignore_cleanup_errors=True) as tmp_str:
        work = Path(tmp_str)
        inp_path = work / "mesh.inp"
        inp_path.write_bytes(inp_bytes)

        nodes = _parse_inp_nodes(inp_path)
        elements = _parse_inp_elements(inp_path)

    if not elements:
        return {
            "available": True,
            "mesh_path": mesh_path,
            "node_count": len(nodes),
            "element_count": 0,
            "element_type": None,
            "target_size_mm": _preview_mesh_size_mm(package_path, inp_bytes),
            "nodes": [],
            "edges": [],
            "quality": {"coarse_flag": False},
        }

    coords, edges = _extract_surface_wireframe(nodes, elements)
    element_type = elements[0]["type"]
    node_count = len(nodes)
    element_count = len(elements)
    target_size_mm = _preview_mesh_size_mm(package_path, inp_bytes)

    # Simple coarse-quality heuristic: fewer than 100 solid elements is treated
    # as a sanity-check warning rather than a rigorous mesh-quality verdict.
    coarse_flag = element_count < 100

    return {
        "available": True,
        "mesh_path": mesh_path,
        "node_count": node_count,
        "element_count": element_count,
        "element_type": element_type,
        "target_size_mm": target_size_mm,
        "nodes": coords,
        "edges": edges,
        "quality": {
            "coarse_flag": coarse_flag,
            "note": "Mesh appears coarse (< 100 elements)" if coarse_flag else None,
        },
    }


# ── Mesh quality diagnostics (#279) ───────────────────────────────────────────

_TET_TYPES = {"C3D4": 4, "C3D10": 10}
# A tet is degenerate (flat/collapsed) when its volume is negligible relative to
# its edge length; "poor" when it is a sliver or highly stretched. Thresholds are
# scale-invariant (volume normalized by mean-edge cubed; aspect = max/min edge).
_POOR_VOL_RATIO = 0.02
_POOR_ASPECT_RATIO = 10.0
# Advisory: less than 10% of the straight-sided local volume scale remains.
_LOW_DET_RATIO = 0.1


_FOLDED_MESSAGE = (
    "Some curved C3D10 elements fold outside the four points CalculiX evaluates. The solve runs; "
    "do not quote a stress next to locations_mm without a finer mesh."
)


def _c3d10_samples() -> tuple[Any, Any, list[tuple[int, int]]]:
    """Ten nodes, then CalculiX's four integration points; and the shape gradients there."""
    import numpy as np

    # CalculiX INP order, not Gmsh type 11 (last two edges reversed).
    edges = [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]
    corners = np.eye(4)
    b = (5 - math.sqrt(5)) / 20
    samples = np.vstack((corners, [corners[[i, j]].mean(0) for i, j in edges],
                         b + (1 - 4 * b) * corners))
    # Barycentric derivatives of Li(2Li-1) and 4LiLj in reference coordinates.
    d = np.vstack((-np.ones(3), np.eye(3)))
    gradients = np.array([
        np.vstack(((4 * bary[:, None] - 1) * d,
                   [4 * (bary[i] * d[j] + bary[j] * d[i]) for i, j in edges])).T
        for bary in samples
    ])
    return samples, gradients, edges


_SOLVER_SAMPLES = slice(10, 14)


def _c3d10_det_ratios(xyz: Any) -> Any:
    """det(J) at every sample over the absolute corner determinant, (elements, 14)."""
    import numpy as np

    offsets = xyz - xyz[:, :1]
    # (elements, samples, 3, 3)
    det = np.linalg.det(_c3d10_samples()[1] @ offsets[:, None])
    with np.errstate(divide="ignore", invalid="ignore"):
        return det / np.abs(np.linalg.det(offsets[:, 1:4]))[:, None]


def _quadratic_findings(element_ids: list[Any], points: Any) -> list[dict[str, Any]]:
    """Sample signed C3D10 det(J) relative to the absolute corner determinant.

    ``points`` holds the node coordinates, shaped (elements, 10, 3).
    """
    import numpy as np

    samples, _, edges = _c3d10_samples()
    kinds = {
        # CalculiX aborts on these.
        "nonpositive_c3d10_jacobian": ("error", 0, (
            "Nonpositive C3D10 Jacobian at a CalculiX integration point; inspect curved edges "
            "near locations_mm and remesh locally before solving.")),
        "folded_c3d10": ("warning", 0, _FOLDED_MESSAGE),
        "near_singular_c3d10": ("warning", _LOW_DET_RATIO, (
            "Near-singular C3D10 Jacobian; inspect curved edges "
            "near locations_mm and remesh locally before solving.")),
    }
    findings: dict[str, dict[str, Any]] = {}
    for start in range(0, len(points), 4096):
        xyz = points[start:start + 4096]
        ratios = _c3d10_det_ratios(xyz)  # Degenerate corner tets already failed.
        minima = ratios.min(axis=1)
        at_solver_points = ratios[:, _SOLVER_SAMPLES].min(axis=1)
        for k in np.flatnonzero(minima < _LOW_DET_RATIO):
            ratio = float(minima[k])
            eid = element_ids[start + k]
            code = ("nonpositive_c3d10_jacobian" if at_solver_points[k] <= 0
                    else "folded_c3d10" if ratio <= 0 else "near_singular_c3d10")
            if code not in findings:
                severity, threshold, message = kinds[code]
                findings[code] = {
                    "severity": severity, "code": code,
                    "count": 0, "element_ids": [], "locations_mm": [],
                    "threshold": threshold, "message": message,
                }
            finding = findings[code]
            finding["count"] += 1
            worst = ratio < finding.get("min_det_ratio", math.inf)
            if len(finding["element_ids"]) < 10 or worst:
                bary = samples[ratios[k].argmin()]
                weights = np.r_[bary * (2 * bary - 1), [4 * bary[i] * bary[j] for i, j in edges]]
                location = (weights @ xyz[k]).tolist()
                if len(finding["element_ids"]) < 10:
                    finding["element_ids"].append(eid)
                    finding["locations_mm"].append(location)
                if worst:
                    finding.update(min_det_ratio=ratio, worst_element_id=eid, location_mm=location)
    return [findings[code] for code in kinds if code in findings]


def _tet_aspects_and_volume_ratios(corners: Any) -> tuple[Any, Any]:
    """(edge aspect ratios, normalized volume ratios) of tets, ``corners`` shaped (n, 4, 3).

    For a tetrahedron all six corner-pair distances are edges, so
    ``max_edge / min_edge`` is a clean aspect metric. The volume ratio
    ``vol / mean_edge**3`` is ~0.117 for a regular tet and → 0 for a flat one.
    """
    import numpy as np

    first, second = np.triu_indices(4, 1)
    edges = np.linalg.norm(corners[:, first] - corners[:, second], axis=2)
    shortest, mean = edges.min(axis=1), edges.mean(axis=1)
    u, v, w = np.moveaxis(corners[:, 1:] - corners[:, :1], 1, 0)
    volume = np.abs(np.einsum("ij,ij->i", np.cross(u, v), w)) / 6
    return (
        np.divide(edges.max(axis=1), shortest, out=np.full(len(edges), np.inf), where=shortest > 0),
        np.divide(volume, mean ** 3, out=np.zeros(len(edges)), where=mean > 0),
    )


def compute_mesh_quality(
    nodes: dict[int, tuple[float, float, float]],
    elements: list[dict[str, Any]],
) -> dict[str, Any]:
    """Deterministic element-quality verdict for a solid mesh (#279).

    Scoped to tetrahedral elements (C3D4/C3D10 — the dominant Gmsh → CalculiX
    output); other element types are counted and reported as ``quality_not_computed``.
    Corner shape checks are augmented by sampled quadratic Jacobians for C3D10.
    A nonpositive sample fails at an integration point and warns at a node;
    small positive samples warn.
    """
    import numpy as np

    tets = [e for e in elements if str(e.get("type")) in _TET_TYPES]
    others = [e for e in elements if str(e.get("type")) not in _TET_TYPES]
    unsupported_types = sorted({str(e.get("type")) for e in others})

    base = {
        "element_count": len(elements),
        "tet_count": len(tets),
        "unsupported_element_count": len(others),
        "unsupported_element_types": unsupported_types,
        "thresholds": {
            "degenerate_volume_ratio": _DEGENERATE_VOL_RATIO,
            "poor_volume_ratio": _POOR_VOL_RATIO,
            "poor_aspect_ratio": _POOR_ASPECT_RATIO,
            "low_c3d10_det_ratio": _LOW_DET_RATIO,
        },
        "metric": "tet edge-ratio aspect + normalized volume + C3D10 det(J)/abs(corner det)",
        "note": (
            "Tetrahedra only. C3D10 samples at ten nodes and four Gauss points "
            "cannot rule out folds between samples. Set coverage is separate."
        ),
    }

    if not tets:
        base.update({
            "verdict": "unknown",
            "degenerate_element_count": 0,
            "poor_element_count": 0,
            "broken_element_count": 0,
            "degenerate_element_ids": [],
            "poor_element_ids": [],
            "broken_element_ids": [],
            "max_aspect_ratio": None,
            "mean_aspect_ratio": None,
            "worst_element_id": None,
            "findings": [{
                "severity": "info",
                "code": "quality_not_computed",
                "message": "No supported tetrahedral elements found; mesh quality was not computed.",
            }],
        })
        return base

    ids = [e.get("id") for e in tets]
    corners = np.full((len(tets), 4, 3), np.nan)
    usable = np.zeros(len(tets), dtype=bool)
    curved_rows, curved = np.empty(0, dtype=int), np.empty((0, 10, 3))
    node_ids = np.fromiter(nodes, dtype=np.int64, count=len(nodes))
    order = node_ids.argsort()
    node_ids = node_ids[order]
    coordinates = np.array(list(nodes.values()), dtype=float)[order]
    for name, width in _TET_TYPES.items():
        rows = np.array([i for i, e in enumerate(tets)
                         if e["type"] == name and len(e.get("nodes") or ()) == width], dtype=int)
        if not len(rows) or not nodes:
            continue
        used = np.array([tets[i]["nodes"] for i in rows])
        found = np.searchsorted(node_ids, used).clip(max=len(nodes) - 1)
        points = coordinates[found]
        valid = (node_ids[found] == used).all(axis=1) & np.isfinite(points).all(axis=(1, 2))
        if width == 10:
            valid &= (np.diff(np.sort(used, axis=1), axis=1) > 0).all(axis=1)
            curved_rows, curved = rows[valid], points[valid]
        corners[rows], usable[rows] = points[:, :4], valid

    aspects, volume_ratios = _tet_aspects_and_volume_ratios(corners[usable])
    usable_rows = np.flatnonzero(usable)
    flat = volume_ratios < _DEGENERATE_VOL_RATIO
    poor = ~flat & ((volume_ratios < _POOR_VOL_RATIO) | (aspects > _POOR_ASPECT_RATIO))
    broken_ids = [ids[i] for i in np.flatnonzero(~usable)]
    degenerate_ids = [ids[i] for i in usable_rows[flat]]
    poor_ids = [ids[i] for i in usable_rows[poor]]
    worst_id = ids[usable_rows[aspects.argmax()]] if len(aspects) else None

    solid = ~np.isin(curved_rows, usable_rows[flat])
    jacobian_findings = _quadratic_findings(
        [ids[i] for i in curved_rows[solid]], curved[solid])
    if degenerate_ids or broken_ids or any(f["severity"] == "error" for f in jacobian_findings):
        verdict = "fail"
    elif poor_ids or jacobian_findings:
        verdict = "warning"
    else:
        verdict = "ok"

    findings: list[dict[str, Any]] = []
    if broken_ids:
        findings.append({
            "severity": "error",
            "code": "broken_element_connectivity",
            "count": len(broken_ids),
            "element_ids": broken_ids[:10],
            "message": (
                "One or more tetrahedra have invalid or missing node references; the mesh "
                "handoff is unsafe until connectivity is fixed."
            ),
        })
    if degenerate_ids:
        findings.append({
            "severity": "error",
            "code": "degenerate_tetrahedra",
            "count": len(degenerate_ids),
            "element_ids": degenerate_ids[:10],
            "threshold": _DEGENERATE_VOL_RATIO,
            "message": (
                "Collapsed or near-flat tetrahedra detected by normalized volume; "
                "rerun meshing or repair geometry before solving."
            ),
        })
    findings.extend(jacobian_findings)
    if poor_ids:
        findings.append({
            "severity": "warning",
            "code": "poor_tetrahedra",
            "count": len(poor_ids),
            "element_ids": poor_ids[:10],
            "thresholds": {
                "poor_volume_ratio": _POOR_VOL_RATIO,
                "poor_aspect_ratio": _POOR_ASPECT_RATIO,
            },
            "max_aspect_ratio": round(float(aspects.max()), 4) if len(aspects) else None,
            "worst_element_id": worst_id,
            "message": (
                "Sliver or high-aspect tetrahedra detected; treat solver results as "
                "mesh-sensitive until the mesh is refined or regenerated."
            ),
        })
    if not findings:
        findings.append({
            "severity": "info",
            "code": "tet_quality_ok",
            "message": "Supported tetrahedral elements passed the heuristic quality checks.",
        })

    base.update({
        "verdict": verdict,
        "degenerate_element_count": len(degenerate_ids),
        "poor_element_count": len(poor_ids),
        "broken_element_count": len(broken_ids),
        "degenerate_element_ids": degenerate_ids[:50],
        "poor_element_ids": poor_ids[:50],
        "broken_element_ids": broken_ids[:50],
        "max_aspect_ratio": round(float(aspects.max()), 4) if len(aspects) else None,
        "mean_aspect_ratio": round(float(aspects.mean()), 4) if len(aspects) else None,
        "worst_element_id": worst_id,
        "findings": findings,
    })
    return base


def get_run_mesh_diagnostics(package_path: Path, run_id: str) -> dict[str, Any]:
    """Inspect only the selected archived deck, never the active mesh or mapping."""
    import zlib

    from aieng.simulation.force_balance import archived_cload_resultant
    from aieng.simulation.static_mesh_summary import mesh_summary
    from aieng.simulation.surface_loads import parse_mesh
    from .project_io import _is_safe_run_id
    from .step_load_cases import _unique_object

    result: dict[str, Any] = {
        "scope": "element_quality_only",
        "available": False,
        "verdict": "unknown",
        "limitations": "No current set coverage, volume estimate, element certification or run validation.",
    }
    if not isinstance(run_id, str) or not _is_safe_run_id(run_id) or run_id != run_id.strip():
        return {**result, "code": "invalid_run_id", "message": "Expected a safe run_id."}

    prefix = f"simulation/runs/{run_id}/"
    member = prefix + "solver_input.inp"
    provenance = prefix + "deck_provenance.json"
    result.update(run_id=run_id, solver_input_member=member)
    try:
        with zipfile.ZipFile(package_path) as zf:
            names = zf.namelist()
            if names.count(member) != 1:
                raise ValueError(f"Missing or ambiguous {member}")
            data = zf.read(member)
            digest = hashlib.sha256(data).hexdigest()
            result["solver_input_sha256"] = digest
            if names.count(provenance) != 1:
                raise ValueError(f"Missing or ambiguous {provenance}")
            record = json.loads(zf.read(provenance), object_pairs_hook=_unique_object)
            if (not isinstance(record, dict) or record.get("run_id", run_id) != run_id
                    or record.get("solver_input", member) != member):
                raise ValueError("Invalid or conflicting deck provenance")
            link = record.get("geometry_link")
            if not isinstance(link, dict) or link.get("solver_input_sha256") != digest:
                raise ValueError("Missing or mismatched solver input SHA-256 in deck provenance")

            try:
                manifest = json.loads(zf.read("manifest.json"), object_pairs_hook=_unique_object)
                units = manifest["units"]
                metric = names.count("manifest.json") == 1 and units["force"] == "N" and units["length"] == "mm"
            except Exception:
                # Optional unit evidence (even a corrupt ZIP entry) cannot invalidate mesh quality.
                metric = False

        deck = data.decode("utf-8")
        nodes, elements, sets = parse_mesh(deck, strict_nsets=True)
        summary = mesh_summary(deck, nodes, elements)
        # Curved edges preclude straight-sided volume, not sampled Jacobians.
        # Keep flat tets for the quality failure and its element IDs.
        unsupported = summary["status"] != "computed" and summary.get("reason") != "Non-midpoint C3D10 nodes"
        if unsupported and not summary.get("warning"):
            raise ValueError(summary["reason"])
        quality = compute_mesh_quality(nodes, [
            {"id": eid, "type": kind, "nodes": ids} for eid, kind, ids in elements
        ])
        if unsupported and quality["verdict"] != "fail":
            raise ValueError(summary["reason"])
        # Coincident corners give infinite aspect; keep the failing IDs JSON-safe.
        for metrics in [quality, *quality["findings"]]:
            for key in ("max_aspect_ratio", "mean_aspect_ratio"):
                if metrics.get(key) is not None and not math.isfinite(metrics[key]):
                    metrics[key] = None
        json.dumps(quality, allow_nan=False)
    except (ValueError, ArithmeticError, OSError, RuntimeError, zipfile.BadZipFile, zlib.error) as exc:
        return {**result, "code": "invalid_run_mesh", "message": str(exc)}

    try:
        if not metric:
            raise ValueError
        resultant = archived_cload_resultant(deck, nodes, sets)
    except (ValueError, KeyError, ArithmeticError):
        resultant = {"status": "unavailable", "reason": "Requires manifest mm/N and simple static nodal CLOAD."}
    findings = quality["findings"]
    return {
        **result, **quality,
        "applied_load": resultant,
        "available": quality["verdict"] != "unknown",
        "node_count": len(nodes),
        "warnings": [f["message"] for f in findings if f["severity"] == "warning"],
        "error_element_ids": sorted({
            eid for f in findings if f["severity"] == "error" for eid in f["element_ids"]
        }),
    }


def get_mesh_quality_diagnostics(package_path: Path) -> dict[str, Any]:
    """Read the package mesh deck and return an element-quality verdict.

    ``{"available": False}`` when no mesh is present so callers can degrade
    cleanly (mirrors :func:`get_mesh_preview`).
    """
    package_path = Path(package_path)
    inp_bytes, mesh_path = _read_mesh_inp_member(package_path)
    if not inp_bytes:
        return {"available": False}

    with tempfile.TemporaryDirectory(prefix="aieng_mesh_quality_", ignore_cleanup_errors=True) as tmp_str:
        inp_path = Path(tmp_str) / "mesh.inp"
        inp_path.write_bytes(inp_bytes)
        nodes = _parse_inp_nodes(inp_path)
        elements = _parse_inp_elements(inp_path)

    diagnostics = compute_mesh_quality(nodes, elements)
    diagnostics["available"] = True
    diagnostics["mesh_path"] = mesh_path
    diagnostics["node_count"] = len(nodes)
    diagnostics["element_type"] = elements[0]["type"] if elements else None

    # Surface-set coverage: does each CAE load/BC face actually catch mesh nodes?
    cae_raw = _read_member(package_path, "simulation/cae_mapping.json")
    topo_raw = _read_member(package_path, "geometry/topology_map.json")
    cae_mapping = json.loads(cae_raw) if cae_raw else {"mappings": []}
    topology = json.loads(topo_raw) if topo_raw else {}
    set_coverage = compute_set_coverage(
        nodes, topology, cae_mapping, inp_bytes.decode(errors="replace")
    )
    diagnostics["set_coverage"] = set_coverage
    diagnostics["overall_verdict"] = _combine_verdicts(
        diagnostics.get("verdict"), set_coverage.get("verdict")
    )
    return diagnostics


# ── Mesh generation (STEP -> Gmsh -> persisted mesh artifacts) ────────────────

def _write_members_to_package(package_path: Path, files: dict[str, bytes]) -> None:
    """Atomically add/replace the given members inside the .aieng package."""
    tmp = package_path.with_suffix(".meshtmp.aieng")
    try:
        with zipfile.ZipFile(package_path, "r") as src, \
             zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=FAST_LEVEL) as dst:
            for item in src.infolist():
                if item.filename not in files:
                    copy_member(dst, item, src)
            for archive_path, content_bytes in files.items():
                dst.writestr(archive_path, content_bytes)
        replace_file(tmp, package_path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


#: Elements needed across the thinnest section before a BENDING stress is
#: trustworthy, as ``{order: (reliable_at, marginal_at)}``.
#:
#: Calibrated against the #368 cantilever (100x20x10, tip load, theory
#: 0.1451 mm / 15.0 MPa), same 6 mm size, i.e. ~1.7 elements across:
#:     order 1 (C3D4)  -> 54% / 48% of theory   -> unusable
#:     order 2 (C3D10) -> 99% / 97% of theory   -> good
#: So ~1.7 quadratic elements already resolve the bending gradient (a quadratic
#: element carries a linear strain variation), while linear elements need many
#: more. The thresholds say that instead of inventing a single round number —
#: crying wolf on an accurate mesh costs credibility just like missing a bad one.
_ELEMENTS_THROUGH_THICKNESS_BANDS = {1: (6.0, 3.0), 2: (1.5, 1.0)}


#: PIRA: ceiling — this detects that the box CANNOT be trusted as a wall, and
#: then declines to name a band. It does not measure the wall. A true thickness
#: field (medial axis / ray casting) would let a hollow body keep a real
#: verdict; `cae.mesh_convergence` is the upgrade path in the meantime.
#:
#: A bounding box overstates the thin direction of a HOLLOW body by however
#: hollow it is. `2 * volume / area` is the wall thickness of a thin shell, so
#: when it falls far below the box's smallest side the two proxies contradict
#: each other and the box cannot be trusted. Deliberately a contradiction test
#: rather than a shape classifier: a tapered gusset (2V/A = 3.75 mm vs a 6 mm
#: box side, ratio 0.63) and a slender beam (6.32 vs 10, ratio 0.63) keep their
#: box verdict, while a 3 mm-walled housing (2.92 vs 40, ratio 0.07) does not.
#:
#: The comparison is against `2V/A` of the SOLID box, not the box's smallest
#: side. For a solid box `2V/A = 1 / (1/dx + 1/dy + 1/dz)`, which is only near
#: the smallest side for a plate: for a square bar it is HALF of it and for a
#: cube a third. So the side-based test refused every chunky solid — measured,
#: a 200 x 20 x 20 mm cantilever (2V/A = 9.52 vs 20) reported `band: null`
#: although its box IS its wall. Against the solid box, every solid box scores
#: exactly 1, the beam and gusset ~1 and ~0.84, and the housing 0.16.
_BBOX_CONTRADICTED_BELOW = 0.5


def _solid_box_wall(dims: list[float]) -> float:
    """`2V/A` of a solid box with these side lengths."""
    return 1.0 / sum(1.0 / d for d in dims)


class _BboxContradicted(Exception):
    """A body's own volume contradicts its bounding box as a thickness."""

    def __init__(self, body: str, bbox_mm: float, wall_mm: float) -> None:
        super().__init__(body)
        self.body = body
        self.bbox_mm = bbox_mm
        self.wall_mm = wall_mm


def _wall_from_volume(entity: dict[str, Any]) -> float | None:
    """`2 * V / A` — the wall thickness of a thin shell, or None if unknowable."""
    volume = entity.get("volume")
    area = entity.get("area") or entity.get("surface_area")
    if not isinstance(volume, (int, float)) or not isinstance(area, (int, float)):
        return None
    if volume <= 0 or area <= 0:
        return None
    return 2.0 * float(volume) / float(area)


def _package_geometry_revision(package_path: Path) -> int:
    """The geometry revision this mesh is being built for.

    Returns 0 when the package records none, matching
    `deck_generator._current_geometry_revision`. That agreement is the whole
    point: a baseline mesh is built BEFORE any edit, so recording `None` there
    would leave the comparison "unknown vs 1" and the staleness check could
    never fire on the exact sequence it exists for — baseline, edit, re-solve.
    Which is what happened on the first attempt at this fix.

    A mesh written before this field existed has no `geometry_revision` key at
    all, and the reader treats that absence as unknown; this function is only
    ever asked about a mesh being written now.
    """
    try:
        raw = _read_member(package_path, "state/revalidation_status.json")
        if not raw:
            return 0
        revision = json.loads(raw).get("current_geometry_revision")
    except Exception:  # noqa: BLE001 - a missing/unreadable status file is not fatal
        return 0
    return int(revision) if isinstance(revision, int) else 0


def thinnest_body_extent(topology: dict[str, Any] | None) -> tuple[float, str] | None:
    """Smallest wall thickness among the model's solids → (mm, body name).

    The whole-model bounding box is the wrong ruler for the canonical case: a
    120 x 80 x 6 mm plate carrying a 25 mm rib has a bbox whose smallest
    dimension is 29 mm (plate + rib), while the part that actually bends is the
    6 mm plate. Measured on that bracket at mesh 3 mm, the bbox rule reported
    ~9.8 elements "through the thinnest extent" and a `reliable` band when the
    load-bearing plate carried 2 — optimistic in exactly the direction the
    quadratic-element work exists to prevent.

    Each solid's own smallest bounding-box dimension is a much better proxy for
    its wall thickness, and the smallest across solids governs. Still a
    bounding-box heuristic, not a true thickness field: a solid whose thin
    feature is not axis-aligned (a diagonal web) is not captured, and
    ``cae.mesh_convergence`` remains the real answer.
    """
    if not isinstance(topology, dict):
        return None
    best: tuple[float, str] | None = None
    for entity in topology.get("entities") or []:
        if not isinstance(entity, dict) or entity.get("type") != "solid":
            continue
        if entity.get("assembly"):
            continue  # a wrapper compound, not a physical wall
        bbox = entity.get("bounding_box")
        if not isinstance(bbox, list) or len(bbox) != 6:
            continue
        dims = [abs(bbox[3] - bbox[0]), abs(bbox[4] - bbox[1]), abs(bbox[5] - bbox[2])]
        positive = [d for d in dims if d > 1e-9]
        if not positive:
            continue
        smallest = min(positive)
        name = str(entity.get("name") or entity.get("id") or "solid")
        wall = _wall_from_volume(entity)
        if (
            wall is not None
            and len(positive) == 3
            and wall < _BBOX_CONTRADICTED_BELOW * _solid_box_wall(positive)
        ):
            # The box says this body is `smallest` mm thick and its own volume
            # says otherwise. Measured on a 3 mm-walled housing: the box read
            # 40 mm (the OUTER envelope of a hollow shell), so ~1 element
            # through the real wall was stamped `reliable` and the credibility
            # downgrade this band exists to trigger became unreachable for
            # every thin-walled part — which is what `housing()` builds.
            #
            # `2V/A` is not used as the answer either: it conflates taper with
            # hollowness, so it would mis-rule a gusset. Neither proxy is
            # trustworthy here, and the honest report is that the band is
            # undetermined. Returning `None` would NOT say that — `None` means
            # "no usable solid data" and falls back to the mesh bounding box,
            # which for a hollow body is the same wrong 40 mm.
            raise _BboxContradicted(name, smallest, wall)
        if best is None or smallest < best[0]:
            best = (smallest, name)
    return best


def assess_mesh_accuracy(
    nodes: dict[int, tuple[float, float, float]],
    element_type: str | None,
    target_size_mm: float,
    thinnest_override: tuple[float, str] | None = None,
) -> dict[str, Any]:
    """Judge whether this mesh can carry a trustworthy BENDING stress result.

    Pure and deterministic. The product's worst failure mode is reporting a
    number it has no right to trust: on the #368 cantilever, linear tets at
    6 mm returned 48% of the analytical root stress and it was still stamped
    ``executed_solver_result``. This gives that stamp something to check.

    The signal is the count of elements across the SMALLEST overall dimension
    (the thin direction, where a bending gradient has to be resolved) together
    with the element order. It is a heuristic on the model bounding box, not a
    convergence study — ``cae.mesh_convergence`` remains the real answer, and
    the reason string says so.
    """
    order = 2 if str(element_type or "").upper() in {"C3D10", "C3D20", "C3D15"} else 1
    result: dict[str, Any] = {
        "element_order": order,
        "element_type": element_type,
        "reliable_for_bending": None,
        "reason": "",
        "recommended_action": None,
    }
    if not nodes:
        result["reason"] = "no nodes — cannot assess."
        return result

    governing_body: str | None = None
    if thinnest_override is not None and thinnest_override[0] > 0:
        thinnest, governing_body = thinnest_override
        result["measured_on"] = "thinnest_body"
        result["governing_body"] = governing_body
    else:
        xs = [c[0] for c in nodes.values()]
        ys = [c[1] for c in nodes.values()]
        zs = [c[2] for c in nodes.values()]
        extents = [max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)]
        thinnest = min(e for e in extents if e > 0) if any(e > 0 for e in extents) else 0.0
        result["measured_on"] = "model_bounding_box"
    result["thinnest_extent_mm"] = round(thinnest, 6)

    if thinnest <= 0 or target_size_mm <= 0:
        result["reason"] = "degenerate extent or mesh size — cannot assess."
        return result

    through = thinnest / float(target_size_mm)
    reliable_at, marginal_at = _ELEMENTS_THROUGH_THICKNESS_BANDS[order]
    result["elements_through_thinnest"] = round(through, 2)
    result["min_elements_required"] = reliable_at

    if through >= reliable_at:
        band = "reliable"
    elif through >= marginal_at:
        band = "marginal"
    else:
        band = "unreliable"
    result["band"] = band
    result["reliable_for_bending"] = band == "reliable"

    through_what = (
        f"{governing_body} ({thinnest:.3g} mm thick)" if governing_body
        else f"the thinnest extent ({thinnest:.3g} mm)"
    )
    where = f"~{through:.1f} order-{order} element(s) through {through_what}"
    if band == "reliable":
        result["reason"] = (
            f"{where} meets the {reliable_at:g}-element bar for bending. Results "
            f"remain mesh-dependent until cae.mesh_convergence is run."
        )
    elif band == "marginal":
        result["reason"] = (
            f"{where} — enough to resolve the bending gradient, but with little "
            f"margin. Treat as a first-pass number and confirm with "
            f"cae.mesh_convergence before relying on it."
        )
        result["recommended_action"] = (
            f"confirm with cae.mesh_convergence, or re-mesh with "
            f"mesh_size_mm <= {thinnest / reliable_at:g}"
        )
    else:
        result["reason"] = (
            f"only {where}, below the {marginal_at:g}-element minimum. Bending "
            f"stress from this mesh is likely UNDER-predicted (non-conservative) "
            f"and must not be treated as a reliable result."
        )
        result["recommended_action"] = (
            f"re-mesh with mesh_size_mm <= {thinnest / reliable_at:g}"
            + ("" if order >= 2 else " or use quadratic elements (element_order=2)")
        )
    return result


def _refinement_basis(package: Path, mesh: bytes, step_hash: str) -> tuple[float, int]:
    meta = json.loads(_read_member(package, MESH_METADATA_PATH) or b"{}")
    order = meta.get("element_order")
    if (type(order) is not int or order not in (1, 2)
            or meta.get("generator") != "gmsh" or meta.get("step_sha256") != step_hash
            or meta.get("geometry_revision") != _package_geometry_revision(package)
            or meta.get("mesh_sha256") != hashlib.sha256(mesh).hexdigest()
            or meta.get("element_type") != ("C3D4" if order == 1 else "C3D10")
            or "area_refinement" in meta):
        raise ValueError("Require current, unadjusted Gmsh mesh.")
    return _positive_mesh_size_mm(meta["target_size_mm"]), order


def _area_mismatch_faces(package: Path, work: Path, token: str, step_hash: str,
                         size: float, order: int) -> list[dict]:
    def read(name: str) -> bytes | None:
        return _read_member(package, name)

    mesh = read(CANONICAL_MESH_INP_PATH)
    if (not mesh or token != source_deck_input_hash(read)
            or _refinement_basis(package, mesh, step_hash) != (size, order)):
        raise ValueError("Require matching input_hash, size and order.")

    topology = json.loads(read(_TOPOLOGY_PATH))
    mapping = json.loads(read(_CAE_MAPPING_PATH))
    prior = work / "prior.inp"
    prior.write_bytes(mesh)
    diagnostics = {}
    methods = {}
    sets = _build_nsets(_parse_inp_nodes(prior), topology, mapping, mesh.decode(),
                        methods=methods, diagnostics=diagnostics)
    return _refinement_targets(topology, sets, methods, diagnostics)


def _refinement_targets(topology: dict, sets: dict, methods: dict, diagnostics: dict) -> list[dict]:
    issues = [issue for group in diagnostics.values() for issue in group]
    ids = {issue["face_id"] for issue in issues}
    entities = topology.get("entities") or topology.get("faces") or []
    faces = [f for f in entities if f.get("type") == "face" and f.get("id") in ids]
    if (not 1 <= len(ids) <= 4 or len(faces) != len(ids)
            or any(not nodes and methods.get(name) != "area_mismatch" for name, nodes in sets.items())
            or any(issue["candidate_count"] != 1 for issue in issues)):
        raise ValueError("Require one to four unambiguous area mismatches; inspect unresolved bindings.")
    return faces


def generate_mesh_for_package(
    package_path: Path,
    *,
    mesh_size_mm: float | None = None,
    element_order: int = DEFAULT_ELEMENT_ORDER,
    refine_area_mismatches: str | None = None,
    strict_jacobian: bool = False,
) -> dict[str, Any]:
    """Mesh the package's STEP geometry with Gmsh and persist the FE mesh.

    Writes two artifacts into the ``.aieng`` package:

    - ``simulation/mesh/mesh.inp`` — the CalculiX-format mesh deck (``*NODE`` /
      ``*ELEMENT``).
    - ``simulation/mesh/mesh_metadata.json`` — mesh stats + quality verdict.

    This produces **only the FE mesh** — it does not build NSETs, bind boundary
    conditions/loads, assemble a solver deck, or run a solver. Those remain the
    job of the setup/deck/solver tools. Mesh size is taken from the ``mesh_size_mm``
    argument, then setup.yaml, solver settings, prior results, or automatic sizing.
    Pass the current source-deck input hash as refine_area_mismatches for one
    local adjustment at unchanged base size and order; recheck bindings afterward.
    strict_jacobian requires positive Gmsh minSJ on ordinary C3D10 meshes.

    Returns a status dict. Degrades honestly: ``tools_unavailable`` when Gmsh is
    not importable, ``no_geometry`` when the package has no STEP, ``mesh_failed``
    when Gmsh raises (e.g. non-manifold / no 3D volume).
    """
    package_path = Path(package_path)
    if not package_path.exists():
        return {"status": "error", "code": "file_not_found",
                "message": f"Package not found: {package_path}"}

    if not _gmsh_available():
        return {
            "status": "tools_unavailable",
            "missing_tools": ["gmsh"],
            "message": "Gmsh is not importable in this environment; cannot mesh.",
        }

    try:
        configured = _read_mesh_target_size_mm(package_path) if mesh_size_mm is None else None
    except ValueError as exc:
        return {"status": "error", "code": "bad_input", "message": str(exc)}
    if mesh_size_mm is not None:
        size, size_basis = float(mesh_size_mm), "given"
    elif configured is not None:
        size, size_basis = configured, "configured in the package's CAE setup"
    else:
        size, size_basis = _auto_mesh_size_mm(package_path)
    if not math.isfinite(size) or size <= 0:
        return {"status": "error", "code": "bad_input",
                "message": f"mesh_size_mm must be positive and finite, got {size}"}
    if isinstance(element_order, bool) or element_order not in (1, 2):
        return {"status": "error", "code": "bad_input", "message": "element_order must be 1 or 2."}
    if too_fine := _too_fine_message(package_path, size):
        return {"status": "mesh_failed", "code": "mesh_too_fine", "message": too_fine,
                "target_size_mm": size, "size_basis": size_basis}
    order = element_order
    if not isinstance(strict_jacobian, bool) or (strict_jacobian and (
            order != 2 or refine_area_mismatches is not None)):
        return {"status": "error", "code": "bad_input",
                "message": "strict_jacobian must be boolean; true requires C3D10 without refine_area_mismatches."}

    with tempfile.TemporaryDirectory(prefix="aieng_generate_mesh_", ignore_cleanup_errors=True) as tmp_str:
        work = Path(tmp_str)
        step_path = _extract_step(package_path, work)
        if step_path is None:
            return {
                "status": "no_geometry",
                "message": "No STEP geometry found in package — run CAD generation first.",
            }

        jacobian: dict[str, Any] = {}
        diagnosis: dict[str, Any] = {}
        try:
            step_sha256 = hashlib.sha256(step_path.read_bytes()).hexdigest()
            refinement = {}
            options = {}
            if strict_jacobian:
                options["strict_jacobian"] = True
            if refine_area_mismatches is not None:
                try:
                    faces = _area_mismatch_faces(package_path, work, refine_area_mismatches,
                                                 step_sha256, size, order)
                except (KeyError, TypeError, ValueError, AttributeError) as exc:
                    raise _InvalidRefinement(str(exc)) from exc
                options["refine_faces"] = faces
                refinement["area_refinement"] = {
                    "face_ids": [f["id"] for f in faces], "target_size_mm": size / 4,
                    "input_hash": refine_area_mismatches,
                }
            options["element_order"] = order
            mesh_inp = _mesh_with_gmsh(
                step_path, work, size, quality_out=jacobian, mesh_diagnosis=diagnosis, **options)
        except _InvalidRefinement as exc:
            return {"status": "error", "code": "bad_input", "message": str(exc)}
        except MeshTimeoutError as exc:
            return {"status": "mesh_failed", "code": "mesh_timeout", "target_size_mm": size, "size_basis": size_basis,
                    "message": f"{exc} at {size:g} mm. Pass a larger mesh_size_mm, or remove small details first."}
        except GmshCrashError as exc:
            return {"status": "mesh_failed", "code": "gmsh_error", "target_size_mm": size, "size_basis": size_basis,
                    "message": f"{exc} at {size:g} mm, twice. Try another mesh_size_mm, or remove small details first."}
        except InvertedElementsError as exc:
            return {"status": "mesh_failed", "code": "inverted_elements",
                    "message": str(exc) + diagnosis.get("overlaps", ""), "target_size_mm": size, "jacobian": exc.quality}
        except Exception as exc:  # noqa: BLE001 — surface the mesher error honestly
            # A MemoryError has no text: the message read "Gmsh meshing failed: "
            # after 16 minutes on a 5 m assembly at 2.5 mm. Name the type.
            detail = str(exc).strip() or "no message"
            hint = (
                "The elements are too small for the part: pass a larger mesh_size_mm."
                if isinstance(exc, MemoryError) else
                "The file holds surfaces but no solid body. Export the part as a solid."
                if "No 3D volumes" in detail else
                "If the last CAD change warned of an invalid solid, undo it. Otherwise try another mesh_size_mm."
            )
            return {
                "status": "mesh_failed",
                "code": "gmsh_error",
                "message": f"Gmsh meshing failed at {size:g} mm ({type(exc).__name__}: {detail})."
                           + (diagnosis.get("overlaps") or f" {hint}"),
                "target_size_mm": size,
                "size_basis": size_basis,
            }

        overlaps = diagnosis.pop("overlaps", "")
        # Gmsh puts its temporary output filename under *Heading. Replace
        # only that title, before hashing the bytes that enter the package.
        mesh_bytes = re.sub(
            rb"\A(\*Heading\r?\n)[^\r\n]*[/\\]mesh\.inp(?=\r?\n)",
            rb"\1 " + CANONICAL_MESH_INP_PATH.encode(),
            mesh_inp.read_bytes(),
            flags=re.IGNORECASE,
        )
        nodes = _parse_inp_nodes(mesh_inp)
        elements = _parse_inp_elements(mesh_inp)

    if strict_jacobian and elements and (
        jacobian.get("inverted_element_count") != 0
        or not (jacobian.get("min_scaled_jacobian") or 0) > 0
    ):
        message = "Strict recovery could not establish positive minimum scaled Jacobian. Try another mesh_size_mm."
        if limit := jacobian.get("local_repair_limit"):
            message = (
                f"Strict mesh failed. {jacobian['element_count']} elements exceed the local repair "
                f"entry limit of {limit}. If sizing permits, try a larger mesh_size_mm to leave "
                "room for local refinement. Recheck quality and convergence."
            )
        return {"status": "mesh_failed", "code": "inverted_elements",
                "message": message,
                "target_size_mm": size, "jacobian": jacobian}

    # An element inverted where ccx evaluates it is not a quality concern but an
    # unsolvable mesh: ccx aborts with "nonpositive jacobian". Refuse here, where
    # the cause and the remedy are known, instead of letting the solver report it.
    if not jacobian_solvable(jacobian):
        return {
            "status": "mesh_failed",
            "code": "inverted_elements",
            "message": (
                f"{jacobian['inverted_element_count']} element(s) have a non-positive "
                "Jacobian; CalculiX would abort "
                "with 'nonpositive jacobian'. Re-mesh with a different mesh_size_mm "
                "or check the geometry for slivers." + overlaps
            ),
            "target_size_mm": size,
            "jacobian": jacobian,
        }

    quality = compute_mesh_quality(nodes, elements)
    if jacobian:
        quality["jacobian"] = jacobian
    if jacobian.get("inverted_element_count") and quality["verdict"] != "fail":
        quality["verdict"] = "warning"
        quality["findings"] = [f for f in quality["findings"]
                               if f["code"] not in ("folded_c3d10", "tet_quality_ok")] + [{
            "severity": "warning", "code": "folded_c3d10",
            "count": jacobian["inverted_element_count"],
            "locations_mm": jacobian["solver_points"]["folded_locations_mm"][:10],
            "message": _FOLDED_MESSAGE,
        }]
    element_type = elements[0]["type"] if elements else None
    node_count = len(nodes)
    element_count = len(elements)

    if node_count == 0 or element_count == 0:
        return {
            "status": "mesh_failed",
            "code": "empty_mesh",
            "message": (
                f"Gmsh produced no solid elements for this geometry at {size:g} mm"
                + (f" ({diagnosis['diagnosis']})" if diagnosis.get("diagnosis") else "")
                + ". Check the target size against thin features and inspect the STEP geometry "
                "for slivers or overlapping faces." + overlaps),
            "target_size_mm": size,
            "size_basis": size_basis,
        }

    expected = "C3D10" if order == 2 else "C3D4"
    if any(e["type"] != expected for e in elements) or quality["verdict"] == "fail":
        return {
            "status": "mesh_failed", "code": "mesh_validation_failed",
            "message": f"Expected only valid {expected} elements. Stop and inspect mesh quality and connectivity.",
            "target_size_mm": size, "element_order": order, "element_type": element_type,
            "quality_verdict": quality["verdict"], "quality": quality,
        }

    topology: dict[str, Any] | None = None
    try:
        topo_raw = _read_member(package_path, _TOPOLOGY_PATH)
        topology = json.loads(topo_raw) if topo_raw else None
    except Exception as exc:  # noqa: BLE001 - fall back to the bbox rule
        LOGGER.info("could not read topology for mesh accuracy: %s", exc)
    accuracy = judge_mesh_accuracy(nodes, element_type, size, topology)
    if mesh_size_mm is None and configured is None and element_count > 1.5 * AUTO_MESH_TARGET_ELEMENTS:
        size_basis += f". The mesh has {element_count:,} elements" + (
            ": curved faces were meshed finer to remove folded elements" if "curvature_retry" in jacobian else "")

    metadata = {
        "schema_version": "0.1",
        # What geometry this mesh was built for. The deck already records its own
        # revision and `stale_deck` refuses a deck built for another one — but a
        # deck generated AFTER an edit is new, so that guard cannot fire while
        # the MESH underneath it is still the old one. Measured on the reference
        # beam: edit 10 -> 20 mm, generate a fresh deck for run_002, skip the
        # re-mesh, solve. Result: 2.480533 -> 2.480533 mm and 175.746 ->
        # 175.746 MPa — 0.0% change on a doubled thickness, `geometry_changed:
        # true`, `warnings: []`, nothing refused. The same wrong answer #532
        # fixed, reached one layer down.
        "geometry_revision": _package_geometry_revision(package_path),
        "generator": "gmsh",
        "step_sha256": step_sha256,
        "mesh_sha256": hashlib.sha256(mesh_bytes).hexdigest(),
        **refinement,
        "element_type": element_type,
        "element_order": order,
        "node_count": node_count,
        "element_count": element_count,
        "target_size_mm": size,
        "size_basis": size_basis,
        **({"algorithm_3d_fallback": diagnosis} if diagnosis else {}),
        "min_size_mm": (jacobian.get("fold_retry") or jacobian.get("curvature_retry")
                        or {}).get("min_size_mm", size / (8.0 if jacobian.get("algorithm_3d") == "hxt" else 4.0)),
        "algorithm_3d": ("delaunay" if diagnosis.get("retried_with") or jacobian.get("new_process")
                         else jacobian.get("algorithm_3d", "frontal_delaunay")),
        "quality": quality,
        "accuracy": accuracy,
    }

    _write_members_to_package(
        package_path,
        {
            CANONICAL_MESH_INP_PATH: mesh_bytes,
            MESH_METADATA_PATH: json.dumps(metadata, indent=2).encode(),
        },
    )

    return {
        "status": "success",
        **refinement,
        "node_count": node_count,
        "element_count": element_count,
        "element_type": element_type,
        "element_order": order,
        "target_size_mm": size,
        "size_basis": size_basis,
        "quality_verdict": quality.get("verdict"),
        "quality": quality,
        # Element quality alone says nothing about whether a BENDING stress from
        # this mesh can be trusted — that is what `accuracy` answers.
        "accuracy": accuracy,
        "written_artifacts": [
            CANONICAL_MESH_INP_PATH,
            MESH_METADATA_PATH,
        ],
    }


def judge_mesh_accuracy(
    nodes: dict[int, tuple[float, float, float]],
    element_type: str | None,
    size: float,
    topology: dict[str, Any] | None,
) -> dict[str, Any]:
    """The ``accuracy`` block for a mesh, judged against the thinnest SOLID.

    Shared by ``generate_mesh_for_package`` and ``solve_package_static`` so a
    batch solve (sizing sweep, DOE) reports the same band ``cae.generate_mesh``
    would — a sweep at one mesh size gives its THINNEST variant the fewest
    elements through the thickness, so that is where the band matters most.
    """
    # Judge the mesh against the part that actually bends (the thinnest solid),
    # not the whole-model bounding box — see thinnest_body_extent.
    thinnest_override: tuple[float, str] | None = None
    contradicted: _BboxContradicted | None = None
    try:
        if topology:
            thinnest_override = thinnest_body_extent(topology)
    except _BboxContradicted as exc:
        contradicted = exc
    except Exception as exc:  # noqa: BLE001 - fall back to the bbox rule
        LOGGER.info("could not read topology for mesh accuracy: %s", exc)

    if contradicted is not None:
        through = contradicted.wall_mm / float(size) if size > 0 else 0.0
        accuracy = {
            "element_order": 2 if str(element_type or "").upper() in
            {"C3D10", "C3D20", "C3D15"} else 1,
            "element_type": element_type,
            "band": None,
            "reliable_for_bending": None,
            "measured_on": "not_determined",
            "governing_body": contradicted.body,
            "thinnest_extent_mm": None,
            "elements_through_thinnest": None,
            "min_elements_required": None,
            "wall_from_volume_mm": round(contradicted.wall_mm, 3),
            "bbox_thinnest_mm": round(contradicted.bbox_mm, 3),
            "reason": (
                f"Cannot judge bending accuracy for {contradicted.body}: its "
                f"bounding box is {contradicted.bbox_mm:.3g} mm across the thin "
                f"direction, but its volume implies a wall of about "
                f"{contradicted.wall_mm:.3g} mm — the box is the OUTER envelope "
                "of a hollow or highly non-convex body, not a wall. At this mesh "
                f"size that wall would carry roughly {through:.1f} element(s). "
                "Treat the stress as unverified and run cae.mesh_convergence."
            ),
            "recommended_action": "cae.mesh_convergence",
        }
    else:
        accuracy = assess_mesh_accuracy(nodes, element_type, size, thinnest_override)
    return accuracy


# ── Source solver deck synthesis (close the decoupled MCP solve loop) ─────────
#
# The staged MCP path (cae.generate_solver_input -> cae.run_solver) assembles its
# deck from simulation/cae_imports/source_solver_deck.inp, binding loads/BCs to
# NSETs *by name* (the cae_mapping cae_entity). A bare Gmsh mesh names surfaces
# SURF{tag}, not the cae_entity NSETs, so an imported source deck was required and
# a freshly-meshed model could not solve via MCP. These helpers synthesize that
# source deck from the persisted mesh + topology + cae_mapping, using the same
# geometric face->node binding (_build_nsets) the legacy one-shot path uses.

SOURCE_SOLVER_DECK_PATH = "simulation/cae_imports/source_solver_deck.inp"


# CalculiX 3D solid element types (C3D4/C3D10/C3D8/C3D20/C3D6/C3D15…). The Gmsh
# .inp also carries 2D surface elements (CPS3/S3/…) for its surface physical
# groups; those must NOT reach the solver — mixing 2D and 3D elements makes ccx
# abort ("*ERROR in gen3delem"). We keep solid elements only.
_SOLID_ELEMENT_PREFIX = "C3D"


def _element_type_from_header(header: str) -> str | None:
    """Extract the TYPE= value from a (comma- or space-delimited) *ELEMENT header."""
    for token in header.replace(" ", "").split(","):
        if token.upper().startswith("TYPE="):
            return token.split("=", 1)[1].upper()
    return None


def _filter_mesh_to_solid(mesh_text: str) -> tuple[list[str], list[tuple[str, list[str]]]]:
    """Split a Gmsh CalculiX-format mesh into solid-only sections.

    Returns ``(node_lines, solid_blocks)`` where ``node_lines`` are the raw
    ``*NODE`` data lines and ``solid_blocks`` is a list of
    ``(element_type, [raw_data_lines])`` for 3D solid ``*ELEMENT`` blocks only.
    Drops 2D surface elements, Gmsh's own ``*ELSET``/``*NSET``/``*SURFACE`` sets
    (we emit our own canonical EALL set + NSETs), and tolerates Gmsh's
    comma-attached, lowercase keyword dialect (``*ELEMENT, type=C3D4, ELSET=…``).
    """
    node_lines: list[str] = []
    solid_blocks: list[tuple[str, list[str]]] = []
    section: str | None = None  # "node" | "solid" | None(skip)

    for raw in mesh_text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("*"):
            upper = stripped.upper()
            head = upper.split(",")[0].split()[0]  # robust to comma/space attachment
            if head == "*NODE" and not any(
                kw in upper for kw in ("FILE", "PRINT", "OUTPUT")
            ):
                section = "node"
            elif head == "*ELEMENT":
                etype = _element_type_from_header(stripped[len("*ELEMENT"):])
                if etype and etype.startswith(_SOLID_ELEMENT_PREFIX):
                    section = "solid"
                    solid_blocks.append((etype, []))
                else:
                    section = None  # 2D surface / unsupported element block → drop
            else:
                section = None  # any other keyword ends the mesh copy
            continue
        if not stripped:
            continue
        if section == "node":
            node_lines.append(raw)
        elif section == "solid":
            solid_blocks[-1][1].append(raw)

    return node_lines, solid_blocks


def build_source_deck_from_mesh(
    mesh_text: str,
    setup: dict[str, Any],
    nsets: dict[str, list[int]],
    solids: list[dict[str, Any]] | None = None,
) -> tuple[str, list[str]]:
    """Build a SOLID-ONLY CalculiX source deck: mesh + *SOLID SECTION + named *NSETs.

    This is the mesh-and-sets half of a deck — materials, BCs, loads, and the
    analysis step are added later by ``aieng.simulation.deck_generator``. The
    NSETs are named per ``cae_mapping`` cae_entity so the deck generator's
    BC/load ``target`` references resolve. Returns ``(deck_text, empty_nsets)``
    where ``empty_nsets`` lists cae_entities that caught no mesh nodes (so the
    caller can warn honestly instead of emitting a dangling NSET reference).

    The 3D solid elements are re-emitted under a single canonical
    ``*ELEMENT, TYPE=<t>, ELSET=EALL`` header (rather than preserving Gmsh's
    output verbatim) for two reasons learned from running real CalculiX:
    Gmsh's 2D surface elements abort the solver when mixed with the solids, and
    Gmsh's comma-attached ``*ELSET,ELSET=EALL`` is dropped by the deck
    generator's mesh-section extractor — so a verbatim mesh left ``EALL``
    undefined. A clean, canonical, solid-only deck sidesteps both.
    """
    from aieng.simulation.parse_once import parse_once

    node_lines, solid_blocks = parse_once(_filter_mesh_to_solid, mesh_text)

    lines: list[str] = ["*NODE", *node_lines]
    for element_type, data_lines in solid_blocks:
        lines.append(f"*ELEMENT, TYPE={element_type}, ELSET=EALL")
        lines.extend(data_lines)

    # Assign the canonical EALL solid element set a section so the elements carry
    # a material. Use the raw setup material name so it matches the deck
    # generator's *MATERIAL block (avoids a rename).
    mat_name = setup.get("material_name") or next(
        iter((setup.get("materials") or {}).keys()), "AIENG_MATERIAL"
    )
    if solids is None:
        lines.append(f"*SOLID SECTION, ELSET=EALL, MATERIAL={mat_name}")
    else:
        by_material: dict[str, list[str]] = {}
        for (element_type, data), material in zip(
            solid_blocks, block_materials(node_lines, solid_blocks, solids)
        ):
            width = {"C3D4": 5, "C3D10": 11}[element_type.upper()]
            fields = " ".join(data).replace(",", " ").split()
            by_material.setdefault(material, []).extend(fields[::width])
        for index, (material, elements) in enumerate(by_material.items(), start=1):
            lines.append(f"*ELSET, ELSET=MATERIAL_{index}")
            for i in range(0, len(elements), 16):
                lines.append(", ".join(elements[i : i + 16]))
            lines.append(f"*SOLID SECTION, ELSET=MATERIAL_{index}, MATERIAL={material}")

    # All-nodes set — a thermal-structural analysis needs it to seed the strain-free
    # reference temperature via *INITIAL CONDITIONS, TYPE=TEMPERATURE. Harmless for
    # other analysis types.
    all_node_ids = [ln.split(",", 1)[0].strip() for ln in node_lines if ln.strip()]
    if all_node_ids:
        lines.append("*NSET, NSET=NALL")
        for i in range(0, len(all_node_ids), 16):
            lines.append(", ".join(all_node_ids[i : i + 16]))

    empty_nsets: list[str] = []
    for nset_name, node_ids in nsets.items():
        if not node_ids:
            empty_nsets.append(nset_name)
            continue
        lines.append(f"*NSET, NSET={nset_name}")
        for i in range(0, len(node_ids), 16):
            lines.append(", ".join(str(n) for n in node_ids[i : i + 16]))

    return "\n".join(lines) + "\n", empty_nsets


_PARSED_LOADS_PATH = "simulation/cae_imports/parsed_loads.json"
_PARSED_BCS_PATH = "simulation/cae_imports/parsed_boundary_conditions.json"
_CAE_MAPPING_PATH = "simulation/cae_mapping.json"
_TOPOLOGY_PATH = "geometry/topology_map.json"
_LOAD_CASES_PREFIX = "simulation/load_cases/"


def _topology_face_ids(topology: dict[str, Any]) -> set[str]:
    return {
        str(e["id"])
        for e in (topology.get("entities") or topology.get("faces") or [])
        if isinstance(e, dict) and e.get("type") == "face" and "id" in e
    }


def _face_ref_from_target(value: Any, face_ids: set[str]) -> str | None:
    """Return the topology face id a load/BC ``target`` points at, else None.

    Accepts ``@face:<id>`` pointers (the product-wide convention) and bare face
    ids that exist in the topology. A target that is already an NSET name (not a
    face) returns None and is left untouched.
    """
    if not isinstance(value, str):
        return None
    v = value.strip()
    if v.startswith("@face:"):
        return v[len("@face:"):] or None
    if v in face_ids:
        return v
    return None


def _list_members(package_path: Path, prefix: str) -> list[str]:
    try:
        with zipfile.ZipFile(package_path) as zf:
            return [n for n in zf.namelist() if n.startswith(prefix)]
    except (FileNotFoundError, zipfile.BadZipFile):
        return []


_PARSED_MATERIALS_PATH = "simulation/cae_imports/parsed_materials.json"


def _canonical_material(m: dict[str, Any]) -> dict[str, Any]:
    """Coerce a material dict into the form the deck generator reads (#376).

    The deck generator wants ``{name, elastic:{youngs_modulus, poisson_ratio}, density}``
    in a **consistent mm-N-MPa-tonne** unit system (E in MPa, density in t/mm^3) —
    but ``apply_setup_patch``'s documented example uses flat SI fields
    (``youngs_modulus_pa``, ``density_kg_m3``). Translate the SI/flat forms (and
    leave an already-canonical material untouched), so following the documented
    schema still yields a deck with real ``*ELASTIC`` constants instead of a silent
    "no elastic constants" solver abort. Unit conversions: Pa->MPa (/1e6),
    kg/m^3 -> t/mm^3 (*1e-12).
    """
    out: dict[str, Any] = {"name": m.get("name") or "AIENG_MATERIAL"}

    el = m.get("elastic") if isinstance(m.get("elastic"), dict) else None
    nu = el.get("poisson_ratio") if el else None
    if nu is None:
        nu = m.get("poisson_ratio")
    if el and el.get("youngs_modulus") is not None:
        E = float(el["youngs_modulus"])
    else:
        E = None
        if m.get("youngs_modulus_pa") is not None:
            E = float(m["youngs_modulus_pa"]) / 1e6          # Pa -> MPa
        elif m.get("youngs_modulus_mpa") is not None:
            E = float(m["youngs_modulus_mpa"])
        elif m.get("youngs_modulus") is not None:
            E = float(m["youngs_modulus"])
            if E > 1e7:                                       # looks like Pa
                E /= 1e6
    if E is not None:
        # Round to 8 significant figures: a unit conversion (e.g. 2700*1e-12) can
        # yield an 18-digit float repr that overflows CalculiX's fixed-width field
        # reader. 8 s.f. is well within engineering precision.
        out["elastic"] = {"youngs_modulus": float(f"{E:.8g}")}
    # Keep missing properties missing so synthesis can disclose its defaults.
    # A declared ratio is independent of whether a modulus was supplied.
    if nu is not None:
        out.setdefault("elastic", {})["poisson_ratio"] = nu

    if m.get("density") is not None:
        out["density"] = m["density"]
    elif m.get("density_kg_m3") is not None:
        out["density"] = float(f"{float(m['density_kg_m3']) * 1e-12:.8g}")  # kg/m^3 -> t/mm^3

    if "specific_heat_j_kg_k" in m:
        out["specific_heat_j_kg_k"] = m["specific_heat_j_kg_k"]

    ys = m.get("yield_strength_pa")
    if ys is not None:
        out["yield_strength"] = float(ys) / 1e6               # Pa -> MPa
    elif m.get("yield_strength") is not None:
        out["yield_strength"] = m["yield_strength"]
    elif m.get("yield_strength_mpa") is not None:
        out["yield_strength"] = m["yield_strength_mpa"]

    # Thermal conductivity for heat-transfer analyses. W/(m·K) is numerically
    # equal to mW/(mm·K), so a SI W/(m·K) value is already consistent with the
    # mm-tonne-s system the rest of the deck uses — pass it through unchanged.
    if m.get("conductivity") is not None:
        out["conductivity"] = m["conductivity"]
    elif m.get("thermal_conductivity_w_mk") is not None:
        out["conductivity"] = m["thermal_conductivity_w_mk"]
    elif m.get("thermal_conductivity") is not None:
        out["conductivity"] = m["thermal_conductivity"]

    # Thermal expansion coefficient (1/K) for thermal-structural analyses. Unit is
    # the same number in SI and the mm-tonne-s system, so pass it through.
    if m.get("expansion") is not None:
        out["expansion"] = m["expansion"]
    elif m.get("thermal_expansion_per_k") is not None:
        out["expansion"] = m["thermal_expansion_per_k"]
    elif m.get("thermal_expansion") is not None:
        out["expansion"] = m["thermal_expansion"]
    return out


def _synthesize_setup_from_parsed(package_path: Path) -> dict[str, Any] | None:
    """Build a ``setup.yaml``-shaped dict from the parsed CAE artifacts.

    The translation itself lives in :mod:`aieng.cae_setup_view` — reading a
    package's physics is a package-format concern, and keeping a second copy
    here is how the topology-optimization derivation ended up never learning
    about the key-free authoring path at all. This wrapper stays because the
    solver path and its tests call it by name.
    """
    ensure_aieng_on_path()
    from aieng.cae_setup_view import synthesize_setup_from_parsed

    try:
        with zipfile.ZipFile(package_path) as zf:
            return synthesize_setup_from_parsed(zf)
    except (OSError, zipfile.BadZipFile):
        return None


class FaceOwnerMismatch(ValueError):
    """A load or support would transfer to an unverified solid."""


def _surviving_replacement(
    package: Path, topology: dict[str, Any], face_ids: set[str], previous: str, candidate: str,
) -> bool:
    """Veto an old signature matching a different face preserved by this edit."""
    from .project_io import compute_topology_hash

    try:
        report = json.loads(_read_member(package, "diagnostics/topology_id_stability.json") or "{}")
        diff = json.loads(_read_member(package, "state/last_edit_diff.json") or "{}")
    except ValueError:
        return False
    if not isinstance(report, dict) or not isinstance(diff, dict) or report.get("applied") is not True:
        return False
    fresh, retired = report.get("fresh_ids"), report.get("retired_ids")
    if not all(isinstance(ids, list) and all(isinstance(fid, str) for fid in ids) for ids in (fresh, retired)):
        return False
    # Stability reports are not revision-stamped. Require both the retirement
    # and a matching current edit before using one as negative evidence.
    return (
        previous in retired and face_ids.isdisjoint(retired)
        and candidate not in fresh and face_ids.issuperset(fresh)
        and report.get("preserved") == len(face_ids) - len(fresh)
        and diff.get("tool") not in ("cad.undo", "cad.redo")
        and diff.get("to_revision_id") == str(_package_geometry_revision(package))
        and diff.get("to_geometry_id") == compute_topology_hash(topology)
    )


def normalize_cae_bindings(package_path: Path) -> dict[str, Any]:
    """Make agent-authored CAE setup runnable without a hand-written mapping (#376).

    Two normalizations so the documented, pointer-centric agent path produces a
    bound deck:

    1. **Loads location.** If loads live only under ``simulation/load_cases/*.json``
       (what ``apply_setup_patch``'s schema example suggests) but not in
       ``parsed_loads.json`` (what the deck generator reads), copy them across.
    2. **Face-pointer targets.** For any BC/load whose ``target`` is an
       ``@face:<id>`` pointer (or a bare topology face id), synthesise a
       ``cae_mapping`` entry binding a named NSET to that face and rewrite the
       target to the NSET name — so the existing deck-generation path resolves it.
       Explicit, already-correct mappings/targets are preserved.

    A third normalization recovers a binding whose recorded face id no longer
    exists by re-running the deterministic resolver over the phrase that first
    chose it (``target_selector``) — see ``_reresolve``. Recoveries are listed in
    ``rebound_from_selector`` rather than applied quietly.

    Returns ``{normalized, derived_entities, rebound_from_selector,
    loads_promoted}``. Best-effort: any read/parse failure leaves the package
    untouched.
    """
    package_path = Path(package_path)
    derived: list[str] = []
    rebound: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    moved: list[str] = []  # NSETs pointed at another face, which must reach disk
    loads_promoted = False

    topo_raw = _read_member(package_path, _TOPOLOGY_PATH)
    topology: dict[str, Any] = json.loads(topo_raw) if topo_raw else {}
    face_ids = _topology_face_ids(topology)
    faces_by_id = {str(e.get("id")): e for e in (topology.get("entities") or []) if isinstance(e, dict)}

    loads_raw = _read_member(package_path, _PARSED_LOADS_PATH)
    parsed_loads: dict[str, Any] = json.loads(loads_raw) if loads_raw else {}
    loads = parsed_loads.get("loads") if isinstance(parsed_loads, dict) else None

    # 1. Promote load_cases/*.json loads into parsed_loads.json.
    if not loads:
        collected: list[dict[str, Any]] = []
        for member in sorted(_list_members(package_path, _LOAD_CASES_PREFIX)):
            if not member.endswith(".json"):
                continue
            raw = _read_member(package_path, member)
            if not raw:
                continue
            try:
                lc = json.loads(raw)
            except json.JSONDecodeError:
                continue
            for item in lc.get("loads") or []:
                if isinstance(item, dict):
                    collected.append(item)
        if collected:
            parsed_loads = {"loads": collected}
            loads = collected
            loads_promoted = True

    bcs_raw = _read_member(package_path, _PARSED_BCS_PATH)
    parsed_bcs: dict[str, Any] = json.loads(bcs_raw) if bcs_raw else {}
    bcs = parsed_bcs.get("boundary_conditions") if isinstance(parsed_bcs, dict) else None

    cae_raw = _read_member(package_path, _CAE_MAPPING_PATH)
    cae_mapping: dict[str, Any] = json.loads(cae_raw) if cae_raw else {}
    mappings: list[dict[str, Any]] = list(cae_mapping.get("mappings") or [])

    # face id -> existing cae_entity, and the set of used entity names
    face_to_entity: dict[str, str] = {}
    used_names: set[str] = set()
    for m in mappings:
        ent = m.get("cae_entity")
        if ent:
            used_names.add(ent)
            for fid in m.get("face_ids") or []:
                face_to_entity.setdefault(str(fid), ent)

    bcs_changed = False
    loads_changed = False

    def _mapped_faces(target: Any) -> list[str]:
        if isinstance(target, str) and target:
            for mapping in mappings:
                if mapping.get("cae_entity") == target:
                    return [str(f) for f in (mapping.get("face_ids") or [])]
        return []

    def _entity_still_bound(target: Any) -> bool:
        """Is `target` an NSET name whose mapped faces are all still in topology?"""
        faces = _mapped_faces(target)
        return bool(faces) and face_ids.issuperset(faces)

    def _phrases_disagree(item: dict[str, Any]) -> bool:
        """A resultant summed from several phrases whose words no longer agree.

        `cae.setup_static` sums forces on the same faces; each phrase must still
        pick the same faces, or one force would follow another's words. A phrase
        that is not text (a list of faces) cannot be re-resolved, so it refuses,
        and so does the signature fallback, for the same reason.
        """
        phrases = item.get("target_selectors")
        if not (isinstance(phrases, list) and len(phrases) > 1):
            return False
        if not all(isinstance(p, str) and p.strip() for p in phrases):
            return True
        try:
            from .cae_setup_intent import resolve_face_intent

            sets = {tuple(sorted(str(f) for f in (h.get("face_ids") or [])))
                    if h.get("status") == "ok" else None
                    for h in (resolve_face_intent(topology, p) for p in phrases)}
        except Exception:  # noqa: BLE001
            return True
        return None in sets or len(sets) != 1

    def _reresolve(item: dict[str, Any]) -> tuple[str | None, str]:
        """Recover a face whose id is gone, from the words that first chose it.

        A resolved `@face:` pointer cannot survive an edit that MOVES the face:
        measured on the canonical two-body bracket, editing the constant that
        both dimensions the plate and positions the rib retires the rib's top
        face id, so the promised edit -> re-solve -> compare task dead-ended at
        `unbound_setup_faces` — with `ai_preprocessing` (an Anthropic API key)
        as the only documented recovery, on a workbench whose whole premise is
        that the backend needs no key.

        `cae.setup_static` now stores the phrase it resolved (`"rib_main top"`)
        beside the pointer, and the SAME deterministic resolver runs again
        against the current topology. It is not a loosening: `resolve_face_intent`
        refuses ambiguity, so a phrase that no longer picks one face fails here
        exactly as it would have failed at authoring time.
        """
        selector = item.get("target_selector")
        try:
            from .cae_setup_intent import (
                is_outer_group_selector, match_face_signature, match_hole_group, resolve_face_intent,
            )
        except Exception:  # noqa: BLE001 - never break deck generation on an import
            return None, "selector"
        try:
            hit = (
                resolve_face_intent(topology, selector)
                if isinstance(selector, str) and selector.strip()
                else {"status": "no_selector"}
            )
        except Exception:  # noqa: BLE001
            hit = {"status": "error"}
        if _phrases_disagree(item):
            return None, "selector"
        if hit.get("status") != "ok":
            if is_outer_group_selector(selector):
                # One matching signature cannot prove group membership.
                return None, "selector"
            siblings = _interchangeable_siblings(item)
            if hit.get("status") == "ambiguous" and len(siblings) > 1:
                # A hole of another size was added, so "bolt holes" names two sizes now.
                holes = match_hole_group(topology, selector, [s.get("target_signature") for s in siblings])
                return _recover_group(item, holes), "hole_size"
            # No phrase, or one that names the face only by its retired id (an
            # explicit `@face:` pointer): fall back to the face's character as
            # recorded at authoring time. Measured 2026-11-05: an agent bound the
            # load by pointer because "top" picked the plate, the thickness edit
            # retired the id, and the one-call re-analysis was refused until it
            # re-authored the setup. Older setups didn't check uniqueness at
            # selection, so also check whether the candidate already existed.
            candidate = match_face_signature(topology, item.get("target_signature"))
            if candidate:
                target = item.get("target")
                pointer = _face_ref_from_target(target, face_ids)
                old = [pointer] if pointer else _mapped_faces(target)
                if len(old) == 1 and _surviving_replacement(package_path, topology, face_ids, old[0], candidate):
                    return None, "signature"
            return candidate, "signature"
        recovered = [str(f) for f in (hit.get("face_ids") or []) if str(f) in face_ids]
        if len(recovered) == 1:
            # One face for a GROUP is the count changing (two holes became one),
            # refused below for any other count; returning it here bound every
            # entry of the group to the same face.
            if len(_interchangeable_siblings(item)) > 1:
                return None, "selector"
            return recovered[0], "selector"
        # A MULTI-face selector — `fix: "bolt holes"` is the canonical one, and
        # `cae.setup_static` splits it into one entry per hole, every entry
        # carrying the same phrase. Recovering them one at a time is impossible
        # by construction: each asks "which single face is 'bolt holes'?" and
        # gets four. Measured in the part-family sweep, that refused the whole
        # promised task on a bolted mount plate — the most ordinary mechanical
        # fixture there is.
        #
        # PIRA: ceiling — only an interchangeable group recovers. A group whose
        # entries differ physically (one hole restraining fewer DOFs) still
        # refuses, because honouring it needs a per-entry face identity that
        # unstable ids cannot provide. Upgrade path: persist a per-entry
        # geometric signature at authoring time, the way `face_signatures`
        # records character for the re-verification check.
        #
        # The group is recoverable when it is INTERCHANGEABLE: same kind, same
        # DOFs, same value, so the physics is the union of the node sets and it
        # does not matter which entry takes which face. Face ids are not stable,
        # so no per-entry identity could be honoured anyway; a homogeneous group
        # is exactly the case where none is needed.
        return _recover_group(item, recovered), "selector"

    def _recover_group(item: dict[str, Any], recovered: list[str]) -> str | None:
        """One face from a multi-face selector, if the group can take them all."""
        selector = item.get("target_selector")
        siblings = _interchangeable_siblings(item)
        if len(siblings) != len(_selector_group(selector)):
            # Entries sharing the phrase but not the physics: a per-entry
            # identity would be needed and cannot be had. Refuse.
            return None
        if len(recovered) != len(siblings):
            # Four holes became three: the restraint genuinely changed, which is
            # not something to paper over with a rebind.
            return None
        # A face a sibling still holds stays with it; only the free faces go to
        # the siblings whose face retired, in id order. Indexing over every
        # recovered face could hand a retired entry a face another entry still
        # holds — two restraints on one hole, none on the other.
        held = {f for sibling in siblings for f in _held_faces(sibling)}
        from .cae_setup_intent import is_outer_group_selector

        if is_outer_group_selector(selector) and not held.issubset(recovered):
            # A surviving sibling is no longer in the group. Filling only
            # the retired slots would leave a different face unbound.
            return None
        free = [f for f in sorted(recovered) if f not in held]
        retired = sorted(
            (s for s in siblings if not _held_faces(s)), key=lambda s: str(s.get("id") or "")
        )
        # Membership was already resolved by the full selector. Pair the
        # interchangeable entries within each solid, not across solids when
        # the order of the new face IDs changes. Leave legacy ordering alone.
        if all((s.get("target_signature") or {}).get("body_id") for s in retired):
            retired.sort(key=lambda s: s["target_signature"]["body_id"])
            free.sort(key=lambda f: str(faces_by_id.get(f, {}).get("body_id") or ""))
        try:
            index = retired.index(item)
        except ValueError:
            return None
        return free[index] if index < len(free) else None

    def _held_faces(item: dict[str, Any]) -> list[str]:
        """The live faces `item` is bound to right now (empty if retired)."""
        fid = _face_ref_from_target(item.get("target"), face_ids)
        if fid is not None:
            return [fid] if fid in face_ids else []
        faces = _mapped_faces(item.get("target"))
        return faces if face_ids.issuperset(faces) else []

    def _interchangeable_siblings(item: dict[str, Any]) -> list[dict[str, Any]]:
        """Entries resolved from the same phrase with the same physics as `item`."""
        return [
            sibling
            for sibling in _selector_group(item.get("target_selector"))
            if _binding_shape(sibling) == _binding_shape(item)
        ]

    def _binding_shape(item: dict[str, Any]) -> tuple:
        """What makes two entries interchangeable — everything but the face."""
        direction = item.get("direction")
        value_n = item.get("value_n")
        total = _area_share_total(item)
        if total is not None:
            # An area share is DERIVED from the face it lands on and is re-split
            # after binding (`_reshare_area_loads`), so it is no part of the
            # entry's identity: what the group shares is the total force.
            value_n = ("area_share", total)
        return (
            str(item.get("type") or ""),
            item.get("dof_start"),
            item.get("dof_end"),
            (item.get("surface") or {}).get("axes"),
            item.get("value"),
            value_n,
            item.get("pressure_mpa"),
            tuple(direction) if isinstance(direction, list) else None,
            item.get("torque_n_m"),
            item.get("mass_kg"),
            item.get("total_force_n") if total is None else None,
            str(item.get("point_mm")),
        )

    def _selector_group(selector: Any) -> list[dict[str, Any]]:
        """Every BC/load entry that was resolved from the same phrase."""
        if not isinstance(selector, str) or not selector.strip():
            return []
        return [
            entry
            for entry in list(bcs or []) + list(loads or [])
            if isinstance(entry, dict) and entry.get("target_selector") == selector
        ]

    def _move_binding(item: dict[str, Any], fid: str, previous: str = "") -> str | None:
        """Point this entry's existing NSET at `fid`; return the face it left.

        The existing NSET must MOVE, not gain a sibling. Leaving the old entry
        behind leaves an NSET bound to a retired face, which resolves to zero
        nodes — `unbound_setup_faces`, with the right face sitting next to it
        under another name. That applies to a face recovered from its phrase and
        equally to a pointer the caller re-authored: measured 2026-11-05, an
        agent re-ran cae.setup_static after an edit with the rib's new face, the
        response confirmed it, and every deck was still refused over the
        orphaned pre-edit LOAD_001 until it hand-wrote cae_mapping.json.
        """
        target_id = str(item.get("id") or "")
        previous_face: str | None = None
        for mapping in mappings:
            same_entity = previous and mapping.get("cae_entity") == previous
            same_target = target_id and str(
                (mapping.get("maps_to") or {}).get("cae_target_id") or ""
            ) == target_id
            if not (same_entity or same_target):
                continue
            holder = pinned.get(mapping.get("cae_entity"))
            if holder is not None:
                # When the recorded owner leaves a shared set, its remaining
                # user must still be able to retarget it by ID after a repick.
                if same_target and holder.get("id"):
                    mapping["maps_to"].update(
                        cae_target_id=holder["id"],
                        role="fixed_support" if holder in (bcs or []) else "load_application",
                    )
                    mapping.pop("cae_type", None)  # Recompute from the new role.
                    moved.append(mapping["cae_entity"])
                continue
            if [str(f) for f in mapping.get("face_ids") or []] == [fid]:
                continue
            for old_fid in mapping.get("face_ids") or []:
                previous_face = previous_face or f"@face:{old_fid}"
                face_to_entity.pop(str(old_fid), None)
            mapping["face_ids"] = [fid]
            # `face_signatures` describe the OLD face; keeping them would
            # make the next re-verification compare against a face this
            # binding no longer uses.
            mapping.pop("face_signatures", None)
            face_to_entity[fid] = str(mapping.get("cae_entity") or "")
            moved.append(str(mapping.get("cae_entity") or ""))
        return previous_face

    def _missing_part(item: dict[str, Any]) -> str | None:
        """Say so when the part this entry was bound to has left the model."""
        from .cae_setup_intent import _body_names, joined_into

        signature = item.get("target_signature")
        part = signature.get("body_name") if isinstance(signature, dict) else None
        parts = sorted(set(_body_names(topology).values()))
        if not part or not parts or part in parts:
            return None
        if whole := joined_into(topology, signature):
            return f"its part {part!r} was joined into {whole.get('name') or whole['id']!r}"
        return f"its part {part!r} is no longer in the model. Parts: {', '.join(parts[:12])}"

    def _explain_words(item: dict[str, Any]) -> None:
        """Record why the setup's own words do not pick their face any more."""
        from .cae_setup_intent import resolve_face_intent

        words = item.get("target_selector")
        if isinstance(words, str) and words not in {entry["selector"] for entry in unresolved}:
            hit = resolve_face_intent(topology, words)
            if gone := _missing_part(item):
                unresolved.append({"selector": words, "candidates": [], "reason": gone})
            elif hit["status"] != "ok":
                unresolved.append({"selector": words, "reason": hit["reason"], "candidates": hit["candidates"]})
            else:
                # The words still work, so the number of faces changed, e.g. with a removed part.
                unresolved.append({
                    "selector": words, "candidates": [],
                    "reason": f"it now picks {len(hit['face_ids'])} face(s), which do not replace the recorded ones"
                              f" ({hit['reason']})"})

    def _bind(item: dict[str, Any], kind: str) -> bool:
        """Rewrite item.target @face -> NSET name, adding a mapping if needed."""
        fid = _face_ref_from_target(item.get("target"), face_ids)
        if fid is None and _entity_still_bound(item.get("target")):
            # Already normalised to an NSET whose faces all still exist. Nothing
            # to do — and re-resolving here would report a rebind that did not
            # happen, on every run after the first.
            return False
        # A pointer whose face an edit retired before any deck was written is as
        # dead as an NSET bound to one, and is recovered the same way.
        recovered, matched_by = (None, "") if fid in face_ids else _reresolve(item)
        if recovered is None:
            if fid not in face_ids:  # The words of a face that is still there have not failed.
                _explain_words(item)
            if fid is None:
                return False
            # An explicit pointer is authoritative: it was just written by
            # cae.setup_static or cae.apply_setup_patch. One that is dead and
            # unrecoverable is bound as written, so the refusal names its face.
            _move_binding(item, fid)
        else:
            dead_pointer = f"@face:{fid}" if fid else None
            fid = recovered
            previous = str(item.get("target") or "")
            previous_face = _move_binding(item, fid, previous) or dead_pointer
            item["target"] = f"@face:{fid}"
            rebound.append({
                "id": item.get("id"),
                "selector": item.get("target_selector"),
                **({"selectors": item["target_selectors"]} if item.get("target_selectors") else {}),
                "matched_by": matched_by,
                "face_id": fid,
                "previous_face": previous_face,
                "previous_target": previous or None,
            })
        entity = face_to_entity.get(fid)
        if entity is None:
            base = _sanitize_name(str(item.get("id") or f"{kind}_{fid}")).upper() or f"{kind.upper()}_SET"
            entity = base
            n = 1
            while entity in used_names:
                n += 1
                entity = f"{base}_{n}"
            used_names.add(entity)
            face_to_entity[fid] = entity
            mappings.append({
                "cae_entity": entity,
                "face_ids": [fid],
                "maps_to": {
                    "cae_target_id": item.get("id") or entity,
                    "role": "fixed_support" if kind == "bc" else "load_application",
                },
            })
            derived.append(entity)
        item["target"] = entity
        return True

    bindings = [i for i in [*(bcs or []), *(loads or [])] if isinstance(i, dict)]

    # Don't let a recoverable selector move a shared NSET out from under a
    # refused pick. The selector can get its own set; the pick stays unbound.
    pinned = {
        str(i.get("target")): i for i in bindings
        if _face_ref_from_target(i.get("target"), face_ids) is None
        and not _entity_still_bound(i.get("target")) and _reresolve(i)[0] is None
    }
    for item in (bcs or []):
        if isinstance(item, dict) and _bind(item, "bc"):
            bcs_changed = True
    for item in (loads or []):
        if isinstance(item, dict) and _bind(item, "load"):
            loads_changed = True

    # Check the final assignment before writing anything, including for shared
    # sets and reused face IDs. Ownership is a veto, never a tie-breaker.
    from .cae_setup_intent import face_owner, follow_surface, joined_into

    joined: list[dict[str, Any]] = []
    for item in bindings:
        signature = item.get("target_signature")
        if not isinstance(signature, dict):
            continue
        owner = {k: signature[k] for k in ("body_id", "body_name") if k in signature}
        if not owner:  # Legacy signatures carry no ownership evidence.
            continue
        whole = joined_into(topology, owner)
        for fid in _held_faces(item):
            current = face_owner(topology, faces_by_id.get(fid, {}))
            if any(current.get(k) != v for k, v in owner.items()):
                if whole and current.get("body_id") == whole["id"]:
                    # Its material is all still there: the setup now belongs to the joined part.
                    for key in ("body_id", "body_name"):
                        signature.pop(key, None)
                    signature.update(current)
                    joined.append({"id": item.get("id"), "part": owner.get("body_name") or owner["body_id"],
                                   "into": whole.get("name") or whole["id"], "face_id": fid})
                    bcs_changed = bcs_changed or item in (bcs or [])
                    loads_changed = loads_changed or item in (loads or [])
                    continue
                if gone := _missing_part(item):
                    raise FaceOwnerMismatch(f"{item.get('id')}: {gone}. Select a face with cae.setup_static.")
                raise FaceOwnerMismatch(
                    f"{item.get('id')}: cannot verify @face:{fid} belongs to the original solid "
                    f"{owner}. Select the intended face again with cae.setup_static."
                )

    # A sliding, symmetry or hinge support follows its face, which an edit may
    # have tilted or moved.
    for item in (bcs or []):
        if isinstance(item, dict) and "surface" in item:
            held = _held_faces(item)
            before = dict(item)
            if held:
                follow_surface(item, faces_by_id[held[0]])
            bcs_changed = bcs_changed or item != before

    # 3. Re-split a force shared by area over the faces as they are NOW, after
    # any rebind above moved an entry to a different face.
    area_shares = _reshare_area_loads(loads or [], mappings, topology)
    if any(entry["status"] == "recomputed" for entry in area_shares):
        loads_changed = True

    # Material normalization: coerce documented SI/flat materials into the
    # canonical mm-MPa-tonne form with an `elastic` block the deck generator reads.
    mats_raw = _read_member(package_path, _PARSED_MATERIALS_PATH)
    materials_normalized = False
    if mats_raw:
        try:
            mats_doc = json.loads(mats_raw)
        except json.JSONDecodeError:
            mats_doc = None
        if isinstance(mats_doc, dict) and isinstance(mats_doc.get("materials"), list):
            canon = [
                _canonical_material(m) for m in mats_doc["materials"] if isinstance(m, dict)
            ]
            if canon != mats_doc["materials"]:
                mats_doc["materials"] = canon
                materials_normalized = True

    writes: dict[str, bytes] = {}
    if materials_normalized:
        writes[_PARSED_MATERIALS_PATH] = json.dumps(mats_doc, indent=2).encode()
    if derived or rebound or moved or (not cae_raw and mappings):
        from aieng.simulation.cae_mapping_writer import METHOD_POINTER, finalize_cae_mapping

        out_mapping = {**cae_mapping, "mappings": mappings}
        topo_hash = topology.get("topology_hash") or topology.get("hash")
        if topo_hash:
            out_mapping["topology_hash"] = topo_hash
        # Every binding here came from an explicit @face: pointer, so the method
        # is exact by construction and there is no source deck (#513).
        out_mapping = finalize_cae_mapping(out_mapping, method=METHOD_POINTER)
        writes[_CAE_MAPPING_PATH] = json.dumps(out_mapping, indent=2).encode()
    if loads_promoted or loads_changed:
        writes[_PARSED_LOADS_PATH] = json.dumps(parsed_loads, indent=2).encode()
    if bcs_changed:
        writes[_PARSED_BCS_PATH] = json.dumps(parsed_bcs, indent=2).encode()

    if writes:
        _write_members_to_package(package_path, writes)

    # Record each bound face's character (surface type + normal) alongside the
    # mapping. Binding re-verification (#475) treats a mapping WITHOUT this
    # evidence as unverifiable and refuses conservatively after any geometry
    # change — so an agent-authored mapping, which is derived here rather than by
    # ai_preprocessing, could never survive a parametric edit: measured
    # 2026-08-11, every sizing-sweep variant failed with "CAE face references do
    # not match current topology" even though the ids were stable. Deriving the
    # binding and recording what it means belong together.
    needs_signatures = _CAE_MAPPING_PATH in writes or any(
        isinstance(m, dict) and m.get("face_ids") and not m.get("face_signatures")
        for m in mappings
    )
    if needs_signatures:
        try:
            from .project_io import annotate_cae_mapping_face_character

            annotate_cae_mapping_face_character(package_path)
        except Exception as exc:  # noqa: BLE001 - annotation is best-effort
            LOGGER.warning("face-character annotation failed for %s: %s", package_path, exc)

    return {
        "normalized": bool(writes),
        "derived_entities": derived,
        # Reported, never silent: a rebind means the face the setup NAMED is
        # gone and another one is carrying the load now. It is the right answer
        # and the user still has to be able to see that it happened.
        "rebound_from_selector": rebound,
        "joined_parts": joined,
        "unresolved_selectors": unresolved,
        # A force split by area whose per-face shares changed with the geometry
        # (`recomputed`), or could not be re-checked (`not_recomputed`, shares
        # left as authored) — never applied quietly either way.
        "area_shares": area_shares,
        "loads_promoted": loads_promoted,
        "materials_normalized": materials_normalized,
    }


def _area_share_total(item: dict[str, Any]) -> float | None:
    """The group total of a load entry that `cae.setup_static` split by area."""
    total = item.get("total_force_n")
    if item.get("load_share_basis") != "area" or isinstance(total, bool):
        return None
    if not isinstance(total, (int, float)) or not math.isfinite(total):
        return None
    return float(total)


def _reshare_area_loads(
    loads: list[Any], mappings: list[dict[str, Any]], topology: dict[str, Any]
) -> list[dict[str, Any]]:
    """Re-split each area-shared force by the CURRENT areas of its faces.

    `cae.setup_static` divides one force over several faces by area, but froze
    each share at authoring time: an edit that resized the faces unequally kept
    the old split, so the deck applied a load distribution that matched no
    geometry. Each entry records its group's `total_force_n`, so the split is a
    derived quantity and is recomputed here. Mutates `loads` in place and
    reports every group whose shares changed or could not be re-checked; a
    setup written before the total was recorded carries no basis and is left
    alone.
    """
    face_area = {
        str(e.get("id")): float(e.get("area") or 0.0)
        for e in (topology.get("entities") or [])
        if isinstance(e, dict) and e.get("type") == "face"
    }
    entity_faces = {
        str(m.get("cae_entity")): [str(f) for f in (m.get("face_ids") or [])]
        for m in mappings
        if isinstance(m, dict) and m.get("cae_entity")
    }
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for item in loads:
        if not isinstance(item, dict):
            continue
        total = _area_share_total(item)
        if total is None:
            continue
        direction = item.get("direction")
        key = (
            # The group id when recorded; older setups only have the phrase.
            item.get("load_group") or item.get("target_selector"),
            total,
            tuple(direction) if isinstance(direction, list) else None,
        )
        groups.setdefault(key, []).append(item)

    report: list[dict[str, Any]] = []
    for (selector, total, _direction), members in groups.items():
        # The entries of ONE split add up to its total. If they do not, the
        # bucket holds more than one authored group (same phrase, total and
        # direction) or a hand-edited share; re-splitting would spread a single
        # total over all of them, so leave them as written and say so.
        authored = [item.get("value_n") for item in members]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in authored) \
                or abs(sum(authored) - total) > 1e-6 * abs(total):
            report.append({
                "selector": selector,
                "total_force_n": total,
                "status": "not_recomputed",
                "reason": "the entries of this load group do not add up to its recorded "
                          "total (more than one group shares the phrase, or a share was "
                          "edited), so the shares were left as authored",
            })
            continue
        faces: list[str | None] = []
        for item in members:
            target = str(item.get("target") or "")
            bound = entity_faces.get(target)
            if bound is None and target.startswith("@face:"):
                bound = [target.split(":", 1)[1]]
            faces.append(bound[0] if bound and len(bound) == 1 else None)
        areas = [face_area.get(f, 0.0) if f else 0.0 for f in faces]
        if not all(a > 0.0 for a in areas):
            report.append({
                "selector": selector,
                "total_force_n": total,
                "status": "not_recomputed",
                "reason": "a face of this load group has no bound face or no recorded "
                          "area, so the shares were left as authored and may not match "
                          "the current geometry",
            })
            continue
        total_area = sum(areas)
        changes = []
        for item, fid, area in zip(members, faces, areas, strict=True):
            share = total * area / total_area
            previous = item.get("value_n")
            if isinstance(previous, (int, float)) and abs(previous - share) <= 1e-9 * abs(total):
                continue
            item["value_n"] = share
            changes.append({"id": item.get("id"), "face_id": fid,
                            "previous_n": previous, "value_n": share})
        if changes:
            report.append({"selector": selector, "total_force_n": total,
                           "status": "recomputed", "entries": changes})
    return report


def ensure_source_deck_from_mesh(package_path: Path) -> dict[str, Any]:
    """Synthesize ``source_solver_deck.inp`` from a persisted mesh.

    First normalizes agent-authored setup (#376): promotes ``load_cases`` loads
    into ``parsed_loads.json`` and auto-derives a ``cae_mapping`` from ``@face:``
    targets so a hand-written mapping is not required.

    Re-synthesizes when the setup inputs (mesh / mapping / BCs / loads) change so a
    corrected mapping is not shadowed by a stale empty-NSET deck. A source deck
    that AIENG did **not** auto-synthesize (an externally imported ``.inp``, which
    has no synth marker) is always preserved — imported decks win. Returns
    ``status=no_mesh`` when there is no package mesh to build from. Never runs a
    solver; safe to call before ``cae.generate_solver_input``.
    """
    package_path = Path(package_path)

    mesh_bytes, mesh_path = _read_mesh_inp_member(package_path)
    if not mesh_bytes:
        return {"created": False, "status": "no_mesh"}

    setup_raw = _read_member(package_path, "simulation/setup.yaml")
    setup = (yaml.safe_load(setup_raw) or {}) if setup_raw else {}
    solids = solids_with_materials(package_path, setup)

    # Normalize setup BEFORE hashing/binding so derived mappings are accounted for.
    normalization = normalize_cae_bindings(package_path)

    input_hash = source_deck_input_hash(lambda name: _read_member(package_path, name))
    existing_deck = _read_member(package_path, SOURCE_SOLVER_DECK_PATH)
    prior_methods: dict[str, str] = {}
    recheck = False
    if existing_deck:
        marker_raw = _read_member(package_path, _SYNTH_MARKER_PATH)
        if not marker_raw:
            # No synth marker => externally imported deck. Imported wins.
            return {"created": False, "status": "exists", "reason": "imported_deck"}
        try:
            prior_marker = json.loads(marker_raw)
        except json.JSONDecodeError:
            prior_marker = {}
        # A cached source deck doesn't carry the empty-set errors. Recheck
        # missing faces as well as ambiguous surfaces and area mismatches.
        prior_methods = prior_marker.get("binding_methods") or {}
        current = prior_marker.get("input_hash") == input_hash
        recheck = current and any(
            method in ("missing_face", "ambiguous_surface", "area_mismatch", "mixed")
            for method in prior_methods.values()
        )
        if current and not recheck:
            return {
                "created": False,
                "status": "exists",
                "reason": "up_to_date",
                "input_hash": input_hash,
                # A repeat call must still show which sets are approximate.
                "binding_methods": prior_methods,
                # ...and a load group that still cannot be re-split by area: the
                # deck keeps using its authored shares, so the warning must not
                # vanish just because nothing changed since the last call.
                "area_shares": normalization.get("area_shares") or [],
                "rebound_from_selector": normalization.get("rebound_from_selector") or [],
                "joined_parts": normalization["joined_parts"],
            }
        # else: inputs changed -> fall through and re-synthesize.

    cae_raw = _read_member(package_path, _CAE_MAPPING_PATH)
    cae_mapping: dict[str, Any] = json.loads(cae_raw) if cae_raw else {"mappings": []}
    topo_raw = _read_member(package_path, _TOPOLOGY_PATH)
    topology: dict[str, Any] = json.loads(topo_raw) if topo_raw else {}

    with tempfile.TemporaryDirectory(prefix="aieng_source_deck_", ignore_cleanup_errors=True) as tmp_str:
        tmp_mesh_path = Path(tmp_str) / "mesh.inp"
        tmp_mesh_path.write_bytes(mesh_bytes)
        nodes = _parse_inp_nodes(tmp_mesh_path)

    binding_methods: dict[str, str] = {}
    diagnostics: dict[str, list[dict[str, Any]]] = {}
    nsets = (
        _build_nsets(
            nodes, topology, cae_mapping, mesh_bytes.decode(errors="replace"),
            methods=binding_methods, diagnostics=diagnostics,
        )
        if cae_mapping.get("mappings")
        else {}
    )
    deck_text, empty_nsets = build_source_deck_from_mesh(
        mesh_bytes.decode(errors="replace"), setup, nsets, solids
    )
    source_bytes = deck_text.encode()
    unchanged = recheck and existing_deck == source_bytes and prior_methods == binding_methods
    if not unchanged:
        marker = json.dumps({
            "auto": True,
            "input_hash": input_hash,
            "binding_methods": binding_methods,
            "mesh_sha256": hashlib.sha256(mesh_bytes).hexdigest(),
            "source_deck_sha256": hashlib.sha256(source_bytes).hexdigest(),
        }).encode()
        _write_members_to_package(
            package_path,
            {SOURCE_SOLVER_DECK_PATH: source_bytes, _SYNTH_MARKER_PATH: marker},
        )

    # Map each empty NSET back to the @face pointer(s) it failed to resolve, so a
    # caller can tell the user exactly which load/BC binding caught no mesh nodes
    # (a silently-wrong solve otherwise — see the gate in cae.generate_solver_input).
    entity_faces = {
        m.get("cae_entity"): [f"@face:{fid}" for fid in (m.get("face_ids") or [])]
        for m in cae_mapping.get("mappings") or []
    }
    empty_nset_faces = {name: entity_faces.get(name, []) for name in empty_nsets}

    adjustment = {}
    if diagnostics and mesh_path == CANONICAL_MESH_INP_PATH:
        try:
            _refinement_targets(topology, nsets, binding_methods, diagnostics)
            step = _step_bytes(package_path)
            if step:
                size, order = _refinement_basis(package_path, mesh_bytes, hashlib.sha256(step).hexdigest())
                adjustment = {"mesh_size_mm": size, "element_order": order, "refine_area_mismatches": input_hash}
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            pass  # Keep the binding failure visible without offering an invalid adjustment.

    return {
        "created": not unchanged,
        **({"area_adjustment": adjustment} if adjustment else {}),
        "status": "exists" if unchanged else "synthesized",
        **({"reason": "up_to_date"} if unchanged else {}),
        "source_deck_path": SOURCE_SOLVER_DECK_PATH,
        "mesh_path": mesh_path,
        "nset_names": [n for n in nsets if nsets[n]],
        "empty_nsets": empty_nsets,
        "empty_nset_faces": empty_nset_faces,
        "binding_diagnostics": diagnostics,
        # How each set's nodes were found: `mesh_surface` is exact (the nodes of
        # the mesh surfaces the face consists of); `geometric_band` is the
        # tolerance-band fallback and is an approximation.
        "binding_methods": binding_methods,
        "derived_entities": normalization["derived_entities"],
        "unresolved_selectors": normalization.get("unresolved_selectors") or [],
        "rebound_from_selector": normalization.get("rebound_from_selector") or [],
        "joined_parts": normalization["joined_parts"],
        "area_shares": normalization.get("area_shares") or [],
        "loads_promoted": normalization["loads_promoted"],
        "input_hash": input_hash,
    }


_VERDICT_RANK = {"unknown": 0, "ok": 1, "warning": 2, "fail": 3}


def _combine_verdicts(*verdicts: str | None) -> str:
    """Return the most severe verdict (fail > warning > ok > unknown)."""
    best = "unknown"
    for v in verdicts:
        if _VERDICT_RANK.get(str(v), 0) > _VERDICT_RANK[best]:
            best = str(v)
    return best


# Minimum nodes for a surface set to define a meaningful boundary condition; a set
# that catches 1-2 nodes is undersampled (sparse), 0 is broken (empty).
_SPARSE_SET_MIN_NODES = 3


def compute_set_coverage(
    nodes: dict[int, tuple[float, float, float]],
    topology: dict[str, Any],
    cae_mapping: dict[str, Any],
    mesh_text: str | None = None,
) -> dict[str, Any]:
    """Validate that each CAE surface set resolves to actual mesh nodes (#279).

    A load/BC bound to a face that catches **zero** mesh nodes (``empty``) or to a
    ``@face`` id absent from the topology (``unresolved_face``) is silently dropped
    by the deck builder, producing a wrong/singular solve — so both fail the
    handoff. A set that catches only 1-2 nodes is ``sparse`` (warning). Reuses the
    same node-mapping (:func:`_nodes_on_face`) as the deck builder. ``unknown`` when
    no surface-set mappings exist (e.g. a pure-CAD project).
    """
    face_index: dict[str, dict[str, Any]] = {
        e["id"]: e
        for e in (topology.get("entities") or topology.get("faces") or [])
        if isinstance(e, dict) and e.get("type") == "face" and "id" in e
    }

    resolver = _FaceNodeResolver(nodes, mesh_text)
    sets: list[dict[str, Any]] = []
    for mapping in cae_mapping.get("mappings") or []:
        cae_entity = mapping.get("cae_entity") or ""
        if not cae_entity:
            continue
        face_ids = [str(fid) for fid in (mapping.get("face_ids") or [])]
        missing = [fid for fid in face_ids if fid not in face_index]
        node_ids: set[int] = set()
        methods: set[str] = set()
        diagnostics: list[dict[str, Any]] = []
        for fid in face_ids:
            entity = face_index.get(fid)
            if entity:
                ids, method = resolver.nodes_for_face(entity, diagnostics)
                node_ids.update(ids)
                methods.add(method)
        count = 0 if diagnostics or "ambiguous_surface" in methods else len(node_ids)
        if missing:
            status = "unresolved_face"
        elif count == 0:
            status = "empty"
        elif count < _SPARSE_SET_MIN_NODES:
            status = "sparse"
        else:
            status = "ok"
        sets.append({
            "cae_entity": cae_entity,
            "face_ids": face_ids,
            "missing_face_ids": missing,
            "resolved_node_count": count,
            **({"binding_diagnostics": diagnostics} if diagnostics else {}),
            "binding_method": (
                methods.pop() if len(methods) == 1 else ("mixed" if methods else None)
            ),
            "status": status,
        })

    empty = sum(1 for s in sets if s["status"] == "empty")
    unresolved = sum(1 for s in sets if s["status"] == "unresolved_face")
    sparse = sum(1 for s in sets if s["status"] == "sparse")

    if not sets:
        verdict = "unknown"
    elif empty or unresolved:
        verdict = "fail"
    elif sparse:
        verdict = "warning"
    else:
        verdict = "ok"

    return {
        "verdict": verdict,
        "set_count": len(sets),
        "empty_set_count": empty,
        "unresolved_set_count": unresolved,
        "sparse_set_count": sparse,
        "sparse_min_nodes": _SPARSE_SET_MIN_NODES,
        "sets": sets,
        "note": (
            "Surface-set coverage reuses the deck builder's face->node mapping; an "
            "empty/unresolved set would be silently dropped by the solver. A set "
            "bound by `mesh_surface` holds exactly the nodes of the mesh surfaces "
            "that make up the face; `geometric_band` is a tolerance-band "
            "approximation used only when no mesh surface matches."
        ),
    }


# ── Face → node mapping ───────────────────────────────────────────────────────

def _nodes_on_face(
    nodes: dict[int, tuple[float, float, float]],
    face_entity: dict[str, Any],
) -> list[int]:
    """Find node IDs that lie on a topology face.

    Strategy (in priority order):
    1. Cylinder: radial distance from inferred axis + Z-extent check.
    2. Plane with stored normal: point-to-plane distance using face normal and
       centroid as the plane origin, plus coarse AABB filter.
       Works for axis-aligned AND inclined/chamfered planes.
    3. Fallback (no normal stored): thin-dimension bounding-box heuristic
       (axis-aligned planes only — retained for backwards compatibility).
    """
    bbox = face_entity.get("bounding_box", [])
    if len(bbox) < 6:
        return []

    surface_type = face_entity.get("surface_type", "plane")
    # Tolerance: 2% of longest bbox dimension, minimum 0.5 mm.
    span = max(bbox[3] - bbox[0], bbox[4] - bbox[1], bbox[5] - bbox[2], 1.0)
    tol = max(0.5, span * 0.02)
    # Free-form faces (loft/sweep/sphere) only carry a PROXY normal sampled at the
    # UV midpoint, so the tangent-plane band must be wider to capture a usable
    # patch of the curved surface near the pick. Approximate by design.
    is_freeform = bool(face_entity.get("freeform")) or (
        surface_type == "other" and face_entity.get("normal")
    )
    if is_freeform:
        tol = max(1.0, span * 0.10)

    # ── Cylinder ──────────────────────────────────────────────────────────────
    if surface_type == "cylinder" and _cylinder_axis(face_entity) is not None:
        radius = float(face_entity.get("radius", 0.0))
        return [
            nid for nid, p in nodes.items()
            if abs(_distance_to_axis(p, face_entity) - radius) < tol
            and _within_bbox(p, bbox, tol)
        ]
    if surface_type == "cylinder":
        # PIRA: legacy assumption for topology written before `axis` was
        # recorded — the axis is +Z through the bbox centre. Wrong for any
        # other axis and for a partial (fillet) cylinder; kept only because
        # such a face carries nothing better to go on.
        radius = float(face_entity.get("radius", 0.0))
        cx = (bbox[0] + bbox[3]) / 2.0
        cy = (bbox[1] + bbox[4]) / 2.0
        zmin, zmax = bbox[2], bbox[5]
        result = []
        for nid, (x, y, z) in nodes.items():
            dist = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
            if abs(dist - radius) < tol and zmin - tol <= z <= zmax + tol:
                result.append(nid)
        return result

    # ── Planar face — normal-vector path ──────────────────────────────────────
    raw_normal = face_entity.get("normal")
    if raw_normal and len(raw_normal) == 3:
        nx, ny, nz = float(raw_normal[0]), float(raw_normal[1]), float(raw_normal[2])
        mag = (nx * nx + ny * ny + nz * nz) ** 0.5
        if mag > 1e-9:
            nx, ny, nz = nx / mag, ny / mag, nz / mag
            # Use stored centroid; fall back to bbox midpoint
            cpt = face_entity.get("center") or [
                (bbox[0] + bbox[3]) / 2.0,
                (bbox[1] + bbox[4]) / 2.0,
                (bbox[2] + bbox[5]) / 2.0,
            ]
            px, py, pz = float(cpt[0]), float(cpt[1]), float(cpt[2])
            # Plane equation: dot(n, point) = d
            d = nx * px + ny * py + nz * pz
            result = []
            for nid, (x, y, z) in nodes.items():
                # Coarse AABB filter — rejects nodes far from face region
                if not (
                    bbox[0] - tol <= x <= bbox[3] + tol
                    and bbox[1] - tol <= y <= bbox[4] + tol
                    and bbox[2] - tol <= z <= bbox[5] + tol
                ):
                    continue
                # Exact point-to-plane distance
                if abs(nx * x + ny * y + nz * z - d) <= tol:
                    result.append(nid)
            return result

    # ── Fallback: thin-dimension bounding-box heuristic (axis-aligned only) ──
    dims = [bbox[3] - bbox[0], bbox[4] - bbox[1], bbox[5] - bbox[2]]
    thin = dims.index(min(dims))
    center = (bbox[thin] + bbox[thin + 3]) / 2.0
    result = []
    for nid, (x, y, z) in nodes.items():
        coords = (x, y, z)
        if abs(coords[thin] - center) > tol:
            continue
        in_plane = all(
            bbox[i] - tol <= coords[i] <= bbox[i + 3] + tol
            for i in range(3)
            if i != thin
        )
        if in_plane:
            result.append(nid)
    return result


def _cylinder_axis(face: dict[str, Any]) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    """``(unit axis, point on axis)`` recorded for a cylindrical face, else None."""
    axis, point = face.get("axis"), face.get("axis_point")
    if not (isinstance(axis, (list, tuple)) and len(axis) == 3):
        return None
    if not (isinstance(point, (list, tuple)) and len(point) == 3):
        return None
    ax = tuple(float(c) for c in axis)
    mag = (ax[0] ** 2 + ax[1] ** 2 + ax[2] ** 2) ** 0.5
    if mag < 1e-12:
        return None
    return (ax[0] / mag, ax[1] / mag, ax[2] / mag), tuple(float(c) for c in point)  # type: ignore[return-value]


def _distance_to_axis(p: tuple[float, float, float], face: dict[str, Any]) -> float:
    axis = _cylinder_axis(face)
    assert axis is not None
    (ax, ay, az), (px, py, pz) = axis
    dx, dy, dz = p[0] - px, p[1] - py, p[2] - pz
    along = dx * ax + dy * ay + dz * az
    rx, ry, rz = dx - along * ax, dy - along * ay, dz - along * az
    return (rx * rx + ry * ry + rz * rz) ** 0.5


def _within_bbox(p: tuple[float, float, float], bbox: list[float], tol: float) -> bool:
    return all(bbox[i] - tol <= p[i] <= bbox[i + 3] + tol for i in range(3))


_SOLID_TYPES_FOR_FACETS = ("C3D4", "C3D10")


class _FaceNodeResolver:
    """Which mesh nodes lie on a topology face — from the mesh's own surfaces.

    gmsh meshes every CAD surface separately and ``_mesh_with_gmsh`` writes each
    one to ``mesh.inp`` as its own 2D element set (``ELSET=Surface<tag>``). A
    topology face is therefore EXACTLY a union of those surfaces, and its nodes
    are their nodes — no tolerance band involved. The geometric test is only
    used to decide which whole surfaces belong to the face, and for planes and
    cylinders it is tight, because gmsh places every surface node (mid-side
    nodes included) on the CAD surface itself.

    The band it replaces caught interior nodes. Its tolerance was 2 % of the
    face's longest side, so a symmetry BC on the 100 x 20 mm face of a 10 mm bar
    also restrained 412 nodes up to 1.83 mm INSIDE the bar — measured on a
    uniform-tension patch test whose exact answer is known, that pushed the
    peak stress 8 % high. A whole-surface test cannot catch a node that is not
    on the surface, and a surface shared by two bodies (a glued interface after
    OCC fragment) is skipped because it is inside the material.

    When no surface matches — a mesh with no surface sets, an inclined face
    whose recorded centre is off its plane, a free-form face whose box is not
    unique — the old band is used, restricted to nodes on the model's free
    boundary, and the method says so (``geometric_band``).
    """

    def __init__(self, nodes: dict[int, tuple[float, float, float]], mesh_text: str | None) -> None:
        from aieng.simulation import surface_loads as _sl

        self.nodes = nodes
        self.surfaces: list[dict[str, Any]] = []
        self.boundary: set[int] | None = None
        if not mesh_text:
            return
        _mesh_nodes, solids, _nsets = _sl.parse_mesh(mesh_text)
        free = _sl.free_facets(solids)
        if not free:
            return
        free_keys = {frozenset(f.corners) for f in free}
        self.boundary = set()
        for f in free:
            self.boundary.update(f.corners)
            self.boundary.update(f.midsides)
        for name, triangles in _surface_element_sets(mesh_text).items():
            internal = sum(1 for tri in triangles if frozenset(tri[:3]) not in free_keys)
            self._add_surface(name, triangles, internal * 2 > len(triangles))

    def _add_surface(self, name, triangles, internal):
        nodes = self.nodes
        members = {n for tri in triangles for n in tri if n in nodes}
        if not members:
            return
        self.surfaces.append({
            "triangles": triangles,
            "name": name,
            "nodes": members,
            "corners": {n for tri in triangles for n in tri[:3] if n in nodes},
            "internal": internal,
        })

    def external_names(self, face: dict[str, Any]) -> set[str]:
        """Stable Gmsh surface identities; a tolerance band proves no identity."""
        matched = self._matching_surfaces(face)
        if not isinstance(matched, list):
            return set()
        return {s["name"] for s in matched if not s["internal"]}

    def nodes_for_face(
        self, face: dict[str, Any], diagnostics: list[dict[str, Any]] | None = None,
    ) -> tuple[list[int], str]:
        """``(node ids, method)`` for a topology face.

        ``mesh_surface``: exactly the nodes of the mesh surfaces the face is.
        ``area_mismatch``: no coplanar combination passes the area check.
        ``internal_surface`` / ``ambiguous_surface``: a match exists but must
        not be used — the face lies inside the material (a glued interface), or
        more than one combination of coplanar surfaces fits it — so NO nodes
        are returned and the empty set is refused downstream. Falling back to
        the band there would bind the interface's perimeter, or the foreign
        surface, while still looking bound.
        ``geometric_band``: no mesh surface matched at all; tolerance band.
        """
        matched = self._matching_surfaces(face)
        if isinstance(matched, dict):
            if diagnostics is not None:
                diagnostics.append({"face_id": face.get("id"), **matched})
            return [], matched["reason"]
        if matched == "ambiguous":
            return [], "ambiguous_surface"
        if matched:
            external = [s for s in matched if not s["internal"]]
            if not external:
                return [], "internal_surface"
            return sorted(set().union(*(s["nodes"] for s in external))), "mesh_surface"
        band = _nodes_on_face(self.nodes, face)
        if self.boundary is not None:
            band = [n for n in band if n in self.boundary]
        return band, "geometric_band"

    def _matching_surfaces(self, face: dict[str, Any]) -> list[dict[str, Any]] | str | dict[str, Any]:
        """Return surfaces, an ambiguity flag or an area diagnostic. Only [] allows a band."""
        bbox = face.get("bounding_box") or []
        if len(bbox) < 6 or not self.surfaces:
            return []
        span = max(bbox[3] - bbox[0], bbox[4] - bbox[1], bbox[5] - bbox[2], 1e-6)
        tight = 1e-3 + 1e-4 * span
        surface_type = face.get("surface_type", "plane")

        if surface_type == "plane" and face.get("normal"):
            n = [float(c) for c in face["normal"]]
            mag = (n[0] ** 2 + n[1] ** 2 + n[2] ** 2) ** 0.5
            if mag < 1e-12:
                return []
            n = [c / mag for c in n]
            centre = face.get("center") or [(bbox[i] + bbox[i + 3]) / 2 for i in range(3)]
            d_face = sum(n[i] * float(centre[i]) for i in range(3))
            loose = max(0.5, span * 0.02)
            groups: dict[float, list[dict[str, Any]]] = {}
            for s in self.surfaces:
                pts = [self.nodes[i] for i in s["corners"]]
                offsets = [n[0] * p[0] + n[1] * p[1] + n[2] * p[2] for p in pts]
                if max(offsets) - min(offsets) > 2 * tight:
                    continue  # not parallel to this face
                d_s = sum(offsets) / len(offsets)
                if abs(d_s - d_face) > loose:
                    continue
                if not all(_within_bbox(p, bbox, tight) for p in pts):
                    continue
                key = round(d_s / tight) * tight
                groups.setdefault(key, []).append(s)
            if not groups:
                return []
            # Parallel surfaces at different offsets inside the box are
            # different faces; the one nearest the recorded plane is this one.
            group = groups[min(groups, key=lambda k: abs(k - d_face))]
            for surface in group:
                if "area" not in surface:
                    surface["area"] = _planar_mesh_area(surface["triangles"], self.nodes)
            return _area_consistent(group, face.get("area"))

        if surface_type == "cylinder" and _cylinder_axis(face) is not None:
            radius = float(face.get("radius", 0.0))
            return [
                s for s in self.surfaces
                if all(
                    abs(_distance_to_axis(p, face) - radius) <= tight and _within_bbox(p, bbox, tight)
                    for p in (self.nodes[i] for i in s["corners"])
                )
            ]

        if face.get("freeform") or surface_type not in ("plane", "cylinder"):
            # No analytic surface to test against: accept a mesh surface only
            # when its extent IS the face's box, and only if exactly one does.
            # The tolerance allows for chordal sag (a curved face's extreme may
            # fall between nodes). Several surfaces can sit inside it — the
            # bottom face of a thin plate is within 2 % of an edge face's box —
            # so the closest one is taken only when it is clearly closest.
            box_tol = max(0.1, 0.02 * span)
            scored = []
            for s in self.surfaces:
                pts = [self.nodes[i] for i in s["corners"]]
                lo = [min(p[i] for p in pts) for i in range(3)]
                hi = [max(p[i] for p in pts) for i in range(3)]
                deviation = max(
                    max(abs(lo[i] - bbox[i]), abs(hi[i] - bbox[i + 3])) for i in range(3)
                )
                if deviation <= box_tol:
                    scored.append((deviation, s))
            scored.sort(key=lambda item: item[0])
            if not scored:
                return []
            if len(scored) > 1 and scored[1][0] <= 2 * scored[0][0] + 1e-6 * span:
                return "ambiguous"  # two surfaces fit about equally well
            return [scored[0][1]]
        return []


def _planar_mesh_area(triangles, nodes) -> float:
    """Include quadratic hole edges: corner chords underestimate the cutouts."""
    import numpy as np
    from aieng.simulation.surface_loads import Facet, facet_area, quadratic_faces_area

    area = 0.0
    quadratic = []
    for tri in triangles:
        if len(tri) == 6 and all(n in nodes for n in tri):
            quadratic.append([nodes[n] for n in tri])
        elif all(n in nodes for n in tri[:3]):
            # Surface elements have no opposite vertex. Orientation is
            # immaterial for scalar area.
            area += facet_area(Facet(0, 0, tuple(tri[:3]), (), tri[0]), nodes)
    return area + quadratic_faces_area(np.array(quadratic, dtype=float)) if quadratic else area


#: Relative tolerance for "these coplanar mesh surfaces add up to the face".
_AREA_MATCH_RTOL = 0.005


def _area_consistent(
    group: list[dict[str, Any]], face_area: Any,
) -> list[dict[str, Any]] | str | dict[str, Any]:
    """The coplanar surfaces that ARE the face, judged by area.

    The plane test cannot tell a ring-shaped face from another solid's flush cap
    sitting in its hole: both lie on the plane inside the ring's box. A face is
    a union of mesh surfaces, so their areas must add up to the face's own
    area. When the whole group is too large, the unique sub-combination that
    matches is the face; zero fits is an area mismatch, several are ambiguous.
    """
    try:
        target = float(face_area)
    except (TypeError, ValueError):
        return group
    if target <= 0:
        return group
    total = sum(s["area"] for s in group)
    if total <= target * (1 + _AREA_MATCH_RTOL):
        return group  # whole face, or the free part of a face split by a glue
    if len(group) > 12:
        return "ambiguous"
    import itertools

    fits = [
        list(combo)
        for size in range(1, len(group))
        for combo in itertools.combinations(group, size)
        if abs(sum(s["area"] for s in combo) - target) <= target * _AREA_MATCH_RTOL
    ]
    if fits:
        return fits[0] if len(fits) == 1 else "ambiguous"
    error_percent = 100 * (total - target) / target
    return {
        "reason": "area_mismatch",
        "candidate_count": len(group),
        "cad_area_mm2": target,
        "mesh_area_mm2": total,
        "relative_error_percent": error_percent,
        "tolerance_percent": 100 * _AREA_MATCH_RTOL,
        "message": (
            f"CAD area {target:.5f} mm²; {len(group)} coplanar mesh surface(s) total "
            f"{total:.5f} mm² ({error_percent:+.2f}%). No combination matches within "
            f"{100 * _AREA_MATCH_RTOL:g}%. Check mesh resolution and independently verify "
            "the face sets before applying loads."
        ),
    }


def _surface_element_sets(mesh_text: str) -> dict[str, list[tuple[int, ...]]]:
    """gmsh's per-CAD-surface 2D element blocks: ``{ELSET name: [node tuples]}``."""
    out: dict[str, list[tuple[int, ...]]] = {}
    current: str | None = None
    for raw in mesh_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            current = None
            upper = line.upper().replace(" ", "")
            if upper.startswith("*ELEMENT"):
                params = {
                    p.split("=", 1)[0]: p.split("=", 1)[1]
                    for p in line.replace(" ", "").split(",")[1:] if "=" in p
                }
                upper_params = {k.upper(): v for k, v in params.items()}
                etype = upper_params.get("TYPE", "").upper()
                if etype and not etype.startswith("C3D") and upper_params.get("ELSET"):
                    current = upper_params["ELSET"]
                    out.setdefault(current, [])
            continue
        if current is not None:
            try:
                ids = [int(t) for t in line.split(",") if t.strip()]
            except ValueError:
                continue
            if len(ids) >= 4:
                out[current].append(tuple(ids[1:]))
    return out


def _mapped_surfaces(gmsh, solve_mesh: _SolveMesh) -> dict[str, set[str]]:
    """Identify mapped CAD surfaces before discarding the folded mesh, without exporting it."""
    if not solve_mesh.mapping.get("mappings"):
        return {}
    ids, coords, _ = gmsh.model.mesh.getNodes()
    nodes = dict(zip(ids, coords.reshape(-1, 3)))
    resolver = _FaceNodeResolver(nodes, None)
    for _, tag in gmsh.model.getEntities(2):
        _, conn = gmsh.model.mesh.getElementsByType(9, tag)  # six-node triangles
        adjacent, _ = gmsh.model.getAdjacencies(2, tag)
        resolver._add_surface(f"Surface{tag}", conn.reshape(-1, 6), len(adjacent) != 1)
    topology = solve_mesh.topology
    faces = {f["id"]: f for f in topology.get("entities") or topology.get("faces") or []
             if isinstance(f, dict) and f.get("type") == "face" and "id" in f}
    return {
        fid: resolver.external_names(faces.get(fid, {}))
        for mapping in solve_mesh.mapping.get("mappings") or []
        for fid in mapping.get("face_ids") or []
    }


def _build_nsets(
    nodes: dict[int, tuple[float, float, float]],
    topology: dict[str, Any],
    cae_mapping: dict[str, Any],
    mesh_text: str | None = None,
    methods: dict[str, str] | None = None,
    original_surfaces: dict[str, set[str]] | None = None,
    diagnostics: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, list[int]]:
    """Map cae_mapping face IDs to mesh node IDs.

    With ``mesh_text`` (the gmsh ``mesh.inp``) a face's nodes are those of the
    mesh surfaces it consists of — see :class:`_FaceNodeResolver`. ``methods``,
    when given, receives ``{nset: "mesh_surface" | "geometric_band" | "mixed"}``.
    """
    face_index: dict[str, dict[str, Any]] = {
        e["id"]: e
        for e in (topology.get("entities") or topology.get("faces") or [])
        if isinstance(e, dict) and e.get("type") == "face" and "id" in e
    }
    resolver = _FaceNodeResolver(nodes, mesh_text)

    nsets: dict[str, list[int]] = {}
    for mapping in cae_mapping.get("mappings") or []:
        nset_name = mapping.get("cae_entity", "")
        if not nset_name:
            continue
        node_ids: set[int] = set()
        used: set[str] = set()
        issues: list[dict[str, Any]] = []
        for fid in mapping.get("face_ids") or []:
            entity = face_index.get(fid)
            if original_surfaces is not None:
                # Check each face before union: losing one can still leave a nonempty load set.
                expected = original_surfaces.get(fid)
                if not expected or not entity or resolver.external_names(entity) != expected:
                    raise ValueError(f"Cannot confirm unchanged CAD binding for face {fid} after remesh")
            if entity:
                ids, method = resolver.nodes_for_face(entity, issues)
                node_ids.update(ids)
                used.add(method)
            else:
                used.add("missing_face")
        # A partial set would silently redistribute the load onto the remaining faces.
        nsets[nset_name] = [] if issues or "ambiguous_surface" in used else sorted(node_ids)
        if diagnostics is not None and issues:
            diagnostics[nset_name] = issues
        if methods is not None and used:
            methods[nset_name] = used.pop() if len(used) == 1 else "mixed"

    return nsets


def _unresolved_bc_load_faces(
    setup: dict[str, Any],
    cae_mapping: dict[str, Any],
    nsets: dict[str, list[int]],
) -> list[dict[str, Any]]:
    """Return loads/BCs whose mapped face(s) matched zero mesh nodes.

    A load or boundary condition whose target feature maps to an NSET that
    resolved to no nodes (face ↔ mesh mismatch) is silently dropped by the deck
    builder, so the solve would run with a missing constraint/load and produce a
    wrong (often singular) result. Surfacing these as @face hints lets the caller
    re-pick the face — or remesh — *before* paying for the solver run. Targets
    with no mapping at all are left to the normal completeness checks; this only
    flags the "selected a face but it caught no nodes" case.
    """
    feat_map: dict[str, tuple[str, list[str]]] = {}
    for m in cae_mapping.get("mappings") or []:
        fid = mapping_target_id(m)
        if fid:
            feat_map[fid] = (m.get("cae_entity", ""), list(m.get("face_ids") or []))

    problems: list[dict[str, Any]] = []
    for kind, items in (
        ("boundary_condition", setup.get("boundary_conditions") or []),
        ("load", setup.get("loads") or []),
    ):
        for item in items:
            target = item.get("target_feature", "")
            nset_name, face_ids = feat_map.get(target, ("", []))
            if nset_name and not nsets.get(nset_name):
                problems.append({
                    "kind": kind,
                    "target_feature": target,
                    "cae_entity": nset_name,
                    "face_pointers": [f"@face:{fid}" for fid in face_ids],
                })
    return problems


# ── CalculiX deck generation ──────────────────────────────────────────────────

def _sanitize_name(name: str) -> str:
    """Make a name safe for CalculiX (alphanumeric + underscore, max 80 chars)."""
    import re
    return re.sub(r"[^A-Za-z0-9_]", "_", name)[:80]


def _build_calculix_deck(
    mesh_inp_text: str,
    setup: dict[str, Any],
    nsets: dict[str, list[int]],
    cae_mapping: dict[str, Any],
) -> str:
    """Build the full CalculiX input deck from the Gmsh mesh + AI preprocessing output."""
    lines: list[str] = []

    # ── Mesh section: solid-only, under a canonical EALL element set ──────────
    # Gmsh emits 2D surface elements (CPS3) for its surface groups alongside the
    # C3D solids; mixing 2D + 3D makes ccx abort ("*ERROR in gen3delem"). Keep
    # only the volume elements (same fix as build_source_deck_from_mesh) so the
    # sizing-sweep / mesh-convergence solver paths run against real CalculiX.
    node_lines, solid_blocks = _filter_mesh_to_solid(mesh_inp_text)
    lines.append("*NODE")
    lines.extend(node_lines)
    for element_type, data_lines in solid_blocks:
        lines.append(f"*ELEMENT, TYPE={element_type}, ELSET=EALL")
        lines.extend(data_lines)

    # ── NALL / NSET definitions ──────────────────────────────────────────────
    if nsets:
        for nset_name, node_ids in nsets.items():
            if not node_ids:
                continue
            safe = _sanitize_name(nset_name)
            lines.append(f"*NSET, NSET={safe}")
            for i in range(0, len(node_ids), 16):
                lines.append(", ".join(str(n) for n in node_ids[i : i + 16]))

    # ── Material ─────────────────────────────────────────────────────────────
    mat_name = setup.get("material_name", "Al6061_T6")
    mat_safe = _sanitize_name(mat_name)
    mat_props = (setup.get("materials") or {}).get(mat_name) or {}
    E = float(mat_props.get("youngs_modulus_mpa", 69000))
    nu = float(mat_props.get("poisson_ratio", 0.33))
    # Convert kg/m³ → t/mm³ for consistent mm/N/MPa unit system
    rho_kg_m3 = float(mat_props.get("density_kg_m3", 2700))
    rho_t_mm3 = rho_kg_m3 * 1e-12

    lines += [
        f"*MATERIAL, NAME={mat_safe}",
        "*ELASTIC",
        f"{E:.1f}, {nu}",
        "*DENSITY",
        f"{rho_t_mm3:.6e}",
        f"*SOLID SECTION, ELSET=EALL, MATERIAL={mat_safe}",
        "",
    ]

    # ── STEP ─────────────────────────────────────────────────────────────────
    lines += ["*STEP", "*STATIC"]

    # Build feature_id → cae_entity index
    feat_to_nset: dict[str, str] = {}
    for m in cae_mapping.get("mappings") or []:
        fid = mapping_target_id(m)
        if fid:
            feat_to_nset[fid] = m.get("cae_entity", "")

    # ── Boundary conditions ──────────────────────────────────────────────────
    bc_written = 0
    for bc in setup.get("boundary_conditions") or []:
        target = bc.get("target_feature", "")
        nset_name = feat_to_nset.get(target, "")
        safe = _sanitize_name(nset_name)
        if safe and nsets.get(nset_name):
            # Solid elements only have translational DOFs, so an unstated range
            # is 1-3. A stated range (a roller / symmetry plane) is honoured:
            # this used to write only `type == "fixed"`, so a symmetry BC was
            # DROPPED from the deck — a solve with a missing restraint.
            dof_start = int(bc.get("dof_start", 1) or 1)
            dof_end = int(bc.get("dof_end", 3) or 3)
            value = bc.get("value", 0)
            lines.append("*BOUNDARY")
            if value:
                lines.append(f"{safe}, {dof_start}, {dof_end}, {value}")
            else:
                lines.append(f"{safe}, {dof_start}, {dof_end}")
            bc_written += 1

    # ── Loads ────────────────────────────────────────────────────────────────
    # Same distribution as the canonical deck generator: a total force becomes
    # the traction-consistent nodal split over the element faces its set
    # covers, a pressure becomes *DLOAD face pressures (aieng.simulation.
    # surface_loads). Equal-per-node is kept only for a set covering no face.
    from aieng.simulation import surface_loads as _sl

    mesh_nodes, solids, _ = _sl.parse_mesh(mesh_inp_text)
    free = _sl.free_facets(solids)
    load_written = 0
    for ld in setup.get("loads") or []:
        target = ld.get("target_feature", "")
        nset_name = feat_to_nset.get(target, "")
        safe = _sanitize_name(nset_name)
        node_ids = nsets.get(nset_name) or []
        if not (safe and node_ids):
            continue
        facets = _sl.facets_within(free, node_ids)
        if str(ld.get("type") or "").lower() == "pressure":
            if not facets:
                continue  # counted as unwritten; the caller refuses on it
            pressure = float(ld.get("pressure_mpa") or 0.0)
            lines.append("*DLOAD")
            for facet in sorted(facets, key=lambda f: (f.element_id, f.face_number)):
                lines.append(f"{facet.element_id}, P{facet.face_number}, {pressure:.8g}")
            load_written += 1
            continue
        value_n = float(ld.get("value_n") or 0.0)
        direction = ld.get("direction") or [0.0, 0.0, -1.0]
        shares = _sl.consistent_weights(facets, mesh_nodes)
        for dof, comp in enumerate(direction[:3], start=1):
            if abs(comp) <= 1e-9:
                continue
            lines.append("*CLOAD")
            if shares:
                for node in sorted(shares):
                    lines.append(f"{node}, {dof}, {value_n * comp * shares[node]:.8g}")
            else:
                lines.append(f"{safe}, {dof}, {value_n * comp / len(node_ids):.6f}")
        load_written += 1

    # ── Output requests ──────────────────────────────────────────────────────
    lines += [
        "*NODE FILE",
        "U",
        "*EL FILE",
        "S",
        "*END STEP",
    ]

    return "\n".join(lines) + "\n", bc_written, load_written


# ── CalculiX execution ────────────────────────────────────────────────────────

def _count_solver_step_cards(deck_text: str) -> tuple[int, int]:
    """Return (*BOUNDARY data lines, *CLOAD and *DLOAD data lines) from a solver deck."""
    boundary_count = 0
    load_count = 0
    section: str | None = None
    for raw in deck_text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("**"):
            continue
        upper = stripped.upper()
        if upper.startswith("*"):
            if upper.startswith("*BOUNDARY"):
                section = "boundary"
            elif upper.startswith(("*CLOAD", "*DLOAD")):
                section = "cload"
            else:
                section = None
            continue
        if section == "boundary":
            boundary_count += 1
        elif section == "cload":
            load_count += 1
    return boundary_count, load_count


#: Setup artifacts the core deck generator falls back to when ``setup.yaml``
#: entries cannot be resolved to an NSET. They must travel with the synthesized
#: runtime package or the runtime path is strictly weaker than the MCP one.
_PARSED_SETUP_MEMBERS = (
    "simulation/cae_imports/parsed_materials.json",
    "simulation/cae_imports/parsed_boundary_conditions.json",
    "simulation/cae_imports/parsed_loads.json",
)


def _read_parsed_setup_members(package_path: Path) -> dict[str, bytes]:
    """Return the parsed_* setup artifacts present in a package."""
    members: dict[str, bytes] = {}
    for name in _PARSED_SETUP_MEMBERS:
        blob = _read_member(package_path, name)
        if blob:
            members[name] = blob
    return members


def _build_core_solver_deck_from_mesh(
    mesh_inp_text: str,
    setup: dict[str, Any],
    nsets: dict[str, list[int]],
    cae_mapping: dict[str, Any],
    *,
    run_id: str = "run_runtime",
    parsed_members: dict[str, bytes] | None = None,
    solids: list[dict[str, Any]] | None = None,
) -> tuple[str, int, int, list[str]]:
    """Build a solver deck through the canonical core deck generator.

    The REST/sizing runtime starts from a live Gmsh mesh rather than an imported
    source deck. Synthesize that source deck, then call the public
    ``generate_solver_input_package`` API so runtime solves and MCP solver input
    generation share material, BC, load, unit, and step assembly code.

    ``parsed_members`` carries the package's ``parsed_*.json`` setup artifacts
    into the synthesized package. Without them the generator can only resolve
    BCs/loads that ``setup.yaml`` maps to an NSET, so a package that
    ``cae.generate_solver_input`` decks successfully (it reads the full package)
    failed here with "missing required setup: boundary_conditions, loads" —
    which silently blocked every sizing sweep / DOE / convergence variant.
    """
    ensure_aieng_on_path()
    from aieng.simulation.deck_generator import generate_solver_input_package

    source_deck, _empty_nsets = build_source_deck_from_mesh(mesh_inp_text, setup, nsets, solids)
    warnings: list[str] = []

    with tempfile.TemporaryDirectory(prefix="aieng_core_deck_", ignore_cleanup_errors=True) as tmp_str:
        pkg = Path(tmp_str) / "runtime_deck.aieng"
        out_path = f"simulation/runs/{run_id}/solver_input.inp"
        with zipfile.ZipFile(pkg, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "manifest.json",
                json.dumps({"schema_version": "0.1", "model_id": "runtime_solver_deck"}),
            )
            zf.writestr("simulation/setup.yaml", yaml.safe_dump(setup))
            zf.writestr(_CAE_MAPPING_PATH, json.dumps(cae_mapping, indent=2))
            zf.writestr(SOURCE_SOLVER_DECK_PATH, source_deck)
            for name, blob in (parsed_members or {}).items():
                zf.writestr(name, blob)

        result = generate_solver_input_package(pkg, run_id=run_id, overwrite=True)
        warnings.extend(result.get("warnings") or [])
        with zipfile.ZipFile(pkg, "r") as zf:
            deck_text = zf.read(out_path).decode("utf-8", errors="replace")

    bc_count, load_count = _count_solver_step_cards(deck_text)
    return deck_text, bc_count, load_count, warnings


_SOLVER_DIAGNOSTIC_CHARS = 2000


def _solver_output_excerpt(text: str) -> str:
    # PIRA: cap excerpts at 2000 characters; full timeout output is scanned below.
    if len(text) <= _SOLVER_DIAGNOSTIC_CHARS:
        return text
    marker = "\n... [truncated] ...\n"
    head = (_SOLVER_DIAGNOSTIC_CHARS - len(marker)) // 2
    tail = _SOLVER_DIAGNOSTIC_CHARS - len(marker) - head
    return text[:head] + marker + text[-tail:]


def _solver_exception_message(exc: Exception) -> str:
    message = str(exc)
    if isinstance(exc, subprocess.TimeoutExpired):
        # TimeoutExpired retains bytes even when subprocess.run uses text=True.
        for label, output in (("STDOUT", exc.stdout), ("STDERR", exc.stderr)):
            if output:
                text = output.decode(errors="replace") if isinstance(output, bytes) else output
                message += f"\n=== {label} ===\n{_solver_output_excerpt(text)}"
                if len(text) > _SOLVER_DIAGNOSTIC_CHARS:
                    # Scan before truncating so a cause in the middle survives.
                    message += "\n" + "\n".join(_diagnose_solver_log(text))
    return message


def _trace_deck_hash(deck: Path) -> str | None:
    try:
        with deck.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except Exception:
        return None  # A missing or unreadable deck must not prevent launch.


def _trace_file_state(path: Path) -> str:
    try:
        return "nonempty" if path.stat().st_size else "empty"
    except FileNotFoundError:
        return "missing"
    except Exception:
        return "unknown"


def _trace_ccx_attempt(
    deck: Path, before: dict[str, Any], started: float, frd: Path, launcher: str,
    outcome: subprocess.CompletedProcess[str] | Exception,
) -> None:
    """AIENG_CCX_TRACE=1: one local aieng_ccx_*.json per launch in system temp."""
    try:
        elapsed = time.perf_counter() - started
        name = Path(launcher).name.lower()
        kind = "other"
        if name in {"conda", "conda.exe", "conda.bat", "conda.cmd"}:
            kind = "conda_wrapper"
        elif name in {"ccx", "ccx.exe"}:
            kind = "direct_ccx"
        frd_after = _trace_file_state(frd)
        record: dict[str, Any] = {
            **before,
            "elapsed_seconds": elapsed,
            "time_ns": time.time_ns(),
            "work_id": hashlib.sha256(os.fsencode(frd.parent.absolute())).hexdigest(),
            "launcher": Path(launcher).name,
            "launcher_kind": kind,
            # returncode belongs to the invoked process, not a wrapper's child.
            "ccx_returncode": None,
            "deck_sha256_after": _trace_deck_hash(deck),
            "dat_after": _trace_file_state(frd.with_suffix(".dat")),
            "frd_after": frd_after,
            "frd_present": None if frd_after == "unknown" else frd_after != "missing",
        }
        if isinstance(outcome, Exception):
            # Exception messages (including TimeoutExpired) can contain the command.
            record["exception"] = type(outcome).__name__
        else:
            record["returncode"] = outcome.returncode
            if kind == "direct_ccx":
                record["ccx_returncode"] = outcome.returncode
        for channel in ("stdout", "stderr"):
            output = getattr(outcome, channel, None) or ""
            if isinstance(output, bytes):
                output = output.decode(errors="replace")
            record[channel] = _solver_output_excerpt(output)
            if channel == "stdout":
                lines = output.rstrip().splitlines()
                record["last_stdout_line"] = lines[-1].strip()[:_SOLVER_DIAGNOSTIC_CHARS] if lines else ""
            if len(output) > _SOLVER_DIAGNOSTIC_CHARS:
                # Preserve the array-limit diagnostic even in the omitted middle.
                match = re.search(r"bounadd", output, re.IGNORECASE)
                if match:
                    start = max(output.rfind("\n", 0, match.start()) + 1, match.start() - 200)
                    window = output[start:start + _SOLVER_DIAGNOSTIC_CHARS]
                    record[channel + "_bounadd"] = window.split("\n", 1)[0]
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix="aieng_ccx_", suffix=".json", delete=False,
        ) as trace:
            json.dump(record, trace)
    except Exception:
        LOGGER.warning("Could not write CalculiX attempt trace")


def _run_calculix(
    inp_path: Path,
    work_dir: Path,
    timeout: int = 180,
    *,
    reserve_multi: Callable[[list[str]], None] | None = None,
) -> tuple[int, str, Path | None]:
    """Run CalculiX. Returns (returncode, combined_log, frd_path or None)."""
    ccx_cmd = _find_ccx()
    if not ccx_cmd:
        raise RuntimeError("CalculiX (ccx) not found")
    require_memory(inp_path.read_bytes())

    frd = work_dir / f"{inp_path.stem}.frd"
    trace = os.environ.get("AIENG_CCX_TRACE") == "1"
    if reserve_multi is not None:
        reserve_multi(ccx_cmd)
    if trace:
        try:
            before = {
                "deck_sha256_before": _trace_deck_hash(inp_path),
                "dat_before": _trace_file_state(frd.with_suffix(".dat")),
                "frd_before": _trace_file_state(frd),
            }
            started = time.perf_counter()
        except Exception:
            LOGGER.warning("Could not start CalculiX attempt trace")
            trace = False
    try:
        result = subprocess.run(
            [*ccx_cmd, inp_path.stem],
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            env=_subprocess_env(),
            creationflags=SOLVER_CREATION_FLAGS,
            # Never inherit the parent's stdin: under the MCP stdio server the
            # parent's stdin is the JSON-RPC protocol pipe, and on Windows a child
            # that inherits it blocks at startup and never runs (measured — same
            # class as the CAD runner hang; see _runner_subprocess_env docs).
            stdin=subprocess.DEVNULL,
        )
    except Exception as exc:
        if trace:
            _trace_ccx_attempt(inp_path, before, started, frd, ccx_cmd[0], exc)
        raise
    if trace:
        _trace_ccx_attempt(inp_path, before, started, frd, ccx_cmd[0], result)
    log = result.stdout + "\n" + result.stderr
    note_solver(log)
    return result.returncode, log, frd if frd.exists() else None


# One silent crash, two codes: `conda run` reports 0xFFFFFFFF, and a launcher that
# passes on the native code reports 0xC0000090 (invalid floating-point operation).
_SILENT_CRASH_CODES = (0xFFFFFFFF, 0xC0000090)
# The crash comes in bursts in which about half of the starts die, each after about
# a second (#549), so a single retry often lands in the same burst.
MAX_CRASH_RETRIES = 4


def _interactive_retry(
    code: int, stdout: str, stderr: str, deck: Path, original: bytes, deadline: float,
) -> tuple[Path, float, str] | None:
    """Retry only the silent Windows size-estimate crash, within the original timeout."""
    if code not in _SILENT_CRASH_CODES or deck.with_suffix(".frd").exists():
        return None
    if not re.search(r"property cards\s*:|\bestimate[sd]?\b", stdout, re.I):
        return None
    # Conda echoes the child's failure status. Ignore only that complete line
    # for classification, including on the REST path's combined log.
    log = re.sub(
        r"(?m)^ERROR conda\.cli\.main_run:execute\(\d+\): `conda run [^`\r\n]+` failed\. "
        r"\(See above for error\)\r?$", "", stdout + "\n" + stderr,
    )
    if _solver_log_error_line(log) or re.search(
        r"\b(error|fatal|failed|singular|divergence|zero pivot|zero diagonal|too many increments|"
        r"no elements|empty element set|inconsistent orientation)\b", log, re.I,
    ):
        return None
    if time.monotonic() >= deadline:
        return None
    # Isolate all outputs (including partial DAT), not just the FRD.
    retry = deck.parent / "retry" / deck.name
    retry.parent.mkdir()
    retry.write_bytes(original)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    return retry, remaining, f"CalculiX exited silently (code {code}); automatic retry with the identical deck."


def _run_calculix_with_crash_retry(
    inp_path: Path,
    work_dir: Path,
    timeout: int = 180,
) -> tuple[int, str, Path | None, dict[str, Any] | None]:
    """``_run_calculix``, re-run when CalculiX dies without saying why.

    Measured with ccx 2.23 on Windows: about one run in three of the cantilever
    V&V crashed with return code 0xFFFFFFFF right after printing its size
    estimates — no ``*ERROR``, no FRD — and the identical deck solved on the
    next attempt. A crash with nothing in the log is not evidence about the
    model or the mesh, so a retry of the same deck is safe: CalculiX is
    deterministic, and a run that then completes is an ordinary result. The known
    crash codes get up to ``MAX_CRASH_RETRIES``, any other code one. A run
    in which CalculiX REPORTS an error is never retried. The retry is returned
    (4th element) so the caller can label the result; ``None`` = no retry.
    """
    returncode, log, frd = _run_calculix(inp_path, work_dir, timeout=timeout)
    if (returncode == 0 and frd) or _solver_log_error_line(log):
        return returncode, log, frd, None
    first_returncode = returncode
    stale_frd = work_dir / f"{inp_path.stem}.frd"
    attempts = 1
    while attempts == 1 or (
        attempts <= MAX_CRASH_RETRIES and returncode in _SILENT_CRASH_CODES
        and not frd and not _solver_log_error_line(log)
    ):
        if stale_frd.exists():
            stale_frd.unlink()  # a partial FRD from the crash must not pass as a result
        returncode, log, frd = _run_calculix(inp_path, work_dir, timeout=timeout)
        attempts += 1
    return returncode, log, frd, {
        "attempts": attempts,
        "first_returncode": first_returncode,
        "reason": "CalculiX exited without a result and without reporting an error; "
                  "the same deck was run again",
        "succeeded": returncode == 0 and frd is not None,
    }


def _solver_log_error_line(log: str) -> str | None:
    """The first error line CalculiX printed, or None if it reported none."""
    for line in (log or "").splitlines():
        if "*ERROR" in line.upper() or "ERROR:" in line.upper():
            return line.strip()
    return None


# ── Solver failure diagnosis ──────────────────────────────────────────────────

def _diagnose_solver_log(log: str, *, timeout_message: str | None = None) -> list[str]:
    """Diagnose captured output without inferring exit status or log persistence."""
    diagnoses: list[str] = []
    up = log.upper()

    if "SINGULAR" in up or "ZERO PIVOT" in up or "ZERO DIAGONAL" in up:
        diagnoses.append(
            "Stiffness matrix is singular — the model may be under-constrained. "
            "Verify that all rigid-body modes are suppressed by the boundary conditions."
        )
    if "TOO MANY INCREMENTS" in up:
        diagnoses.append(
            "Solver did not converge within the increment limit — "
            "try a finer mesh or reduce the applied load magnitude."
        )
    if "DIVERGENCE" in up:
        diagnoses.append(
            "Solution diverged — check for unrealistically large loads or verify material properties."
        )
    if "NO ELEMENTS" in up or "EMPTY ELEMENT SET" in up:
        diagnoses.append(
            "An element set is empty — the face-to-node mapping may have failed. "
            "Check that the geometry STEP and topology_map.json are consistent."
        )
    if "ERROR IN FACE" in up or "INCONSISTENT ORIENTATION" in up:
        diagnoses.append(
            "Mesh has inconsistently oriented faces — the STEP geometry may have "
            "surface normal issues. Try regenerating the CAD model."
        )
    if timeout_message or not diagnoses:
        # A timeout can interrupt a failing solve. Keep the explicit error
        # alongside any recognized clues, not just as a fallback.
        error_line = _solver_log_error_line(log)
        if error_line:
            diagnoses.append(f"Solver reported: {_solver_output_excerpt(error_line)}")
    if timeout_message:
        return [timeout_message, *diagnoses]
    return diagnoses or ["No specific failure cause was recognized in the solver output."]


# ── Result extraction ─────────────────────────────────────────────────────────

def _extract_metrics(frd_path: Path) -> dict[str, Any]:
    """Parse FRD file using the existing aieng simulation module."""
    ensure_aieng_on_path()
    from aieng.simulation.frd_result_extractor import extract_computed_metrics

    return extract_computed_metrics(frd_path, static_deck=frd_path.with_suffix(".inp").read_text())


def _folded_warning(frd_path: Path, jacobian: dict[str, Any], size: float) -> list[str]:
    """What the caller must know about a solve on a mesh with accepted folds."""
    folds = (jacobian.get("solver_points") or {}).get("folded_locations_mm")
    if not folds:
        return []
    from aieng.simulation.field_derivation import stress_tensor_from_frd, von_mises
    from aieng.simulation.field_region_extractor import _extract_node_coords_from_frd
    from aieng.simulation.frd_result_extractor import parse_frd

    fields = parse_frd(frd_path)
    stress = fields.get("STRESS") or fields.get("S") or {}
    values = {node: von_mises(tensor) for node, row in (stress.get("node_data") or {}).items()
              if (tensor := stress_tensor_from_frd(stress.get("components"), row)) and None not in tensor}
    text = f"{jacobian['inverted_element_count']} curved element(s) fold outside CalculiX's evaluation points"
    if not values:
        return [f"{text}; the distance to the stress peak was not examined."]
    peak = _extract_node_coords_from_frd(frd_path)[max(values, key=values.get)]
    gap = min(math.dist(peak, fold) for fold in folds)
    jacobian.update(peak_to_fold_mm=round(gap, 4), peak_beside_fold=gap <= size)
    if gap <= size:
        return [f"{text}, and the stress peak is {gap:.3g} mm from one: do not rely on that "
                "stress without a finer mesh."]
    return [f"{text}, away from the stress peak."]


def _reject_element_targets(setup, cae_mapping, parsed_members) -> None:
    """Remeshing and splits can invalidate element IDs and local face numbers."""
    groups = [cae_mapping.get("mappings")]
    for path, key in ((_PARSED_LOADS_PATH, "loads"), (_PARSED_BCS_PATH, "boundary_conditions")):
        groups.append(setup.get(key))
        if path in parsed_members:
            groups.append(json.loads(parsed_members[path]).get(key))
    for group in groups:
        for item in group or []:
            if (item.get("element_ids") or item.get("element_id") is not None
                    or str(item.get("target_type")).lower() in {"element", "elset"}):
                raise ValueError("Cannot transfer explicit element IDs across Tet10 remeshing or reconstruction")


def _invalid_static_order(order: int | None) -> dict[str, Any] | None:
    if order is None or (type(order) is int and order in (1, 2)):
        return None
    return {
        "solver_executed": False, "status": "bad_input", "metrics": {}, "warnings": [],
        "error": "element_order must be the integer 1 or 2",
    }


def solve_package_static(
    package_path: Path,
    *,
    mesh_size_mm: float | None = None,
    timeout: int = 180,
    rebind_faces: bool = False,
    baseline_package_path: Path | str | None = None,
    repair_marginal_tets: bool = False,
    elements_per_circle: int = 12,
    refinement_counts: tuple[int | None, int] | None = None,
    element_order: int | None = None,
    allow_crash_retry: bool = True,
    inspect_stress_peak: bool = False,
    local_grid: LocalGrid | None = None,
    retain_deck: bool = False,
    recipe_intent: dict | None = None,
) -> dict[str, Any]:
    """Mesh + solve a package's CURRENT static geometry; return scalar metrics.

    Package-level counterpart to ``_run_simulation_core`` (no project/SSE/approval
    machinery) intended for batch use — e.g. a parametric sizing sweep that solves
    each dimension variant. Reuses the same proven leaf helpers: extract STEP →
    Gmsh mesh → NSETs from topology + cae_mapping → CalculiX deck → solve → parse
    FRD. Never mutates the package.

    Args:
        recipe_intent: Verify the approved static case before a single solver attempt;
            update its evidence in place with deck checks, call count and support RF.
        local_grid: Internal bounded C3D10 probe; embeds fixed material points.
        inspect_stress_peak: Attach a stress_peak observation from this solve's
            FRD, STEP and emitted deck. Incomplete evidence leaves examined false.
        allow_crash_retry: Disable the extra launch for strictly budgeted studies.
        element_order: Request C3D4 (1) or C3D10 (2). None keeps the mesher default.
        refinement_counts: Optional (previous solid element count, maximum new
            count). Use None for the previous count to cap the first grid only.
        repair_marginal_tets: Internal sizing sweep / DOE opt-in. Refuse the
            variant if local reconstruction cannot clear positive minSJ < 0.1.
        elements_per_circle: With ``repair_marginal_tets``, the elements around a round
            edge. Double it when halving the size, or small holes are not refined.
        rebind_faces: If True and the package's CAE face references are stale,
            attempt a geometric rebind against ``baseline_package_path`` before
            refusing the solve. The baseline package is never mutated; a throwaway
            rebound copy is used internally.
        baseline_package_path: Package containing the original topology the CAE
            mapping was bound to. Required when ``rebind_faces`` is True and the
            current package's face references do not match its own topology.

    Returns ``{solver_executed, status, metrics, warnings, [error]}`` where
    ``metrics`` carries scalar ``max_von_mises_stress`` / ``max_displacement``.
    Degrades honestly (``solver_executed=False`` + a reason) when Gmsh/ccx are
    unavailable, the setup is missing, face references are stale, or the solve
    fails — it never reports an unsolved variant as success.

    The setup is normalized first (``normalize_cae_bindings``, the same step
    deck generation runs) on a throwaway COPY, so the caller's package is still
    never written. Without it, a setup authored by ``cae.setup_static`` — whose
    targets are ``@face:`` pointers with no ``cae_mapping.json`` — reached
    CalculiX as ``*CLOAD`` on an undefined set ``@FACE:FACE_002``: measured on a
    100 x 20 mm cantilever, every variant of ``opt.sizing_sweep`` and every
    point of ``opt.doe_sizing_study`` aborted with code 201, and the sweep then
    blamed the MESH and suggested a finer one.
    """
    if recipe_intent is not None:
        recipe_intent.setdefault("evidence", {}).update(solver_calls=0, reaction_n=None, deck_verified=False)
        allow_crash_retry = False
    if error := _invalid_static_order(element_order):
        return error
    package_path = Path(package_path)
    tools = check_simulation_tools()
    if not tools["ready"]:
        return {
            "solver_executed": False,
            "status": "tools_unavailable",
            "metrics": {},
            "warnings": [],
            "error": f"required tools unavailable: {', '.join(tools['missing'])}",
        }
    with tempfile.TemporaryDirectory(prefix="aieng_solve_pkg_", ignore_cleanup_errors=True) as pkg_tmp:
        work_pkg = Path(pkg_tmp) / "package.aieng"
        work_baseline: Path | None = None
        try:
            shutil.copy2(package_path, work_pkg)
            if recipe_intent is not None:
                from .recipe_deck import verify_authored_setup

                verify_authored_setup(work_pkg, recipe_intent)
            normalize_cae_bindings(work_pkg)
            if baseline_package_path is not None:
                work_baseline = Path(pkg_tmp) / "baseline.aieng"
                shutil.copy2(Path(baseline_package_path), work_baseline)
                normalize_cae_bindings(work_baseline)
        except Exception as exc:  # noqa: BLE001 - one bad variant must not abort a study
            return {
                "solver_executed": False, "status": "solve_error", "metrics": {}, "warnings": [],
                "error": f"could not prepare the CAE setup: {type(exc).__name__}: {exc}",
            }
        return _solve_package_static_normalized(
            work_pkg,
            mesh_size_mm=mesh_size_mm,
            timeout=timeout,
            rebind_faces=rebind_faces,
            baseline_package_path=work_baseline,
            repair_marginal_tets=repair_marginal_tets,
            elements_per_circle=elements_per_circle,
            refinement_counts=refinement_counts,
            element_order=element_order,
            allow_crash_retry=allow_crash_retry,
            inspect_stress_peak=inspect_stress_peak,
            local_grid=local_grid,
            retain_deck=retain_deck,
            recipe_intent=recipe_intent,
        )


def _solve_package_static_normalized(
    package_path: Path,
    *,
    mesh_size_mm: float | None,
    timeout: int,
    rebind_faces: bool,
    baseline_package_path: Path | None,
    repair_marginal_tets: bool = False,
    elements_per_circle: int = 12,
    refinement_counts: tuple[int | None, int] | None = None,
    element_order: int | None = None,
    allow_crash_retry: bool = True,
    inspect_stress_peak: bool = False,
    local_grid: LocalGrid | None = None,
    retain_deck: bool = False,
    recipe_intent: dict | None = None,
) -> dict[str, Any]:
    """``solve_package_static`` on a package whose CAE bindings are normalized."""
    if error := _invalid_static_order(element_order):
        return error
    setup_raw = _read_member(package_path, "simulation/setup.yaml")
    setup = yaml.safe_load(setup_raw) if setup_raw else None
    if not setup:
        # A setup authored through the documented, key-free agent path lives in
        # simulation/cae_imports/parsed_*.json, not setup.yaml (only the
        # LLM-backed ai_preprocessing writes that). Requiring setup.yaml here
        # made the whole optimize→verify loop — sizing sweep, DOE, candidate
        # evaluation — unreachable for MCP-authored packages: every variant came
        # back `solver_executed: false, "simulation/setup.yaml not found"`
        # (measured 2026-08-11, #489) even though cae.run_solver on the SAME
        # package solved fine.
        setup = _synthesize_setup_from_parsed(package_path)
    if not setup:
        return {
            "solver_executed": False, "status": "no_setup", "metrics": {}, "warnings": [],
            "error": (
                "no CAE setup found — write simulation/setup.yaml, or author "
                "materials/loads/boundary conditions with cae.apply_setup_patch"
            ),
        }
    setup_provenance = {
        key: setup[key] for key in ("synthesized_from", "assumed_properties") if key in setup
    }
    assumed_properties = setup.get("assumed_properties") or []
    setup_warnings = [
        "Material properties assumed from generic-aluminium defaults: "
        + ", ".join(assumed_properties)
        + ". Supply these properties explicitly to avoid assumed material data."
    ] if assumed_properties else []
    cae_raw = _read_member(package_path, "simulation/cae_mapping.json")
    cae_mapping: dict[str, Any] = json.loads(cae_raw) if cae_raw else {"mappings": []}
    topo_raw = _read_member(package_path, "geometry/topology_map.json")
    topology: dict[str, Any] = json.loads(topo_raw) if topo_raw else {}

    # Stale face refs would silently drop loads/BCs → refuse rather than mis-solve.
    # Optionally try a geometric rebind first (e.g. parametric sizing sweep / design
    # study candidate where the baseline CAE mapping is carried onto a regenerated
    # topology). The baseline package is never mutated; rebound data lives in memory.
    rebind_report: dict[str, Any] | None = None
    topo_val = validate_cae_topology_references(package_path)
    if not topo_val.get("valid", True):
        # A geometric match cannot certify that a selector still means the same group.
        if (rebind_faces and baseline_package_path is not None
                and not topo_val.get("outer_group_mismatch")):
            baseline_pkg = Path(baseline_package_path)
            old_topo_raw = _read_member(baseline_pkg, "geometry/topology_map.json")
            old_cae_raw = _read_member(baseline_pkg, "simulation/cae_mapping.json")
            if old_topo_raw and old_cae_raw:
                old_topology = json.loads(old_topo_raw)
                old_cae_mapping = json.loads(old_cae_raw)
                rebind_report = rebind_cae_faces(old_cae_mapping, old_topology, topology)
                if rebind_report.get("all_resolved"):
                    cae_mapping = rebind_report["cae_mapping"]
                    # Skip package-level validation; rebind all_resolved guarantees the
                    # new face_ids exist in ``topology``.
                    topo_val = {"valid": True}
                else:
                    return {
                        **setup_provenance,
                        "solver_executed": False,
                        "status": "stale_topology_references",
                        "metrics": {},
                        "warnings": setup_warnings,
                        "error": (
                            "CAE face references do not match current topology "
                            "and automatic rebind failed or was ambiguous."
                        ),
                        "rebind_report": rebind_report,
                    }
            else:
                return {
                    **setup_provenance,
                    "solver_executed": False,
                    "status": "stale_topology_references",
                    "metrics": {},
                    "warnings": setup_warnings,
                    "error": (
                        "CAE face references are stale and baseline topology/mapping "
                        "was not provided for rebind."
                    ),
                }
        else:
            return {
                **setup_provenance,
                "solver_executed": False, "status": "stale_topology_references", "metrics": {},
                "warnings": setup_warnings, "error": "CAE face references do not match current topology",
            }

    size = float(mesh_size_mm or (setup.get("mesh") or {}).get("target_size_mm") or 2.5)
    with tempfile.TemporaryDirectory(prefix="aieng_sweep_solve_", ignore_cleanup_errors=True) as tmp_str:
        work = Path(tmp_str)
        step_path = _extract_step(package_path, work)
        if not step_path:
            return {
                **setup_provenance,
                "solver_executed": False, "status": "no_step", "metrics": {}, "warnings": setup_warnings,
                "error": "no STEP geometry in package",
            }
        patch = _SizingPatch(elements_per_circle) if repair_marginal_tets else None
        solve_mesh = _SolveMesh(topology, cae_mapping, scoped_recipe=bool(recipe_intent and "distance_mm" in recipe_intent),
                                recipe_local=recipe_intent.get("local") if recipe_intent else None,
                                multi_load_recipe=bool(recipe_intent and "reserve_multi" in recipe_intent),
                                allow_folded=recipe_intent is None and local_grid is None)
        try:
            options = {} if element_order is None else {"element_order": element_order}
            if local_grid:
                options["local_grid"] = local_grid
            if too_fine := _too_fine_message(package_path, size):
                raise ValueError(too_fine)
            mesh_inp = _mesh_with_gmsh(
                step_path, work, size, sizing_patch=patch, solve_mesh=solve_mesh, **options
            )
            nodes = _parse_inp_nodes(mesh_inp)
            elements = _parse_inp_elements(mesh_inp)
            types = {element["type"] for element in elements}
            actual_order = 1 if types == {"C3D4"} else 2 if types == {"C3D10"} else None
            if actual_order is None or (element_order is not None and actual_order != element_order):
                raise ValueError(f"Expected C3D4 (1) or C3D10 (2) for order {element_order}, got {sorted(types)}")
            # The REALIZED mesh size, which a convergence study needs: Gmsh
            # does not deliver the requested size on thin or curved features.
            element_count = len(elements)
            mesh_accuracy = judge_mesh_accuracy(
                nodes, elements[0]["type"] if elements else None, size, topology
            )
            mesh_accuracy["jacobian"] = solve_mesh.quality
            setup_provenance["mesh_accuracy"] = mesh_accuracy
            if solve_mesh.recipe_local is not None and mesh_accuracy.get("band") != "reliable":
                raise ValueError("Local recipe requires a reliable mesh before solving.")
            binding_nodes = nodes
            parsed_members = _read_parsed_setup_members(package_path)
            if patch and patch.report:
                mesh_accuracy["local_tet_patch"] = patch.report
            if patch and patch.original_max_node is not None:
                # Reconstruction retains every original node and quadratic
                # boundary facet. Never admit new interior nodes to a geometric
                # band, even if the free-facet filter is unavailable.
                binding_nodes = {n: p for n, p in nodes.items() if n <= patch.original_max_node}
            if refinement_counts is not None:
                from .adaptive_convergence import refinement_skip

                skip = refinement_skip(element_count, *refinement_counts)
                if skip:
                    return {**setup_provenance, **skip, "warnings": setup_warnings}
            if local_grid or solve_mesh.original_surfaces is not None or (patch and patch.original_max_node is not None):
                _reject_element_targets(setup, cae_mapping, parsed_members)
            mesh_text = mesh_inp.read_text(errors="replace")
            methods: dict[str, str] = {}
            nsets = _build_nsets(binding_nodes, topology, cae_mapping, mesh_text,
                                 methods=methods, original_surfaces=solve_mesh.original_surfaces)
            unresolved = _unresolved_bc_load_faces(setup, cae_mapping, nsets)
            if unresolved:
                return {
                    **setup_provenance,
                    "solver_executed": False, "status": "unresolved_face_mapping", "metrics": {},
                    "warnings": setup_warnings, "error": "load/BC face(s) matched zero mesh nodes",
                }
            (
                deck_text,
                _bc_count,
                _load_count,
                deck_warnings,
            ) = _build_core_solver_deck_from_mesh(
                mesh_text, setup, nsets, cae_mapping, run_id="sizing_solve",
                parsed_members=parsed_members,
                solids=solids_with_materials(package_path, setup),
            )
            if local_grid:
                local_grid.verify(deck_text, element_count, mesh_accuracy)
            deck_inp = work / "aieng_run.inp"
            if recipe_intent is not None:
                from .recipe_deck import verify_deck, read_results

                deck_text = verify_deck(recipe_intent, deck_text, mesh_text, setup, cae_mapping, nsets, methods, size)
            deck_inp.write_text(deck_text)
            launch_options = {}
            if recipe_intent is not None:
                if deck_inp.read_text() != deck_text:
                    raise ValueError("Written recipe deck differs from verified input")
                evidence = recipe_intent["evidence"]
                if "reserve_multi" in recipe_intent:
                    launch_options["reserve_multi"] = recipe_intent["reserve_multi"]
                else:
                    if "distance_mm" in recipe_intent:
                        recipe_intent["reserve"]()
                    evidence.update(deck_verified=True, solver_calls=1)
            if allow_crash_retry and not local_grid and not launch_options:
                returncode, solver_log, frd_path, solver_retry = _run_calculix_with_crash_retry(
                    deck_inp, work, timeout=timeout
                )
            else:
                returncode, solver_log, frd_path = _run_calculix(deck_inp, work, timeout=timeout, **launch_options)
                solver_retry = None
                if recipe_intent is not None and returncode == 0 and frd_path:
                    if error := _solver_log_error_line(solver_log):
                        raise ValueError(f"CalculiX reported an error: {error}")
                    read_results(recipe_intent, deck_text, frd_path, deck_inp.with_suffix(".dat"))
        except InvertedElementsError as exc:
            return {
                **setup_provenance,
                "mesh_accuracy": {"jacobian": exc.quality},
                "solver_executed": False, "status": "inverted_elements", "metrics": {},
                "warnings": setup_warnings, "error": str(exc),
            }
        except Exception as exc:  # noqa: BLE001
            accuracy = setup_provenance.setdefault("mesh_accuracy", {})
            if solve_mesh.quality:
                accuracy["jacobian"] = solve_mesh.quality
            if patch and patch.report:
                accuracy["local_tet_patch"] = patch.report
            return {
                **setup_provenance,
                "solver_executed": False, "status": "solve_error", "metrics": {}, "warnings": setup_warnings,
                "error": f"{type(exc).__name__}: {_solver_exception_message(exc)}",
            }
        if returncode != 0 or not frd_path:
            # Say WHY: the log was discarded, so an undefined-set deck error and
            # a mesh CalculiX rejects read identically to the caller.
            return {
                **setup_provenance,
                "solver_executed": False, "status": "solver_error", "metrics": {}, "warnings": setup_warnings,
                "error": f"CalculiX returned code {returncode} or produced no FRD",
                "failure_kind": (
                    "solver_reported_error" if _solver_log_error_line(solver_log)
                    else "solver_crash_undiagnosed"
                ),
                "solver_diagnosis": _diagnose_solver_log(solver_log),
                "solver_retry": solver_retry,
                "mesh_accuracy": mesh_accuracy,
            }
        extracted = _extract_metrics(frd_path)

        from aieng.converters.sizing_sweep import extract_static_metrics

        metrics = extract_static_metrics(extracted)
        deck_warnings = deck_warnings + _folded_warning(frd_path, mesh_accuracy["jacobian"], size)
        if inspect_stress_peak:
            from .stress_observation import observe_stress_peak

            regions = None if local_grid else setup_provenance.setdefault("region_peaks", {})
            setup_provenance["stress_peak"] = observe_stress_peak(
                metrics["max_von_mises_stress"], frd_path, step_path, deck_text, size,
                setup, cae_mapping, parsed_members.get(_PARSED_LOADS_PATH),
                region_peaks=regions, methods=methods,
                graph=_read_member(package_path, "graph/feature_graph.json") if regions is not None else None,
            )
            if local_grid and setup_provenance["stress_peak"]["examined"]:
                try:
                    setup_provenance["local_samples"] = local_grid.read_samples(frd_path)
                except Exception as exc:
                    setup_provenance["local_error"] = str(exc)

    return {
        **setup_provenance,
        "solver_executed": True,
        "status": "success",
        "metrics": metrics,
        # Full computed_metrics doc (carries metrics_source.software=CalculiX) — used
        # by the design-study candidate solver to write candidate-local results.
        "computed_metrics": extracted,
        "force_balance": extracted.get("force_balance", {"status": "unknown"}),
        **({"static_deck": deck_text} if retain_deck else {}),
        # The band `cae.generate_mesh` would report for this mesh — without it a
        # batch caller cannot tell a trustworthy stress from an under-predicted one.
        "mesh_accuracy": mesh_accuracy,
        "solver_retry": solver_retry,
        "warnings": setup_warnings + deck_warnings + (extracted.get("warnings") or []),
        "mesh_size_mm": size,
        "node_count": len(nodes),
        "element_count": element_count,
        "element_order": actual_order,
    }


# ── Orchestration ─────────────────────────────────────────────────────────────
#
# run_simulation (sync) and run_simulation_stream (SSE) share ONE pipeline,
# _run_simulation_core, so they cannot drift. The core is a generator that
# yields progress events ({"step": ...}) and a terminal {"step": "done",
# "result": {...}} event, and raises _SimAbort for contract-bearing aborts
# (confirmed gate, missing package/setup, stale-topology, unresolved faces).
# The sync wrapper drains the events, re-raising _SimAbort as the historical
# HTTPException; the stream wrapper formats every event as SSE and never raises.
#
# Note: the REST run-simulation[-stream] endpoints are the legacy embedded-agent
# path; the MCP `cae.run_solver` tool is the canonical agent-driven solver path.
# See docs/simulation_runner_audit.md.


def _sse(event: dict[str, Any]) -> str:
    """Format a dict as an SSE data line."""
    return f"data: {json.dumps(event)}\n\n"


class _SimAbort(Exception):
    """A pipeline abort that carries both response contracts.

    ``http_status`` / ``detail`` reproduce the historical HTTPException raised by
    the sync path; ``sse_event`` is the error event the streaming path emits.
    Keeping both on one object is what lets a single core serve both wrappers
    without the two diverging again.
    """

    def __init__(self, http_status: int, detail: Any, sse_event: dict[str, Any]) -> None:
        super().__init__(str(detail))
        self.http_status = http_status
        self.detail = detail
        self.sse_event = sse_event


def _run_simulation_core(
    settings: Any,
    project_id: str,
    payload: dict[str, Any],
) -> Generator[dict[str, Any], None, None]:
    """Canonical mesh → solve → parse pipeline shared by both REST entry points.

    Yields progress events and a terminal ``{"step": "done", "result": {...}}``
    event. Raises :class:`_SimAbort` for aborts that carry a response contract.

    Requires confirmed=true in payload (approval gate — this runs external
    processes). Writes simulation/solver_log.txt, simulation/result.frd, and
    simulation/results_summary.json into the .aieng package atomically.
    """
    from .project_io import get_project, resolve_project_path

    if not payload.get("confirmed"):
        raise _SimAbort(
            400,
            "confirmed=true is required — simulation runs external processes (Gmsh + CalculiX)",
            {"step": "error", "message": "confirmed=true is required"},
        )

    try:
        project = get_project(settings, project_id)
    except Exception as exc:
        raise _SimAbort(
            404,
            f"Project not found: {exc}",
            {"step": "error", "message": f"Project not found: {exc}"},
        )

    package_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if package_path is None or not package_path.exists():
        raise _SimAbort(
            404,
            ".aieng package not found",
            {"step": "error", "message": ".aieng package not found"},
        )

    # ── Step 1: check tools (graceful degradation) ───────────────────────────
    yield {"step": "checking_tools", "message": "Checking Gmsh and CalculiX…"}
    tools = check_simulation_tools()
    if not tools["ready"]:
        result: dict[str, Any] = {
            "status": "tools_unavailable",
            "project_id": project_id,
            "missing_tools": tools["missing"],
            "message": f"Required tools not installed: {', '.join(tools['missing'])}. "
                       "Install Gmsh (pip install gmsh) and CalculiX (ccx).",
        }
        yield {"step": "done", "message": "Tools unavailable", "result": result}
        return

    # ── Prerequisites ─────────────────────────────────────────────────────────
    setup_raw = _read_member(package_path, "simulation/setup.yaml")
    if not setup_raw:
        raise _SimAbort(
            422,
            "simulation/setup.yaml not found — run AI preprocessing first",
            {"step": "error", "message": "simulation/setup.yaml not found — run AI preprocessing first"},
        )
    setup = yaml.safe_load(setup_raw)

    cae_raw = _read_member(package_path, "simulation/cae_mapping.json")
    cae_mapping: dict[str, Any] = json.loads(cae_raw) if cae_raw else {"mappings": []}

    topo_raw = _read_member(package_path, "geometry/topology_map.json")
    topology: dict[str, Any] = json.loads(topo_raw) if topo_raw else {}

    # Fail fast if the CAE face references are stale relative to current topology.
    # Enforced for BOTH the sync and the streaming path (previously the stream
    # path skipped this, so it could solve against stale face references and
    # report a wrong result as success).
    topology_validation = validate_cae_topology_references(package_path)
    if not topology_validation["valid"]:
        detail = {
            "code": "stale_topology_references",
            "message": (
                "Aborted before meshing: CAE face references do not match the "
                "current topology. Re-run AI preprocessing to refresh face "
                "references, or update simulation/cae_mapping.json manually."
            ),
            "topology_validation": topology_validation,
        }
        raise _SimAbort(422, detail, {"step": "error", **detail})

    mesh_size_mm = float(
        payload.get("mesh_size_mm")
        or (setup.get("mesh") or {}).get("target_size_mm")
        or 2.5
    )
    timeout = int(payload.get("timeout_s") or 180)

    with tempfile.TemporaryDirectory(prefix="aieng_sim_", ignore_cleanup_errors=True) as tmp_str:
        work_dir = Path(tmp_str)

        # ── Step 2: extract STEP ──────────────────────────────────────────────
        step_path = _extract_step(package_path, work_dir)
        if not step_path:
            raise _SimAbort(
                422,
                "No STEP file in package — run text-to-CAD generation first",
                {"step": "error", "message": "No STEP file in package — run text-to-CAD generation first"},
            )

        # ── Step 3: mesh ──────────────────────────────────────────────────────
        yield {"step": "meshing", "message": f"Generating mesh with Gmsh (target size {mesh_size_mm} mm)…"}
        solve_mesh = _SolveMesh(topology, cae_mapping)
        try:
            mesh_inp = _mesh_with_gmsh(step_path, work_dir, mesh_size_mm, solve_mesh=solve_mesh)
        except InvertedElementsError as exc:
            detail = {"code": "inverted_elements", "message": str(exc), "jacobian": exc.quality}
            raise _SimAbort(422, detail, {"step": "error", **detail}) from exc
        nodes = _parse_inp_nodes(mesh_inp)
        node_count = len(nodes)

        # ── Step 4: build NSETs from topology + cae_mapping ───────────────────
        face_count = len(cae_mapping.get("mappings") or [])
        yield {"step": "building_nsets", "message": f"Mapping {face_count} face(s) to mesh nodes ({node_count:,} nodes)…"}
        parsed_members = _read_parsed_setup_members(package_path)
        try:
            if solve_mesh.original_surfaces is not None:
                _reject_element_targets(setup, cae_mapping, parsed_members)
            nsets = _build_nsets(
                nodes, topology, cae_mapping, mesh_inp.read_text(errors="replace"),
                original_surfaces=solve_mesh.original_surfaces,
            )
        except ValueError as exc:
            detail = {"code": "unresolved_face_mapping", "message": str(exc)}
            raise _SimAbort(422, detail, {"step": "error", **detail}) from exc
        empty_nsets = [k for k, v in nsets.items() if not v]

        # Fail fast: a load/BC whose face matched zero mesh nodes would be
        # silently dropped, yielding a wrong/singular solve. Abort with @face
        # hints before invoking CalculiX so the caller can re-pick or remesh.
        unresolved = _unresolved_bc_load_faces(setup, cae_mapping, nsets)
        if unresolved:
            hint_faces = ", ".join(
                fp for prob in unresolved for fp in prob["face_pointers"]
            ) or "(no face hints available)"
            detail = {
                "code": "unresolved_face_mapping",
                "message": (
                    "Aborted before solving: load/boundary-condition face(s) "
                    "matched zero mesh nodes. Re-pick the face(s) or reduce "
                    "mesh_size_mm, then retry."
                ),
                "unresolved": unresolved,
            }
            sse_event = {
                "step": "error",
                "code": "unresolved_face_mapping",
                "message": (
                    "Load/BC face(s) matched zero mesh nodes — aborted before "
                    f"solving. Re-pick or remesh: {hint_faces}"
                ),
                "unresolved": unresolved,
            }
            raise _SimAbort(422, detail, sse_event)

        # ── Generate solver deck ──────────────────────────────────────────────
        mesh_text = mesh_inp.read_text(errors="replace")
        (
            deck_text,
            bc_count,
            load_count,
            deck_warnings,
        ) = _build_core_solver_deck_from_mesh(
            mesh_text, setup, nsets, cae_mapping, run_id="rest_simulation",
            parsed_members=parsed_members,
            solids=solids_with_materials(package_path, setup),
        )
        deck_inp = work_dir / "aieng_run.inp"
        deck_inp.write_text(deck_text)

        # ── Step 5: solve ─────────────────────────────────────────────────────
        yield {"step": "solving", "message": f"Running CalculiX ({node_count:,} nodes)…"}
        original = deck_inp.read_bytes()
        deadline = time.monotonic() + timeout
        returncode, solver_log, frd_path = _run_calculix(deck_inp, work_dir, timeout=timeout)
        first_log = ""
        retry_deck = deck_inp
        for _ in range(MAX_CRASH_RETRIES):
            retry = _interactive_retry(returncode, solver_log, "", retry_deck, original, deadline)
            if not retry:
                break
            retry_deck, remaining, notice = retry
            first_log += f"{solver_log}\n=== RETRY ===\n"
            if notice not in deck_warnings:
                deck_warnings.append(notice)
            try:
                returncode, solver_log, frd_path = _run_calculix(retry_deck, retry_deck.parent, timeout=remaining)
            except Exception as exc:
                message = f"{notice} Retry failed: {_solver_exception_message(exc)}"
                raise _SimAbort(500, message, {"step": "error", "message": message}) from exc

        # ── Step 6: parse results ─────────────────────────────────────────────
        yield {"step": "parsing", "message": "Parsing FRD results…"}
        warnings: list[str] = list(deck_warnings)
        if empty_nsets:
            warnings.append(f"NSETs with no matched nodes (face ID mismatch): {empty_nsets}")
        if bc_count == 0:
            warnings.append("No boundary conditions were applied — model may be unconstrained")
        if load_count == 0:
            warnings.append("No loads were applied")

        von_mises_max: float | None = None
        displacement_max: float | None = None
        frd_bytes: bytes | None = None
        full_metrics: dict[str, Any] = {}
        result_extraction_failed = False

        solver_error = _solver_log_error_line(solver_log)
        if returncode == 0 and not solver_error and frd_path:
            frd_bytes = frd_path.read_bytes()
            try:
                extracted = _extract_metrics(frd_path)
                load_cases = extracted.get("load_cases") or {}
                lc = next(iter(load_cases.values()), {}) if load_cases else {}
                von_mises_max = lc.get("max_von_mises_stress_mpa")
                displacement_max = lc.get("max_displacement_mm")
                warnings.extend(extracted.get("warnings") or [])
                full_metrics = extracted
            except Exception as exc:
                result_extraction_failed = True
                warnings.append(f"FRD result parsing failed: {exc}")

        status = "success" if frd_bytes and not result_extraction_failed else "solver_error"

        # ── Post-processing: verdict vs design targets ────────────────────────
        verdict: dict[str, Any] = {}
        if status == "success" and (von_mises_max is not None or displacement_max is not None):
            from . import post_processing

            targets_raw = _read_member(package_path, "task/design_targets.yaml")
            design_targets: list[dict[str, Any]] = []
            if targets_raw:
                try:
                    import yaml as _yaml
                    doc = _yaml.safe_load(targets_raw)
                    if isinstance(doc, dict):
                        design_targets = doc.get("targets") or []
                except Exception:
                    pass
            material_name = (setup.get("material_name") or setup.get("material") or "")
            verdict = post_processing.interpret_results(
                von_mises_max, displacement_max, design_targets, str(material_name)
            )

        balance = full_metrics.get("force_balance", {"status": "unknown"})
        if balance["status"] != "balanced":
            verdict = {"status": "fail" if balance["status"] == "unbalanced" else "unknown",
                       "reason": "force_balance"}
        results_summary: dict[str, Any] = {
            "schema_version": "0.1",
            "solver": "CalculiX",
            "status": status,
            "returncode": returncode,
            "node_count": node_count,
            "mesh_size_mm": mesh_size_mm,
            "bc_count": bc_count,
            "load_count": load_count,
            "von_mises_max_mpa": von_mises_max,
            "displacement_max_mm": displacement_max,
            "warnings": warnings,
            "full_metrics": full_metrics,
            "force_balance": balance,
            "verdict": verdict,
        }

        # ── Write artifacts atomically ────────────────────────────────────────
        mesh_inp_bytes = mesh_inp.read_bytes()
        written = [
            "simulation/solver_log.txt",
            "simulation/results_summary.json",
            CANONICAL_MESH_INP_PATH,
        ]
        if frd_bytes:
            written.append("simulation/result.frd")
        _write_results_to_package(package_path, first_log + solver_log, frd_bytes, results_summary, mesh_inp_bytes)

        result = {
            "status": status,
            "project_id": project_id,
            "returncode": returncode,
            "von_mises_max_mpa": von_mises_max,
            "displacement_max_mm": displacement_max,
            "node_count": node_count,
            "mesh_size_mm": mesh_size_mm,
            "written_artifacts": written,
            "warnings": warnings,
            "force_balance": balance,
            "verdict": verdict,
        }
        if status == "solver_error":
            result["solver_log_tail"] = solver_log[-2000:]
            result["diagnosis"] = _diagnose_solver_log(solver_log)

        done_msg = "Simulation complete" if status == "success" else f"Solver error (code {returncode})"
        yield {"step": "done", "message": done_msg, "result": result}


def run_simulation(
    settings: Any,
    project_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Mesh with Gmsh + solve with CalculiX + parse results, all in one call.

    Thin synchronous wrapper over :func:`_run_simulation_core`: drains the
    progress events and returns the terminal result dict. Pipeline aborts are
    re-raised as the historical ``HTTPException`` so the REST contract is
    unchanged.
    """
    result: dict[str, Any] | None = None
    try:
        for event in _run_simulation_core(settings, project_id, payload):
            if event.get("step") == "done":
                result = event.get("result")
    except _SimAbort as abort:
        raise HTTPException(status_code=abort.http_status, detail=abort.detail)

    if result is None:  # defensive — the core always yields a terminal event
        raise HTTPException(status_code=500, detail="Simulation produced no result")
    return result


def run_simulation_stream(
    settings: Any,
    project_id: str,
    payload: dict[str, Any],
) -> Generator[str, None, None]:
    """Streaming variant of run_simulation — yields SSE-formatted progress events.

    Events: checking_tools → meshing → building_nsets → solving → parsing →
            done (with full result) | error (on any failure).

    Thin SSE wrapper over :func:`_run_simulation_core`. The generator never
    raises; all failures are surfaced as SSE error events.
    """
    try:
        for event in _run_simulation_core(settings, project_id, payload):
            yield _sse(event)
    except _SimAbort as abort:
        yield _sse(abort.sse_event)
    except Exception as exc:
        yield _sse({"step": "error", "message": _solver_exception_message(exc)})
