"""cae runtime tool registrations.

Extracted from runtime_tool_registry.py to keep domain logic focused.
"""

from __future__ import annotations

import json
import logging
import math
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from aieng.replace_file import replace_file
from aieng.cae_run_comparison import compare_runs as _compare_runs
from aieng.simulation import GEOMETRY_STEP_MEMBERS
from aieng.simulation.cae_mapping_writer import mapping_target_id
from aieng.simulation.deck_generator import (
    next_run_id,
    normalize_analysis_type,
    supported_analysis_types,
    unsupported_analysis_type,
)
from aieng.simulation.parse_once import reuse_parsed_files

from .. import blocked_reason_codes as _blocked_reason_codes
from .. import next_actions as _next_actions
from .. import operation_receipt as _receipt
from .. import setup_origin as _setup_origin
from ..beside_original import is_users_file
from ..cae_setup_intent import read_case_setup
from ..legacy_app_symbols import sync_main_symbols
from ..logging_utils import log_exception
from ..project_io import save_project
from ..solver_memory import SolverMemoryError, note_solver, require_memory

try:
    from aieng import cae_case_evidence as _case_evidence
except ImportError:
    # The backend still starts with an incomplete core; agent_context reports what is missing.
    pass
else:
    # Requirements are recorded in words; core alone only knows pointers and axes.
    _case_evidence.read_setup = read_case_setup

LOGGER = logging.getLogger("app.app_factory")

# Named STEP cases count one launch per distinct load, even through the pipeline.
_counted_analysis = ContextVar("counted_analysis", default=False)

# Windows NTSTATUS failure codes (e.g. 0xC0000005 access violation) are >= this.
_WINDOWS_CRASH_THRESHOLD = 0xC0000000

_RECOVERY_CONSTRAINTS = (
    "Stay within existing approval and remaining budget. Preserve physics and load case. "
    "For a fresh pipeline run omit task_description, run_id and overwrite. "
    "Never use partial results as evidence."
)


def rebind_warnings_for(source_deck_synthesis: Any) -> list[str]:
    """One warning per binding that was recovered from its recorded selector.

    A rebind is a signal, so it does not stay inside a sub-block — AGENTS.md
    says exactly that of the stale flag, and it is just as true here: the face
    the setup NAMED is gone and a different one is carrying the load now. That
    is the right answer, and the caller still has to see it without digging
    through `source_deck_synthesis`.
    """
    entries = (source_deck_synthesis or {}).get("rebound_from_selector") or []
    warnings: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        found_by = (
            "the only face with the same type, normal and area"
            if entry.get("matched_by") == "signature"
            else f"{str(entry.get('selector'))!r} names holes of several sizes, and one with the recorded radius"
            if entry.get("matched_by") == "hole_size"
            else f"{str(entry.get('selector'))!r}"
        )
        warnings.append(
            f"{entry.get('id')}: the face this setup named "
            f"({entry.get('previous_face') or 'the recorded @face: pointer'}) no "
            f"longer exists; {found_by} is now @face:{entry.get('face_id')} and "
            "the binding was moved to it. Confirm that is the face you intend."
        )
    for entry in (source_deck_synthesis or {}).get("joined_parts") or []:
        warnings.append(
            f"{entry['id']}: an edit joined its part {entry['part']!r} into {entry['into']!r}. It now acts on "
            f"@face:{entry['face_id']} of the joined part. Confirm that is what you intend."
        )
    # Re-split area shares are the same kind of signal: the newtons on each face
    # are no longer the ones the setup recorded.
    for group in (source_deck_synthesis or {}).get("area_shares") or []:
        if not isinstance(group, dict):
            continue
        if group.get("status") == "recomputed":
            parts = ", ".join(
                f"{e.get('id')} {e.get('previous_n'):.6g} -> {e.get('value_n'):.6g} N"
                if isinstance(e.get("previous_n"), (int, float))
                else f"{e.get('id')} -> {e.get('value_n'):.6g} N"
                for e in group.get("entries") or []
            )
            warnings.append(
                f"the {group.get('total_force_n'):.6g} N load on "
                f"{str(group.get('selector'))!r} was re-split by the faces' current "
                f"areas: {parts}."
            )
        elif group.get("status") == "not_recomputed":
            warnings.append(
                f"the {group.get('total_force_n'):.6g} N load on "
                f"{str(group.get('selector'))!r} could not be re-split by area: "
                f"{group.get('reason')}."
            )
    return warnings


def _audit_artifact_paths(artifacts: list) -> list[str]:
    """Normalise a ``changed_artifacts`` list to package-internal path strings.

    ``changed_artifacts`` holds artifact descriptor dicts (``{"path", "kind",
    "role"}``), but ``build_audit_event`` expects ``list[str]`` of paths. Extract
    the path from each dict (tolerating bare strings), dropping anything pathless —
    so audit logging never crashes on ``str``-only operations like ``.endswith``.
    """
    paths: list[str] = []
    for a in artifacts or []:
        p = a.get("path") if isinstance(a, dict) else a
        if isinstance(p, str) and p:
            paths.append(p)
    return paths


def _solver_subprocess_env() -> dict[str, str]:
    """Environment for the ccx subprocess (see simulation_runner._subprocess_env)."""
    from .. import simulation_runner as _simulation_runner

    return _simulation_runner._subprocess_env()


def _ccx_dll_crash_hint(return_code: int | None, stdout: str, frd_exists: bool) -> str | None:
    """Return a remediation hint when ccx appears to have crashed on DLL load.

    A bare ``ccx.exe`` invoked outside its conda environment (e.g. an absolute
    ``AIENG_CCX_CMD`` path on Windows) fails to load its runtime DLLs and exits
    with a Windows access-violation NTSTATUS code, producing no stdout and no
    FRD. Detect that signature and steer the operator to an env-activating
    launcher rather than surfacing a cryptic non-zero exit.
    """
    if frd_exists or (stdout or "").strip():
        return None
    if return_code is None:
        return None
    if (int(return_code) & 0xFFFFFFFF) < _WINDOWS_CRASH_THRESHOLD:
        return None
    return (
        "Solver exited with a Windows access-violation code and produced no "
        "output — ccx likely could not load its runtime DLLs. Set AIENG_CCX_CMD "
        "to a launcher that activates the CalculiX environment, e.g. "
        "'conda run -n calculix-env ccx', rather than a bare ccx.exe path."
    )



def _material_display(material: dict[str, Any]) -> tuple[str, float | None, float | None]:
    """(name, E in GPa, poisson) from a material in EITHER recorded shape.

    `cae.setup_static` now writes the canonical mm-N-MPa-tonne form, while
    packages written before it — and `apply_setup_patch`'s documented SI/flat
    example — carry `youngs_modulus_pa`. Reading only one shape is what made this
    helper necessary: canonicalising the writer silently emptied the documented
    `material: Al6061-T6 (E=69 GPa)` line for every new package.
    """
    from .. import simulation_runner as _sr

    canonical = _sr._canonical_material(material)
    elastic = canonical.get("elastic") or {}
    modulus_mpa = elastic.get("youngs_modulus")
    return (
        str(canonical.get("name") or material.get("name") or "?"),
        float(modulus_mpa) / 1000.0 if modulus_mpa is not None else None,
        elastic.get("poisson_ratio"),
    )


def _load_magnitude_and_direction(
    load: dict[str, Any],
) -> tuple[float | None, list[float] | None]:
    """Newtons and unit direction for EITHER documented load form.

    `parsed_cae_loads.schema.json` declares two complete forms and says so:
    `dof` + `value` is how a solver deck states a load, `value_n` + `direction`
    is how an engineer does. This reader knew only the authored one, so a
    package whose loads came from an imported deck rendered as **`0 N`** — the
    exact value `cae.setup_static` REFUSES because it "would converge on an
    unloaded model and report zero stress as a result". Measured on project
    6bd4cbe32c00, whose `parsed_loads.json` holds `{"dof": 3, "value": -50}`:
    the read-back AGENTS.md points at to answer "what is set up here?" said
    `load: 0 N`.

    The direction is derived, never defaulted. It used to fall back to
    `[0, 0, -1]`, which happened to be right for that project and would be
    wrong for any load on X or Y or any positive one — a default standing in
    for missing input, indistinguishable from a stated value.
    """
    value_n = load.get("value_n")
    direction = load.get("direction")
    if isinstance(value_n, (int, float)) and not isinstance(value_n, bool):
        axis: list[float] | None = None
        if isinstance(direction, (list, tuple)) and len(direction) >= 3:
            try:
                axis = [float(c) for c in list(direction)[:3]]
            except (TypeError, ValueError):
                axis = None
        return float(value_n), axis

    value = load.get("value")
    dof = load.get("dof")
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isinstance(dof, int)
        and dof in (1, 2, 3)
    ):
        axis = [0.0, 0.0, 0.0]
        axis[dof - 1] = -1.0 if float(value) < 0 else 1.0
        return abs(float(value)), axis
    return None, None


def _attach_peak_singularity(package_path: Path, clusters: list[dict[str, Any]],
                             warnings: list[str], source_member: str | None = None) -> None:
    """Give each stress cluster a `peak_singularity` verdict (see `stress_peak_check`).

    `source_member` is the package FRD the clusters came from. Everything the
    verdict is judged against is THAT run's, read from its `deck_provenance.json`:
    which restraints were fully fixed (`restraint_dofs`), their faces
    (`setup_bindings`) and the element size it was solved with. The faces and
    sharp edges are measured on the current geometry only when the run was
    solved on it. Whatever the run did not record is reported as not examined,
    never filled in from today's setup or mesh.
    """
    import tempfile
    import zipfile

    from ..simulation_runner import GEOMETRY_STEP_MEMBERS, _package_geometry_revision
    from ..stress_peak_check import (concave_edge_samples, fully_fixed_restraints, judge_stress_peak,
                                     nearest_restraint, restraint_face_boxes)

    if not any(isinstance(c, dict) and c.get("peak_location") for c in clusters):
        return
    run_dir = str(Path(source_member).parent.parent).replace("\\", "/") if source_member else None
    with zipfile.ZipFile(package_path) as zf:
        names = set(zf.namelist())

        def _read(member: str) -> Any:
            return json.loads(zf.read(member)) if member in names else None

        provenance = (_read(f"{run_dir}/deck_provenance.json") if run_dir else None) or {}
        step = next((zf.read(m) for m in GEOMETRY_STEP_MEMBERS if m in names), None)
        topology = _read("geometry/topology_map.json") or {}
        mesh = _read("simulation/mesh/mesh_metadata.json") or {}
    # Folded elements are recorded for the current mesh: use them only if the run solved it.
    link = provenance.get("geometry_link") or {}
    jacobian = ((mesh.get("quality") or {}).get("jacobian") or {}
                if link.get("mesh_sha256") and link["mesh_sha256"] == mesh.get("mesh_sha256") else {})
    folds = (jacobian.get("solver_points") or {}).get("folded_locations_mm") or []
    run_dofs = provenance.get("restraint_dofs")
    size = provenance.get("element_size_mm")
    size = float(size) if isinstance(size, (int, float)) and size > 0 else None
    bindings = provenance.get("setup_bindings")
    # A rigid restraint of every translation is singular at its edge; a roller
    # or symmetry plane (one DOF) is not.
    nsets = provenance.get("setup_nsets")
    fully_fixed, whole, unlocated = fully_fixed_restraints(
        run_dofs or {}, bindings if isinstance(bindings, dict) else None,
        nsets if isinstance(nsets, dict) else None)
    geometry_ok = (size is not None and isinstance(bindings, dict)
                   and provenance.get("geometry_revision") is not None
                   and provenance.get("geometry_revision") == _package_geometry_revision(package_path))
    if not isinstance(run_dofs, dict):
        warnings.append("fixed-face check not examined: the run that produced this result records "
                        "no restraint DOFs (an external FRD, or a deck written before they were recorded)")
    if not geometry_ok:
        warnings.append("proximity and sharp-edge checks not examined: the run was not solved on the "
                        "current geometry, or records no element size or face bindings")
    # Faces of each fully fixed restraint in that run, so a peak one element
    # away from the clamp is judged too, not only one on its node set.
    face_boxes = {str(e.get("id")): e.get("bounding_box") for e in (topology.get("entities") or [])
                  if isinstance(e, dict) and e.get("type") == "face" and e.get("bounding_box")}
    restraint_boxes, incomplete = (restraint_face_boxes(fully_fixed, face_boxes)
                                   if geometry_ok else ({}, []))
    for bc_id in incomplete:
        warnings.append(f"fixed-face check: face geometry missing for restraint {bc_id}, "
                        "so a peak beside it is not judged against all of it")
    if geometry_ok and unlocated:
        # Without its faces a restraint may complete a clamp elsewhere (y and z
        # on the faces x holds), so no face can be called "not fixed".
        warnings.append("fixed-face check not examined: the run records no faces for restraint(s) "
                        f"{', '.join(unlocated)}, so which faces are fully fixed is unknown")
    restraints_examined = isinstance(run_dofs, dict) and geometry_ok and not incomplete and not unlocated
    samples = None
    if geometry_ok and step is not None:
        with tempfile.TemporaryDirectory() as tmp:
            step_path = Path(tmp) / "model.step"
            step_path.write_bytes(step)
            try:
                samples = concave_edge_samples(step_path, size / 4.0)
            except Exception as exc:  # noqa: BLE001 - say the edges were not examined
                warnings.append(f"sharp-edge check skipped: {type(exc).__name__}: {exc}")
    for cluster in clusters:
        peak = cluster.get("peak_location") if isinstance(cluster, dict) else None
        if not peak:
            continue
        target = cluster.get("cae_target_ref")
        point = (float(peak["x"]), float(peak["y"]), float(peak["z"]))
        restraint, gap = None, None
        if target in whole:
            # The peak node is in this restraint's node set and every node of
            # it is fully fixed (both from the run's own deck); measure it too
            # when the faces are known. A restraint fixed on only some of its
            # faces is judged by proximity below.
            restraint = str(target)
            own = nearest_restraint(point, {restraint: restraint_boxes.get(restraint) or []}, float("inf"))
            gap = own[1] if own else None
        elif geometry_ok:
            near = nearest_restraint(point, restraint_boxes, size)
            if near is not None:
                restraint, gap = near
        cluster["peak_singularity"] = judge_stress_peak(
            peak, concave_samples=samples, element_size_mm=size,
            restraint_id=restraint, restraint_distance_mm=gap,
            restraints_examined=restraints_examined,
            point_load_distance_mm=min((math.dist(point, p) for p in provenance.get("point_loads_mm") or []), default=None),
        )
        gap = min((math.dist(point, fold) for fold in folds), default=math.inf)
        if size is not None and gap <= size:
            cluster["peak_singularity"]["folded_element_distance_mm"] = round(gap, 4)
            warnings.append(f"the stress peak at node {peak.get('node_id')} is {gap:.3g} mm from a folded "
                            "element: do not quote it without a finer mesh")


def _describe_cae_setup(package_path: Path) -> list[str]:
    """State the bound physics in engineering language, for a preflight read-back.

    `cae.setup_static` echoes what IT just bound; this answers the other
    question — "I opened someone else's project, what is set up here?" — from
    the package alone, naming the face, its surface type, area, normal and
    owning part rather than an NSET id. Best-effort and read-only: an
    unreadable package simply yields no description.
    """
    import json as _json
    import zipfile as _zipfile

    from .. import cae_setup_intent as _intent

    try:
        with _zipfile.ZipFile(package_path, "r") as zf:
            names = set(zf.namelist())

            def _read(member: str) -> Any:
                if member not in names:
                    return None
                raw = zf.read(member)
                if member.endswith(".yaml"):
                    import yaml as _yaml

                    return _yaml.safe_load(raw)
                return _json.loads(raw)

            topology = _read("geometry/topology_map.json") or {}
            materials = _read("simulation/cae_imports/parsed_materials.json") or {}
            bcs = _read("simulation/cae_imports/parsed_boundary_conditions.json") or {}
            loads = _read("simulation/cae_imports/parsed_loads.json") or {}
            origin = _setup_origin.load(zf)
            settings = _read("simulation/solver_settings.json") or {}
            mapping = _read("simulation/cae_mapping.json") or {}
            # Both are legitimate: `cae.generate_mesh` writes
            # simulation/mesh/mesh.inp, an imported source deck puts the mesh at
            # simulation/mesh.inp. Checking only the first made this read-back
            # say "mesh: not generated yet" in the SAME response whose preflight
            # reported has_mesh: true and mesh_artifact_path: simulation/mesh.inp.
            has_mesh = any(
                candidate in names
                for candidate in ("simulation/mesh/mesh.inp", "simulation/mesh.inp")
            )
    except Exception:  # noqa: BLE001 - description is a courtesy, never a gate
        return []

    faces = {
        str(e.get("id")): e for e in (topology.get("entities") or [])
        if isinstance(e, dict) and e.get("type") == "face"
    }
    body_names = {
        str(e.get("id")): str(e.get("name"))
        for e in (topology.get("entities") or [])
        if isinstance(e, dict) and e.get("type") == "solid" and e.get("name")
    }
    entity_faces: dict[str, list[str]] = {
        str(m.get("cae_entity")): [str(f) for f in (m.get("face_ids") or [])]
        for m in (mapping.get("mappings") or []) if isinstance(m, dict) and m.get("cae_entity")
    }

    def _face_ids_for(target: Any) -> list[str]:
        text = str(target or "")
        if text.startswith("@face:"):
            return [text[len("@face:"):]]
        if text in faces:
            return [text]
        return entity_faces.get(text, [])

    def _render(target: Any) -> str:
        ids = _face_ids_for(target)
        described = [
            _intent.describe_face(faces[fid], body_names) for fid in ids if fid in faces
        ]
        return "; ".join(described) if described else f"{target} (unresolved)"

    lines: list[str] = []
    for material in (materials.get("materials") or []):
        if isinstance(material, dict):
            name, modulus_gpa, _nu = _material_display(material)
            lines.append(
                "material: {}{}".format(
                    name,
                    f" (E={modulus_gpa:.4g} GPa)" if modulus_gpa else "",
                )
            )
    for label, name in (materials.get("part_materials") or {}).items():
        lines.append(f"material of {label}: {name}")
    for bc in (bcs.get("boundary_conditions") or []):
        if isinstance(bc, dict) and bc.get("dof_start") == 11:
            lines.append(f"temperature: {bc.get('value')} (as applied) on {_render(bc.get('target'))}")
        elif isinstance(bc, dict):
            lines.append(
                "held ({}, {}): {}".format(
                    bc.get("type", "fixed"),
                    f"along {', '.join(bc['surface']['axes'])} only" if bc.get("type") == "partial" and bc.get("surface")
                    else "along its surface" if bc.get("dof_start") == 0
                    else f"DOF {bc.get('dof_start', 1)}-{bc.get('dof_end', 3)}",
                    _render(bc.get("target")),
                )
            )
    # Entries of one torque, remote force or bearing load each carry its whole size:
    # listed one by one, 2000 N on two lugs read as 4000 N.
    together: dict[str, list[Any]] = {}
    for load in (loads.get("loads") or []):
        if isinstance(load, dict) and load.get("load_group"):
            together.setdefault(str(load["load_group"]), []).append(load.get("target"))
    for load in (loads.get("loads") or []):
        if isinstance(load, dict):
            special = _intent.describe_load(load)
            if special:
                targets = [load.get("target")]
                if load.get("load_group"):
                    targets = together.pop(str(load["load_group"]), [])
                    if not targets:
                        continue
                where = "" if load.get("target") == "EALL" else f" on {'; '.join(map(_render, targets))}"
                if len(targets) > 1:
                    where += " (one load shared by these faces)"
                lines.append(f"load: {special}{where}")
                continue
            newtons, direction = _load_magnitude_and_direction(load)
            if newtons is None:
                lines.append(
                    "load: magnitude not recorded in either documented form "
                    "(value_n+direction, or dof+value) on {}".format(
                        _render(load.get("target"))
                    )
                )
                continue
            if direction is None:
                arrow = "an unrecorded direction"
            else:
                arrow = "[{:.2f}, {:.2f}, {:.2f}]".format(*direction)
            lines.append(
                "load: {:g} N along {} on {}".format(
                    newtons, arrow, _render(load.get("target"))
                )
            )
    if not lines:
        return []
    analysis = str(settings.get("analysis_type") or "static")
    lines.insert(0, f"analysis: {analysis}")
    lines.append("mesh: present" if has_mesh else "mesh: not generated yet")
    return lines + (_setup_origin.describe(origin) if origin else [])


def _find_package_frd(
    package_path: Path, run_id: str = "", *, require_run: bool = False
) -> tuple[str, str, str] | None:
    """Extract the package's own newest `.frd` to a temp file → (path, tempdir, member).

    The member name is returned because the temp path is useless to anyone who
    opens the package later: `metrics_source` used to record it verbatim, so an
    exported package pointed at a directory that no longer existed and could not
    say which run produced its numbers.

    The result of a solve lives inside the `.aieng` zip, so a tool that wants a
    filesystem path cannot simply be handed the member name. Callers must remove
    the returned temp directory when done.
    """
    import logging as _logging
    import shutil as _shutil
    import tempfile as _tempfile
    import zipfile as _zipfile
    from pathlib import Path as _Path

    try:
        with _zipfile.ZipFile(package_path, "r") as zf:
            candidates = [
                info for info in zf.infolist()
                if info.filename.startswith("simulation/runs/")
                and info.filename.endswith(".frd")
                and info.file_size > 0
            ]
            if run_id:
                scoped = [c for c in candidates if f"/runs/{run_id}/" in c.filename]
                if require_run:
                    # An explicit request answered with a different run's result
                    # is the caller asking for A and getting B — and the metrics
                    # would then be recorded against the run they asked for.
                    candidates = scoped
                else:
                    candidates = scoped or candidates
            if not candidates:
                return None
            # Newest by archive timestamp, then by name so ties are deterministic.
            chosen = max(candidates, key=lambda i: (i.date_time, i.filename))
            tmpdir = _tempfile.mkdtemp(prefix="aieng_frd_")
            out = _Path(tmpdir) / _Path(chosen.filename).name
            with zf.open(chosen) as src, open(out, "wb") as dst:
                _shutil.copyfileobj(src, dst)
            return str(out), tmpdir, chosen.filename
    except Exception as exc:  # noqa: BLE001 - caller reports its own error
        # Swallowing this silently once already hid a NameError behind a
        # "no result in this package" message; leave a trace.
        _logging.getLogger("app.runtime_registry.cae").warning(
            "could not extract an FRD from %s: %s", package_path, exc
        )
        return None


def _replace_named_setup_bindings(
    mapping: dict[str, Any], prior_setup: dict[str, Any], bindings: list[dict[str, Any]],
) -> bool:
    """Replace setup.yaml's authored pointer bindings, not imported or independent regions."""
    from aieng.simulation.cae_mapping_writer import METHOD_POINTER, finalize_cae_mapping

    rows = mapping.get("mappings")
    if not isinstance(rows, list):
        return False
    roles = {"boundary_conditions": "fixed_support", "loads": "load_application"}
    named = {
        item["target_feature"]: role
        for key, role in roles.items() if isinstance(prior_setup.get(key), list)
        for item in prior_setup[key]
        if isinstance(item, dict) and isinstance(item.get("target_feature"), str)
    }
    replaced = []
    retained = []
    for row in rows:
        block = row.get("maps_to") if isinstance(row, dict) else None
        target = block.get("cae_target_id") if isinstance(block, dict) else None
        if not isinstance(target, str) or target not in named:
            retained.append(row)
            continue
        faces = row.get("face_ids")
        if (mapping.get("source_files") != [] or row.get("mapping_method") != METHOD_POINTER
                or row.get("mapping_status") != "mapped"
                or not isinstance(faces, list) or len(faces) != 1
                or row.get("maps_to") != {"cae_target_id": target, "role": named[target],
                                          "target_pointers": [f"@face:{faces[0]}"]}):
            raise ValueError(f"Cannot safely replace setup.yaml binding {target!r} in cae_mapping.json.")
        replaced.append(named[target])
    if not replaced:
        return False

    # Author from current resolutions only. Never transfer an old face or
    # match old and new loads by position in their respective arrays.
    fresh = [
        {"cae_entity": item["id"].upper(), "face_ids": [item["target"].removeprefix("@face:")],
         "maps_to": {"cae_target_id": item["id"],
                     "role": "fixed_support" if item["id"].startswith("bc_") else "load_application"}}
        for item in bindings if item["target"].startswith("@face:")
    ]
    fresh_roles = [row["maps_to"]["role"] for row in fresh]
    if not fresh or (mapping.get("stale") and sorted(replaced) != sorted(fresh_roles)):
        raise ValueError("A complete fresh setup is required to replace named CAE bindings.")
    authored = finalize_cae_mapping({"mappings": fresh}, method=METHOD_POINTER)
    mapping["mappings"] = retained + authored["mappings"]
    mapping["notes"] = authored["notes"] if not retained else mapping["notes"] + authored["notes"]
    return True


def _refresh_stale_setup_mapping(
    mapping: dict[str, Any], bindings: list[dict[str, Any]], topology: dict[str, Any],
) -> bool:
    """Rebind only a complete set of setup-authored, single-face NSETs, adding those of new entries."""
    from ..project_io import compute_topology_hash
    from aieng.simulation.cae_mapping_writer import METHOD_POINTER, finalize_cae_mapping

    rows = mapping.get("mappings")
    if not isinstance(rows, list) or not rows or mapping.get("source_files"):
        return False
    # These are fresh setup resolutions, not the previous mapping's face IDs.
    # The patch writer checks all new IDs against the package topology.
    remaining = {item["id"]: item["target"].removeprefix("@face:") for item in bindings
                 if item["target"].startswith("@face:")}
    for row in rows:
        target = mapping_target_id(row)
        if not target or target not in remaining:
            return False
        role = "fixed_support" if target.startswith("bc_") else "load_application"
        if (row.get("maps_to") != {"cae_target_id": target, "role": role}
                or row.get("cae_entity") != target.upper()
                or row.get("mapping_method") != "resolved_from_pointer"
                or row.get("mapping_status") != "mapped"
                or not isinstance(row.get("face_ids"), list) or len(row["face_ids"]) != 1):
            return False
        row["face_ids"] = [remaining.pop(target)]
        row.pop("face_signatures", None)  # re-annotated after the patch
    if remaining:
        rows += finalize_cae_mapping({"mappings": [
            {"cae_entity": target.upper(), "face_ids": [face],
             "maps_to": {"cae_target_id": target,
                         "role": "fixed_support" if target.startswith("bc_") else "load_application"}}
            for target, face in remaining.items()]}, method=METHOD_POINTER)["mappings"]
    mapping["topology_hash"] = compute_topology_hash(topology)
    for key in ("stale", "stale_reason", "stale_at", "topology_hash_at_stale"):
        mapping.pop(key, None)
    return True


def _validate_cae_mapping_for_solver(package_path: Path) -> dict[str, Any]:
    """Check that loads/BCs reference NSETs which are defined and non-empty.

    Reads simulation/setup.yaml (target_feature) and the parsed_*.json fallbacks
    (target NSET name) together with simulation/cae_mapping.json. Returns:
      - cae_mapping_exists
      - referenced_nsets: NSET names referenced by loads/BCs
      - undefined_nsets: referenced but not present in cae_mapping
      - empty_nsets: mapped but with no face_ids
      - missing_face_ids: face_ids in mapping absent from topology
      - valid: True when every referenced NSET is defined and non-empty
      - warnings: human-readable notes
    """
    import json as _json
    import zipfile as _zipfile

    result: dict[str, Any] = {
        "cae_mapping_exists": False,
        "referenced_nsets": [],
        "defined_nsets": [],
        "undefined_nsets": [],
        "unmapped_features": [],
        "empty_nsets": [],
        "missing_face_ids": [],
        "valid": True,
        "warnings": [],
    }

    try:
        with _zipfile.ZipFile(package_path, "r") as zf:
            names = set(zf.namelist())
            cae_raw = zf.read("simulation/cae_mapping.json") if "simulation/cae_mapping.json" in names else None
            setup_raw = zf.read("simulation/setup.yaml") if "simulation/setup.yaml" in names else None
            bcs_raw = zf.read("simulation/cae_imports/parsed_boundary_conditions.json") if "simulation/cae_imports/parsed_boundary_conditions.json" in names else None
            loads_raw = zf.read("simulation/cae_imports/parsed_loads.json") if "simulation/cae_imports/parsed_loads.json" in names else None
            topo_raw = zf.read("geometry/topology_map.json") if "geometry/topology_map.json" in names else None
    except Exception as exc:
        result["warnings"].append(f"Could not read package for NSET validation: {exc}")
        result["valid"] = False
        return result

    cae_mapping: dict[str, Any] = {}
    if cae_raw:
        try:
            cae_mapping = _json.loads(cae_raw)
            result["cae_mapping_exists"] = True
        except _json.JSONDecodeError:
            result["warnings"].append("simulation/cae_mapping.json is not valid JSON.")
            result["valid"] = False
            return result

    # Build lookup tables from cae_mapping.
    # cae_entity -> mapping, and feature_id -> cae_entity.
    nset_by_entity: dict[str, dict[str, Any]] = {}
    nset_by_feature: dict[str, str] = {}
    all_mapped_face_ids: set[str] = set()
    for mapping in cae_mapping.get("mappings", []) or []:
        if not isinstance(mapping, dict):
            continue
        entity = str(mapping.get("cae_entity", "") or "")
        if not entity:
            continue
        nset_by_entity[entity] = mapping
        fid = mapping_target_id(mapping)
        if fid:
            nset_by_feature[fid] = entity
        for fid in mapping.get("face_ids") or []:
            if fid:
                all_mapped_face_ids.add(str(fid))

    valid_face_ids: set[str] = set()
    topology_parse_ok = True
    if topo_raw:
        try:
            topology = _json.loads(topo_raw)
            valid_face_ids = {
                str(e.get("id"))
                for e in (topology.get("entities") or [])
                if isinstance(e, dict) and e.get("type") == "face" and e.get("id")
            }
        except _json.JSONDecodeError as exc:
            topology_parse_ok = False
            result["warnings"].append(
                f"geometry/topology_map.json is not valid JSON: {exc}"
            )

    if topology_parse_ok:
        result["missing_face_ids"] = sorted(all_mapped_face_ids - valid_face_ids)
    else:
        # Cannot verify face IDs against a broken topology file.
        result["missing_face_ids"] = sorted(all_mapped_face_ids)
    if result["missing_face_ids"]:
        result["warnings"].append(
            f"cae_mapping.json references face IDs not in topology: {result['missing_face_ids']}"
        )

    referenced: set[str] = set()
    unmapped_features: set[str] = set()
    setup: dict[str, Any] = {}
    if setup_raw:
        try:
            import yaml as _yaml
            setup = _yaml.safe_load(setup_raw) or {}
        except Exception as exc:
            result["warnings"].append(f"simulation/setup.yaml could not be parsed: {exc}")

    for bc in setup.get("boundary_conditions") or []:
        if isinstance(bc, dict):
            target_feature = bc.get("target_feature")
            if not target_feature:
                continue
            if target_feature in nset_by_feature:
                referenced.add(nset_by_feature[target_feature])
            else:
                unmapped_features.add(str(target_feature))
    for load in setup.get("loads") or []:
        if isinstance(load, dict):
            target_feature = load.get("target_feature")
            if not target_feature:
                continue
            if target_feature in nset_by_feature:
                referenced.add(nset_by_feature[target_feature])
            else:
                unmapped_features.add(str(target_feature))

    # Fallback parsed files use explicit NSET target names.
    parsed_bcs: dict[str, Any] = {}
    parsed_loads: dict[str, Any] = {}
    if bcs_raw:
        try:
            parsed_bcs = _json.loads(bcs_raw)
        except _json.JSONDecodeError as exc:
            result["warnings"].append(
                f"simulation/cae_imports/parsed_boundary_conditions.json is not valid JSON: {exc}"
            )
    if loads_raw:
        try:
            parsed_loads = _json.loads(loads_raw)
        except _json.JSONDecodeError as exc:
            result["warnings"].append(
                f"simulation/cae_imports/parsed_loads.json is not valid JSON: {exc}"
            )
    for bc in parsed_bcs.get("boundary_conditions") or []:
        if isinstance(bc, dict) and bc.get("target"):
            referenced.add(str(bc["target"]))
    for load in parsed_loads.get("loads") or []:
        if isinstance(load, dict) and load.get("target") and load["target"] != "EALL":
            referenced.add(str(load["target"]))

    # A load/BC may target an `@face:<id>` pointer instead of a named NSET —
    # that is the documented agent path, and `normalize_cae_bindings` (#376)
    # synthesises the NSET mapping for it at deck generation. Treating those as
    # "undefined NSETs" made the preflight BLOCK a setup that was already
    # correct and hand the caller a REPLACE_WITH_REFERENCED_NSET template for a
    # mapping it did not need (measured 2026-08-11: cae.generate_solver_input on
    # the very same package derived BC_001/LOAD_001 with no empty sets). Only a
    # pointer that does not resolve to a real topology face is a real problem.
    def _pointer_face_id(target: str) -> str | None:
        candidate = target[len("@face:"):] if target.startswith("@face:") else target
        if topology_parse_ok and candidate in valid_face_ids:
            return candidate
        return candidate if target.startswith("@face:") else None

    pending_pointers: dict[str, str] = {}
    unresolved_pointers: list[str] = []
    for target in sorted(referenced):
        if target in nset_by_entity:
            continue
        face_id = _pointer_face_id(target)
        if face_id is None:
            continue
        if topology_parse_ok and face_id not in valid_face_ids:
            unresolved_pointers.append(target)
        else:
            pending_pointers[target] = face_id

    result["referenced_nsets"] = sorted(referenced)
    result["defined_nsets"] = sorted(nset_by_entity.keys())
    result["unmapped_features"] = sorted(unmapped_features)
    if pending_pointers:
        result["pointer_targets_pending_binding"] = sorted(pending_pointers)
        result["warnings"].append(
            f"{len(pending_pointers)} load/BC target(s) are @face: pointers that resolve to "
            "real faces; cae.generate_solver_input binds them automatically — no cae_mapping "
            "entry needs to be written by hand."
        )

    undefined = sorted(
        referenced - set(nset_by_entity.keys()) - set(pending_pointers)
    )
    if undefined:
        result["undefined_nsets"] = undefined
        unresolved_note = (
            " (these look like @face: pointers but no such face exists in the current "
            "topology — re-pick the face)" if unresolved_pointers else ""
        )
        result["warnings"].append(
            f"Loads/BCs reference undefined NSETs (no cae_mapping entry): {undefined}"
            + unresolved_note
        )

    if unmapped_features:
        result["warnings"].append(
            f"Loads/BCs target features with no cae_mapping entry: {sorted(unmapped_features)}"
        )

    empty = [
        entity
        for entity in referenced
        if entity in nset_by_entity and not list(nset_by_entity[entity].get("face_ids") or [])
    ]
    if empty:
        result["empty_nsets"] = sorted(empty)
        result["warnings"].append(
            f"Mapped NSETs have no face_ids (would produce empty node sets): {sorted(empty)}"
        )

    # If no loads/BCs reference any NSET, there is nothing to bind-check yet.
    if not result["referenced_nsets"] and not unmapped_features:
        result["valid"] = True
        return result

    # A package whose loads/BCs target @face: pointers has no cae_mapping.json
    # yet — it is written for it at deck generation — so requiring the file here
    # would keep the preflight blocked on a setup that is already complete.
    mapping_ready = result["cae_mapping_exists"] or bool(pending_pointers)
    result["valid"] = (
        mapping_ready
        and topology_parse_ok
        and not result["undefined_nsets"]
        and not result["unmapped_features"]
        and not result["empty_nsets"]
        and not result["missing_face_ids"]
    )
    return result


def _run_id_from_deck_path(deck_path: str | None) -> str:
    """The run a deck lives under, e.g. `simulation/runs/run_002/...` -> run_002."""
    parts = str(deck_path or "").replace("\\", "/").split("/")
    if len(parts) > 3 and parts[0] == "simulation" and parts[1] == "runs":
        return parts[2]
    return ""


def _mesh_and_current_revision(package_path: Path) -> tuple[int | None, int]:
    """`(revision the mesh was built for, current geometry revision)`.

    The mesh side is `None` when there is no mesh or it records no revision
    (meshes written before meshes recorded one).
    """
    import json as _json
    import zipfile as _zipfile

    mesh_revision: int | None = None
    current = 0
    try:
        with _zipfile.ZipFile(package_path, "r") as zf:
            names = set(zf.namelist())
            if "simulation/mesh/mesh_metadata.json" in names:
                meta = _json.loads(zf.read("simulation/mesh/mesh_metadata.json"))
                candidate = meta.get("geometry_revision") if isinstance(meta, dict) else None
                mesh_revision = candidate if isinstance(candidate, int) else None
            if "state/revalidation_status.json" in names:
                status = _json.loads(zf.read("state/revalidation_status.json"))
                if isinstance(status, dict):
                    candidate = status.get("current_geometry_revision")
                    current = candidate if isinstance(candidate, int) else 0
    except Exception:  # noqa: BLE001 - an unreadable package is reported elsewhere
        return None, 0
    return mesh_revision, current


def _stale_mesh_revisions(package_path: Path) -> tuple[int, int] | None:
    """`(mesh revision, current revision)` when they disagree, else None.

    `None` also covers "cannot tell": a mesh written before meshes recorded a
    revision carries none, and refusing on an unknown would block every
    pre-existing package. Same reasoning as `_deck_and_current_revision`.
    """
    mesh_revision, current = _mesh_and_current_revision(package_path)
    if mesh_revision is None:
        return None
    return (mesh_revision, current) if mesh_revision != current else None


# Tools whose schema requires `project_id` and accepts no `package_path`.
_PROJECT_ID_ONLY_TOOLS = frozenset({"ai_preprocessing.run_ai_preprocessing"})


def _selector_rebind_preview(
    package_path: Path, original_validation: dict[str, Any] | None = None
) -> dict[str, Any]:
    """What deck-time binding would recover, measured on a throwaway copy.

    After an edit that moves the bound faces, their ids retire and the
    preflight reports stale references. `cae.generate_solver_input` then
    re-resolves each binding from the phrase that chose it (`target_selector`)
    — which is how a cold-agent trial actually got past it — but the preflight
    recommended `ai_preprocessing` (an API key) and a hand-written
    `cae_mapping.json` instead. Running the same normalisation on a copy turns
    "would the rebind work?" into evidence rather than a guess.

    A rebind repairs MISSING face ids only. A retained face whose character
    changed (`face_character_mismatches` in the original check) is not repaired
    by it — and normalisation re-records signatures from the current faces, so
    the copy cannot show that mismatch afterwards; the original verdict decides.
    The NSET check is re-run on the copy: a broken set unrelated to the moved
    faces stays broken and keeps its own repair advice.
    """
    import shutil as _shutil
    import tempfile as _tempfile
    from pathlib import Path

    from .. import simulation_runner
    from ..project_io import validate_cae_topology_references

    try:
        with _tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            trial = Path(tmp) / Path(package_path).name
            _shutil.copy2(package_path, trial)
            report = simulation_runner.normalize_cae_bindings(trial)
            after = validate_cae_topology_references(trial)
            nset_valid_after = bool(_validate_cae_mapping_for_solver(trial).get("valid"))
    except Exception as exc:  # noqa: BLE001 - a preview must never break the preflight
        return {
            "recovers_all": False, "rebound": [], "nset_valid_after": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
    rebound = report.get("rebound_from_selector") or []
    still_missing = after.get("missing_face_ids") or []
    character_changed = (original_validation or {}).get("face_character_mismatches") or []
    return {
        "recovers_all": bool(rebound) and not still_missing and not character_changed,
        "rebound": rebound,
        "still_missing": still_missing,
        "character_changed": [m.get("face_id") for m in character_changed if isinstance(m, dict)],
        "nset_valid_after": nset_valid_after,
    }


_LINEAR_LIMIT = "Coarse linear tetrahedra can be too stiff and underpredict bending deflection and stress."


def _validate_mesh_reuse(package: Path, run_id: str) -> dict[str, Any] | None:
    """Check the final deck against the actual validated Gmsh export, not just its provenance."""
    import hashlib
    import zipfile

    from aieng.simulation import GEOMETRY_STEP_MEMBERS
    from aieng.simulation.deck_generator import without_added_masses
    from aieng.simulation.parse_once import parse_once
    from ..simulation_runner import (CANONICAL_MESH_INP_PATH, MESH_METADATA_PATH, _filter_mesh_to_solid,
                                     jacobian_solvable)

    with zipfile.ZipFile(package) as zf:
        if MESH_METADATA_PATH not in zf.namelist():
            return None
        meta = json.loads(zf.read(MESH_METADATA_PATH))
        if meta.get("generator") != "gmsh" or "mesh_sha256" not in meta:
            return None  # Legacy or external mesh: no validation evidence.
        mesh = zf.read(CANONICAL_MESH_INP_PATH)
        step = next((name for name in GEOMETRY_STEP_MEMBERS if name in zf.namelist() and zf.getinfo(name).file_size), None)
        if (not step or hashlib.sha256(zf.read(step)).hexdigest() != meta.get("step_sha256")
                or hashlib.sha256(mesh).hexdigest() != meta["mesh_sha256"]):
            raise ValueError("Geometry or mesh differs from the checked mesh inputs.")
        deck = zf.read(f"simulation/runs/{run_id}/solver_input.inp")

    quality = meta["quality"]
    jacobian = quality["jacobian"]
    folded = jacobian["inverted_element_count"]
    if (quality["verdict"] not in ("ok", "warning") or not jacobian_solvable(jacobian)
            or not (folded or jacobian["min_scaled_jacobian"] > 0)):
        raise ValueError("Mesh quality or Jacobian check failed.")
    order = meta["element_order"]
    expected = {1: "C3D4", 2: "C3D10"}[order]
    nodes, blocks = parse_once(_filter_mesh_to_solid, mesh.decode())
    if (not nodes or not blocks or meta["element_type"] != expected
            or any(t != expected or not rows for t, rows in blocks)
            or (nodes, blocks) != _filter_mesh_to_solid(without_added_masses(deck.decode()))):
        raise ValueError(f"Deck nodes, {expected} type or solid connectivity do not match the checked mesh.")
    return {
        "element_type": expected, "element_order": order, "target_size_mm": meta["target_size_mm"],
        "element_count": meta["element_count"], "connectivity_verified": True,
        "quality_verdict": quality["verdict"], "accuracy": meta.get("accuracy"),
        **({"limitation": _LINEAR_LIMIT} if order == 1 else {}),
    }


def _linked_quality_advisories(zf, member: str, element_count: int) -> list[str]:
    """Deck and mesh hashes passed _deck_checks. Verify metadata and STEP before citing findings."""
    from aieng.cae_run_comparison import _sha256
    from aieng.simulation import GEOMETRY_STEP_MEMBERS
    from ..simulation_runner import MESH_METADATA_PATH
    from ..step_load_cases import _unique_object

    run = _run_id_from_deck_path(member)
    prefix = f"simulation/runs/{run}/"
    provenance = prefix + "deck_provenance.json"
    names = zf.namelist()
    # Only an unused generated run: no archived solver artifacts or ambiguous members.
    if (not run or member != prefix + "solver_input.inp" or len(names) != len(set(names))
            or {n for n in names if n.startswith(prefix) and not n.endswith("/")} != {member, provenance}):
        return []
    record = json.loads(zf.read(provenance), object_pairs_hook=_unique_object)
    meta = json.loads(zf.read(MESH_METADATA_PATH), object_pairs_hook=_unique_object)
    link = record["geometry_link"]
    quality = meta["quality"]
    if (record["solver_input"] != member or record["run_id"] != run
            or meta["generator"] != "gmsh" or meta["element_type"] != "C3D10"
            or meta["element_count"] != element_count or quality["verdict"] != "warning"
            or meta["geometry_revision"] != record["geometry_revision"]
            or meta["mesh_sha256"] != link["mesh_sha256"] or meta["step_sha256"] != link["step_sha256"]):
        return []
    step = next(n for n in GEOMETRY_STEP_MEMBERS if n in names and zf.getinfo(n).file_size)
    if _sha256(zf, step) != link["step_sha256"]:
        return []

    advice = {
        "near_singular_c3d10": "Near-singular C3D10 Jacobians. Inspect curved edges and remesh locally before solving.",
        "folded_c3d10": "Curved C3D10 elements fold outside the solver's points. Do not quote a stress beside them.",
        "poor_tetrahedra": "Sliver or high-aspect tetrahedra. Refine the mesh and check result sensitivity.",
    }
    warnings = []
    for finding in quality["findings"]:
        if not isinstance(finding, dict) or finding.get("severity") != "warning":
            continue
        code = finding.get("code")
        if isinstance(code, str) and code in advice:
            count = finding.get("count")
            suffix = f" ({count})" if type(count) is int and 0 < count <= element_count else ""
            warnings.append(f"{code}{suffix}: {advice.pop(code)}")
    return warnings


def _deck_checks(zf, member: str, data: bytes | None = None, *, advisories: list[str] | None = None):
    """Share generated input checks between preflight and launch."""
    import hashlib
    import re

    from aieng.cae_run_comparison import _sha256
    from aieng.simulation.static_mesh_summary import mesh_summary
    from aieng.simulation.surface_loads import parse_mesh
    from ..simulation_runner import CANONICAL_MESH_INP_PATH

    status = _deck_staleness(zf, member)
    try:
        provenance = json.loads(zf.read(f"{member.rsplit('/', 1)[0]}/deck_provenance.json"))
    except Exception:  # As for revision checks, unreadable provenance is not evidence.
        return (*status, None)
    if not isinstance(provenance, dict) or provenance.get("solver_input", member) != member:
        return (*status, None)
    link = provenance.get("geometry_link")
    if not isinstance(link, dict) or not link.get("solver_input_sha256"):
        return (*status, None)
    try:
        if data is None:
            data = zf.read(member)
        if hashlib.sha256(data).hexdigest() != link["solver_input_sha256"]:
            # A setup fingerprint describes the generated input, not a replacement.
            if provenance.get("setup_sha256") and provenance.get("solver_input") == member:
                return (*status[:2], f"{member} differs from the recorded solver input.", None)
            return (*status, None)
        # deck_generator links the raw canonical mesh, including for non-static decks.
        recorded = link.get("mesh_sha256")
        mesh_verified = False
        if (not status[2] and isinstance(recorded, str) and re.fullmatch(r"[0-9a-fA-F]{64}", recorded)
                and zf.namelist().count(CANONICAL_MESH_INP_PATH) == 1):
            try:
                current = _sha256(zf, CANONICAL_MESH_INP_PATH)
            except Exception:  # Unreadable mesh is not evidence of a mismatch.
                pass
            else:
                if current != recorded.lower():
                    return (*status[:2], f"{member} was generated for a different mesh.", None)
                mesh_verified = True
        deck = data.decode("utf-8")
        procedures = {
            "*STEP", "*STATIC", "*END STEP", "*FREQUENCY", "*BUCKLE", "*DYNAMIC",
            "*HEAT TRANSFER", "*UNCOUPLED TEMPERATURE-DISPLACEMENT",
        }
        cards = (line.split(",", 1)[0].strip().upper() for line in deck.splitlines()
                 if line.lstrip().startswith("*"))
        if [c for c in cards if c in procedures] != ["*STEP", "*STATIC", "*END STEP"]:
            return (*status, None)
        nodes, elements, _ = parse_mesh(deck, strict_nsets=True)
        summary = mesh_summary(deck, nodes, elements)
    except (ValueError, OverflowError):
        return (*status, None)  # Legacy or unreadable evidence cannot establish degeneracy.
    warning = summary.get("warning")
    if warning and warning.get("code") == "degenerate_tetrahedra":
        return (*status, warning)
    if advisories is not None and summary["status"] == "computed" and all(
        kind == "C3D4" for _, kind, _ in elements
    ):
        advisories.append(_LINEAR_LIMIT)
    elif (advisories is not None and mesh_verified
          and (summary["status"] == "computed" or summary.get("reason") == "Non-midpoint C3D10 nodes")
          and all(kind == "C3D10" for _, kind, _ in elements)):
        try:
            advisories.extend(_linked_quality_advisories(zf, member, len(elements)))
        except Exception:  # Missing or unreadable optional evidence must not discard revision checks.
            return (*status, None)
    return (*status, None)


def _mesh_refusal(member: str, warning: dict[str, Any], free_run_id: str) -> str:
    return (
        f"{member} contains {warning['count']} degenerate tetrahedra "
        f"(sample element IDs: {warning['element_ids']}). Remesh with cae.generate_mesh, "
        f"then rebuild with cae.generate_solver_input under a new run_id (e.g. {free_run_id})."
    )


def _deck_staleness(zf, deck_path: str) -> tuple[int | None, int | None, str | None]:
    """Return deck and current geometry revisions, plus any proven mismatch.

    Either may be None, and a None means "cannot tell", not "they differ": a
    deck generated before decks recorded their provenance carries no revision,
    and a package that never tracked geometry revisions has no current one.
    Refusing on an unknown would block every pre-existing package.
    """
    import json as _json

    revision = None
    provenance = None
    provenance_path = f"{deck_path.rsplit('/', 1)[0]}/deck_provenance.json"
    try:
        if provenance_path in zf.namelist():
            provenance = _json.loads(zf.read(provenance_path))
            if isinstance(provenance, dict):
                candidate = provenance.get("geometry_revision")
                revision = candidate if isinstance(candidate, int) else None
    except Exception:  # noqa: BLE001 - unreadable provenance is "cannot tell"
        revision = None

    # No recorded edit means revision 0 — the number the edit path counts up
    # from — not "unknown". Reading it as unknown would disable the check on
    # exactly the sequence it exists for: baseline solve, edit, re-solve.
    current = 0 if revision is not None else None
    try:
        if "state/revalidation_status.json" in zf.namelist():
            status = _json.loads(zf.read("state/revalidation_status.json"))
            if isinstance(status, dict):
                candidate = status.get("current_geometry_revision")
                current = candidate if isinstance(candidate, int) else current
    except Exception:  # noqa: BLE001
        pass
    if revision is not None and current is not None and revision != current:
        return revision, current, (
            f"{deck_path} was generated for geometry revision {revision}; "
            f"the project is now at revision {current}."
        )
    if isinstance(provenance, dict):
        from aieng.simulation.deck_generator import deck_setup_changed

        if deck_setup_changed(zf, provenance, deck_path):
            return revision, current, f"{deck_path} was generated for a different simulation setup."
    return revision, current, None


def _mesh_preflight(path: Path, names: set[str], setup: dict) -> tuple[str | None, float | None]:
    """Check the mesh half of deck_generator._geometry_link before synthesis."""
    import zipfile

    from aieng.cae_run_comparison import _sha256
    from aieng.simulation import GEOMETRY_STEP_MEMBERS, deck_generator as dg
    from ..simulation_runner import CANONICAL_MESH_INP_PATH, _positive_mesh_size_mm

    if not {CANONICAL_MESH_INP_PATH, dg.MESH_METADATA_PATH} <= names:
        return None, None
    if dg.SOURCE_DECK_PATH in names and dg.SYNTH_MARKER_PATH not in names:
        return None, None  # An imported source deck takes precedence over synthesis.
    with zipfile.ZipFile(path) as zf:
        step = next((n for n in GEOMETRY_STEP_MEMBERS if n in names and zf.getinfo(n).file_size), None)
        if not step:
            return None, None
        try:
            mesh = json.loads(zf.read(dg.MESH_METADATA_PATH))
            settings = json.loads(zf.read(dg.SOLVER_SETTINGS_PATH)) if dg.SOLVER_SETTINGS_PATH in names else {}
        except ValueError:
            return None, None
        if (not isinstance(mesh, dict) or mesh.get("generator") != "gmsh"
                or dg.unsupported_analysis_type(settings, setup) or normalize_analysis_type(settings, setup) != "static"):
            return None, None
        if digest := mesh.get("step_sha256"):
            if digest != _sha256(zf, step):
                return _blocked_reason_codes.GEOMETRY_REVIEW, None
            if mesh.get("mesh_sha256") == _sha256(zf, CANONICAL_MESH_INP_PATH):
                return None, None
        else:
            # Legacy topology can reveal a substituted part, not prove mesh ancestry.
            try:
                from .. import cae_recipe

                stored = json.loads(zf.read("geometry/topology_map.json"))
                if step == cae_recipe._GENERATED:
                    cae_recipe._generated_topology(zf.read(step), stored)
                elif stored["entities"] != cae_recipe._project_topology(zf.read(step), stored)["entities"]:
                    return _blocked_reason_codes.GEOMETRY_REVIEW, None
            except Exception:  # OCC unavailable or geometry cannot be verified.
                return _blocked_reason_codes.GEOMETRY_REVIEW, None
        try:
            size = _positive_mesh_size_mm(mesh.get("target_size_mm"))
        except (ValueError, TypeError, OverflowError):
            size = None
        return _blocked_reason_codes.MESH_UNVERIFIED, size


def _current_unused_input(path: Path, selected: str) -> str | None:
    """Recommend only a uniquely verified generated deck, never an executed run."""
    import zipfile
    from collections import Counter

    from aieng.cae_run_comparison import _sha256
    from aieng.simulation import GEOMETRY_STEP_MEMBERS, deck_generator as dg
    from ..project_io import _RUN_ID_PATTERN
    from ..step_load_cases import _unique_object

    try:
        with zipfile.ZipFile(path) as zf:
            def record(name: str) -> dict:
                return json.loads(zf.read(name), object_pairs_hook=_unique_object)

            names = set(zf.namelist())
            if len(names) != len(zf.infolist()):
                return None
            runs = record("manifest.json")["resources"]["simulation"]["runs"]
            # A generated, unused run has just the input and its provenance.
            counts = Counter(_run_id_from_deck_path(n).casefold() for n in names if not n.endswith("/"))
            mesh = record(dg.MESH_METADATA_PATH)
            revision = (record(dg.REVALIDATION_STATUS_PATH)["current_geometry_revision"]
                        if dg.REVALIDATION_STATUS_PATH in names else 0)
            if mesh["generator"] != "gmsh" or not all(
                type(r) is int and r == revision >= 0 for r in (revision, mesh["geometry_revision"])
            ):
                return None
            setup = dg._setup_sha256(zf)
            match = None
            for run, entry in runs.items():
                if run.casefold() == selected.casefold() or not _RUN_ID_PATTERN.fullmatch(run):
                    continue
                member = dg.SOLVER_INPUT_PATH_TEMPLATE.format(run_id=run)
                provenance = dg.DECK_PROVENANCE_PATH_TEMPLATE.format(run_id=run)
                if (counts[run.casefold()] != 2 or not {member, provenance} <= names
                        or entry != {"solver_input": member, "deck_provenance": provenance}):
                    continue
                deck = record(provenance)
                if (deck["run_id"] != run or deck["solver_input"] != member
                        or type(deck["geometry_revision"]) is not int or deck["geometry_revision"] != revision
                        or deck["setup_sha256"] != setup):
                    continue
                link = deck["geometry_link"]
                if (link["step_sha256"] != mesh["step_sha256"] or link["mesh_sha256"] != mesh["mesh_sha256"]
                        or not zf.getinfo(member).file_size or link["solver_input_sha256"] != _sha256(zf, member)):
                    continue
                if match is not None:
                    return None
                match = run
            if match:
                step = next(n for n in GEOMETRY_STEP_MEMBERS if n in names)
                if (_sha256(zf, step) == mesh["step_sha256"]
                        and _sha256(zf, "simulation/mesh/mesh.inp") == mesh["mesh_sha256"]):
                    return match
    except Exception:  # As for staleness, unreadable evidence cannot support a recommendation.
        return None
    return None


def _retry_solver_input(path: Path, inp: dict[str, Any]) -> dict[str, Any]:
    import tempfile
    import zipfile

    from aieng.simulation import deck_generator as dg
    from filelock import FileLock
    from ..project_io import _RUN_ID_PATTERN
    from ..step_load_cases import _unique_object

    source, dest = inp.get("retry_from_run_id"), inp.get("run_id")
    result = {"tool": "cae.generate_solver_input", "solver_execution_performed": False}
    try:
        if ("runId" in inp or "retryFromRunId" in inp or inp.get("overwrite", False) is not False
                or not all(isinstance(s, str) and _RUN_ID_PATTERN.fullmatch(s) for s in (source, dest))
                or source.casefold() == dest.casefold()):
            raise ValueError("Specify retry_from_run_id and a distinct fresh run_id, without overwrite or aliases.")
        if path.suffix != ".aieng":
            raise ValueError("Expected an .aieng package.")
        member = dg.SOLVER_INPUT_PATH_TEMPLATE.format(run_id=source)
        out = dg.SOLVER_INPUT_PATH_TEMPLATE.format(run_id=dest)
        provenance = dg.DECK_PROVENANCE_PATH_TEMPLATE.format(run_id=source)
        with FileLock(str(path) + ".lock", timeout=30), zipfile.ZipFile(path) as zf:
            def record(name: str) -> dict:
                data = json.loads(zf.read(name), object_pairs_hook=_unique_object)
                if not isinstance(data, dict):
                    raise ValueError(f"Invalid {name}")
                return data

            names = zf.namelist()
            if len(names) != len(set(names)):
                raise ValueError("Ambiguous duplicate package members.")
            manifest = record("manifest.json")
            runs = manifest["resources"]["simulation"]["runs"]
            if (not isinstance(runs, dict) or runs[source].get("solver_input") != member
                    or runs[source].get("deck_provenance") != provenance):
                raise ValueError("Missing or conflicting manifest entry for the source run.")
            ids = set(runs)
            for name in names:
                parts = name.replace("\\", "/").split("/")
                if len(parts) >= 3 and "/".join(parts[:2]).casefold() == "simulation/runs":
                    ids.add(parts[2])
            if any(s.casefold() == dest.casefold() or (s.casefold() == source.casefold() and s != source) for s in ids):
                raise ValueError("Destination already used or source run_id ambiguous.")

            run = record(f"simulation/runs/{source}/solver_run.json")
            if (run.get("run_id") != source or run.get("state") != "failed"
                    or run.get("solved") is not False or run.get("input_files") != [member]):
                raise ValueError("Expected a failed run of the standard solver_input.inp.")
            deck = record(provenance)
            if deck.get("run_id") != source or deck.get("solver_input") != member:
                raise ValueError("Conflicting deck provenance.")
            revision = deck.get("geometry_revision")
            current = (record(dg.REVALIDATION_STATUS_PATH).get("current_geometry_revision")
                       if dg.REVALIDATION_STATUS_PATH in names else 0)
            mesh = record(dg.MESH_METADATA_PATH).get("geometry_revision")
            if not all(type(r) is int and r >= 0 and r == revision for r in (revision, current, mesh)):
                raise ValueError("Missing or stale geometry or mesh revision.")
            if deck.get("setup_sha256") != dg._setup_sha256(zf):
                raise ValueError("Missing or stale setup fingerprint.")
            members = dg._read_existing_members(zf, out)
            files = {info.filename: data for info, data in members}
            text = files[member].decode("utf-8")
            link = dg._geometry_link(files, text)
            if not text.strip() or not link or link != deck.get("geometry_link"):
                raise ValueError("Cannot verify geometry, mesh and solver input hashes.")
            if ("artifact_sha256" in run
                    and run["artifact_sha256"].get("solver_input.inp") != link["solver_input_sha256"]):
                raise ValueError("Solver record disagrees with deck provenance.")

            # Keep even the original heading intact. The new identity lives in provenance.
            deck.update(run_id=dest, solver_input=out, retry_from_run_id=source)
            with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                staged = Path(tmp) / path.name
                dg._rewrite_package(
                    staged, members, manifest, out, text,
                    provenance_path=dg.DECK_PROVENANCE_PATH_TEMPLATE.format(run_id=dest),
                    provenance=deck,
                    source_path=path,
                )
                zf.close()
                replace_file(staged, path)
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, OSError,
            RuntimeError, zipfile.BadZipFile, dg.DeckGenerationError) as exc:
        return {**result, "ok": False, "status": "error", "code": "retry_refused", "message": str(exc)}
    return {
        **result, "ok": True, "status": "completed", "package_path": str(path),
        "run_id": dest, "retry_from_run_id": source, "out_path": out,
        "solver_input_sha256": link["solver_input_sha256"],
        "artifacts": [{"path": out, "kind": "solver_input_deck", "role": "calculix_input"}],
    }


def register_cae_tools(rt: Any, active_settings: Any, app_context: Any, _schema: Any) -> dict[str, Any]:
    """Register cae runtime tools."""
    sync_main_symbols(globals())
    from ..runtime_tool_registry import _resolve_ccx_cmd
    from ..project_io import validate_cae_topology_references, load_topology_face_ids

    _delete_project_everywhere = app_context.delete_project_everywhere
    _load_project_feature_parameters = app_context.load_project_feature_parameters

    def _normalize_cae_setup_patches(inp: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
        raw_patches = inp.get("patches")
        if raw_patches is not None:
            if isinstance(raw_patches, dict):
                raw_patches = [raw_patches]
            if not isinstance(raw_patches, list):
                return [], "Input field 'patches' must be a list of patch objects."
            patches = list(raw_patches)
        else:
            legacy_patch = inp.get("patch")
            if legacy_patch is None:
                return [], None
            if isinstance(legacy_patch, list):
                patches = list(legacy_patch)
            elif isinstance(legacy_patch, dict):
                if (
                    "path" in legacy_patch
                    or "action_type" in legacy_patch
                    or "operation" in legacy_patch
                ):
                    patches = [dict(legacy_patch)]
                else:
                    patches = []
                    for op_key, op_value in legacy_patch.items():
                        if not isinstance(op_value, dict):
                            return [], (
                                "Legacy input field 'patch' must contain patch objects keyed by "
                                "operation name."
                            )
                        op = dict(op_value)
                        op.setdefault("action_type", str(op_key).split(":", 1)[0])
                        patches.append(op)
            else:
                return [], "Input field 'patch' must be a patch object or list of patch objects."

        normalized: list[dict[str, Any]] = []
        for patch in patches:
            if not isinstance(patch, dict):
                return [], "Each CAE setup patch must be an object."
            op = dict(patch)
            action = op.get("action_type") or op.get("operation")
            if (
                action in {"replace_json", "merge_object", "append_array_item"}
                and "value" not in op
                and "content" in op
            ):
                op["value"] = op.pop("content")
            normalized.append(op)
        return normalized, None

    def _load_case_sidecar(project_id: str):
        from .. import cae_load_cases as _lc_mod
        from ..main import project_dir

        try:
            return project_dir(active_settings, project_id) / _lc_mod.LOAD_CASES_FILENAME
        except Exception:  # noqa: BLE001
            return None

    def _recorded_load_cases(pkg, path):
        import zipfile

        from .. import cae_load_cases

        if pkg is not None and pkg.exists():
            with zipfile.ZipFile(pkg) as zf:
                doc = cae_load_cases.read_package_load_cases(zf)
            if doc is not None:
                return doc
        # Older packages and requirements authored before geometry use the sidecar.
        return cae_load_cases.read_load_cases(path.read_bytes() if path and path.exists() else None)

    def _tool_cae_author_load_case(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Record a load case as a requirement — in engineering language, checked now."""
        import json as _json
        import zipfile as _zipfile

        import yaml as _yaml

        from .. import cae_load_cases as _lc_mod
        from .. import cae_setup_intent as _intent
        from .. import simulation_runner as _sr

        project_id = str(inp.get("project_id") or "").strip()
        if not project_id:
            return {"status": "error", "code": "missing_project_id",
                    "message": "project_id is required."}

        try:
            case = _lc_mod.normalize_load_case(inp)
        except ValueError as exc:
            return {"status": "error", "code": "invalid_load_case", "message": str(exc)}

        # Resolve the words against the CURRENT geometry, if there is any. A
        # requirement whose phrases cannot be pinned to faces is exactly the
        # requirement that later turns into a wrong analysis, so the ambiguity is
        # surfaced while it is still cheap to reword.
        resolution: dict[str, Any] = {"checked_against_geometry": False}
        pkg = resolve_project_path(
            active_settings, project_id,
            (get_project(active_settings, project_id) or {}).get("aieng_file"),
        )
        if pkg is not None and pkg.exists():
            try:
                with _zipfile.ZipFile(pkg, "r") as zf:
                    names = set(zf.namelist())
                    topo_raw = (
                        zf.read("geometry/topology_map.json")
                        if "geometry/topology_map.json" in names else None
                    )
                topology = _json.loads(topo_raw) if topo_raw else None
            except Exception:  # noqa: BLE001
                topology = None
            if topology:
                resolution["checked_against_geometry"] = True
                supports = _intent.parse_supports(case["fix"])
                loads = [s for s in _intent.load_specs(case.get("load")) if "at" in s]
                hits = [("fix" if len(supports) == 1 else f"fix[{i}]", s["type"],
                         _intent.resolve_face_intent(topology, s["at"])) for i, s in enumerate(supports)]
                hits += [("load" if len(loads) == 1 else f"load[{i}]", _intent.parse_load(s)["kind"],
                          _intent.resolve_face_intent(topology, s["at"])) for i, s in enumerate(loads)]
                resolution.update({key: hit for key, _kind, hit in hits})
                unresolved = [key for key, _kind, hit in hits if hit.get("status") != "ok"]
                if unresolved:
                    return {
                        "status": "needs_user_input",
                        "code": "load_case_unresolved",
                        "message": (
                            "Recorded nothing: "
                            + "; ".join(
                                f"{key}: {resolution[key]['reason']}" for key in unresolved
                            )
                        ),
                        "candidates": [
                            line for key in unresolved
                            for line in (resolution[key].get("candidates") or [])
                        ],
                        "resolution": resolution,
                    }
                try:
                    for _key, kind, hit in hits:
                        _intent.check_surfaces(topology, kind, hit["face_ids"])
                except _intent.SetupSpecError as exc:
                    return {**exc.refusal(), "message": f"Recorded nothing: {exc}"}
                case["resolved_when_authored"] = {
                    key: {
                        "face_pointers": [f"@face:{f}" for f in hit["face_ids"]],
                        "why": hit["reason"],
                        "confidence": hit["confidence"],
                    }
                    for key, _kind, hit in hits
                }

        path = _load_case_sidecar(project_id)
        if path is None:
            return {"status": "error", "code": "project_dir_error",
                    "message": "could not resolve the project directory."}
        try:
            doc = _lc_mod.upsert_load_case(_recorded_load_cases(pkg, path), case)
            raw = (_json.dumps(doc, indent=2, allow_nan=False) + "\n").encode()
        except Exception as exc:
            return {"status": "error", "code": "invalid_load_cases", "message": str(exc)}
        members = {_lc_mod.PACKAGE_MEMBER: raw}

        # ── Acceptance criteria → the package's existing design-targets doc ──
        targets_written = None
        if case.get("acceptance") and pkg is not None and pkg.exists():
            try:
                with _zipfile.ZipFile(pkg, "r") as zf:
                    names = set(zf.namelist())
                    prior_raw = (
                        zf.read("task/design_targets.yaml")
                        if "task/design_targets.yaml" in names else None
                    )
                prior = _yaml.safe_load(prior_raw) if prior_raw else None
                merged = _lc_mod.acceptance_to_design_targets(case, prior)
                if merged is not None:
                    members["task/design_targets.yaml"] = _yaml.safe_dump(
                        merged, sort_keys=False, allow_unicode=True
                    ).encode()
                    targets_written = [t["id"] for t in merged.get("targets", [])
                                       if t.get("source") == _lc_mod.target_source(case["name"])]
            except Exception as exc:  # noqa: BLE001 - still store the requirement
                targets_written = None
                resolution["design_targets_error"] = str(exc)

        try:
            if pkg is not None and pkg.exists():
                _sr._write_members_to_package(pkg, members)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        except Exception as exc:
            return {"status": "error", "code": "write_failed", "message": str(exc)}

        return {
            "status": "ok",
            "tool": "cae.author_load_case",
            "project_id": project_id,
            "stored_at": _lc_mod.LOAD_CASES_FILENAME,
            "load_case": case,
            "resolution": resolution,
            "design_targets_written": targets_written,
            "load_case_names": [c.get("name") for c in doc.get("load_cases", [])],
            "next_actions": [{
                "tool": "cae.apply_load_case",
                "input": {"project_id": project_id, "name": case["name"]},
                "reason": "Materialise this requirement into the CAE setup when you are ready to analyse.",
            }],
            "claim_boundary": (
                "A load case is a recorded requirement and its acceptance criteria are "
                "acceptance criteria — not evidence. Nothing here meshes, solves, or "
                "claims the part complies."
            ),
        }

    def _tool_cae_apply_load_case(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Materialise a recorded load case into the CAE setup."""

        project_id = str(inp.get("project_id") or "").strip()
        if not project_id:
            return {"status": "error", "code": "missing_project_id",
                    "message": "project_id is required."}
        pkg = resolve_project_path(
            active_settings, project_id,
            (get_project(active_settings, project_id) or {}).get("aieng_file"),
        )
        try:
            doc = _recorded_load_cases(pkg, _load_case_sidecar(project_id))
        except Exception as exc:
            return {"status": "error", "code": "invalid_load_cases", "message": str(exc)}
        cases = [c for c in doc.get("load_cases", []) if isinstance(c, dict)]
        if not cases:
            return {
                "status": "error",
                "code": "no_load_cases",
                "message": "No load case recorded — call cae.author_load_case first.",
            }
        wanted = str(inp.get("name") or "").strip()
        if wanted:
            case = next((c for c in cases if c.get("name") == wanted), None)
            if case is None:
                return {
                    "status": "error",
                    "code": "load_case_not_found",
                    "message": f"No load case named {wanted!r}.",
                    "available": [c.get("name") for c in cases],
                }
        elif len(cases) == 1:
            case = cases[0]
        else:
            return {
                "status": "needs_user_input",
                "code": "ambiguous_load_case",
                "message": "Several load cases are recorded — name the one to apply.",
                "available": [c.get("name") for c in cases],
            }

        setup_input: dict[str, Any] = {
            "project_id": project_id,
            "material": case.get("material"),
            "fix": case.get("fix"),
            "analysis_type": case.get("analysis_type") or "static",
        }
        if case.get("load"):
            setup_input["load"] = case["load"]
        if case.get("mesh_size_mm"):
            setup_input["mesh_size_mm"] = case["mesh_size_mm"]

        result = _tool_cae_setup_static(setup_input, _ctx)
        if isinstance(result, dict):
            result = dict(result)
            result["applied_load_case"] = case.get("name")
            result["acceptance"] = case.get("acceptance") or {}
            result.setdefault("tool", "cae.apply_load_case")
            result["tool"] = "cae.apply_load_case"
        return result

    def _tool_cae_setup_static(
        inp: dict[str, Any], _ctx: dict[str, Any], *, origin: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Author a complete CAE setup from one engineering-language call."""
        import json as _json
        import math
        import zipfile as _zipfile
        from pathlib import Path as _Path

        from .. import cae_setup_intent as _intent
        from .. import materials_bridge as _mb
        from .. import part_materials as _parts
        from .. import simulation_runner as _sr

        package_path: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        if not package_path and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path = str(pkg)
        if not package_path or not _Path(package_path).exists():
            return {
                "status": "error",
                "code": "package_not_found",
                "message": "No .aieng package for this project — build geometry first.",
            }

        try:
            with _zipfile.ZipFile(package_path, "r") as zf:
                names = set(zf.namelist())
                topo_raw = (
                    zf.read("geometry/topology_map.json")
                    if "geometry/topology_map.json" in names else None
                )
                prior_setup_raw = (
                    zf.read("simulation/setup.yaml") if "simulation/setup.yaml" in names else None
                )
                mapping_path = "simulation/cae_mapping.json"
                mapping = _json.loads(zf.read(mapping_path)) if mapping_path in names else None
                # The supports and loads an earlier call authored, all replaced by this one.
                earlier_ids = {
                    str(entry.get("id"))
                    for key in ("boundary_conditions", "loads")
                    if (member := f"simulation/cae_imports/parsed_{key}.json") in names
                    and isinstance(document := _json.loads(zf.read(member)), dict)
                    and document.get("authored_by") == "cae.setup_static"
                    for entry in document.get(key) or [] if isinstance(entry, dict)
                }
                feature_graph = (
                    _json.loads(zf.read(_parts.FEATURE_GRAPH_PATH))
                    if _parts.FEATURE_GRAPH_PATH in names else {}
                )
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "code": "package_unreadable", "message": str(exc)}
        if not topo_raw:
            return {
                "status": "error",
                "code": "no_topology",
                "message": "Package has no geometry/topology_map.json — build geometry first.",
            }
        try:
            topology = _json.loads(topo_raw)
        except _json.JSONDecodeError as exc:
            return {"status": "error", "code": "bad_topology", "message": str(exc)}

        analysis_type = str(inp.get("analysis_type") or "static")
        solver_settings: dict[str, Any] = {"solver": "CalculiX", "analysis_type": analysis_type}
        if unsupported_analysis_type(solver_settings) is not None:
            return {"status": "error", "code": "unsupported_analysis_type",
                    "message": f"analysis_type {analysis_type!r} is not available. Supported: "
                               f"{', '.join(supported_analysis_types())}."}
        modal = normalize_analysis_type(solver_settings) == "modal"
        thermal = normalize_analysis_type(solver_settings) == "thermal"
        if "num_modes" in inp:
            count = inp["num_modes"]
            if not modal or type(count) is not int or not 1 <= count <= 100:
                return {"status": "error", "code": "invalid_num_modes",
                        "message": "num_modes must be an integer from 1 to 100 for modal or frequency only."}
            solver_settings["num_modes"] = count
        if inp.get("mesh_size_mm"):
            solver_settings["mesh_size_mm"] = inp["mesh_size_mm"]
        if inp.get("reference_temperature_c") is not None:
            solver_settings["reference_temperature"] = inp["reference_temperature_c"]

        # ── Material ────────────────────────────────────────────────────────
        material = inp.get("material")
        if isinstance(material, str) and material.strip():
            material_record = _parts.library_record(material.strip())
            if material_record is None:
                return _mb.get_material_details(material.strip())
        elif isinstance(material, dict) and material:
            material_record = _parts.with_library_values(material)
            if modal and material.get("density") is None and material.get("density_kg_m3") is not None:
                if type(material["density_kg_m3"]) not in (int, float):
                    return {"status": "error", "code": "material_incomplete",
                            "message": "Modal analysis needs a positive numeric density_kg_m3."}
            # Checked here, before anything is written or meshed: a dict whose
            # modulus is under a key the deck generator does not read used to pass,
            # and the run was refused only at deck generation, after meshing
            # (H-CCX round 6: {"E_mpa": 200000, "nu": 0.3}).
            if not thermal and "youngs_modulus" not in (_sr._canonical_material(material_record).get("elastic") or {}):
                return {
                    "status": "error",
                    "code": "material_incomplete",
                    "message": (
                        f"No Young's modulus found in material keys {sorted(material_record)}. "
                        "Pass a library name (list_materials) or properties under these keys: "
                        "youngs_modulus_pa or youngs_modulus_mpa, poisson_ratio, density_kg_m3, "
                        "yield_strength_pa or yield_strength_mpa."
                    ),
                }
        else:
            return {
                "status": "error",
                "code": "missing_material",
                "message": "Pass `material` as a library name (e.g. \"Al6061-T6\") or a property dict.",
            }

        # ── Faces ───────────────────────────────────────────────────────────
        fix_intent = inp.get("fix")
        try:
            load_kinds = [_intent.load_kind(spec) for spec in _intent.load_specs(inp.get("load"))]
        except _intent.SetupSpecError as exc:
            return exc.refusal()
        # In a thermal analysis convection can settle the temperatures; check_thermal asks for one of the two.
        if fix_intent in (None, "", []) and not thermal:
            return {
                "status": "error",
                "code": "missing_fix",
                "message": (
                    "Pass `fix` — where the part is held. Engineering words work: "
                    "\"bottom\", \"bolt holes\", \"base_plate bottom\", or an @face: pointer."
                ),
            }
        try:
            supports = _intent.parse_supports(fix_intent) if fix_intent not in (None, "", []) else []
            _intent.check_thermal(normalize_analysis_type(solver_settings), supports, load_kinds, inp.get("reference_temperature_c"))
            _intent.check_masses(normalize_analysis_type(solver_settings), load_kinds)
        except _intent.SetupSpecError as exc:
            return exc.refusal()
        for support in supports:
            support["hit"] = _intent.resolve_face_intent(topology, support["at"])
            if support["hit"]["status"] != "ok":
                return {
                    "status": "needs_user_input",
                    "code": f"fix_{support['hit']['status']}",
                    "message": (f"Could not pin down where the part is held: {support['hit']['reason']}"
                                if support["type"] != "temperature" else
                                f"Could not pin down which face is at {support['temperature_c']:g} °C: "
                                f"{support['hit']['reason']}"),
                    "candidates": support["hit"].get("candidates") or [],
                    "resolved": {"fix": support["hit"]},
                }
            try:
                _intent.check_surfaces(topology, support["type"], support["hit"]["face_ids"])
            except _intent.SetupSpecError as exc:
                return exc.refusal()

        # One force {at, force_n, direction}, or a list of them acting together
        # in this one load case. Another load case is another setup and run.
        try:
            load_specs = _intent.load_specs(inp.get("load"))
            parsed_loads: list[dict[str, Any]] = []
            reversed_loads: list[str] = []
            assumed_directions: list[str] = []
            held = {f for s in supports if s["type"] == "fixed" for f in s["hit"]["face_ids"]}
            for index, spec in enumerate(load_specs):
                label = "load" if len(load_specs) == 1 else f"load[{index}]"
                parsed = _intent.parse_load(spec, label)
                if parsed["size"] < 0 and parsed["kind"] not in ("pressure", "heat"):
                    if "direction" not in spec:
                        raise _intent.SetupSpecError(
                            "bad_direction", f"{label} is negative and has no direction. Give a positive size and "
                            "the direction it acts in, e.g. \"-Z\" or \"+Z\".")
                    reversed_loads.append(label)
                if parsed["direction"] and "direction" not in spec:
                    assumed_directions.append(label)
                hit = None
                if parsed["kind"] != "gravity" and not (parsed["kind"] == "convection" and spec.get("at") in (None, "", [])):
                    hit = _intent.resolve_face_intent(topology, spec.get("at"))
                    if hit["status"] != "ok":
                        return {
                            "status": "needs_user_input",
                            "code": f"load_{hit['status']}",
                            "message": f"Could not pin down where {label} acts: {hit['reason']}",
                            "candidates": hit.get("candidates") or [],
                            "resolved": {"fix": supports[0]["hit"] if supports else None, "load": hit},
                        }
                    _intent.check_surfaces(topology, parsed["kind"], hit["face_ids"])
                    if parsed["kind"] == "point_force":
                        _intent.check_point_on_faces(topology, parsed["point"], hit["face_ids"], label)
                    if both := [f"@face:{f}" for f in hit["face_ids"] if f in held]:
                        # Solved before: 0 mm and 0 MPa, reported as a normal result.
                        raise _intent.SetupSpecError(
                            "load_on_fixed_face",
                            f"{label} acts on {', '.join(both)}, which fix holds completely. That part of the load "
                            "goes straight into the support and does not strain the part. Choose another face for "
                            f"the load or the support. fix: {supports[0]['hit']['reason']}; {label}: {hit['reason']}")
                parsed_loads.append({**parsed, "hit": hit})
        except _intent.SetupSpecError as exc:
            return exc.refusal()
        # Forces on the same faces act as one traction there, so they are summed
        # into their resultant: one group per face set, never two groups that a
        # later selector rebind could not tell apart.
        load_groups: list[dict[str, Any]] = []
        for load in parsed_loads:
            if load["kind"] != "force":
                continue
            hit = load["hit"]
            selector = load["at"] if isinstance(load["at"], str) else None
            key = tuple(sorted(hit["face_ids"]))
            vector = [load["size"] * c for c in load["direction"]]
            group = next((g for g in load_groups if g["key"] == key), None)
            if group is None:
                load_groups.append({"key": key, "hit": hit, "selector": selector, "vector": vector,
                                    "selectors": [selector]})
            else:
                group["vector"] = [a + b for a, b in zip(group["vector"], vector)]
                if selector not in group["selectors"] or not isinstance(selector, str):
                    # A non-text phrase (a list of faces) cannot be re-resolved;
                    # keep it visible so a rebind refuses rather than guesses.
                    group["selectors"].append(selector)
        for group in load_groups:
            magnitude = sum(c * c for c in group["vector"]) ** 0.5
            if magnitude < 1e-9:
                return {
                    "status": "error",
                    "code": "zero_force",
                    "message": ("The forces on {} cancel to 0 N; that would solve an unloaded model."
                                .format(group["selector"] or ", ".join(group["key"]))),
                }
            group["force_n"] = magnitude
            group["direction"] = [c / magnitude for c in group["vector"]]

        # ── Write the setup artifacts in the shapes the deck generator reads ──
        # `target_selector` keeps the WORDS that chose this face, beside the face
        # they chose. A resolved pointer alone cannot survive an edit that moves
        # the face: measured on the canonical two-body bracket, editing the
        # constant that both dimensions the plate and positions the rib retires
        # the rib's top face id, and the promised task dead-ends at
        # `unbound_setup_faces` with `ai_preprocessing` (an API key) as the only
        # documented recovery. The phrase re-resolves deterministically against
        # the new topology, or refuses exactly as it would have the first time.
        faces_by_id = {
            str(e.get("id")): e for e in (topology.get("entities") or [])
            if isinstance(e, dict) and e.get("type") == "face"
        }

        def face_target(fid: str, selector: Any) -> dict[str, Any]:
            target = {"target": f"@face:{fid}", "target_signature": _intent.face_signature(topology, fid)}
            if isinstance(selector, str):
                target["target_selector"] = selector
            return target

        boundary_conditions: list[dict[str, Any]] = []
        for support in supports:
            for fid in support["hit"]["face_ids"]:
                bc = {"id": f"bc_{len(boundary_conditions) + 1:03d}", "type": support["type"],
                      **face_target(fid, support["at"]),
                      "dof_start": 1, "dof_end": 3, "value": 0}
                if support["type"] == "temperature":
                    bc.update(dof_start=11, dof_end=11, value=support["temperature_c"])
                elif support["type"] == "partial":
                    bc.update(surface={"axes": support["axes"]}, dof_start=0, dof_end=0)
                elif support["type"] != "fixed":
                    _intent.follow_surface(bc, faces_by_id[fid])
                boundary_conditions.append(bc)
        from aieng.simulation.cae_setup_writer import authored_setup_document

        # Canonical mm-N-MPa-tonne up front. `_canonical_material` exists to
        # translate the documented SI/flat form, and it leaves an already-
        # canonical material untouched — writing the target form here means new
        # packages carry one shape instead of two (#513).
        from .. import simulation_runner as _sr

        material_record = _sr._canonical_material(material_record)
        try:
            materials, part_materials = _parts.compose_setup(material_record, feature_graph, topology)
        except _parts.PartMaterialError as exc:
            return {"status": "error", "code": "part_material_invalid", "message": str(exc)}
        if modal:
            for mat in materials:
                density = mat.get("density")
                if type(density) not in (int, float) or not math.isfinite(density) or density <= 0:
                    return {"status": "error", "code": "material_incomplete",
                            "message": f"Modal analysis needs positive finite density_kg_m3 for {mat.get('name')}."}
        needed = {"thermal": ("conductivity",), "thermal_structural": ("conductivity", "expansion")}
        for name in needed.get(normalize_analysis_type(solver_settings), ()):
            if lacking := [str(m.get("name")) for m in materials if m.get(name) is None]:
                key = {"conductivity": "thermal_conductivity_w_mk", "expansion": "thermal_expansion_per_k"}[name]
                return {"status": "error", "code": "material_incomplete",
                        "message": f"This analysis needs {key}, which the material library does not hold; missing for "
                                   f"{', '.join(lacking)}. Add it from a data sheet: material "
                                   f"{{\"name\": \"{lacking[0]}\", \"{key}\": ...}}."}
        if any(load["kind"] == "gravity" for load in parsed_loads):
            no_density = [str(m.get("name")) for m in materials if m.get("density") is None]
            if no_density:
                return {"status": "error", "code": "material_incomplete",
                        "message": "A gravity load needs density_kg_m3 for every material; missing for "
                                   f"{', '.join(no_density)}."}
        for mat in materials:
            if problem := _parts.impossible_value(mat):
                return {"status": "error", "code": "material_impossible",
                        "message": f"Material {mat.get('name')}: {problem}. Check the units."}
        materials_doc = authored_setup_document("materials", materials, authored_by="cae.setup_static")
        if part_materials:
            materials_doc["part_materials"] = part_materials

        # `authored_by`, not a `source_file`: these were written from engineering
        # intent, never parsed from the synthesised source deck.
        patches: list[dict[str, Any]] = [
            {"action_type": "create_file", "path": "simulation/solver_settings.json",
             "content": solver_settings},
            {"action_type": "create_file", "path": "simulation/cae_imports/parsed_materials.json",
             "content": materials_doc},
            {"action_type": "create_file",
             "path": "simulation/cae_imports/parsed_boundary_conditions.json",
             "content": authored_setup_document(
                 "boundary_conditions", boundary_conditions, authored_by="cae.setup_static")},
        ]
        if origin:
            patches.append({"action_type": "create_file", "path": _setup_origin.MEMBER, "content": origin})
        elif _setup_origin.MEMBER in names:
            patches.append({"action_type": "delete_file", "path": _setup_origin.MEMBER})
        loads: list[dict[str, Any]] = []
        share_bases: list[str] = []
        setup_warnings: list[str] = [
            f"{label} is negative, so it acts opposite to the direction given." for label in reversed_loads
        ] + [f"{label} has no direction, so it acts along -Z. Pass direction if that is not down in this model."
             for label in assumed_directions]
        if modal and not any(s["type"] == "fixed" for s in supports):
            setup_warnings.append(
                "Partial supports may leave rigid-body modes. Check restraints before interpreting frequencies."
            )
        replaced = {k: v for k, v in part_materials.items() if v.upper() != material_record["name"].upper()}
        if replaced:
            setup_warnings.append(
                "Parts keep the material set with set_part_material instead of "
                f"{material_record['name']}: "
                + ", ".join(f"{label} = {name}" for label, name in replaced.items())
                + "."
            )
        if len(materials) > 1:
            setup_warnings.append(
                "Several materials: nodal stresses are averaged across the joints between "
                "them, and no single yield strength applies, so judge strength part by part."
            )
        face_area = {
            str(e.get("id")): float(e.get("area") or 0.0)
            for e in (topology.get("entities") or [])
            if isinstance(e, dict) and e.get("type") == "face"
        }
        for group in load_groups:
            # A force spread over several faces is one uniform traction, so each
            # face carries its AREA share. An equal share per face put the same
            # newtons on a 10 mm² face as on a 1000 mm² one.
            force_n, direction, hit = group["force_n"], group["direction"], group["hit"]
            areas = [face_area.get(str(fid), 0.0) for fid in hit["face_ids"]]
            total_area = sum(areas)
            if total_area > 0 and all(areas):
                basis = "area"
                shares = [force_n * a / total_area for a in areas]
            else:
                # Not every face records an area, so an area share cannot be
                # formed. Say so: an equal share per face is a different load.
                basis = "equal" if len(areas) > 1 else "single_face"
                shares = [force_n / len(areas)] * len(areas)
                if len(areas) > 1:
                    setup_warnings.append(
                        "The load spans {} faces but not all of them record an area in "
                        "the topology, so the force was split EQUALLY per face instead "
                        "of by area; a small face carries as much as a large one. "
                        "Rebuild the geometry to refresh the topology, or bind each "
                        "face with its own force.".format(len(areas))
                    )
            if len(areas) == 1:
                basis = "single_face"
            share_bases.append(basis)
            entries = [
                {"id": f"load_{len(loads) + i + 1:03d}", "type": "force",
                 **face_target(fid, group["selector"]),
                 "value_n": share, "direction": direction}
                for i, (fid, share) in enumerate(zip(hit["face_ids"], shares))
            ]
            if len(group["selectors"]) > 1:
                # Every phrase that contributed to this resultant: a rebind after
                # an edit moves it only if they all still pick the same faces.
                for entry in entries:
                    entry["target_selectors"] = list(group["selectors"])
            if basis == "area":
                # The share is derived from the faces' areas, so record what it
                # was derived FROM: deck-time binding re-splits the total by the
                # areas the faces have after an edit instead of keeping this split.
                for entry in entries:
                    entry["load_share_basis"] = "area"
                    entry["total_force_n"] = force_n
                    # Which split this share belongs to: two groups with the
                    # same total and direction (or no phrase) stay apart.
                    entry["load_group"] = entries[0]["id"]
            loads.extend(entries)
        for load in parsed_loads:
            if load["kind"] == "force":
                continue
            common = {"type": load["kind"], "direction": load["direction"], **{
                "gravity": {"acceleration_mm_s2": load["size"] * _intent.STANDARD_GRAVITY_MM_S2},
                "torque": {"torque_n_m": load["size"]},
                "pressure": {"pressure_mpa": load["size"]},
                "heat": {"power_w": load["size"]},
                "mass": {"mass_kg": load["size"]},
                "convection": {"film_w_m2k": load["size"], "ambient_c": load.get("ambient_c")},
            }.get(load["kind"], {"total_force_n": load["size"]})}
            if load["point"]:
                common["point_mm"] = load["point"]
            if not load["direction"]:
                del common["direction"]
            if not load["hit"]:
                loads.append({"id": f"load_{len(loads) + 1:03d}", "target": "EALL", **common})
                continue
            if load["kind"] != "pressure":
                # Each face states the whole load; the deck applies it once over the group.
                common["load_group"] = f"load_{len(loads) + 1:03d}"
            for fid in load["hit"]["face_ids"]:
                loads.append({
                    "id": f"load_{len(loads) + 1:03d}", **face_target(fid, load["at"]), **common})
        if loads:
            patches.append({
                "action_type": "create_file",
                "path": "simulation/cae_imports/parsed_loads.json",
                "content": authored_setup_document(
                    "loads", loads, authored_by="cae.setup_static"),
            })
        elif (earlier := "simulation/cae_imports/parsed_loads.json") in names:
            # Kept, the earlier setup's force was solved while this call reported no load.
            patches.append({"action_type": "delete_file", "path": earlier})
            setup_warnings.append("No load was given, so the loads of the earlier setup were removed.")

        # Every reader prefers a non-empty simulation/setup.yaml (written by AI
        # preprocessing or a hand patch) over the parsed_* artifacts written here:
        # the deck generator takes its materials, and its loads/BCs whenever the
        # mapping resolves them. Left in place it solved its OLD values while this
        # call reported the new ones. It is replaced as a whole, since a remnant
        # without loads would still outrank them, and the response names what went.
        replaced_setup: list[str] | None = None
        prior_setup = None
        if prior_setup_raw is not None:
            import yaml as _yaml

            try:
                prior_setup = _yaml.safe_load(prior_setup_raw)
            except _yaml.YAMLError:
                replaced_setup = ["<unparseable>"]
            else:
                if isinstance(prior_setup, dict):
                    replaced_setup = sorted(str(k) for k in prior_setup)
                else:  # an empty document is valid YAML and carries no sections
                    replaced_setup = [] if prior_setup is None else ["<not a mapping>"]
            patches.append({"action_type": "delete_file", "path": "simulation/setup.yaml"})
            # Name only what the file actually held: claiming it supplied material
            # or loads when it held none would be a misleading report.
            physics = [s for s in ("materials", "loads", "boundary_conditions") if s in replaced_setup]
            consequence = (
                "so the solve would have used its {} instead of these".format(", ".join(physics))
                if physics else "it held no materials, loads or boundary conditions"
            )
            setup_warnings.append(
                "Removed simulation/setup.yaml (sections: {}), written by AI preprocessing or a "
                "hand patch: a setup.yaml outranks this setup at deck generation; {}.".format(
                    ", ".join(replaced_setup) or "none, empty document", consequence)
            )

        if isinstance(mapping, dict):
            bindings = boundary_conditions + loads
            try:
                changed = isinstance(prior_setup, dict) and _replace_named_setup_bindings(
                    mapping, prior_setup, bindings)
            except ValueError as exc:
                return {"status": "error", "code": "setup_write_failed", "message": str(exc)}
            # Fewer supports or loads than before: a row kept for a removed one is refused on writing.
            # A load on the whole part reuses the id of a face load but binds no face.
            removed = earlier_ids - {item["id"] for item in bindings if item["target"].startswith("@face:")}
            rows = mapping.get("mappings")
            if removed and isinstance(rows, list):
                kept = [row for row in rows if not (isinstance(row, dict) and isinstance(row.get("maps_to"), dict)
                                                    and row["maps_to"].get("cae_target_id") in removed)]
                changed = changed or len(kept) != len(rows)
                mapping["mappings"] = kept
            if mapping.get("stale"):
                if _refresh_stale_setup_mapping(mapping, bindings, topology):
                    changed = True
                else:
                    setup_warnings.append("CAE mapping remains stale: setup did not rebind the entire mapping.")
            if changed:
                patches.append({"action_type": "create_file", "path": mapping_path, "content": mapping})

        patch_result = _tool_cae_apply_setup_patch(
            {"package_path": package_path, "project_id": project_id, "patches": patches}, _ctx,
            fresh_face_selections=True,
        )
        if patch_result.get("status") != "ok":
            return {
                "status": "error",
                "code": "setup_write_failed",
                "message": "Failed to write the CAE setup artifacts.",
                "detail": patch_result,
            }

        from ..cad_generation import _refresh_cad_handoff

        setup_warnings.extend(_refresh_cad_handoff(_Path(package_path), active_settings.aieng_root))

        # ── Echo what was actually bound, in the same language ──────────────
        body_names = {
            str(e.get("id")): str(e.get("name"))
            for e in (topology.get("entities") or [])
            if isinstance(e, dict) and e.get("type") == "solid" and e.get("name")
        }
        _mat_name, _mat_e_gpa, _mat_nu = _material_display(material_record)
        summary_lines = [
            # GPa, matching the `setup_description` line AGENTS.md documents.
            # Reading `youngs_modulus_pa` here broke the moment the writer began
            # recording the canonical form.
            "material: {} (E={} GPa, nu={})".format(
                _mat_name,
                f"{_mat_e_gpa:.4g}" if _mat_e_gpa is not None else "unknown",
                _mat_nu,
            ),
            *(f"material of {label}: {name}" for label, name in part_materials.items()),
            *(
                ("fixed (all DOF 1-3): " if support["type"] == "fixed" else
                 f"temperature {support['temperature_c']:g} °C: " if support["type"] == "temperature" else
                 f"held along {', '.join(support['axes'])} only: " if support["type"] == "partial" else
                 f"{support['type']}: ")
                + "; ".join(_intent.describe_face(faces_by_id[fid], body_names)
                            for fid in support["hit"]["face_ids"] if fid in faces_by_id)
                for support in supports
            ),
        ]
        for group in load_groups:
            summary_lines.append(
                "load: {:.6g} N along [{:.2f}, {:.2f}, {:.2f}] on ".format(group["force_n"], *group["direction"])
                + "; ".join(
                    _intent.describe_face(faces_by_id[fid], body_names)
                    for fid in group["hit"]["face_ids"] if fid in faces_by_id
                )
            )
        other_loads = [load for load in parsed_loads if load["kind"] != "force"]
        for load in other_loads:
            stored = next(e for e in loads if e["type"] == load["kind"]
                          and (e["target"] == "EALL" if load["hit"] is None else e["target"] == f"@face:{load['hit']['face_ids'][0]}"))
            summary_lines.append("load: " + str(_intent.describe_load(stored)) + (
                " on " + "; ".join(_intent.describe_face(faces_by_id[fid], body_names)
                                   for fid in load["hit"]["face_ids"] if fid in faces_by_id)
                if load["hit"] else ""))
        if not loads and analysis_type in ("static", "buckling", "buckle"):
            summary_lines.append(
                f"load: NONE — a {analysis_type} analysis needs one; the solver input is refused without it."
            )

        has_mesh = False
        try:
            with _zipfile.ZipFile(package_path, "r") as zf:
                has_mesh = "simulation/mesh/mesh.inp" in set(zf.namelist())
        except Exception:  # noqa: BLE001
            has_mesh = False

        resolved_loads = [
            {"face_pointers": [f"@face:{f}" for f in g["hit"]["face_ids"]],
             "why": g["hit"]["reason"], "confidence": g["hit"]["confidence"],
             "total_force_n": g["force_n"], "direction": g["direction"]}
            for g in load_groups
        ] + [
            {"type": load["kind"], "size": load["size"],
             **{k: load[k] for k in ("direction", "ambient_c") if load.get(k) is not None},
             **({"point_mm": load["point"]} if load["point"] else {}),
             **({"face_pointers": [f"@face:{f}" for f in load["hit"]["face_ids"]],
                 "why": load["hit"]["reason"], "confidence": load["hit"]["confidence"]} if load["hit"] else {})}
            for load in other_loads
        ]
        resolved_fix = [
            {"type": s["type"], **({"temperature_c": s["temperature_c"]} if "temperature_c" in s else {}),
             "face_pointers": [f"@face:{f}" for f in s["hit"]["face_ids"]],
             "why": s["hit"]["reason"], "confidence": s["hit"]["confidence"]}
            for s in supports
        ]
        return {
            "status": "ok",
            "tool": "cae.setup_static",
            "analysis_type": analysis_type,
            "summary": summary_lines,
            # How one force was divided over several faces: `area` (a uniform
            # traction), `equal` (areas unknown — see warnings) or `single_face`.
            "load_share_basis": (share_bases[0] if len(share_bases) == 1 else share_bases or None),
            "warnings": setup_warnings,
            "resolved": {
                "fix": resolved_fix[0] if len(resolved_fix) == 1 else resolved_fix,
                # One load: an object, as before. Several: one entry per face set.
                "load": (resolved_loads[0] if len(resolved_loads) == 1 else resolved_loads or None),
                "material": material_record,
                "part_materials": part_materials,
            },
            "written_artifacts": [p["path"] for p in patches if p["action_type"] != "delete_file"],
            "replaced_setup_yaml": replaced_setup,
            "next_actions": [
                {"tool": "cae.generate_mesh", "input": {"project_id": project_id},
                 "reason": "Mesh the geometry before generating the solver deck."}
                if not has_mesh else
                {"tool": "cae.prepare_solver_run", "input": {"project_id": project_id},
                 "reason": "Preflight the run; the mesh is already present."}
            ],
            "claim_boundary": (
                "Setup authoring only. No mesh was generated, no solver was run, and no "
                "engineering claim is advanced by writing boundary conditions."
            ),
        }

    def _tool_cae_apply_setup_patch(
        inp: dict[str, Any], _ctx: dict[str, Any], *, fresh_face_selections: bool = False,
    ) -> dict[str, Any]:
        from .. import aieng_bridge
        from pathlib import Path as _Path

        # Guard: reject claims_advanced requests
        if inp.get("claims_advanced"):
            return {
                "status": "error",
                "code": "unsupported_operation",
                "message": "claims_advanced=true is not supported in this version.",
            }

        package_path: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")

        if not package_path and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path = str(pkg)

        if not package_path:
            return {
                "status": "error",
                "code": "missing_package_path",
                "message": (
                    "No package path provided and no project_id could be resolved. "
                    "Pass packagePath or a project_id with an .aieng file."
                ),
            }

        if not _Path(package_path).exists():
            return {
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path}",
            }

        patches, patch_error = _normalize_cae_setup_patches(inp)
        if patch_error:
            return {
                "status": "error",
                "code": "invalid_patch_input",
                "message": patch_error,
            }
        if not patches:
            return {
                "status": "error",
                "code": "no_patches",
                "message": "No patches provided.",
            }

        def _extract_patch_face_ids(patch: dict[str, Any]) -> set[str]:
            """Collect face_ids referenced by a cae_mapping.json patch."""
            seen: set[str] = set()
            for key in ("value", "content", "payload"):
                doc = patch.get(key)
                if doc is not None:
                    break
            if not isinstance(doc, dict):
                return seen
            mappings = doc.get("mappings")
            if isinstance(mappings, list):
                for mapping in mappings:
                    if not isinstance(mapping, dict):
                        continue
                    face_ids = mapping.get("face_ids")
                    for fid in face_ids if isinstance(face_ids, list) else []:
                        if fid:
                            seen.add(str(fid))
                    maps_to = mapping.get("maps_to")
                    if isinstance(maps_to, dict):
                        pointers = maps_to.get("target_pointers")
                        for ptr in pointers if isinstance(pointers, list) else []:
                            if isinstance(ptr, str) and ptr.startswith("@face:"):
                                seen.add(ptr[len("@face:"):])
            return seen

        if not fresh_face_selections and any(
                str(patch.get("path", "")).startswith("simulation/cae_imports/parsed_") for patch in patches):
            with zipfile.ZipFile(package_path) as archive:
                if _setup_origin.MEMBER in archive.namelist():
                    patches.append({"action_type": "merge_object", "path": _setup_origin.MEMBER,
                                    "value": {"edited_after_reading": True}})

        # Validate all patches before applying any
        valid_face_ids: set[str] | None = None
        for i, patch in enumerate(patches):
            path = patch.get("path", "")
            action = patch.get("action_type") or patch.get("operation") or ""
            if not _is_allowed_patch_path(path):
                return {
                    "status": "error",
                    "code": "forbidden_path",
                    "message": (
                        f"Patch {i}: path {path!r} is not in the allowed patch locations. "
                        "Only simulation/setup.yaml, simulation/cae_imports/, "
                        "simulation/load_cases/, simulation/solver_settings.json, "
                        "simulation/cae_mapping.json, and graph/constraints.json are writable."
                    ),
                }
            if action not in _SUPPORTED_PATCH_OPERATIONS:
                return {
                    "status": "error",
                    "code": "unsupported_operation",
                    "message": (
                        f"Patch {i}: action_type {action!r} is not supported. "
                        f"Supported: {sorted(_SUPPORTED_PATCH_OPERATIONS)}"
                    ),
                }

            if path == "simulation/cae_mapping.json":
                if valid_face_ids is None:
                    valid_face_ids = load_topology_face_ids(package_path)
                referenced = _extract_patch_face_ids(patch)
                unknown = sorted(referenced - valid_face_ids)
                if unknown:
                    return {
                        "status": "error",
                        "code": "unknown_face_ids",
                        "message": (
                            f"Patch {i} for simulation/cae_mapping.json references "
                            f"face IDs not present in the current topology: {unknown}. "
                            "Use @face:* pointers from the project's B-Rep graph."
                        ),
                    }

        try:
            changed_paths, apply_warnings, artifact_diffs = _apply_patches_to_package(
                _Path(package_path), patches, fresh_face_selections=fresh_face_selections,
            )
        except ValueError as exc:
            return {"status": "error", "code": "patch_error", "message": str(exc)}
        except Exception as exc:
            return {"status": "error", "code": "patch_error", "message": f"Patch failed: {exc}"}

        refreshed_artifacts: list[dict[str, Any]] = []
        refresh_warnings: list[str] = []

        # Record each bound face's character while the binding is known-good, so
        # a later topology change can be RE-VERIFIED instead of blanket-refused.
        try:
            from ..project_io import annotate_cae_mapping_face_character

            annotate_cae_mapping_face_character(package_path)
        except Exception as exc:  # noqa: BLE001 - annotation is best-effort
            refresh_warnings.append(f"cae_mapping_face_character_annotation_failed: {exc}")

        do_refresh = bool(inp.get("refresh_preprocessing_summary", True))
        if do_refresh:
            try:
                refresh_result = aieng_bridge.refresh_preprocessing_summary(
                    package_path,
                    aieng_root=active_settings.aieng_root,
                    overwrite=True,
                )
                refreshed_artifacts.extend(refresh_result.get("artifacts", []))
            except Exception as exc:
                refresh_warnings.append(
                    f"preprocessing_summary_refresh_failed: {exc}. "
                    "Refresh manually via postprocess.refresh_cae_summary."
                )

        refreshed_paths = [a["path"] for a in refreshed_artifacts]
        stale_artifacts = _compute_stale_artifacts(changed_paths, refreshed_paths)
        all_warnings = apply_warnings + refresh_warnings

        return {
            "status": "ok",
            "changed_artifacts": [
                {"path": p, "kind": "cae_setup_patch", "role": "patched_setup_artifact"}
                for p in changed_paths
            ],
            "refreshed_artifacts": refreshed_artifacts,
            "stale_artifacts": stale_artifacts,
            "artifact_diffs": artifact_diffs,
            "warnings": all_warnings,
        }

    def _tool_cae_compare_runs(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Review a load envelope or compare before/after runs.

        `results/computed_metrics.json` is one fixed path, so the re-solve's
        extraction replaces the baseline's numbers. Until this tool the only
        comparison in the repo lived in the assertions of
        `tests/test_acceptance_edit_resolve_compare.py` — the deliverable
        existed as a test rather than as something a user could be handed.
        """
        from pathlib import Path as _Path

        # Normalize the legacy spellings before selecting a pair. Only omitted
        # selectors may use the oldest/newest defaults.
        if "load_envelope" not in inp:
            aliases = {"packagePath": "package_path", "baselineRun": "baseline_run",
                       "currentRun": "current_run", "loadCaseId": "load_case_id"}
            normalized = {aliases.get(k, k): v for k, v in inp.items()}
            if (len(normalized) != len(inp)
                    or normalized.keys() - _schema("cae.compare_runs")["properties"].keys()
                    or any(not isinstance(v, str) or not v.strip() for v in normalized.values())):
                return {
                    "status": "error", "code": "invalid_input",
                    "message": "Use baseline_run, current_run and load_case_id once each as nonempty strings "
                               "or omit them for defaults. Put envelope options inside load_envelope.",
                }
            inp = normalized
        if "redistribute_force_n" in inp or "min_share_fraction" in inp:
            return {
                "status": "error", "code": "invalid_input",
                "message": "Put redistribute_force_n and optional min_share_fraction inside load_envelope.",
            }
        if "load_envelope" in inp:
            import sys

            from jsonschema import Draft7Validator

            envelope = inp["load_envelope"]
            schema = _schema("cae.compare_runs")["properties"]["load_envelope"]
            if inp.keys() != {"project_id", "load_envelope"}:
                return {
                    "status": "error", "code": "invalid_input",
                    "message": "Use load_envelope with project_id only, not package paths or comparison options.",
                }
            if (
                not Draft7Validator(schema).is_valid(envelope)
                or ("min_share_fraction" in envelope and not 0 <= envelope["min_share_fraction"] <= 0.5)
                or not envelope["limit_mm"] <= sys.float_info.max
                or not isinstance(inp["project_id"], str)
                or not inp["project_id"].strip()
            ):
                return {
                    "status": "error", "code": "invalid_input",
                    "message": "Provide a project_id and load_envelope with component Ux/Uy/Uz, "
                               "finite positive limit_mm and optionally unique run_ids "
                               "(1-64 ASCII letters, digits, underscores or hyphens). "
                               "redistribute_force_n requires three numbers and exactly two run_ids. "
                               "min_share_fraction requires redistribution and a finite number in [0, 0.5].",
                }
            if "redistribute_force_n" in envelope:
                force = envelope["redistribute_force_n"]
                if not all(abs(n) <= sys.float_info.max for n in force) or sum(n != 0 for n in force) != 1:
                    return {
                        "status": "error", "code": "invalid_input",
                        "message": "Use a finite redistribute_force_n with exactly one nonzero global component.",
                    }

        package_path: str | None = inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        if not package_path and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path = str(pkg)
        if not package_path:
            return {
                "status": "error",
                "code": "missing_package_path",
                "message": (
                    "Use a project_id with an active .aieng file." if "load_envelope" in inp else
                    "No package path provided and no project_id could be resolved. "
                    "Pass package_path or a project_id with an .aieng file."
                ),
            }
        if not _Path(package_path).exists():
            return {
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path}",
            }

        if "load_envelope" in inp:
            from aieng.simulation.load_envelope import review_load_envelope

            try:
                result = review_load_envelope(package_path, **envelope)
            except ValueError as exc:
                return {"status": "error", "code": "invalid_input", "message": str(exc)}
            result.setdefault("project_id", project_id)
            return result

        def snapshot_step(digest: str) -> tuple[_Path, str, bytes] | None:
            from ..cae_recipe import _snapshot_steps

            return next(_snapshot_steps(active_settings, project_id, digest), None)

        project_only = project_id and "package_path" not in inp
        result = _compare_runs(
            package_path,
            snapshot_step=snapshot_step if project_only else None,
            baseline_run=inp.get("baseline_run"),
            current_run=inp.get("current_run"),
            load_case_id=inp.get("load_case_id"),
        )
        if result.get("status") == "ok" and all(
            result[side]["analysis_type"] == "static" for side in ("baseline", "current")
        ):
            from zipfile import BadZipFile, ZipFile

            from ..agent_context import packaged_load_requirements

            try:
                with ZipFile(package_path) as archive:
                    cases = packaged_load_requirements(archive)
            except (BadZipFile, OSError, RuntimeError, ValueError, TypeError, KeyError, OverflowError):
                result["warnings"].append("Cannot verify packaged load requirements.")
            else:
                if cases:
                    result["load_case_requirements"] = cases
                    scope = (
                        "Comparing archived runs, even with matching geometry, does not prove "
                        "that either run meets these package requirements."
                    )
                    if project_only:
                        scope += " See target_comparison in aieng.agent_context for current project evidence."
                    result["load_case_scope"] = scope
        if (project_id and set(inp) == {"project_id"} and result.get("code") == "not_enough_runs"
                and result.get("runs") == []):
            from ..cae_recipe import compare_recipe_history

            result = compare_recipe_history(active_settings, _Path(package_path), project_id) or result
        result.setdefault("project_id", project_id)
        return result

    def _tool_cae_extract_solver_results(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        if "point_query" in inp:
            from ..point_result import query

            if set(inp) != {"point_query"}:
                return {"status": "error", "code": "bad_input", "message": "Use point_query alone, without project options."}
            return query(inp["point_query"])

        from .. import aieng_bridge
        from pathlib import Path as _Path

        package_path: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        frd_path: str | None = inp.get("frdPath") or inp.get("frd_path")

        if not package_path and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path = str(pkg)

        if not package_path:
            return {
                "status": "error",
                "code": "missing_package_path",
                "message": (
                    "No package path provided and no project_id could be resolved. "
                    "Pass packagePath or a project_id with an .aieng file."
                ),
            }

        if not _Path(package_path).exists():
            return {
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path}",
            }

        # The FRD normally lives inside the package, at the path this same
        # toolset PLANS in cae.prepare_solver_run and WRITES in cae.run_solver.
        # Demanding it back from the caller asked for something the package
        # already owns — and as a member inside the zip there is no filesystem
        # path to hand over. Default to the package's own newest run output.
        frd_source = "caller"
        frd_tempdir: str | None = None
        frd_run_id: str = str(inp.get("runId") or inp.get("run_id") or "").strip()
        if not frd_path:
            # `frd_run_id`, not a second read of `run_id`: this line used to miss
            # the `runId` spelling accepted two lines above, so a caller asking
            # for one run could be handed the newest FRD from another — and then
            # have their requested run stamped on it.
            found = _find_package_frd(
                _Path(package_path), frd_run_id, require_run=bool(frd_run_id)
            )
            if not found:
                if frd_run_id:
                    message = (
                        f"Run {frd_run_id!r} has no solver result in this package "
                        "(simulation/runs/<run_id>/outputs/*.frd). Run cae.run_solver "
                        "for it first."
                    )
                else:
                    message = (
                        "This package contains no solver result (no "
                        "simulation/runs/*/outputs/*.frd). Run cae.run_solver first, "
                        "or pass frd_path for an externally produced .frd."
                    )
                return {
                    "status": "error",
                    "code": "missing_frd_path",
                    "message": message,
                }
            frd_path, frd_tempdir, frd_member = found
            frd_source = "package"
            frd_run_id = _run_id_from_deck_path(frd_member)

        if not _Path(frd_path).exists():
            return {
                "status": "error",
                "code": "file_not_found",
                "message": f"FRD file not found: {frd_path}",
            }

        load_case_id: str = inp.get("loadCaseId") or inp.get("load_case_id") or "load_case_001"
        software: str = inp.get("software") or "CalculiX"
        overwrite: bool = bool(inp.get("overwrite", True))

        try:
            result = aieng_bridge.extract_frd_solver_results(
                package_path,
                frd_path,
                aieng_root=active_settings.aieng_root,
                load_case_id=load_case_id,
                software=software,
                overwrite=overwrite,
                # Only when the FRD came OUT of this package. A caller-supplied
                # external file is not the package member a run_id names, and
                # stamping that path would point the record at an artifact the
                # metrics did not come from.
                run_id=frd_run_id if frd_source == "package" else None,
            )
        except Exception as exc:
            return {"status": "error", "code": "extraction_error", "message": str(exc)}
        finally:
            if frd_tempdir:
                import shutil as _shutil

                _shutil.rmtree(frd_tempdir, ignore_errors=True)

        # Optionally refresh the result summary so the UI reflects real numbers
        refresh_warnings: list[str] = []
        if inp.get("refresh_result_summary", True):
            try:
                aieng_bridge.refresh_cae_result_summary(
                    package_path,
                    aieng_root=active_settings.aieng_root,
                    overwrite=True,
                )
            except Exception as exc:
                refresh_warnings.append(
                    f"result_summary_refresh_failed: {exc}. "
                    "Refresh manually via postprocess.refresh_cae_summary."
                )

        if refresh_warnings:
            result.setdefault("warnings", []).extend(refresh_warnings)

        if isinstance(result, dict):
            result.setdefault("frd_source", frd_source)
            if balance := (result.get("metrics") or {}).get("force_balance"):
                result["force_balance"] = balance
            if project_id and result.get("status") != "error":
                from .. import target_comparison as _targets

                acceptance = _targets.acceptance_verdict(active_settings, str(project_id), package_path)
                if acceptance:
                    result["acceptance_verdict"] = acceptance

        return result

    def _tool_cae_extract_field_regions(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import aieng_bridge
        from pathlib import Path as _Path

        package_path_str: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        frd_path: str | None = inp.get("frdPath") or inp.get("frd_path")
        field: str = inp.get("field") or "S"
        metric: str = inp.get("metric") or "von_mises"
        max_clusters: int = int(inp.get("maxClusters") or inp.get("max_clusters") or 3)
        threshold_percentile: float = float(
            inp.get("thresholdPercentile") or inp.get("threshold_percentile") or 90.0
        )
        overwrite: bool = bool(inp.get("overwrite", False))
        refresh_field_summary: bool = bool(inp.get("refreshFieldSummary", inp.get("refresh_field_summary", True)))

        if not package_path_str and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path_str = str(pkg)

        if not package_path_str:
            return {
                "ok": False,
                "tool": "cae.extract_field_regions",
                "status": "error",
                "code": "missing_package_path",
                "message": "No package path provided and no project_id could be resolved.",
            }

        if not _Path(package_path_str).exists():
            return {
                "ok": False,
                "tool": "cae.extract_field_regions",
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path_str}",
            }

        # Resolve the FRD source. Accept, in order: an existing filesystem
        # path, a package-relative member path, or (when omitted) the newest
        # solver-run FRD inside the package. Package members are extracted to
        # a temp file for the parser.
        temp_frd_path: str | None = None
        member: str | None = None
        if not frd_path or not _Path(frd_path).exists():
            import tempfile as _tempfile
            import zipfile as _zipfile

            member: str | None = None
            try:
                with _zipfile.ZipFile(package_path_str, "r") as zf:
                    names = set(zf.namelist())
                    if frd_path:
                        candidate = frd_path.replace("\\", "/").lstrip("/")
                        if candidate in names:
                            member = candidate
                    else:
                        run_frds = sorted(
                            n for n in names
                            if n.startswith("simulation/runs/") and n.endswith(".frd")
                        )
                        if run_frds:
                            member = run_frds[-1]
                    if member is not None:
                        with _tempfile.NamedTemporaryFile(
                            mode="wb", suffix=".frd", delete=False
                        ) as fh:
                            fh.write(zf.read(member))
                            temp_frd_path = fh.name
            except (OSError, _zipfile.BadZipFile):
                member = None
            if temp_frd_path is None:
                if frd_path:
                    return {
                        "ok": False,
                        "tool": "cae.extract_field_regions",
                        "status": "error",
                        "code": "file_not_found",
                        "message": (
                            f"FRD file not found on disk or in the package: {frd_path}"
                        ),
                    }
                return {
                    "ok": False,
                    "tool": "cae.extract_field_regions",
                    "status": "error",
                    "code": "missing_frd_path",
                    "message": (
                        "No FRD result found. The package has no "
                        "simulation/runs/*.frd member; run the solver first or "
                        "pass frd_path explicitly."
                    ),
                }
            frd_path = temp_frd_path

        try:
            result = aieng_bridge.extract_field_regions(
                package_path_str,
                frd_path,
                aieng_root=active_settings.aieng_root,
                field=field,
                metric=metric,
                max_clusters=max_clusters,
                threshold_percentile=threshold_percentile,
                overwrite=overwrite,
                # Which run this FRD belongs to: selects that run's deck for
                # attribution and is recorded as `source_frd`.
                source_member=member if temp_frd_path is not None else None,
            )
        except (FileNotFoundError, ValueError) as exc:
            return {
                "ok": False,
                "tool": "cae.extract_field_regions",
                "status": "error",
                "code": "extraction_error",
                "message": str(exc),
            }
        except RuntimeError as exc:
            return {
                "ok": False,
                "tool": "cae.extract_field_regions",
                "status": "error",
                "code": "bridge_error",
                "message": str(exc),
            }
        finally:
            if temp_frd_path is not None:
                try:
                    _Path(temp_frd_path).unlink(missing_ok=True)
                except OSError:
                    pass

        field_summary_status = "not_requested"
        refreshed_artifacts: list[dict[str, Any]] = []
        warnings = list(result.get("warnings", []))
        if refresh_field_summary:
            try:
                summary_result = aieng_bridge.write_field_summary(
                    package_path_str,
                    aieng_root=active_settings.aieng_root,
                    overwrite=True,
                )
                refreshed_artifacts = summary_result.get("artifacts", [])
                field_summary_status = summary_result.get("status", "ok")
                if field_summary_status == "skipped":
                    warnings.append(
                        f"Field summary skipped: {summary_result.get('reason', 'aieng.cae_field_summary unavailable')}"
                    )
            except Exception as exc:
                field_summary_status = "error"
                warnings.append(
                    f"Field regions were extracted, but field summary refresh failed: {type(exc).__name__}: {exc}"
                )

        clusters = result.get("clusters", [])
        if str(field).lower() in ("s", "stress"):
            try:
                _attach_peak_singularity(_Path(package_path_str), clusters, warnings,
                                         member if temp_frd_path is not None else None)
            except Exception as exc:  # noqa: BLE001 - the regions themselves were extracted
                warnings.append(f"singularity check failed: {type(exc).__name__}: {exc}")

        # Refresh the CAE -> Shape IR result map so hotspots stay tied to nodes.
        cae_result_map_status = "ok"
        try:
            from aieng.converters.cae_result_map import write_cae_result_map
            write_cae_result_map(package_path_str)
        except Exception as exc:  # noqa: BLE001
            cae_result_map_status = "error"
            warnings.append(f"cae_result_map refresh failed: {type(exc).__name__}: {exc}")

        return {
            "ok": True,
            "tool": "cae.extract_field_regions",
            "status": "completed",
            "package_path": package_path_str,
            "out_path": result.get("out_path"),
            "cluster_count": result.get("cluster_count", 0),
            "cae_result_map_refreshed": cae_result_map_status,
            "clusters": clusters,
            "warnings": warnings,
            "artifacts": [
                {
                    "path": result.get("out_path", ""),
                    "kind": "field_regions",
                    "role": "high_magnitude_spatial_clusters",
                }
            ],
            "refreshed_artifacts": refreshed_artifacts,
            "field_summary_status": field_summary_status,
        }

    def _recommended_next_calls(
        project_id: str,
        run_id: str,
        load_case_id: str,
        preflight: dict[str, Any],
        ready_to_run: bool,
        *,
        free_run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Build actionable next-call recommendations for external agents.

        `free_run_id` is the first unused `run_NNN` in this package, from the
        same helper the deck generator's refusal quotes. Recommending the
        caller's `run_id` instead means recommending `run_001` by default —
        the baseline the caller is comparing against.
        """
        recs: list[dict[str, Any]] = []
        deck_run_id = free_run_id or run_id
        if blocker := preflight.get("mesh_blocker"):
            detail = _blocked_reason_codes.detail_for_code(blocker)
            reason = f"{detail['description']} {detail['recommended_action']}"
            if blocker == _blocked_reason_codes.GEOMETRY_REVIEW:
                return [{"tool": None, "action": detail["recommended_action"], "reason": reason}]
            args: dict[str, Any] = {"project_id": project_id}
            if size := preflight.get("remesh_size"):
                args["mesh_size_mm"] = size
            return [{"tool": "cae.generate_mesh", "input": args, "reason": reason,
                     "resolves_blocked_reason_codes": [blocker]}]
        if not preflight["has_mesh"] and preflight["has_step"]:
            recs.append({
                "tool": "cae.generate_mesh",
                "input": {"project_id": project_id},
                "reason": "No mesh yet. Mesh the package's STEP geometry before generating solver input.",
                "resolves_blocked_reason_codes": [_blocked_reason_codes.MISSING_MESH],
            })
        elif not preflight["has_mesh"]:
            recs.append({
                "tool": "cae.write_mesh_handoff",
                "input": {"project_id": project_id, "handoff_id": "mesh_handoff_001"},
                "reason": (
                    "No mesh files found in package. Write a mesh handoff contract "
                    "or import a meshed CalculiX deck before generating solver input."
                ),
                "resolves_blocked_reason_codes": [_blocked_reason_codes.MISSING_MESH],
            })
        # cae.setup_static writes the solver settings together with the setup.
        setup_static_covers_settings = not preflight["has_load_case"] and preflight["has_topology"]
        if not preflight["has_solver_settings"] and not setup_static_covers_settings:
            recs.append({
                "tool": "cae.apply_setup_patch",
                "input": {
                    "project_id": project_id,
                    "patches": [{
                        "path": "simulation/solver_settings.json",
                        "action_type": "create_file",
                        "content": {"solver": "CalculiX", "analysis_type": "linear_static"},
                    }],
                },
                "reason": (
                    "Missing solver settings. Create simulation/solver_settings.json "
                    "with solver target and analysis_type."
                ),
                "resolves_blocked_reason_codes": [
                    _blocked_reason_codes.MISSING_ANALYSIS_TYPE,
                    _blocked_reason_codes.MISSING_SOLVER,
                ],
            })
        if not preflight["has_load_case"]:
            resolves = [_blocked_reason_codes.MISSING_LOADS]
            if setup_static_covers_settings and not preflight["has_solver_settings"]:
                resolves += [_blocked_reason_codes.MISSING_ANALYSIS_TYPE, _blocked_reason_codes.MISSING_SOLVER]
            recs.append({
                "tool": "cae.setup_static",
                # No example values: this response is followed literally, and a
                # sample load would be solved as if the user had asked for it.
                "input": {"project_id": project_id},
                "missing_input": ["material", "fix", "load"],
                "available_now": False,
                "blocked_reason": "Needs the material, supports and loads the user asked for.",
                "reason": (
                    "No loads or supports are set. Pass material, fix and load in the user's "
                    "words, and ask the user for any they did not state. Omit load for a modal analysis."
                ),
                "resolves_blocked_reason_codes": resolves,
            })
        rebind_recovers = bool(preflight.get("selector_rebind_recovers"))
        # Only sets the rebind actually repairs (measured on the copy) lose the
        # hand-written-mapping advice; an unrelated broken set keeps it.
        nsets_repaired = rebind_recovers and bool(preflight.get("selector_rebind_nsets_valid"))
        if not preflight.get("nset_binding_valid", True) and not nsets_repaired:
            recs.append({
                "tool": "cae.apply_setup_patch",
                "input": {
                    "project_id": project_id,
                    "patches": [{
                        "path": "simulation/cae_mapping.json",
                        "action_type": "create_file",
                        "content": {
                            "mappings": [{
                                "cae_entity": "REPLACE_WITH_REFERENCED_NSET",
                                "maps_to": {"cae_target_id": "REPLACE_WITH_BC_OR_LOAD_ID"},
                                "face_ids": ["REPLACE_WITH_FACE_ID"],
                            }],
                        },
                    }],
                },
                "reason": (
                    "Loads/BCs reference NSETs that are undefined or have no face_ids. "
                    "Add a cae_mapping.json entry mapping each referenced NSET to at least one topology face."
                ),
                "resolves_blocked_reason_codes": [_blocked_reason_codes.NSET_BINDING_INVALID],
            })
        # A mesh from before the edit must be rebuilt BEFORE a deck is generated
        # on it — `cae.generate_solver_input` refuses one (`stale_mesh`), and
        # this ordering is why the re-mesh recommendation comes first.
        stale_mesh = preflight.get("stale_mesh")
        mesh_refusal = preflight.get("mesh_refusal")
        if stale_mesh is not None:
            recs.append({
                "tool": "cae.generate_mesh",
                "input": {"project_id": project_id},
                "reason": (
                    f"The mesh was built for geometry revision {stale_mesh[0]} but "
                    f"the project is at {stale_mesh[1]}. A deck generated on it is "
                    "refused (stale_mesh), and solving it would report the old "
                    "geometry's numbers as the new ones."
                ),
            })
        elif mesh_refusal:
            recs.append({
                "tool": "cae.generate_mesh",
                "input": {"project_id": project_id},
                "reason": mesh_refusal,
            })
        deck_codes = []
        if not preflight["has_input_deck"] or preflight.get("stale_deck"):
            deck_codes.append(_blocked_reason_codes.DECK_NOT_PREPARED)
        if preflight["run_already_used"]:
            deck_codes.append(_blocked_reason_codes.RUN_ALREADY_USED)
        if current_run := preflight.get("current_unused_run"):
            recs.append({
                "tool": "cae.prepare_solver_run",
                "input": {"project_id": project_id, "run_id": current_run, "load_case_id": load_case_id},
                "reason": f"{current_run} already has an unused input matching the current geometry, mesh and setup.",
                "resolves_blocked_reason_codes": deck_codes,
            })
        elif deck_codes or rebind_recovers or mesh_refusal:
            if mesh_refusal:
                deck_codes.append("degenerate_tetrahedra")
            resolves = deck_codes or [_blocked_reason_codes.DECK_NOT_PREPARED]
            if rebind_recovers:
                # Deck generation re-resolves the retired faces from the
                # setup's recorded phrases (measured on a copy by the preflight).
                resolves.append(_blocked_reason_codes.STALE_TOPOLOGY_REFERENCE)
                if nsets_repaired:
                    resolves.append(_blocked_reason_codes.NSET_BINDING_INVALID)
            recs.append({
                "tool": "cae.generate_solver_input",
                # A free run id, and NO overwrite: AGENTS.md calls
                # `overwrite: true` "the option that destroys the earlier
                # result", and this response is the one an agent follows
                # literally. It used to recommend exactly that, on run_001.
                "input": {"project_id": project_id, "run_id": deck_run_id},
                "reason": (
                    (
                        f"Generate the deck for the current geometry and setup under {deck_run_id}, "
                        "preserving the earlier run as history. Preflight again before requesting approval."
                        if preflight["run_already_used"] or preflight.get("stale_deck") or rebind_recovers or mesh_refusal
                        else (
                            "Missing solver input deck; generate it once mesh, solver "
                            "settings, material, boundary conditions and loads are present."
                        )
                    )
                    + (
                        " It also rebinds the loads/BCs whose faces the edit retired, "
                        "from the phrases the setup recorded."
                        if rebind_recovers else ""
                    )
                ),
                "resolves_blocked_reason_codes": resolves,
            })
        if not preflight["ccx_available"]:
            recs.append({
                "tool": None,
                "action": "Install CalculiX and ensure ccx is on PATH, or set AIENG_CCX_CMD.",
                "reason": "CalculiX command not found.",
                "resolves_blocked_reason_codes": [_blocked_reason_codes.SOLVER_UNAVAILABLE],
            })
        if ready_to_run:
            recs.append({
                "tool": "cae.run_solver",
                "input": {
                    "project_id": project_id,
                    "run_id": run_id,
                    "load_case_id": load_case_id,
                    "input_deck_path": preflight["deck_member"],
                    "overwrite": False,
                },
                "reason": "All preflight checks passed.",
                "requires_approval": True,
            })
        return recs

    def _tool_cae_prepare_solver_run(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        import zipfile as _zipfile

        package_path_str: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        run_id: str = inp.get("runId") or inp.get("run_id") or "run_001"
        solver: str = inp.get("solver") or "CalculiX"
        load_case_id: str = inp.get("loadCaseId") or inp.get("load_case_id") or "load_case_001"
        input_deck_path_str: str | None = inp.get("inputDeckPath") or inp.get("input_deck_path")
        extract_results: bool = bool(inp.get("extractResults", inp.get("extract_results", True)))
        refresh_summary: bool = bool(inp.get("refreshSummary", inp.get("refresh_summary", True)))

        if not package_path_str and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path_str = str(pkg)

        if not package_path_str:
            return {
                "ok": False,
                "tool": "cae.prepare_solver_run",
                "status": "error",
                "code": "missing_package_path",
                "message": (
                    "No package path provided and no project_id could be resolved. "
                    "Pass packagePath or a project_id with an .aieng file."
                ),
            }

        package_path = Path(package_path_str)
        if not package_path.exists():
            return {
                "ok": False,
                "tool": "cae.prepare_solver_run",
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path_str}",
            }

        try:
            with _zipfile.ZipFile(package_path, "r") as zf:
                names = set(zf.namelist())
        except Exception as exc:
            return {
                "ok": False,
                "tool": "cae.prepare_solver_run",
                "status": "error",
                "code": "package_read_error",
                "message": f"Failed to read package: {exc}",
            }

        mesh_artifact_path = next(
            (
                candidate
                for candidate in ("simulation/mesh/mesh.inp", "simulation/mesh.inp")
                if candidate in names
            ),
            None,
        )
        has_mesh = mesh_artifact_path is not None
        has_mesh_metadata = "simulation/mesh/mesh_metadata.json" in names
        has_solver_settings = "simulation/solver_settings.json" in names
        legacy_load_case = f"simulation/load_cases/{load_case_id}.json" in names

        # Canonical load/BC sources: setup.yaml (preferred) or parsed imports.
        import json as _json
        import yaml as _yaml

        has_setup_yaml = "simulation/setup.yaml" in names
        has_parsed_bcs = "simulation/cae_imports/parsed_boundary_conditions.json" in names
        has_parsed_loads = "simulation/cae_imports/parsed_loads.json" in names
        has_setup_loads = False
        has_setup_constraints = False
        setup_doc = {}
        if has_setup_yaml:
            try:
                with _zipfile.ZipFile(package_path, "r") as zf:
                    setup_doc = _yaml.safe_load(zf.read("simulation/setup.yaml")) or {}
                has_setup_loads = bool(setup_doc.get("loads"))
                has_setup_constraints = bool(setup_doc.get("boundary_conditions"))
            except Exception:
                pass

        parsed_loads_count = 0
        parsed_bcs_count = 0
        if has_parsed_loads:
            try:
                with _zipfile.ZipFile(package_path, "r") as zf:
                    parsed_loads_doc = _json.loads(zf.read("simulation/cae_imports/parsed_loads.json"))
                parsed_loads_count = len(parsed_loads_doc.get("loads") or [])
            except Exception:
                pass
        if has_parsed_bcs:
            try:
                with _zipfile.ZipFile(package_path, "r") as zf:
                    parsed_bcs_doc = _json.loads(zf.read("simulation/cae_imports/parsed_boundary_conditions.json"))
                parsed_bcs_count = len(parsed_bcs_doc.get("boundary_conditions") or [])
            except Exception:
                pass

        has_load_case = (
            legacy_load_case
            or has_setup_loads
            or has_setup_constraints
            or parsed_loads_count > 0
            or parsed_bcs_count > 0
        )

        deck_member = input_deck_path_str or f"simulation/runs/{run_id}/solver_input.inp"
        has_input_deck = deck_member in names
        if input_deck_path_str and not has_input_deck:
            has_input_deck = Path(input_deck_path_str).exists()
        deck_run_id = _run_id_from_deck_path(deck_member) if deck_member in names else ""
        if deck_run_id and not (inp.get("runId") or inp.get("run_id")):
            run_id = deck_run_id

        # The two revisions the DOWNSTREAM guards compare, checked here too.
        # `cae.run_solver` refuses a deck built for another geometry revision
        # (`stale_deck`, #532) and `cae.generate_solver_input` refuses a mesh
        # built for one (`stale_mesh`, #537) — but this preflight, whose
        # documented job is "what do I do next", knew about neither. After a
        # parameter edit it defaults to `run_id="run_001"`, finds that baseline
        # deck present, and reported `ready_to_run: true` with
        # `missing_items: []` while recommending `cae.run_solver` on the
        # PRE-EDIT deck. The guard refused it, so no wrong number escaped — but
        # the answer handed to the agent was "ready", and the way forward
        # (re-mesh, then a deck under a new run id) went unnamed. That is step 3
        # of AGENTS.md's own workflow E.
        mesh_warning = None
        deck_advisories: list[str] = []
        deck_revision: int | None = None
        deck_current_revision: int | None = None
        stale_reason = None
        if deck_member in names:
            try:
                with _zipfile.ZipFile(package_path, "r") as _zf:
                    deck_revision, deck_current_revision, stale_reason, mesh_warning = _deck_checks(
                        _zf, deck_member, advisories=deck_advisories
                    )
            except Exception:  # noqa: BLE001 - unreadable provenance is "cannot tell"
                mesh_warning = None
        stale_deck = stale_reason is not None
        stale_mesh = _stale_mesh_revisions(package_path)
        # A recorded revision change already has its own edit/rebind workflow.
        mesh_blocker, remesh_size = None, None
        if has_load_case and not stale_mesh:
            mesh_blocker, remesh_size = _mesh_preflight(package_path, names, setup_doc)
        free_run_id = next_run_id(names)
        mesh_refusal = _mesh_refusal(deck_member, mesh_warning, free_run_id) if mesh_warning and not mesh_blocker else None

        # Check ccx availability without executing it
        from ..runtime_tool_registry import resolve_ccx_command

        ccx_parts, ccx_reason = resolve_ccx_command()
        ccx_available = ccx_parts is not None

        # Validate that face-scoped CAE references still match the current topology.
        topology_validation = validate_cae_topology_references(package_path)
        topology_refs_ok = topology_validation["valid"]
        # Stale references are not the end of the story: a setup authored in
        # engineering words recovers moved faces at deck time. Measure it.
        selector_rebind = (
            _selector_rebind_preview(package_path, topology_validation)
            if not topology_refs_ok and not mesh_blocker else None
        )
        rebind_recovers = bool(selector_rebind and selector_rebind["recovers_all"])

        # Validate that referenced NSETs are defined and non-empty.
        nset_validation = _validate_cae_mapping_for_solver(package_path)
        nset_binding_valid = nset_validation["valid"]

        missing_items: list[str] = []
        if mesh_blocker:
            detail = _blocked_reason_codes.detail_for_code(mesh_blocker)
            missing_items.append(f"{mesh_blocker}: {detail['description']} {detail['recommended_action']}")
        if deck_run_id and run_id != deck_run_id:
            missing_items.append(f"run_id_conflict: the selected deck belongs to {deck_run_id}, not {run_id}.")
        if mesh_refusal:
            missing_items.append(f"degenerate_tetrahedra: {mesh_refusal}")
        if not has_mesh:
            missing_items.append("simulation/mesh/mesh.inp (no mesh deck found in package)")
        if not has_solver_settings:
            missing_items.append("simulation/solver_settings.json")
        if not has_load_case:
            missing_items.append(
                f"loads/boundary_conditions (none in simulation/setup.yaml, "
                f"simulation/cae_imports/parsed_*.json, or simulation/load_cases/{load_case_id}.json)"
            )
        if not has_input_deck:
            deck_hint = f" (or external: {input_deck_path_str})" if input_deck_path_str else ""
            missing_items.append(f"simulation/runs/{run_id}/solver_input.inp{deck_hint}")
        if not topology_refs_ok:
            missing_items.append(
                "stale_topology_references: CAE face references do not match current geometry."
            )
        if not nset_binding_valid:
            missing_items.append(
                f"nset_binding_invalid: {nset_validation.get('warnings') or ['see nset_validation']}"
            )
        if stale_mesh is not None:
            missing_items.append(
                f"stale_mesh: the mesh was built for geometry revision "
                f"{stale_mesh[0]} but the project is at {stale_mesh[1]}. Re-run "
                "cae.generate_mesh before generating a deck."
            )
        # overwrite=False protects stored files, not execution: a second solve
        # can leave the old record or results alongside new metrics.
        run_prefix = f"simulation/runs/{run_id}"
        used = any(f"{run_prefix}/{name}" in names for name in (
            "solver_run.json", "solver_log.txt", "outputs/result.frd", "outputs/result.dat",
        ))
        current_run = None
        if (stale_deck or used) and not missing_items and deck_member == f"{run_prefix}/solver_input.inp":
            current_run = _current_unused_input(package_path, run_id)
        if not ccx_available:
            missing_items.append(f"CalculiX command unavailable: {ccx_reason}")
        if current_run:
            advice = f"Use cae.prepare_solver_run with run_id={current_run} to check its existing input."
        if used:
            used_reason = f"{run_id} has solver artifacts. Archived results alone do not verify the current setup."
            missing_items.append(f"run_already_used: {used_reason}")
        if stale_deck and mesh_blocker:
            missing_items.append(f"stale_deck: {stale_reason}")
        elif stale_deck and current_run:
            missing_items.append(f"stale_deck: {stale_reason} Running {run_id} is refused. {advice}")
        elif stale_deck:
            missing_items.append(
                f"stale_deck: {stale_reason} Use cae.generate_solver_input under a new run_id "
                f"(e.g. {free_run_id}); running this one is refused."
            )

        ready_to_run = (
            len(missing_items) == 0
            and topology_refs_ok
            and nset_binding_valid
        )

        planned_artifacts: list[dict[str, str]] = [
            {"path": f"{run_prefix}/solver_run.json", "kind": "solver_run_record", "role": "run_metadata"},
            {"path": f"{run_prefix}/solver_log.txt", "kind": "solver_log", "role": "solver_stdout"},
            {"path": f"{run_prefix}/outputs/result.frd", "kind": "frd_result", "role": "primary_result"},
        ]
        if extract_results:
            planned_artifacts.append(
                {"path": "results/computed_metrics.json", "kind": "computed_metrics", "role": "extracted_metrics"}
            )
        if refresh_summary:
            planned_artifacts.extend([
                {"path": "results/result_summary.json", "kind": "result_summary", "role": "postprocessing_summary"},
                {"path": "results/evidence_index.json", "kind": "evidence_index", "role": "evidence_index"},
                {"path": "results/postprocessing_summary.md", "kind": "markdown_report", "role": "human_readable_summary"},
            ])

        warnings: list[str] = [
            "No solver execution was performed.",
            "This is a preflight plan only. Solver execution requires external CalculiX setup.",
            *deck_advisories,
        ]
        warnings.extend(topology_validation.get("warnings") or [])
        warnings.extend(nset_validation.get("warnings") or [])
        if used:
            warnings.append(used_reason)
        if not ready_to_run:
            warnings.append(f"Run is not ready: {len(missing_items)} item(s) missing.")

        preflight = {
            "mesh_warning": mesh_warning,
            "has_mesh": has_mesh,
            "mesh_artifact_path": mesh_artifact_path,
            "has_mesh_metadata": has_mesh_metadata,
            "has_solver_settings": has_solver_settings,
            "has_load_case": has_load_case,
            "has_setup_yaml": has_setup_yaml,
            "has_parsed_loads": has_parsed_loads,
            "has_parsed_bcs": has_parsed_bcs,
            "has_legacy_load_case": legacy_load_case,
            "has_input_deck": has_input_deck,
            "run_already_used": used,
            "ccx_available": ccx_available,
            "missing_items": missing_items,
            "topology_references_valid": topology_refs_ok,
            "topology_hash_current": topology_validation.get("topology_hash_current"),
            "topology_hash_expected": topology_validation.get("topology_hash_expected"),
            "hash_status": topology_validation.get("hash_status"),
            "cae_mapping_stale": topology_validation.get("cae_mapping_stale"),
            "references_reverified": topology_validation.get("references_reverified", False),
            "reverification_note": topology_validation.get("reverification_note"),
            "stale_topology_references": topology_validation.get("stale_references", []),
            "nset_binding_valid": nset_binding_valid,
            "nset_validation": nset_validation,
            # The evidence behind the two staleness verdicts, so a reader can
            # tell "checked, and they agree" from "no revision recorded".
            "deck_geometry_revision": deck_revision,
            "current_geometry_revision": deck_current_revision,
            "stale_deck": stale_deck,
            # Reported whether or not it is stale: `None` means the mesh records
            # no revision (or there is no mesh), never "it agrees".
            "mesh_geometry_revision": _mesh_and_current_revision(package_path)[0],
            "selector_rebind": selector_rebind,
            "stale_mesh": stale_mesh is not None,
            "next_free_run_id": free_run_id,
        }

        recommendations = _recommended_next_calls(
            project_id or "",
            run_id,
            load_case_id,
            {
                "deck_member": deck_member,
                "mesh_refusal": mesh_refusal,
                "mesh_blocker": mesh_blocker,
                "remesh_size": remesh_size,
                "has_mesh": has_mesh,
                "has_step": not set(GEOMETRY_STEP_MEMBERS).isdisjoint(names),
                "has_topology": "geometry/topology_map.json" in names,
                "has_solver_settings": has_solver_settings,
                "has_load_case": has_load_case,
                "has_input_deck": has_input_deck,
                "ccx_available": ccx_available,
                "nset_binding_valid": nset_binding_valid,
                "stale_mesh": stale_mesh,
                "stale_deck": stale_deck,
                "current_unused_run": current_run,
                "run_already_used": used,
                "selector_rebind_recovers": rebind_recovers,
                "selector_rebind_nsets_valid": bool(
                    selector_rebind and selector_rebind.get("nset_valid_after")
                ),
            },
            ready_to_run,
            free_run_id=free_run_id,
        )
        if rebind_recovers:
            moves = "; ".join(
                f"{r.get('id')} {str(r.get('selector'))!r} -> @face:{r.get('face_id')}"
                for r in selector_rebind["rebound"]
            )
            nsets_ok = bool(selector_rebind.get("nset_valid_after"))
            warnings.append(
                "The face ids this setup was bound to were retired by the geometry "
                "edit, but the phrases the setup recorded resolve to the current "
                f"faces ({moves}). cae.generate_solver_input rebinds them and reports "
                "each move"
                + (
                    "; nothing needs re-authoring."
                    if nsets_ok
                    else ". Those face references recover, but an NSET stays invalid "
                    "after the rebind (preflight.selector_rebind.nset_valid_after: "
                    "false); repair the mapping, or re-run cae.setup_static, before "
                    "solving."
                )
            )
        elif not topology_refs_ok and not mesh_blocker:
            resolves_codes = [_blocked_reason_codes.STALE_TOPOLOGY_REFERENCE]
            if nset_validation.get("missing_face_ids"):
                resolves_codes.append(_blocked_reason_codes.NSET_BINDING_INVALID)
            recommendations.insert(0, {
                "tool": "ai_preprocessing.run_ai_preprocessing",
                "input": {
                    "project_id": project_id or "",
                    "task_description": "Refresh CAE face references after geometry change",
                },
                "reason": (
                    "CAE face references are stale relative to the current topology, "
                    "and the setup's recorded phrases do not recover them. Re-run "
                    "cae.setup_static (or cae.apply_load_case) with the same engineering "
                    "words — no API key needed — or run ai_preprocessing.run_ai_preprocessing "
                    "(needs an Anthropic API key) to rebind loads/BCs to the new face IDs; "
                    "then call cae.prepare_solver_run again. ai_preprocessing is an "
                    "experimental tool: MCP clients list it only when "
                    "AIENG_MCP_EXPERIMENTAL_TOOLS=1."
                ),
                "experimental_tool": True,
                "resolves_blocked_reason_codes": resolves_codes,
            })

        if mesh_blocker:
            preflight["mesh_blocker"] = mesh_blocker
        preflight["blocked_reason_codes"] = _blocked_reason_codes.codes_for_preflight(preflight)
        preflight["blocked_reason_code_details"] = _blocked_reason_codes.details_for_codes(
            preflight["blocked_reason_codes"]
        )
        if mesh_blocker and not topology_refs_ok:
            for detail in preflight["blocked_reason_code_details"]:
                if detail["code"] == _blocked_reason_codes.STALE_TOPOLOGY_REFERENCE:
                    detail["recommended_action"] = "Review and rebind load and support faces on verified geometry."
        if mesh_refusal:
            preflight["blocked_reason_codes"].append("degenerate_tetrahedra")
            preflight["blocked_reason_code_details"].append({
                "code": "degenerate_tetrahedra",
                "label": "Degenerate tetrahedra",
                "description": mesh_refusal,
                "recommended_action": "Remesh, then rebuild under a new run_id.",
            })

        next_actions_raw: list[dict[str, Any]] = list(recommendations)
        if not ready_to_run and not mesh_refusal and not mesh_blocker and not used:
            next_actions_raw.insert(
                0,
                {
                    "tool": "cae.run_solver",
                    "input": {
                        "project_id": project_id or "",
                        "run_id": run_id,
                        "load_case_id": load_case_id,
                        "input_deck_path": deck_member,
                        "overwrite": False,
                    },
                    "reason": "Run the solver once all preflight checks pass.",
                    "available_now": False,
                    "blocked_reason": "Run is not ready: missing required inputs or stale topology references.",
                    "blocked_reason_codes": _blocked_reason_codes.codes_for_run_solver_action(preflight),
                    "priority": "high",
                },
            )
        if not project_id:
            # A caller that named only the package must get calls it can make:
            # `project_id: ""` resolves to nothing (`missing_package_path`).
            for action in next_actions_raw:
                call_input = action.get("input") if isinstance(action, dict) else None
                if not isinstance(call_input, dict) or call_input.get("project_id"):
                    continue
                call_input.pop("project_id", None)
                if action.get("tool") in _PROJECT_ID_ONLY_TOOLS:
                    # This tool takes no package_path: say so rather than hand
                    # over a call that returns `missing_project_id`.
                    action["available_now"] = False
                    action["blocked_reason"] = (
                        f"{action['tool']} needs a project_id; this preflight was "
                        "called with a package_path only."
                    )
                else:
                    call_input["package_path"] = str(package_path)
        next_actions = _next_actions.normalize_next_actions(
            next_actions_raw, source="cae.prepare_solver_run"
        )

        result = {
            "ok": True,
            "tool": "cae.prepare_solver_run",
            "ready_to_run": ready_to_run,
            "solver": solver,
            "run_id": run_id,
            "load_case_id": load_case_id,
            "load_case_scope": (
                "Preflight checks the current input. load_case_id does not select or verify a named requirement. "
                "Check agent_brief.load_case_requirements. To switch, use cae.apply_load_case and preflight again."
            ),
            "requires_approval": True,
            "solver_execution_performed": False,
            "setup_description": _describe_cae_setup(package_path),
            "preflight": preflight,
            "planned_artifacts": [] if used else planned_artifacts,
            "warnings": warnings,
            "blocked_reason_codes": preflight["blocked_reason_codes"],
            "blocked_reason_code_details": preflight["blocked_reason_code_details"],
            "recommended_next_calls": recommendations,
            "next_actions": next_actions,
        }
        result = _receipt.receipt_from_prepare_solver_run(result)
        if current_run:
            # Normalization (including the receipt) adds generic "generate" advice.
            for item in [preflight, *next_actions, *result.get("receipt", {}).get("next_actions", [])]:
                for key in ("blocked_reason_code_details", "resolves_blocked_reason_code_details"):
                    for detail in item.get(key, []):
                        if detail["code"] == _blocked_reason_codes.DECK_NOT_PREPARED:
                            detail.update(description=stale_reason, recommended_action=advice)
                        elif detail["code"] == _blocked_reason_codes.RUN_ALREADY_USED:
                            detail.update(recommended_action=advice)
        return result

    def _tool_cae_generate_solver_input(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        import shutil
        import tempfile

        from .. import aieng_bridge
        from pathlib import Path as _Path

        package_path_str: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        run_id: str = inp.get("runId") or inp.get("run_id") or "run_001"
        overwrite: bool = bool(inp.get("overwrite", False))

        if not package_path_str and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path_str = str(pkg)

        if not package_path_str:
            return {
                "ok": False,
                "tool": "cae.generate_solver_input",
                "status": "error",
                "code": "missing_package_path",
                "message": "No package path provided and no project_id could be resolved.",
            }

        package_path = _Path(package_path_str)
        if not package_path.exists():
            return {
                "ok": False,
                "tool": "cae.generate_solver_input",
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path_str}",
            }

        if "retry_from_run_id" in inp or "retryFromRunId" in inp:
            return _retry_solver_input(package_path, inp)

        # Close the decoupled solve loop: if the package has a Gmsh mesh
        # (simulation/mesh/mesh.inp, e.g. from cae.generate_mesh) but no imported
        # A stale MESH is refused by name, the way a stale DECK is. The core
        # generator also refuses it, but as `missing_setup` — and this repo has
        # already paid for a code that cannot be branched on: "an agent
        # branching on `code` could not tell 'you named a project that does not
        # exist' from 'the tool crashed'". The mesh is not missing, it is old.
        stale_mesh = _stale_mesh_revisions(package_path)
        if stale_mesh is not None:
            mesh_revision, current_revision = stale_mesh
            return {
                "ok": False,
                "tool": "cae.generate_solver_input",
                "status": "error",
                "code": "stale_mesh",
                "message": (
                    f"The mesh was built for geometry revision {mesh_revision} "
                    f"but this package is at revision {current_revision}. "
                    "Solving a deck built on it would report the OLD geometry's "
                    "numbers as the new ones — measured on the reference beam, "
                    "0.0% change on a doubled thickness. Run cae.generate_mesh "
                    "first, then generate the deck again."
                ),
                "mesh_geometry_revision": mesh_revision,
                "current_geometry_revision": current_revision,
            }

        # source solver deck, synthesize one (mesh + *SOLID SECTION + named NSETs)
        # so the deck generator can bind loads/BCs. An imported deck always wins.
        source_deck_synthesis: dict[str, Any] | None = None
        try:
            from .. import simulation_runner

            source_deck_synthesis = simulation_runner.ensure_source_deck_from_mesh(package_path)
        except simulation_runner.FaceOwnerMismatch as exc:
            return {
                "ok": False,
                "tool": "cae.generate_solver_input",
                "status": "error",
                "code": "unbound_setup_faces",
                "message": str(exc),
            }
        except simulation_runner.PartMaterialError as exc:
            return {
                "ok": False,
                "tool": "cae.generate_solver_input",
                "status": "error",
                "code": "part_material_mismatch",
                "message": str(exc),
            }
        except Exception as exc:  # noqa: BLE001 — best-effort; deck gen reports the real gap
            source_deck_synthesis = {"created": False, "status": "error", "message": str(exc)}

        # A rebind is a signal, so it does not stay inside a sub-block. AGENTS.md
        # says it of the stale flag and it is just as true here: the face the
        # setup NAMED is gone and a different one is carrying the load now. That
        # is the right answer — and the caller has to be able to see it without
        # digging through `source_deck_synthesis`.
        rebind_warnings = rebind_warnings_for(source_deck_synthesis)

        # Honesty gate: a load/BC face that resolved to ZERO mesh nodes would
        # otherwise yield a deck referencing an undefined NSET — a cryptic ccx
        # abort, or worse a silently dropped load. Block here with the exact
        # @face pointers and distinguish mesh discrepancies from missing picks.
        empty_faces = (source_deck_synthesis or {}).get("empty_nset_faces") or {}
        empty_faces = {k: v for k, v in empty_faces.items() if k}
        if empty_faces:
            diagnostics = source_deck_synthesis.get("binding_diagnostics") or {}
            methods = source_deck_synthesis.get("binding_methods") or {}
            details = []
            for name, faces in empty_faces.items():
                detail = f"{name} -> {', '.join(faces) or '(no face)'}"
                for issue in diagnostics.get(name, []):
                    detail += (
                        f" (@face:{issue['face_id']} area mismatch: CAD {issue['cad_area_mm2']:.5f} mm²,"
                        f" mesh {issue['mesh_area_mm2']:.5f} mm², {issue['relative_error_percent']:+.2f}%"
                        f" vs {issue['tolerance_percent']:g}% tolerance)"
                    )
                if methods.get(name) == "ambiguous_surface":
                    detail += " (ambiguous surface match)"
                elif methods.get(name) == "internal_surface":
                    detail += " (inside the material: another part is joined to this whole face)"
                details.append(detail)
            guidance = "Check the face pointers against the topology and inspect mesh coverage."
            if all(methods.get(name) == "internal_surface" for name in empty_faces):
                guidance = (
                    "Nothing outside can push on or hold a covered face. Call cae.setup_static with a free face of "
                    "the joined part, or analyse the model without that part."
                )
            if unresolved := source_deck_synthesis.get("unresolved_selectors"):
                guidance = " ".join(
                    f"After the geometry change, \"{entry['selector']}\" does not pick the setup's face: "
                    f"{entry['reason'].rstrip('.')}."
                    + (f" Candidates: {'; '.join(entry['candidates'])}." if entry["candidates"] else "")
                    for entry in unresolved
                ) + " Call cae.setup_static again with the words or @face: ids you mean, then solve again."
            if diagnostics:
                adjustment = source_deck_synthesis.get("area_adjustment")
                guidance = (
                    f"Within budget try cae.generate_mesh once with {json.dumps(adjustment)}. "
                    "Quarter size on these faces and trims may change volume counts. Check quality, "
                    "then rerun cae.generate_solver_input under a fresh run_id; stop on failure."
                    if adjustment else
                    "Stop. Do not retry cae.generate_mesh; inspect unresolved bindings and mesh provenance."
                ) + " Independently verify the face sets before applying loads."
            return {
                "ok": False,
                "tool": "cae.generate_solver_input",
                "status": "error",
                "code": "unbound_setup_faces",
                "message": "Cannot build solver input. Unbound face sets: " + "; ".join(details) + ". " + guidance,
                "binding_diagnostics": diagnostics,
                "empty_nset_faces": empty_faces,
                "source_deck_synthesis": source_deck_synthesis,
            }

        try:
            # The bridge writes the run before returning. Publish only after
            # validation, so a separate prepare/run cannot select a rejected deck.
            with tempfile.TemporaryDirectory(dir=package_path.parent) as tmp:
                staged = _Path(tmp) / package_path.name
                shutil.copyfile(package_path, staged)
                result = aieng_bridge.generate_solver_input(
                    staged,
                    aieng_root=active_settings.aieng_root,
                    run_id=run_id,
                    overwrite=overwrite,
                )
                try:
                    validation = _validate_mesh_reuse(staged, run_id)
                except (KeyError, ValueError, TypeError, AttributeError) as exc:
                    return {
                        "ok": False, "tool": "cae.generate_solver_input", "status": "error",
                        "code": "mesh_validation_failed", "solver_execution_performed": False,
                        "message": f"Stop: deck not published. Could not verify mesh reuse: {exc}",
                    }
                replace_file(staged, package_path)
        except ValueError as exc:
            return {
                "ok": False,
                "tool": "cae.generate_solver_input",
                "status": "error",
                "code": "missing_setup",
                "message": str(exc),
                # The bridge wraps MissingSetupError in ValueError.
                "missing_items": getattr(exc, "missing_items", getattr(exc.__cause__, "missing_items", [])),
                "source_deck_synthesis": source_deck_synthesis,
            }
        except (RuntimeError, OSError) as exc:
            return {
                "ok": False,
                "tool": "cae.generate_solver_input",
                "status": "error",
                "code": "generation_failed",
                "message": str(exc),
                "source_deck_synthesis": source_deck_synthesis,
            }

        return {
            "ok": True,
            "tool": "cae.generate_solver_input",
            "mesh_validation": validation,
            "status": "completed",
            "package_path": str(package_path),
            "out_path": result.get("out_path"),
            "warnings": list(result.get("warnings", [])) + rebind_warnings,
            "rebound_from_selector": (
                (source_deck_synthesis or {}).get("rebound_from_selector") or []
            ),
            "source_deck_synthesis": source_deck_synthesis,
            "artifacts": [
                {
                    "path": result.get("out_path", ""),
                    "kind": "solver_input_deck",
                    "role": "calculix_linear_static_input",
                }
            ],
        }

    def _tool_cae_run_solver(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        import hashlib
        import time as _time
        import subprocess as _subprocess
        import tempfile as _tempfile
        import zipfile as _zipfile
        from pathlib import Path as _Path
        from .. import aieng_bridge

        package_path_str: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        requested_run_id: str = inp.get("runId") or inp.get("run_id") or ""
        solver: str = inp.get("solver") or "CalculiX"
        load_case_id: str = inp.get("loadCaseId") or inp.get("load_case_id") or "load_case_001"
        input_deck_path_str: str | None = inp.get("inputDeckPath") or inp.get("input_deck_path")
        # The run the deck belongs to. `run_id` used to default to "run_001"
        # regardless of the deck given, so solving
        # `simulation/runs/run_002/solver_input.inp` wrote its FRD, log and
        # `solver_run.json` OVER run_001 — destroying the baseline the whole
        # before/after comparison depends on, and reporting `run_id: run_001`
        # for a solve of run_002's deck.
        deck_run_id = _run_id_from_deck_path(input_deck_path_str)
        run_id_conflict = bool(
            requested_run_id and deck_run_id and requested_run_id != deck_run_id
        )
        run_id: str = requested_run_id or deck_run_id or "run_001"
        extract_results: bool = bool(inp.get("extractResults", inp.get("extract_results", True)))
        refresh_summary: bool = bool(inp.get("refreshSummary", inp.get("refresh_summary", True)))
        overwrite: bool = bool(inp.get("overwrite", True))
        timeout_seconds: int = int(inp.get("timeout_seconds", inp.get("timeoutSeconds", 120)))
        auto_import_evidence: bool = bool(inp.get("autoImportEvidence", inp.get("auto_import_evidence", True)))

        def _with_run_solver_receipt(result: dict[str, Any]) -> dict[str, Any]:
            result.setdefault("project_id", project_id)
            result.setdefault("run_id", run_id)
            return _receipt.receipt_from_run_solver(result)

        if run_id_conflict:
            return _with_run_solver_receipt({
                "ok": False,
                "tool": "cae.run_solver",
                "status": "error",
                "code": "run_id_conflict",
                "message": (
                    f"run_id={requested_run_id!r} does not match the deck's run "
                    f"directory ({deck_run_id!r}). Pass one or the other, not two "
                    "that disagree — the results are written under run_id."
                ),
                "solver_execution_performed": False,
            })

        # Resolve package path
        if not package_path_str and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path_str = str(pkg)

        if not package_path_str:
            return _with_run_solver_receipt({
                "ok": False,
                "tool": "cae.run_solver",
                "status": "error",
                "code": "missing_package_path",
                "message": "No package path provided and no project_id could be resolved.",
                "solver_execution_performed": False,
            })

        package_path = _Path(package_path_str)
        if not package_path.exists():
            return _with_run_solver_receipt({
                "ok": False,
                "tool": "cae.run_solver",
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path_str}",
                "solver_execution_performed": False,
            })

        # Validate input_deck_path
        if not input_deck_path_str:
            return _with_run_solver_receipt({
                "ok": False,
                "tool": "cae.run_solver",
                "status": "error",
                "code": "missing_input_deck",
                "message": "No input_deck_path provided. Pass the path to the CalculiX .inp file inside the package.",
                "solver_execution_performed": False,
            })

        # Reject absolute paths and path traversal
        normalized = input_deck_path_str.replace("\\", "/")
        if normalized.startswith("/") or ".." in normalized.split("/"):
            return _with_run_solver_receipt({
                "ok": False,
                "tool": "cae.run_solver",
                "status": "error",
                "code": "forbidden_path",
                "message": "input_deck_path must be a relative path inside the package and must not contain '..' or start with a separator.",
                "solver_execution_performed": False,
            })

        if not input_deck_path_str.lower().endswith(".inp"):
            return _with_run_solver_receipt({
                "ok": False,
                "tool": "cae.run_solver",
                "status": "error",
                "code": "invalid_input_deck",
                "message": "input_deck_path must end with .inp",
                "solver_execution_performed": False,
            })

        # Verify input deck exists in package
        try:
            with _zipfile.ZipFile(package_path, "r") as zf:
                names = set(zf.namelist())
                if input_deck_path_str not in names:
                    return _with_run_solver_receipt({
                        "ok": False,
                        "tool": "cae.run_solver",
                        "status": "error",
                        "code": "input_deck_not_found",
                        "message": f"Input deck not found in package: {input_deck_path_str}",
                        "solver_execution_performed": False,
                    })
                inp_data = zf.read(input_deck_path_str)
                deck_revision, current_revision, stale_reason, mesh_warning = _deck_checks(
                    zf, input_deck_path_str, inp_data
                )
        except Exception as exc:
            return _with_run_solver_receipt({
                "ok": False,
                "tool": "cae.run_solver",
                "status": "error",
                "code": "package_read_error",
                "message": f"Failed to read package: {exc}",
                "solver_execution_performed": False,
            })

        # Refuse to run a deck that describes geometry the project has moved on
        # from. Measured on the acceptance run: after a parameter edit,
        # `cae.generate_solver_input` correctly refused to overwrite run_001,
        # and `cae.run_solver` then re-ran that first deck and reported its
        # numbers as the new result — 0.0% change on a beam whose thickness had
        # doubled, `status: completed`, nothing flagged. Three tools each
        # behaving correctly in isolation produced a wrong engineering answer.
        if stale_reason:
            return _with_run_solver_receipt({
                "ok": False,
                "tool": "cae.run_solver",
                "status": "error",
                "code": "stale_deck",
                "message": (
                    f"{stale_reason} Generate a deck for the current geometry "
                    "and setup with cae.generate_solver_input using a "
                    "new run_id, then run that."
                ),
                "deck_geometry_revision": deck_revision,
                "current_geometry_revision": current_revision,
                "solver_execution_performed": False,
            })

        if mesh_warning:
            return _with_run_solver_receipt({
                "ok": False,
                "tool": "cae.run_solver",
                "status": "error",
                "code": mesh_warning["code"],
                "message": _mesh_refusal(input_deck_path_str, mesh_warning, next_run_id(names)),
                "mesh_warning": mesh_warning,
                "solver_execution_performed": False,
            })

        # Refuse to run if the face-scoped CAE references are stale.
        topology_validation = validate_cae_topology_references(package_path)
        if not topology_validation["valid"]:
            return _with_run_solver_receipt({
                "ok": False,
                "tool": "cae.run_solver",
                "status": "error",
                "code": "stale_topology_references",
                "message": " ".join(topology_validation.get("outer_group_mismatch") or []) or (
                    "CAE face references do not match the current topology (the geometry "
                    "changed since the setup was bound). Re-run cae.setup_static with the "
                    "same words, or with the faces' new @face: ids, then solve again; "
                    "cae.prepare_solver_run reports which references are stale."
                ),
                "topology_validation": topology_validation,
                "solver_execution_performed": False,
            })

        # Locate ccx (respects AIENG_CCX_CMD for cross-env launches)
        ccx_parts = _resolve_ccx_cmd()
        if not ccx_parts:
            return _with_run_solver_receipt({
                "ok": False,
                "tool": "cae.run_solver",
                "status": "error",
                "code": "solver_not_found",
                "message": (
                    "CalculiX command unavailable; set a valid AIENG_CCX_CMD "
                    "or ensure ccx is discoverable on PATH."
                ),
                "solver_execution_performed": False,
            })

        try:
            require_memory(inp_data)
        except SolverMemoryError as exc:
            return _with_run_solver_receipt({
                "ok": False,
                "tool": "cae.run_solver",
                "status": "error",
                "code": "not_enough_memory",
                "message": str(exc),
                "solver_execution_performed": False,
            })

        # Run solver in a temp directory
        started_at = datetime.now(timezone.utc).isoformat()
        start_ts = _time.monotonic()
        temp_dir = _tempfile.mkdtemp(prefix="aieng_solver_")
        work_dir = _Path(temp_dir)
        changed_artifacts: list[dict[str, Any]] = []
        warnings: list[str] = []
        errors: list[str] = []
        frd_path: _Path | None = None
        return_code: int | None = None
        stdout = ""
        stderr = ""
        solver_subprocess_error: str | None = None
        timed_out = False
        analysis_type = "static"

        try:
            stem = _Path(input_deck_path_str).stem
            local_inp = work_dir / f"{stem}.inp"
            local_inp.write_bytes(inp_data)
            from ..simulation_runner import (
                MAX_CRASH_RETRIES, SOLVER_CREATION_FLAGS, _diagnose_solver_log, _interactive_retry, _solver_log_error_line,
            )

            def launch(timeout: float):
                return _subprocess.run(
                    ccx_parts + [stem],
                    cwd=str(work_dir),
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=timeout,
                    shell=False,
                    # Explicit env: gmsh corrupts the native Win32 environment
                    # block that children inherit, so a run_simulation_pipeline
                    # that meshed first would otherwise fail to launch ccx.
                    env=_solver_subprocess_env(),
                    creationflags=SOLVER_CREATION_FLAGS,
                    # Never inherit the parent's stdin. Under the MCP stdio
                    # server that handle IS the JSON-RPC protocol pipe, and a
                    # child that inherits it blocks before running any code
                    # (measured: `conda run ... ccx` sat at 0 CPU with no
                    # children until the client's 1800s idle timeout).
                    stdin=_subprocess.DEVNULL,
                )

            first_log = ""
            try:
                proc = launch(timeout_seconds)
                for _ in range(0 if _counted_analysis.get() else MAX_CRASH_RETRIES):
                    retry = _interactive_retry(
                        proc.returncode, proc.stdout or "", proc.stderr or "", local_inp, inp_data,
                        start_ts + timeout_seconds,
                    )
                    if not retry:
                        break
                    first_log += (
                        f"=== STDOUT ===\n{proc.stdout}\n=== STDERR ===\n{proc.stderr}\n"
                        f"=== RETURN CODE ===\n{proc.returncode}\n=== RETRY ===\n"
                    )
                    local_inp, remaining, notice = retry
                    work_dir = local_inp.parent
                    if notice not in warnings:
                        warnings.append(notice)
                    proc = launch(remaining)
                return_code = proc.returncode
                stdout = proc.stdout or ""
                stderr = proc.stderr or ""
                note_solver(stdout)
            except _subprocess.TimeoutExpired as exc:
                timed_out = True
                return_code = -1
                stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
                errors.append(f"Solver timed out after {timeout_seconds} seconds.")
                warnings.append("Check for lingering solver processes; child termination is not confirmed.")
            except Exception as exc:
                return_code = -1
                solver_subprocess_error = f"Failed to run solver subprocess: {exc}"
                errors.append(solver_subprocess_error)

            finished_at = datetime.now(timezone.utc).isoformat()
            duration_seconds = round(_time.monotonic() - start_ts, 3)

            # Write solver log
            log_path = work_dir / "solver_log.txt"
            log_path.write_text(
                f"{first_log}=== STDOUT ===\n{stdout}\n=== STDERR ===\n{stderr}\n=== RETURN CODE ===\n{return_code}\n",
                encoding="utf-8",
            )

            if return_code == 0 and (error := _solver_log_error_line(stdout + "\n" + stderr)):
                errors.append(f"CalculiX reported: {error[:500]}")
            # Conservative: don't claim convergence without reliable evidence
            converged = None

            # Locate generated FRD in temp working directory
            result_frd = work_dir / f"{stem}.frd"

            # Steer past the silent "bare ccx.exe can't load its DLLs" crash.
            _crash_hint = None if timed_out or solver_subprocess_error else _ccx_dll_crash_hint(
                return_code, stdout, result_frd.exists()
            )
            if _crash_hint:
                warnings.append(_crash_hint)
                errors.append(_crash_hint)

            # Detect analysis type from the deck so eigenvalue (modal/buckling)
            # results are routed to the .dat extractor, not the FRD extractor.
            _deck_upper = inp_data.decode("utf-8", errors="replace").upper()
            if "*FREQUENCY" in _deck_upper:
                analysis_type = "modal"
            elif "*BUCKLE" in _deck_upper:
                analysis_type = "buckling"
            elif "TEMPERATURE-DISPLACEMENT" in _deck_upper:
                # Thermal-structural (uncoupled/coupled temp-displacement) writes
                # NDTEMP + DISP + S to the FRD — same FRD path as static.
                analysis_type = "thermal_structural"
            elif "*HEAT TRANSFER" in _deck_upper:
                # Steady-state thermal writes nodal temperature (NDTEMP) to the
                # FRD — extracted via the same FRD path as static, not the .dat path.
                analysis_type = "thermal"
            else:
                analysis_type = "static"
            result_dat = work_dir / f"{stem}.dat"
            if first_log and return_code == 0 and not errors:
                output = result_dat if analysis_type in ("modal", "buckling") else result_frd
                if not output.is_file() or not output.stat().st_size:
                    errors.append(f"CalculiX retry produced no {output.suffix} result.")
            # Failed jobs can leave parseable but partial results.
            solved = return_code == 0 and not errors
            frd_path = result_frd if solved and result_frd.exists() else None
            dat_path = result_dat if solved and result_dat.exists() else None

            # Build diagnosis from solver log when the solve did not succeed.
            diagnosis: list[str] = []
            if not solved:
                diagnosis = _diagnose_solver_log(
                    stdout + "\n" + stderr, timeout_message=errors[0] if timed_out else None,
                )

            # Build solver_run.json
            try:
                from aieng.simulation.solver_warnings import calculix_warnings
            except ModuleNotFoundError as exc:
                if exc.name != "aieng.simulation.solver_warnings":
                    raise
                warnings.append("Solver warnings not parsed. Upgrade aieng-format and inspect solver_log.txt.")
            else:
                warnings.extend(calculix_warnings(stdout, stderr))
            solver_run = {
                "run_id": run_id,
                "solver": solver,
                "state": "completed" if solved else "failed",
                "solved": solved,
                "converged": converged,
                "return_code": return_code,
                "started_at": started_at,
                "finished_at": finished_at,
                "duration_seconds": duration_seconds,
                "input_files": [input_deck_path_str],
                "output_files": [],
                "log_file": f"simulation/runs/{run_id}/solver_log.txt",
                "warnings": warnings,
                "errors": errors,
                "diagnosis": diagnosis,
            }
            if frd_path:
                solver_run["output_files"].append(f"simulation/runs/{run_id}/outputs/result.frd")
            if dat_path:
                solver_run["output_files"].append(f"simulation/runs/{run_id}/outputs/result.dat")
            solver_run["analysis_type"] = analysis_type

            # Write artifacts back into package
            run_prefix = f"simulation/runs/{run_id}"

            def _write_safe(artifact_path: str, source: _Path) -> bool:
                """Copy `source` into the package; report whether it landed.

                The return value is load-bearing for the FRD: with
                `overwrite=False` and a result already sitting under this run,
                the package keeps the OLD file while this run's metrics come
                from the new one. A caller that assumes the write happened
                names the old member as the new metrics' source.
                """
                try:
                    art = write_artifact_to_package(
                        package_path, artifact_path, source, overwrite=overwrite
                    )
                    changed_artifacts.append(art)
                    return True
                except FileExistsError:
                    # The deck `cae.generate_solver_input` wrote under this run
                    # is the one just solved: already there, nothing refused.
                    try:
                        with _zipfile.ZipFile(package_path, "r") as zf:
                            if zf.read(artifact_path) == source.read_bytes():
                                return True
                    except (KeyError, OSError, _zipfile.BadZipFile):
                        pass
                    warnings.append(f"{artifact_path} already exists and overwrite=False")
                except Exception as exc:
                    warnings.append(f"Failed to write {artifact_path}: {exc}")
                return False

            from ..project_io import write_artifacts_to_package

            deck_member = f"{run_prefix}/solver_input.inp"
            log_member = f"{run_prefix}/solver_log.txt"
            frd_member = f"{run_prefix}/outputs/result.frd"
            dat_member = f"{run_prefix}/outputs/result.dat"
            run_member = f"{run_prefix}/solver_run.json"
            run_json_path = work_dir / "solver_run.json"
            sources = {deck_member: local_inp, log_member: log_path}
            if frd_path:
                sources[frd_member] = frd_path
            if dat_path:
                sources[dat_member] = dat_path
            sources[run_member] = run_json_path

            def _stage_record() -> None:
                solver_run.pop("artifact_sha256", None)
                # Only bind this invocation's outputs, never leftovers in the ZIP.
                if (solved and analysis_type in ("static", "modal") and deck_saved and frd_in_package
                        and (dat_path is None or dat_in_package)):
                    hashes = {"solver_input.inp": hashlib.sha256(inp_data).hexdigest()}
                    for suffix, path in (("frd", frd_path), ("dat", dat_path)):
                        if path is not None:
                            with path.open("rb") as stream:
                                hashes[f"outputs/result.{suffix}"] = hashlib.file_digest(stream, "sha256").hexdigest()
                    solver_run["artifact_sha256"] = hashes

                run_json_path.write_text(json.dumps(solver_run, indent=2), encoding="utf-8")

            # The staged record is valid only if the entire batch lands.
            deck_saved = True
            frd_in_package = frd_path is not None
            dat_in_package = dat_path is not None
            try:
                _stage_record()
                changed_artifacts.extend(write_artifacts_to_package(
                    package_path, sources, overwrite=overwrite, skip_identical=True,
                ))
                run_saved = True
            except Exception:
                # Preserve partial saves, per-member warnings and attribution.
                deck_saved = _write_safe(deck_member, local_inp)
                _write_safe(log_member, log_path)
                frd_in_package = frd_path is not None and _write_safe(frd_member, frd_path)
                if frd_path and not frd_in_package:
                    warnings.append(
                        f"{frd_member} is NOT this run's result — the extracted "
                        "metrics come from the solver's output file, which was "
                        "not written into the package."
                    )
                dat_in_package = dat_path is not None and _write_safe(dat_member, dat_path)
                _stage_record()
                run_saved = _write_safe(run_member, run_json_path)

            # Archive raw diagnostics only under a fresh failed record. Never
            # replace prior outputs or pass partial files to extraction.
            if run_saved and not solved and not timed_out and not solver_subprocess_error and run_member not in names:
                for member, output in ((frd_member, result_frd), (dat_member, result_dat)):
                    if member not in names and output.is_file():
                        _write_safe(member, output)

            # Extract results if requested — route by analysis type: modal/buckling
            # read the .dat (eigenfrequencies / buckling factors), static reads FRD.
            # `overwrite` protects this RUN's members. `results/computed_metrics.json`
            # is the package's latest extraction, and once this run's own result
            # file has landed it is this run's to replace: the earlier run keeps
            # its own FRD, which is what `cae.compare_runs` reads. Passing the
            # run-level `overwrite=False` through refused every re-solve's
            # extraction, so `cae.run_simulation_pipeline` returned empty metrics
            # after each edit.
            extraction_failed = False
            extracted_metrics: dict[str, Any] | None = None
            if extract_results and analysis_type in ("modal", "buckling") and dat_path:
                try:
                    ext_result = aieng_bridge.extract_dat_solver_results(
                        str(package_path),
                        str(dat_path),
                        analysis_type,
                        aieng_root=active_settings.aieng_root,
                        load_case_id=load_case_id,
                        software=solver,
                        overwrite=overwrite or dat_in_package,
                    )
                    extracted_metrics = ext_result.get("metrics")
                    changed_artifacts.extend(ext_result.get("artifacts", []))
                except Exception as exc:
                    extraction_failed = True
                    errors.append(f"DAT extraction failed: {exc}")
                    warnings.append(f"DAT extraction failed: {exc}")
            elif extract_results and frd_path:
                try:
                    # This run's own FRD, so the record can name it. Without
                    # `run_id` here the auto-extraction path wrote the staged
                    # temp path into `metrics_source` — the very defect fixed
                    # for `cae.extract_solver_results`, still live on the path
                    # that runs by default.
                    ext_result = aieng_bridge.extract_frd_solver_results(
                        str(package_path),
                        str(frd_path),
                        aieng_root=active_settings.aieng_root,
                        load_case_id=load_case_id,
                        software=solver,
                        overwrite=overwrite or frd_in_package,
                        # ...and only when the package member IS this run's FRD.
                        # If the write was refused (overwrite=False over an
                        # existing result), that member is the PREVIOUS run's
                        # file, and naming it would point the record at an
                        # artifact these metrics did not come from.
                        run_id=run_id if frd_in_package and deck_saved and run_saved else None,
                    )
                    extracted_metrics = ext_result.get("metrics")
                    changed_artifacts.extend(ext_result.get("artifacts", []))
                except Exception as exc:
                    extraction_failed = True
                    errors.append(f"FRD extraction failed: {exc}")
                    warnings.append(f"FRD extraction failed: {exc}")

            # Auto-import solver evidence (.dat) if solver succeeded and file exists
            auto_import_result: dict[str, Any] | None = None
            if auto_import_evidence and solved and dat_path is not None:
                if not dat_in_package:
                    message = f"Cannot import evidence: {dat_member} was not saved for this run."
                    warnings.append(message)
                    auto_import_result = {"status": "error", "message": message}
                else:
                    # Ensure evidence scaffold exists before importing
                    try:
                        with _zipfile.ZipFile(package_path, "r") as zf:
                            has_scaffold = "results/evidence_index.json" in zf.namelist()
                    except Exception:
                        log_exception(
                            LOGGER,
                            "Failed to probe existing solver evidence scaffold in package.",
                            subsystem="app_factory.cae_solver.scaffold_probe",
                            context={"project_id": project_id, "run_id": run_id},
                        )
                        has_scaffold = False
                    if not has_scaffold:
                        try:
                            aieng_bridge.write_evidence_scaffold(
                                package_path,
                                aieng_root=active_settings.aieng_root,
                                overwrite=False,
                                include_claim_map=True,
                            )
                        except Exception as exc:
                            warnings.append(f"Auto-scaffold for evidence import failed: {exc}")
                    try:
                        import_result = aieng_bridge.import_solver_evidence(
                            package_path,
                            dat_path,
                            aieng_root=active_settings.aieng_root,
                            artifact_path=dat_member,
                            result_format="calculix_dat",
                            producer_tool="calculix",
                            claim_support=["claim_solver_result_001"],
                        )
                        auto_import_result = {
                            "status": "ok",
                            "evidence_id": import_result.get("evidence_id"),
                            "artifacts": import_result.get("artifacts", []),
                        }
                        changed_artifacts.extend(import_result.get("artifacts", []))
                    except Exception as exc:
                        warnings.append(f"Auto-import of solver evidence failed: {exc}")
                        auto_import_result = {"status": "error", "message": str(exc)}

            # Refresh summaries if requested
            refreshed_summaries: list[str] = []
            if refresh_summary and solved:
                try:
                    aieng_bridge.refresh_cae_result_summary(
                        str(package_path),
                        aieng_root=active_settings.aieng_root,
                        overwrite=True,
                    )
                    refreshed_summaries.append("result_summary")
                except Exception as exc:
                    warnings.append(f"CAE result summary refresh failed: {exc}")

                try:
                    aieng_bridge.refresh_preprocessing_summary(
                        str(package_path),
                        aieng_root=active_settings.aieng_root,
                        overwrite=True,
                    )
                    refreshed_summaries.append("preprocessing_summary")
                except Exception as exc:
                    warnings.append(f"Preprocessing summary refresh failed: {exc}")

            # Clear geometry-edit stale state when solver run succeeds — fresh
            # results now exist for the current geometry.
            if solved:
                try:
                    _record_solver_validation_in_package(package_path, run_id=run_id)
                except Exception as _exc:
                    warnings.append(f"Could not update revalidation status: {_exc}")
                else:
                    if refresh_summary and run_saved and not extraction_failed:
                        try:
                            paths = aieng_bridge.refresh_solver_handoff(
                                package_path, aieng_root=active_settings.aieng_root,
                            )
                            changed_artifacts.extend(
                                {"path": path, "kind": _Path(path).stem, "role": "generated_handoff"}
                                for path in paths
                            )
                        except Exception as exc:
                            warnings.append(f"Package handoff refresh failed: {exc}")

                try:
                    _rev = _read_revalidation_status(package_path) or {}
                    _artifact_paths = _audit_artifact_paths(changed_artifacts)
                    _solver_artifacts = _artifact_paths + [REVALIDATION_STATUS_PATH]
                    _evidence = [
                        p for p in _artifact_paths
                        if p.endswith("solver_run.json") or p.endswith(".frd")
                    ]
                    _append_audit_event_to_package(
                        package_path,
                        _build_audit_event(
                            tool="cae.run_solver",
                            event_type="solver_run_completed",
                            status="completed",
                            artifacts_written=_solver_artifacts,
                            evidence_created=_evidence,
                            state_changes={
                                "requires_revalidation": False,
                                "last_validated_geometry_revision": _rev.get(
                                    "last_validated_geometry_revision"
                                ),
                                "current_geometry_revision": _rev.get("current_geometry_revision"),
                            },
                            geometry_revision=_rev.get("current_geometry_revision"),
                            revalidation_status="fresh",
                        ),
                    )
                except Exception as _exc:
                    warnings.append(f"Could not write audit event: {_exc}")

            # Always emit a solver-run audit event. On failure it carries the
            # diagnosis so the package timeline / activity stream stays honest.
            if not solved:
                try:
                    _rev = _read_revalidation_status(package_path) or {}
                    _append_audit_event_to_package(
                        package_path,
                        _build_audit_event(
                            tool="cae.run_solver",
                            event_type="solver_run_failed",
                            status="failed",
                            artifacts_written=_audit_artifact_paths(changed_artifacts),
                            evidence_created=[],
                            state_changes={
                                "requires_revalidation": _rev.get("requires_revalidation", True),
                                "last_validated_geometry_revision": _rev.get(
                                    "last_validated_geometry_revision"
                                ),
                                "current_geometry_revision": _rev.get("current_geometry_revision"),
                                "errors": errors,
                                "diagnosis": diagnosis,
                            },
                            geometry_revision=_rev.get("current_geometry_revision"),
                            revalidation_status="stale" if _rev.get("requires_revalidation") else "fresh",
                        ),
                    )
                except Exception as _exc:
                    warnings.append(f"Could not write failure audit event: {_exc}")

            result: dict[str, Any] = {
                "ok": True,
                "tool": "cae.run_solver",
                "status": "completed" if solved and not extraction_failed else "failed",
                "solver_execution_performed": True,
                "return_code": return_code,
                "project_id": project_id,
                "run_id": run_id,
                "changed_artifacts": changed_artifacts,
                "warnings": warnings,
                "errors": errors,
                "diagnosis": diagnosis,
            }
            if timed_out:
                result["timed_out"] = True
            if solver_subprocess_error:
                result["code"] = "solver_subprocess_error"
                result["message"] = solver_subprocess_error
            if extracted_metrics is not None:
                result["extracted_metrics"] = extracted_metrics
            if analysis_type == "static":
                result["force_balance"] = (extracted_metrics or {}).get("force_balance", {"status": "unknown"})
            if refreshed_summaries:
                result["refreshed_summaries"] = refreshed_summaries
            if auto_import_result is not None:
                result["auto_import"] = auto_import_result
            return _with_run_solver_receipt(result)

        finally:
            try:
                shutil.rmtree(temp_dir, ignore_errors=True)
            except Exception:
                log_exception(
                    LOGGER,
                    "Failed to clean temporary solver run directory.",
                    subsystem="app_factory.cae_solver.cleanup_tempdir",
                    context={"run_id": run_id},
                )

    def _tool_cae_generate_mesh(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from pathlib import Path as _Path
        from .. import simulation_runner

        package_path_str: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        mesh_size_raw = inp.get("mesh_size_mm", inp.get("meshSizeMm"))

        if not package_path_str and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path_str = str(pkg)

        if not package_path_str:
            return {
                "ok": False,
                "tool": "cae.generate_mesh",
                "status": "error",
                "code": "missing_package_path",
                "message": "No package path provided and no project_id could be resolved.",
            }

        package_path = _Path(package_path_str)
        if not package_path.exists():
            return {
                "ok": False,
                "tool": "cae.generate_mesh",
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path_str}",
            }

        mesh_size_mm: float | None = None
        if mesh_size_raw is not None:
            try:
                mesh_size_mm = float(mesh_size_raw)
            except (TypeError, ValueError):
                return {
                    "ok": False,
                    "tool": "cae.generate_mesh",
                    "status": "error",
                    "code": "bad_input",
                    "message": f"mesh_size_mm must be a number, got {mesh_size_raw!r}.",
                }

        order_raw = inp.get("element_order", inp.get("elementOrder"))
        element_order = simulation_runner.DEFAULT_ELEMENT_ORDER
        if order_raw is not None:
            if isinstance(order_raw, bool) or order_raw not in (1, 2, "1", "2"):
                return {
                    "ok": False,
                    "tool": "cae.generate_mesh",
                    "status": "error",
                    "code": "bad_input",
                    "message": f"element_order must be 1 or 2, got {order_raw!r}.",
                }
            element_order = int(order_raw)

        options = {}
        if inp.get("strict_jacobian", False) is not False:
            options["strict_jacobian"] = inp["strict_jacobian"]
        if "refine_area_mismatches" in inp:
            token = inp["refine_area_mismatches"]
            if (not isinstance(token, str) or not token or type(mesh_size_raw) not in (int, float)
                    or type(order_raw) is not int):
                return {"ok": False, "tool": "cae.generate_mesh", "status": "error", "code": "bad_input",
                        "message": "Pass the current input_hash, numeric mesh_size_mm and integer element_order."}
            options["refine_area_mismatches"] = token
        result = simulation_runner.generate_mesh_for_package(
            package_path, mesh_size_mm=mesh_size_mm, element_order=element_order, **options
        )
        status = result.get("status")
        ok = status == "success"
        artifacts = [
            {"path": p, "kind": "fe_mesh", "role": "calculix_mesh"}
            for p in result.get("written_artifacts", [])
        ]
        response = {
            "ok": ok,
            "tool": "cae.generate_mesh",
            "status": "completed" if ok else status,
            "package_path": str(package_path),
            "node_count": result.get("node_count"),
            "element_count": result.get("element_count"),
            "element_type": result.get("element_type"),
            "element_order": element_order,
            **({"area_refinement": result["area_refinement"]} if "area_refinement" in result else {}),
            **({"limitation": _LINEAR_LIMIT} if element_order == 1 else {}),
            **({"jacobian": result["jacobian"]} if "jacobian" in result else {}),
            "target_size_mm": result.get("target_size_mm"),
            "quality_verdict": result.get("quality_verdict"),
            "quality": result.get("quality"),
            # Element quality says nothing about whether a BENDING stress from
            # this mesh can be trusted; `accuracy` is the block that does.
            "accuracy": result.get("accuracy"),
            "code": result.get("code"),
            "message": result.get("message"),
            "missing_tools": result.get("missing_tools"),
            "artifacts": artifacts,
        }
        size = result.get("target_size_mm") or mesh_size_mm
        if (not options and not ok and result.get("code") in ("empty_mesh", "inverted_elements")
                and isinstance(size, (int, float)) and math.isfinite(size) and size / 2 > 0):
            linear = result["code"] == "inverted_elements" and element_order == 2
            reason = (
                "If only checking repeatability and an order change is approved, linear tetrahedra "
                "avoid curved midside folds. " + _LINEAR_LIMIT
                if linear else "Refine only if features look under-resolved and cost permits."
            )
            response["recovery"] = {
                "reason": result["code"],
                "attempted": {"mesh_size_mm": size, "element_order": element_order},
                "tool": "cae.generate_mesh",
                "adjustment": {"mesh_size_mm": size if linear else size / 2,
                               "element_order": 1 if linear else element_order},
                "guidance": (
                    f"{reason} Justify the adjustment and try cae.generate_mesh once within budget, "
                    "not another pipeline run. If already adjusted or any check fails, stop; "
                    "never use an older mesh. Use the same size and order on both revisions, "
                    "rechecking the baseline if needed. Require positive Jacobians and ok/warning "
                    "quality. Reuse directly with cae.generate_solver_input under a fresh run_id. "
                    "Before cae.run_solver require mesh_validation matching the requested size, order, "
                    "element type and verified connectivity. Report accuracy limitations."
                ),
                "constraints": _RECOVERY_CONSTRAINTS,
            }
        return response

    def _tool_cae_mesh_diagnostics(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from pathlib import Path as _Path
        from .. import simulation_runner

        package_path_str: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")

        if not package_path_str and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path_str = str(pkg)

        if not package_path_str:
            return {
                "ok": False,
                "tool": "cae.mesh_diagnostics",
                "status": "error",
                "code": "missing_package_path",
                "message": "Pass project_id for the active project or package_path/packagePath.",
                "claim_advancement": "none",
            }

        package_path = _Path(package_path_str)
        if not package_path.exists():
            return {
                "ok": False,
                "tool": "cae.mesh_diagnostics",
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path_str}",
                "package_path": str(package_path),
                "claim_advancement": "none",
            }

        if "run_id" in inp:
            diagnostics = simulation_runner.get_run_mesh_diagnostics(package_path, inp["run_id"])
        else:
            diagnostics = simulation_runner.get_mesh_quality_diagnostics(package_path)
        available = bool(diagnostics.get("available"))
        overall = diagnostics.get("overall_verdict") or diagnostics.get("verdict")
        status = "ok" if available else "missing_mesh"
        if overall == "fail":
            status = "fail"
        elif overall == "warning":
            status = "warning"
        elif overall == "unknown" and available:
            status = "unknown"

        return {
            "ok": available and overall != "fail",
            "tool": "cae.mesh_diagnostics",
            "status": status,
            "project_id": project_id,
            "package_path": str(package_path),
            "claim_advancement": "none",
            **diagnostics,
        }

    def _tool_cae_write_mesh_handoff(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import aieng_bridge
        from pathlib import Path as _Path

        package_path_str: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        overwrite: bool = bool(inp.get("overwrite", False))
        handoff_id: str = inp.get("handoffId") or inp.get("handoff_id") or "mesh_handoff_001"

        if not package_path_str and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path_str = str(pkg)

        if not package_path_str:
            return {
                "ok": False,
                "tool": "cae.write_mesh_handoff",
                "status": "error",
                "code": "missing_package_path",
                "message": "No package path provided and no project_id could be resolved.",
            }

        package_path = _Path(package_path_str)
        if not package_path.exists():
            return {
                "ok": False,
                "tool": "cae.write_mesh_handoff",
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path_str}",
            }

        try:
            result = aieng_bridge.write_mesh_handoff(
                package_path,
                aieng_root=active_settings.aieng_root,
                overwrite=overwrite,
                handoff_id=handoff_id,
            )
        except FileNotFoundError as exc:
            return {
                "ok": False,
                "tool": "cae.write_mesh_handoff",
                "status": "error",
                "code": "topology_missing",
                "message": str(exc),
            }
        except RuntimeError as exc:
            return {
                "ok": False,
                "tool": "cae.write_mesh_handoff",
                "status": "error",
                "code": "handoff_write_failed",
                "message": str(exc),
            }

        return {
            "ok": True,
            "tool": "cae.write_mesh_handoff",
            "status": "completed",
            "package_path": str(package_path),
            "handoff_id": handoff_id,
            "artifacts": result.get("artifacts", []),
        }

    def _tool_cae_import_solver_evidence(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import aieng_bridge
        from pathlib import Path as _Path
        import zipfile as _zipfile

        package_path_str: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        result_file: str | None = inp.get("resultFile") or inp.get("result_file")
        result_format: str = inp.get("resultFormat") or inp.get("result_format") or "calculix_dat"
        producer_tool: str = inp.get("producerTool") or inp.get("producer_tool") or "calculix"
        claim_support: list[str] = inp.get("claimSupport") or inp.get("claim_support") or ["claim_solver_result_001"]
        verification_status: str = inp.get("verificationStatus") or inp.get("verification_status") or "unverified"
        evidence_id: str | None = inp.get("evidenceId") or inp.get("evidence_id")
        auto_scaffold: bool = bool(inp.get("autoScaffold", inp.get("auto_scaffold", True)))

        if not package_path_str and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path_str = str(pkg)

        if not package_path_str:
            return {
                "ok": False,
                "tool": "cae.import_solver_evidence",
                "status": "error",
                "code": "missing_package_path",
                "message": "No package path provided and no project_id could be resolved.",
            }

        package_path = _Path(package_path_str)
        if not package_path.exists():
            return {
                "ok": False,
                "tool": "cae.import_solver_evidence",
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path_str}",
            }

        if not result_file:
            return {
                "ok": False,
                "tool": "cae.import_solver_evidence",
                "status": "error",
                "code": "missing_result_file",
                "message": "No result file provided. Pass resultFile.",
            }

        result_path = _Path(result_file)
        if not result_path.exists():
            return {
                "ok": False,
                "tool": "cae.import_solver_evidence",
                "status": "error",
                "code": "result_file_not_found",
                "message": f"Result file not found: {result_file}",
            }

        # Check if evidence scaffold is present; auto-create if requested
        scaffold_created = False
        if auto_scaffold:
            try:
                with _zipfile.ZipFile(package_path, "r") as zf:
                    has_scaffold = "results/evidence_index.json" in zf.namelist()
            except Exception:
                log_exception(
                    LOGGER,
                    "Failed to probe solver evidence scaffold before import.",
                    subsystem="app_factory.import_solver_evidence.scaffold_probe",
                    context={"project_id": project_id, "package_path": package_path},
                )
                has_scaffold = False
            if not has_scaffold:
                try:
                    aieng_bridge.write_evidence_scaffold(
                        package_path,
                        aieng_root=active_settings.aieng_root,
                        overwrite=False,
                        include_claim_map=True,
                    )
                    scaffold_created = True
                except Exception:
                    log_exception(
                        LOGGER,
                        "Failed to create solver evidence scaffold before import.",
                        subsystem="app_factory.import_solver_evidence.scaffold_create",
                        context={"project_id": project_id, "package_path": package_path},
                    )

        try:
            result = aieng_bridge.import_solver_evidence(
                package_path,
                result_path,
                aieng_root=active_settings.aieng_root,
                result_format=result_format,
                producer_tool=producer_tool,
                claim_support=claim_support,
                verification_status=verification_status,
                evidence_id=evidence_id,
            )
        except (FileNotFoundError, ValueError) as exc:
            return {
                "ok": False,
                "tool": "cae.import_solver_evidence",
                "status": "error",
                "code": "import_validation_failed",
                "message": str(exc),
            }
        except RuntimeError as exc:
            return {
                "ok": False,
                "tool": "cae.import_solver_evidence",
                "status": "error",
                "code": "import_failed",
                "message": str(exc),
            }

        out = {
            "ok": True,
            "tool": "cae.import_solver_evidence",
            "status": "completed",
            "package_path": str(package_path),
            "evidence_id": result.get("evidence_id"),
            "artifacts": result.get("artifacts", []),
            "summary": result.get("summary", {}),
        }
        if scaffold_created:
            out["scaffold_created"] = True
            out.setdefault("warnings", []).append(
                "Evidence scaffold was auto-created because results/evidence_index.json was missing. "
                "No claim status was advanced."
            )
        return out


    from ..runtime_tool_schemas import get_schema as _schema

    # ── agent onboarding tools ────────────────────────────────────────────────

    def _tool_cae_map_results(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Map CAE results back to topology entities / object_registry / source_ir_node;
        write analysis/cae_result_map.json. Read-only analysis (no solver)."""
        from aieng.converters.cae_result_map import write_cae_result_map
        from ..project_io import get_project, resolve_project_path

        pid = str(inp.get("project_id") or "").strip()
        if not pid:
            return {"status": "error", "code": "bad_input", "message": "project_id is required"}
        project = get_project(active_settings, pid)
        pkg = resolve_project_path(active_settings, pid, project.get("aieng_file"))
        if pkg is None or not pkg.exists():
            return {"status": "error", "code": "no_package", "message": ".aieng package not found"}
        try:
            result_map = write_cae_result_map(pkg)
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "code": "map_failed", "message": f"{type(exc).__name__}: {exc}"}
        return {"status": "ok", "tool": "cae.map_results", "cae_result_map": result_map}

    from ..cae_recipe import register_recipe_tools

    register_recipe_tools(rt, active_settings, _tool_cae_setup_static)

    rt.register_tool(
        "cae.map_results",
        _tool_cae_map_results,
        description=(
            "Map stress/displacement clusters and extrema to topology, registry and source_ir_node in "
            "analysis/cae_result_map.json. Reports gaps without solving."
        ),
        input_schema=_schema("cae.map_results"),
    )

    def _tool_cae_setup_static_or_file(inp: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        """``from_file`` supplies what the call leaves out; anything unclear in it stores nothing."""
        source = inp.get("from_file")
        if source in (None, ""):
            return _tool_cae_setup_static(inp, ctx)
        from pathlib import Path as _Path

        from ..analysis_import import AnalysisImportError, read_analysis

        package = inp.get("packagePath") or inp.get("package_path")
        if not package and (project_id := inp.get("project_id")):
            package = resolve_project_path(
                active_settings, project_id, get_project(active_settings, project_id).get("aieng_file"))
        if not package or not _Path(package).is_file():
            return {"status": "error", "code": "package_not_found",
                    "message": "The project has no geometry yet. Import the part first."}
        try:
            read = read_analysis(_Path(package), _Path(str(source)), inp.get("file_case"))
        except AnalysisImportError as exc:
            return {"status": "error", "code": "analysis_file_not_read", "message": str(exc)}
        setup = read.pop("setup")
        if read["not_read"] and inp.get("accept_not_read") != read["not_read"]:
            return {"status": "needs_user_input", "code": "analysis_file_partly_read", "from_file": read,
                    "read": setup,
                    "message": "Nothing was stored, because this part of the file has no counterpart here: "
                               + "; ".join(read["not_read"]) + ". Show it to the user. If they agree to go on without it or with a "
                               "substitute, call again with accept_not_read set to from_file.not_read. A material, "
                               "fix or load given there replaces the one in `read` as a whole."}
        given = {k: v for k, v in inp.items() if k not in ("from_file", "file_case", "accept_not_read") and v is not None}
        origin = _setup_origin.record(_Path(str(source)), read, inp.get("file_case"), given)
        return {**_tool_cae_setup_static({**setup, **given}, ctx, origin=origin), "from_file": read}

    rt.register_tool(
        "cae.author_load_case",
        _tool_cae_author_load_case,
        description=(
            "Before meshing record a named requirement using cae.setup_static terms. Unresolved faces "
            "block storage. Re-author same name to update. Supplied acceptance replaces case targets in "
            "task/design_targets.yaml. loaded_face_nodal_displacement limits absolute global nodal "
            "components per loaded face separately (no automatic verdict, older validators reject). "
            "Apply via cae.apply_load_case. No solve or compliance claim."
        ),
        input_schema=_schema("cae.author_load_case"),
    )

    rt.register_tool(
        "cae.apply_load_case",
        _tool_cae_apply_load_case,
        description=(
            "Write cae.setup_static setup from recorded requirement, returning face bindings and "
            "criteria. Name required for multiple cases."
        ),
        input_schema=_schema("cae.apply_load_case"),
    )

    rt.register_tool(
        "cae.setup_static",
        _tool_cae_setup_static_or_file,
        description=(
            "Write static, buckling or modal setup and inspect returned face bindings (type, area, normal, "
            "owner). Rejects ambiguity with candidates and refuses zero force. For frequencies use "
            "analysis_type modal, num_modes (default 10), material with density, fix and no load. No "
            "mesh, solve, limits or claim. To preserve limits including loaded_face_nodal_displacement "
            "use cae.author_load_case then cae.apply_load_case instead. For custom DOFs "
            "use cae.apply_setup_patch."
        ),
        input_schema=_schema("cae.setup_static"),
    )

    rt.register_tool(
        "cae.apply_setup_patch",
        _tool_cae_apply_setup_patch,
        description=(
            "Patch allowed linear_static setup paths only (no results or traversal). For transient "
            "strain set simulation/solver_settings.json analysis_type thermal_structural with "
            "reference_temperature (initial °C), "
            "thermal_cycle:{time_step_s:dt,temperatures_c:{NSET:[[0,initial],[seconds,degC],...]}}. "
            "Linear ramps, common end, knots on dt grid, ≤100 increments. Prescribe initial DOF 11 "
            "temperature per named set, others stay at reference. Include density_kg_m3, "
            "specific_heat_j_kg_k, thermal_conductivity_w_mk, thermal_expansion_per_k and elastic "
            "properties."
        ),
        input_schema=_schema("cae.apply_setup_patch"),
    )
    rt.register_tool(
        "cae.extract_solver_results",
        _tool_cae_extract_solver_results,
        description=(
            "Read-only point_query alone: {} lists readers; otherwise static displacement. "
            "Or project_id: save FRD displacement/von Mises peaks and signed global nodal extrema "
            "(mm, verified LOAD/temperature sets, not continuous bounds)."
        ),
        input_schema=_schema("cae.extract_solver_results"),
    )
    rt.register_tool(
        "cae.compare_runs",
        _tool_cae_compare_runs,
        description=(
            "Read-only before/after by FRD. Current means second selected run: check geometry_relation, "
            "active_geometry_revision and requires_revalidation. Without package runs project_id alone "
            "may compare untrusted multi-load recipe history (decision_markdown), never current "
            "validation. Prefer load_envelope for static loaded-face absolute Ux/Uy/Uz limits (mm), "
            "project_id only. redistribute_force_n predicts shares from two independent same-mesh runs. "
            "Set min_share_fraction only with explicit engineering guarantee per face, never infer. "
            "Predictions are not solves. Verified nodal breach fails. Pass needs whole-face bounds on "
            "every requested face, else insufficient_evidence. Report scope, gaps, exclusions, "
            "limitations and all adverse current results. No overall acceptance, safety or convergence "
            "implied. Check static_model deck, support/load/mesh bounds and estimated mesh_mass_g "
            "(N-mm-s). Compare force_balance applied_n, reactions and load_sets_n (XYZ N) to bounds or "
            "check load_sets_reason. uniform_face_loads_n indicates consistent CLOAD rows even at "
            "shared nodes, no CAD binding/source proof. load_set_displacements: signed nodal extrema "
            "per LOAD set (mm). recorded_target_element_size_mm is a target. geometry_link matched "
            "links STEP bytes to archived static/modal I/O. matching_snapshot can identify older STEP: "
            "check matches_current_step separately. Mesh hash recorded only. Unverified means "
            "incomplete, mismatch blocks comparison."
        ),
        input_schema=_schema("cae.compare_runs"),
        read_only=True,
    )
    rt.register_tool(
        "cae.extract_field_regions",
        _tool_cae_extract_field_regions,
        description=(
            "Write up to N high FRD stress/displacement clusters (centroid, peak, count) to "
            "results/field_regions.json."
        ),
        input_schema=_schema("cae.extract_field_regions"),
    )
    rt.register_tool(
        "cae.prepare_solver_run",
        _tool_cae_prepare_solver_run,
        read_only=True,
        description=(
            "Preflight before cae.run_solver: mesh, settings, case and deck presence plus "
            "recommended_next_calls. setup_description uses current geometry. references_reverified "
            "checks surface type and planar direction only, no area, position or deck freshness check. "
            "No solve."
        ),
        input_schema=_schema("cae.prepare_solver_run"),
    )
    rt.register_tool(
        "cae.generate_solver_input",
        _tool_cae_generate_solver_input,
        description=(
            "Generate linear static CalculiX deck preserving imported mesh or return missing_items. "
            "Retry identical failed input with retry_from_run_id and fresh run_id: verifies deck, "
            "geometry, mesh and setup without overwriting, copying results or solving. Call "
            "cae.prepare_solver_run before solve approval."
        ),
        input_schema=_schema("cae.generate_solver_input"),
    )
    rt.register_tool(
        "cae.run_solver",
        _tool_cae_run_solver,
        requires_approval=True,
        description=(
            "[APPROVAL REQUIRED] Always call cae.prepare_solver_run first. Runs external ccx on "
            "temporary deck with timeout, saves solver_run.json, solver_log.txt and result.frd in "
            "package. Protect results with overwrite=false (default true). Then call "
            "cae.extract_solver_results."
        ),
        input_schema=_schema("cae.run_solver"),
    )
    rt.register_tool(
        "cae.generate_mesh",
        _tool_cae_generate_mesh,
        description=(
            "Persist Gmsh STEP mesh and metadata to simulation/mesh/ for preview, quality and has_mesh. "
            "No BC/load binding, deck or solve."
        ),
        input_schema=_schema("cae.generate_mesh"),
    )
    rt.register_tool(
        "cae.mesh_diagnostics",
        _tool_cae_mesh_diagnostics,
        read_only=True,
        description=_schema("cae.mesh_diagnostics")["description"],
        input_schema=_schema("cae.mesh_diagnostics"),
    )
    rt.register_tool(
        "cae.write_mesh_handoff",
        _tool_cae_write_mesh_handoff,
        description=(
            "Write simulation/mesh_handoff_contract.json for external Gmsh from topology and "
            "setup.yaml. No meshing."
        ),
        input_schema=_schema("cae.write_mesh_handoff"),
    )
    rt.register_tool(
        "cae.import_solver_evidence",
        _tool_cae_import_solver_evidence,
        description=(
            "Append numeric external solver observations to results/evidence_index.json without "
            "advancing claims."
        ),
        input_schema=_schema("cae.import_solver_evidence"),
    )

    def _compact_phases(phase_results: dict[str, Any]) -> dict[str, Any]:
        """Each stage's verdict and warnings, without its full payload."""
        keep = ("ok", "status", "code", "message", "warnings", "element_count", "rebound_from_selector",
                "mesh_validation")
        return {
            phase: {k: v for k, v in out.items() if k in keep and v not in (None, [], {}, "")}
            for phase, out in phase_results.items()
            if isinstance(out, dict)
        }

    def _highest_cluster(regions: Any) -> dict[str, Any]:
        clusters = regions.get("clusters") if isinstance(regions, dict) else None
        return max((c for c in clusters or [] if isinstance(c, dict)),
                   key=lambda c: (c.get("magnitude") or {}).get("value") or 0.0, default={})

    def _stress_change_warning(before: dict[str, Any], after: dict[str, Any], size: float | None) -> str | None:
        """Why the before/after of two stress peaks may not show the edit's effect."""
        places = [cluster.get("peak_location") for cluster in (before, after)]
        moved = math.dist(*([p[axis] for axis in "xyz"] for p in places)) if all(places) else None
        apart = moved is not None and size is not None and moved > size
        singular = (after.get("peak_singularity") or {}).get("singular") is True
        return " ".join(filter(None, (
            f"The two stress peaks are {moved:.3g} mm apart, so the change in max_von_mises_stress compares "
            "two places." if apart else "",
            "The new stress peak lies beside a sharp concave edge or a fixed face, where the mesh alone can "
            "change it by several percent. A small change there does not show the effect of the edit."
            if singular else "",
        ))) or None

    def _pipeline_findings(
        package_path: Path, project_id: str, run_id: str,
        solver_result: dict[str, Any], invoke: Any,
    ) -> dict[str, Any]:
        """Metrics, mesh accuracy, acceptance verdict and the change since the last run."""
        import zipfile as _zipfile

        from .. import target_comparison as _targets
        from ..simulation_runner import _FOLDED_MESSAGE

        findings: dict[str, Any] = {}
        # What was actually solved, in engineering words, beside the numbers it
        # produced: a model that runs and converges can still solve the wrong
        # physics (arXiv 2605.09360), and the boundary conditions are where
        # agent-built simulations most often go wrong. Read it back here, not
        # in a separate preflight call the one-call loop no longer makes.
        try:
            findings["setup"] = _describe_cae_setup(package_path)
        except Exception:  # noqa: BLE001 - a description must never fail a completed run
            pass
        if "force_balance" in solver_result:
            findings["force_balance"] = solver_result["force_balance"]
        extracted = solver_result.get("extracted_metrics") or {}
        for key in ("load_set_displacements", "boundary_set_displacements", "thermal_cycle"):
            if samples := extracted.get(key):
                findings[key] = samples
        cases = extracted.get("load_cases") or []
        findings["metrics"] = {
            case.get("id"): {
                name: {"value": m.get("value"), "unit": m.get("unit"),
                       **{k: m[k] for k in ("highest_tension_mpa", "highest_compression_mpa") if k in m}}
                for name, m in (case.get("metrics") or {}).items() if isinstance(m, dict)
            }
            for case in cases if isinstance(case, dict)
        }
        from aieng.cae_run_comparison import _active_geometry, _order_results, list_runs

        baseline = None
        try:
            with _zipfile.ZipFile(package_path) as zf:
                names = zf.namelist()
                if "simulation/mesh/mesh_metadata.json" in names:
                    meta = json.loads(zf.read("simulation/mesh/mesh_metadata.json"))
                    accuracy = meta.get("accuracy") or {}
                    findings["mesh"] = {
                        "element_count": meta.get("element_count"),
                        "target_size_mm": meta.get("target_size_mm"),
                        "size_basis": meta.get("size_basis"),
                        "accuracy_band": accuracy.get("band"),
                        "accuracy_reason": accuracy.get("reason"),
                    }
                    jacobian = (meta.get("quality") or {}).get("jacobian") or {}
                    if retry := jacobian.get("fold_retry"):
                        findings["mesh"]["refined_near_folds"] = {
                            "places": retry["refined_places"], "min_size_mm": round(retry["min_size_mm"], 4)}
                    if jacobian.get("inverted_element_count"):
                        findings["mesh"]["folded_elements"] = {
                            "count": jacobian["inverted_element_count"],
                            "locations_mm": jacobian["solver_points"]["folded_locations_mm"][:10],
                            "message": _FOLDED_MESSAGE,
                        }
                active, _, validator = _active_geometry(zf)
            runs = {run["run_id"]: run for run in list_runs(package_path)}
            # A frequency and a stress have no before and after: compare with the last run of this type.
            analysis = runs.pop(run_id, {}).get("analysis_type")
            previous = [
                run for run in runs.values()
                if run["solver_executed"] and run["frd_member"]
                and (analysis is None or run["analysis_type"] in (analysis, None))
            ]
            if previous:
                _order_results(previous, active, validator)
                baseline = previous[-1]["run_id"]
        except Exception:  # noqa: BLE001 - findings are best-effort; the run itself succeeded
            pass
        if baseline:
            comparison = invoke("cae.compare_runs", {
                "project_id": project_id, "baseline_run": baseline, "current_run": run_id,
            })
            if isinstance(comparison, dict) and comparison.get("status") == "ok":
                findings["change_since_previous_run"] = {
                    "baseline_run": baseline,
                    "geometry_changed": comparison.get("geometry_changed"),
                    "binding_count_changed": comparison.get("binding_count_changed"),
                    "changes": [
                        {k: row.get(k) for k in ("metric", "load_case_id", "before", "after", "unit", "percent_change")}
                        for row in comparison.get("comparison") or []
                    ],
                    "warnings": comparison.get("warnings") or [],
                }
        for case in findings["metrics"].values():
            factors = (case.get("buckling_factors") or {}).get("value")
            if factors and max(factors) <= 0:
                findings["buckling_note"] = (
                    f"None of the {len(factors)} computed modes buckles under the load as applied; negative factors "
                    "belong to the reversed load. Check the load direction before quoting a factor.")
        # Whether the peak stress is a number at all. Without the workbench, agents
        # found the bracket's peak was a singularity with a three-mesh study; with
        # it they ran none and quoted it with a hedge. The geometry says so at no
        # solve cost.
        has_stress = any("max_von_mises_stress" in m for m in findings["metrics"].values())
        if has_stress:
            previous: Any = None
            if baseline:
                # The baseline's regions stay in the package until this run's replace them.
                try:
                    with _zipfile.ZipFile(package_path) as zf:
                        stored = json.loads(zf.read("results/field_regions.json"))
                    if (stored["field"], stored["source_frd"]) == (
                            "stress", f"simulation/runs/{baseline}/outputs/result.frd"):
                        previous = stored
                except (KeyError, TypeError, ValueError):
                    pass
            regions = invoke("cae.extract_field_regions", {
                "project_id": project_id, "field": "stress", "overwrite": True,
                "frd_path": f"simulation/runs/{run_id}/outputs/result.frd",
            })
            top = _highest_cluster(regions)
            if top.get("peak_singularity"):
                findings["stress_peak"] = {"value_mpa": (top.get("magnitude") or {}).get("value"),
                                           **top["peak_singularity"]}
            if change := findings.get("change_since_previous_run"):
                size = (findings.get("mesh") or {}).get("target_size_mm")
                if warning := _stress_change_warning(_highest_cluster(previous), top, size):
                    change["warnings"] = [*change["warnings"], warning]
            from ..engineering_report import yield_margin

            # A 276 MPa alloy at 5839 MPa came back as an ordinary result.
            if margin := yield_margin(Path(package_path)):
                findings["yield_check"] = margin = {**margin, "ratio": round(margin["ratio"], 4)}
                if margin["ratio"] < 1:
                    margin["note"] = (
                        "The peak stress is above yield. This linear analysis has no plasticity, so stresses above "
                        "yield are not real values." + (
                            " The peak may be a singularity: read the stress away from it before concluding that the part yields."
                            if (findings.get("stress_peak") or {}).get("singular") else " The part yields there."))
        # Whether the displacement is small enough for this LINEAR analysis to
        # describe: a 1 mm sheet deflecting 19x its thickness came back as an
        # ordinary result. Read from the package by the same reader the
        # credibility stamps use, so the response and the report agree.
        try:
            import zipfile as _zipfile

            from aieng.cae_result_summary import (
                large_deformation_qualification,
                read_large_deformation,
            )

            with _zipfile.ZipFile(package_path) as zf:
                deformation = read_large_deformation(zf)
        except Exception:  # noqa: BLE001 - an unreadable package already failed earlier stages
            deformation = None
        if deformation is not None:
            findings["large_deformation"] = deformation
            qualification = large_deformation_qualification(deformation)
            if qualification:
                findings["large_deformation"]["qualification"] = qualification[0].upper() + qualification[1:] + "."
        verdict = _targets.acceptance_verdict(active_settings, project_id, package_path)
        if verdict:
            findings["acceptance_verdict"] = verdict
        return findings

    @reuse_parsed_files()
    def _tool_cae_run_simulation_pipeline(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Run the full CAE pipeline from setup to results.

        Chains AI preprocessing (optional), mesh generation, solver-input generation,
        CalculiX execution, result extraction, and summary refresh in one call. The
        whole pipeline is approval-gated because it runs the external solver.

        Sub-tools are invoked through the runtime registry so the pipeline is
        testable by monkeypatching ``runtime.invoke_tool`` and so each stage's
        existing error handling is reused unchanged.
        """
        from .. import runtime as _rt

        project_id = str(inp.get("project_id") or "").strip()
        if not project_id:
            return {
                "status": "error",
                "code": "missing_project_id",
                "message": "project_id is required.",
                "tool": "cae.run_simulation_pipeline",
            }

        if "element_order" in inp or "elementOrder" in inp:
            return {
                "status": "error", "ok": False, "code": "bad_input",
                "tool": "cae.run_simulation_pipeline",
                "message": "Set element_order on cae.generate_mesh, then reuse the checked mesh "
                           "with cae.generate_solver_input. The pipeline does not accept an order override.",
            }
        requested_run_id: str | None = inp.get("runId") or inp.get("run_id")
        load_case_id: str = inp.get("loadCaseId") or inp.get("load_case_id") or "load_case_001"
        task_description = str(inp.get("task_description") or "").strip()
        mesh_size_raw = inp.get("mesh_size_mm", inp.get("meshSizeMm"))
        timeout_seconds: int = int(inp.get("timeout_seconds", inp.get("timeoutSeconds", 180)))
        # Never destroy an earlier result by default. This was True with a fixed
        # "pipeline_run_001", so solving again after an edit overwrote the
        # baseline that cae.compare_runs needs — the one-call path silently did
        # what the step-by-step path refuses.
        overwrite: bool = bool(inp.get("overwrite", False))

        # Resolve package path once.
        proj = get_project(active_settings, project_id)
        package_path = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
        if package_path is None or not package_path.exists():
            return {
                "status": "error",
                "code": "package_not_found",
                "message": f"Project {project_id} has no .aieng package.",
                "tool": "cae.run_simulation_pipeline",
            }

        if requested_run_id:
            run_id = str(requested_run_id)
        else:
            # Each pipeline call is a new run, named like every other run
            # (run_NNN), so a re-solve after an edit never touches the baseline.
            import zipfile as _zipfile

            with _zipfile.ZipFile(package_path) as _zf:
                run_id = next_run_id(set(_zf.namelist()))

        phase_results: dict[str, Any] = {}

        def _invoke(tool: str, payload: dict[str, Any]) -> Any:
            return _rt.invoke_tool(tool, payload)

        # Optional AI preprocessing: derives setup.yaml + cae_mapping.json from geometry.
        if task_description:
            preprocess_inp = {
                "project_id": project_id,
                "task_description": task_description,
                "write_files": True,
                "write_brep_graph": True,
                "use_brep_graph": True,
            }
            material_hint = str(inp.get("material_hint") or "").strip()
            mesh_hint = str(inp.get("mesh_hint") or "").strip()
            if material_hint:
                preprocess_inp["material_hint"] = material_hint
            if mesh_hint:
                preprocess_inp["mesh_hint"] = mesh_hint
            try:
                preprocess_result = _invoke("ai_preprocessing.run_ai_preprocessing", preprocess_inp)
                preprocess_ok = bool(preprocess_result.get("status") == "ok")
                phase_results["ai_preprocessing"] = {
                    "ok": preprocess_ok,
                    "code": preprocess_result.get("code"),
                    "message": preprocess_result.get("message"),
                    "written_artifacts": preprocess_result.get("written_artifacts", []),
                    "warnings": preprocess_result.get("all_warnings", []),
                }
            except Exception as exc:  # noqa: BLE001
                return {
                    "status": "error",
                    "code": "preprocessing_failed",
                    "message": f"AI preprocessing failed: {type(exc).__name__}: {exc}",
                    "tool": "cae.run_simulation_pipeline",
                    "phase_results": phase_results,
                }
            if not preprocess_ok:
                # A structured error (e.g. missing LLM API key) must fail the
                # pipeline here with its root cause — continuing would die at
                # deck generation with a misleading "missing setup" message.
                root_cause = preprocess_result.get("message") or "AI preprocessing failed."
                return {
                    "status": "error",
                    "code": "preprocessing_failed",
                    "message": (
                        f"AI preprocessing failed: {root_cause} "
                        "Fallback: write the setup explicitly with cae.apply_setup_patch "
                        "(materials, boundary conditions, loads, cae_mapping, setup.yaml), "
                        "then re-run the pipeline without task_description."
                    ),
                    "tool": "cae.run_simulation_pipeline",
                    "phase_results": phase_results,
                }

        # Check whether a mesh already exists and whether the caller wants to override it.
        import zipfile as _zipfile

        # Re-mesh whenever the existing mesh cannot be the right one: none yet,
        # or built for an earlier geometry revision. The caller should not have
        # to know — after cad.edit_parameter the next pipeline call is simply
        # correct, instead of being refused as stale_mesh at deck generation.
        mesh_required = mesh_size_raw is not None
        mesh_reason = "mesh_size_mm given" if mesh_required else None
        previous_mesh_size: float | None = None
        previous_order = None
        names: set[str] = set()
        try:
            with _zipfile.ZipFile(package_path, "r") as zf:
                names = set(zf.namelist())
                if "simulation/mesh/mesh.inp" not in names:
                    mesh_required, mesh_reason = True, mesh_reason or "no mesh yet"
                elif "simulation/mesh/mesh_metadata.json" in names:
                    meta = json.loads(zf.read("simulation/mesh/mesh_metadata.json"))
                    previous_mesh_size = meta.get("target_size_mm")
                    previous_order = meta.get("element_order")
        except Exception:
            mesh_required, mesh_reason = True, "existing mesh unreadable"
        if not mesh_required and _stale_mesh_revisions(package_path) is not None:
            mesh_required, mesh_reason = True, "mesh predates the current geometry"

        # Meshing takes most of the wait and cannot help an analysis nobody has
        # set up. Only a package with no setup at all is refused here; the deck
        # generator still judges a partial one.
        if names and mesh_required and not task_description and not any(
            name == "simulation/setup.yaml"
            or name.startswith(("simulation/cae_imports/parsed_", "simulation/load_cases/"))
            for name in names
        ):
            return {
                "status": "error",
                "code": "missing_setup",
                "message": "Nothing is set up to analyse: no material, support or load is recorded. "
                           "Run cae.setup_static first; nothing was meshed.",
                "tool": "cae.run_simulation_pipeline",
                "phase_results": phase_results,
            }

        if mesh_required:
            mesh_inp: dict[str, Any] = {"project_id": project_id}
            if previous_order is not None:
                mesh_inp["element_order"] = previous_order
            if mesh_size_raw is None and isinstance(previous_mesh_size, (int, float)):
                mesh_inp["mesh_size_mm"] = float(previous_mesh_size)  # keep the chosen resolution
            if mesh_size_raw is not None:
                try:
                    mesh_inp["mesh_size_mm"] = float(mesh_size_raw)
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "code": "bad_input",
                        "message": f"mesh_size_mm must be a number, got {mesh_size_raw!r}.",
                        "tool": "cae.run_simulation_pipeline",
                        "phase_results": phase_results,
                    }
            mesh_result = _invoke("cae.generate_mesh", mesh_inp)
            phase_results["generate_mesh"] = mesh_result
            if not mesh_result.get("ok"):
                failure = {
                    "status": "error",
                    "code": "mesh_failed",
                    "message": mesh_result.get("message") or "Mesh generation failed.",
                    "tool": "cae.run_simulation_pipeline",
                    "phase_results": phase_results,
                }
                if "recovery" in mesh_result:
                    failure["recovery"] = mesh_result["recovery"]
                return failure

        # Generate the solver input deck.
        deck_result = _invoke(
            "cae.generate_solver_input",
            {"project_id": project_id, "run_id": run_id, "overwrite": overwrite},
        )
        phase_results["generate_solver_input"] = deck_result
        if not deck_result.get("ok"):
            return {
                "status": "error",
                "code": "deck_generation_failed",
                "message": deck_result.get("message") or "Solver deck generation failed.",
                "tool": "cae.run_simulation_pipeline",
                "phase_results": phase_results,
            }

        # Run the solver.
        input_deck_path = f"simulation/runs/{run_id}/solver_input.inp"
        solver_result = _invoke(
            "cae.run_solver",
            {
                "project_id": project_id,
                "run_id": run_id,
                "load_case_id": load_case_id,
                "input_deck_path": input_deck_path,
                "timeout_seconds": timeout_seconds,
                "extract_results": True,
                "refresh_summary": True,
                "auto_import_evidence": True,
                "overwrite": overwrite,
            },
        )
        phase_results["run_solver"] = solver_result

        # run_solver.ok means the tool ran; status carries solve/extraction success.
        ok = (
            bool(solver_result.get("ok"))
            and bool(solver_result.get("solver_execution_performed"))
            and solver_result.get("status") == "completed"
        )
        result: dict[str, Any] = {
            "status": "ok" if ok else "error",
            "tool": "cae.run_simulation_pipeline",
            "ok": ok,
            "project_id": project_id,
            "run_id": run_id,
            "load_case_id": load_case_id,
            "solver_execution_performed": solver_result.get("solver_execution_performed", False),
            "mesh_regenerated": {"done": mesh_required, "reason": mesh_reason},
            "message": (
                "Simulation pipeline completed."
                if ok
                else (
                    solver_result.get("message")
                    or "; ".join(solver_result.get("errors") or solver_result.get("diagnosis") or [])
                    or "Solver stage did not complete successfully."
                )
            ),
        }
        if not ok:
            result["code"] = solver_result.get("code") or "solver_failed"
            result["phase_results"] = phase_results
            if solver_result.get("timed_out") is True:
                # Only the first diagnosis is the timeout itself.
                adjustment = None
                if solver_result["diagnosis"][1:]:
                    guidance = "Stop and inspect the solver diagnosis and log before considering more time."
                elif 0 < timeout_seconds < 3600:
                    adjustment = {"timeout_seconds": min(3600, timeout_seconds * 2)}
                    guidance = (
                        "Check for lingering processes. Only increase time; "
                        "omit mesh_size_mm to reuse a valid current mesh."
                    )
                else:
                    guidance = "Stop: timeout must be within 1–3600 s and cannot be increased past that limit."
                result["recovery"] = {
                    "reason": "solver_timeout",
                    "attempted": {"timeout_seconds": timeout_seconds},
                    "adjustment": adjustment,
                    "guidance": guidance,
                    "constraints": _RECOVERY_CONSTRAINTS,
                }
            return result
        # What the agent needs to judge the run, in the call that produced it;
        # each stage's full output stays available from its own tool.
        result["phase_results"] = _compact_phases(phase_results)
        result.update(_pipeline_findings(package_path, project_id, run_id, solver_result, _invoke))
        return result

    def _tool_cae_mesh_convergence(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Solve the project's current static geometry at several mesh sizes and report,
        per metric, the apparent order of convergence, the Richardson-extrapolated
        mesh-independent value, and the Grid Convergence Index (ASME V&V-20) with a
        converged / not-converged verdict. Save a study report without changing geometry or setup."""
        from ..mesh_convergence_runner import run_mesh_convergence

        pid = str(inp.get("project_id") or "").strip()
        if not pid:
            return {"status": "error", "code": "bad_input", "message": "project_id is required"}
        sizes = inp.get("mesh_sizes")
        defaulted = False
        if sizes is None:
            # "Is this result converged?" means the mesh the result came from.
            # Measured 2026-11-05: three of nine agent runs called this without
            # mesh_sizes and were refused. Default to that mesh as the finest
            # level plus two coarser ones at r = sqrt(2), above the r >= 1.3 the
            # GCI method asks for (Celik et al. 2008).
            current = _current_mesh_size(pid)
            if current is not None:
                sizes = [round(current * 2.0, 3), round(current * 2.0 ** 0.5, 3), current]
                defaulted = True
        if not isinstance(sizes, list) or not sizes:
            return {"status": "error", "code": "bad_input",
                    "message": "mesh_sizes must be a non-empty array of element sizes (mm); "
                               "omit it only when a mesh exists, whose size then becomes the finest level"}
        if inp.get("auto_order") is True:
            for name in ("safety_factor", "converged_gci_percent", "timeout"):
                if name in inp and type(inp[name]) not in ((int,) if name == "timeout" else (int, float)):
                    return {"status": "error", "code": "bad_input", "message": f"Invalid {name}"}
        try:
            report = run_mesh_convergence(
                active_settings,
                pid,
                mesh_sizes=sizes,
                auto_order=inp.get("auto_order", False),
                auto_local=inp.get("auto_local", True),
                metrics=inp.get("metrics"),
                safety_factor=float(inp.get("safety_factor", 1.25)),
                converged_gci_percent=float(inp.get("converged_gci_percent", 5.0)),
                timeout=int(inp.get("timeout", 180)),
            )
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "code": "convergence_failed", "message": f"{type(exc).__name__}: {exc}"}
        if defaulted and isinstance(report, dict):
            report["mesh_sizes_defaulted"] = sizes
        return report

    def _current_mesh_size(project_id: str) -> float | None:
        """Target element size of the project's current mesh, if there is one."""
        import zipfile as _zipfile

        try:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            with _zipfile.ZipFile(pkg) as zf:
                meta = json.loads(zf.read("simulation/mesh/mesh_metadata.json"))
        except Exception:  # noqa: BLE001 - no project, package or mesh: no default
            return None
        size = meta.get("target_size_mm")
        return float(size) if isinstance(size, (int, float)) and size > 0 else None

    rt.register_tool(
        "cae.run_simulation_pipeline",
        _tool_cae_run_simulation_pipeline,
        requires_approval=True,
        read_only=False,
        description=(
            "[APPROVAL REQUIRED] After cae.setup_static pass mesh_size_mm initially, then project_id "
            "alone after edits. Rebuilds missing/stale mesh at prior size, generates deck, solves new "
            "run_NNN without overwrite, extracts metrics, refreshes summary and reports mesh accuracy. "
            "Only pass task_description for AI setup (API key). acceptance_verdict requires successful "
            "saved-criteria comparison, absence gives no decision. change_since_previous_run requires "
            "prior comparison. Verified static load_set_displacements and steady thermal-structural "
            "boundary_set_displacements give signed global nodal Ux/Uy/Uz extrema (mm) per "
            "LOAD/temperature set, no continuous bounds. For heating/cooling use cae.apply_setup_patch "
            "thermal_cycle. Compare samples by time_s and signed axis per set accounting for datum "
            "motion. Peaks sampled in space/time, missing samples cannot establish fit."
        ),
        input_schema=_schema("cae.run_simulation_pipeline"),
    )
    def _tool_cae_analyze_step(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """STEP in, verdict out: analyse an existing part in one call.

        Composes the existing tools through the registry, so each step keeps its
        own checks and refusals: aieng.create_project (unless project_id is
        given) -> aieng.convert -> cae.setup_static -> cae.run_simulation_pipeline.
        A step that does not succeed is returned as it is, with the project_id,
        so the caller can continue with the step-by-step tools.
        """
        from pathlib import Path as _Path

        from .. import runtime as _rt
        from fastapi import HTTPException

        from ..cad_import import READABLE
        from ..project_io import get_project, resolve_project_path, write_json_artifact_to_package

        step = _Path(str(inp.get("step_path") or ""))
        plain = "load_cases" not in inp and "contact" not in inp
        kinds = {".step", ".stp", *(READABLE if plain else ())}
        if not step.is_absolute() or step.suffix.lower() not in kinds or not step.is_file():
            return {"status": "error", "code": "bad_input",
                    "message": f"step_path must be the absolute path of an existing file: {', '.join(sorted(kinds))}."}
        from ..step_load_cases import analyze_cases, validate_cases

        named = "load_cases" in inp
        contact = "contact" in inp
        if contact:
            from ..step_contact_analysis import analyze_contact, validate_contact

            try:
                validate_contact(inp)
            except ValueError as exc:
                return {"status": "error", "code": "bad_input", "message": str(exc)}
        elif named == ("load" in inp) or not {"material", "fix"} <= inp.keys():
            return {"status": "error", "code": "bad_input",
                    "message": "Supply material, fix and exactly one of load or load_cases, or use contact."}
        if named:
            try:
                validate_cases(inp)
            except (ValueError, OverflowError) as exc:
                return {"status": "error", "code": "bad_input", "message": str(exc)}
        below_mm, simplified = inp.get("remove_below_mm"), None
        if below_mm is not None:
            from ..step_simplify import SimplifyError, UnclearPlace, check_stress, simplify_for_setup

            if (isinstance(below_mm, bool) or not isinstance(below_mm, (int, float)) or not 0 < below_mm < float("inf")
                    or named or contact or inp.get("project_id") or step.suffix.lower() not in (".step", ".stp")):
                return {"status": "error", "code": "bad_input",
                        "message": "remove_below_mm is a positive size in mm. It takes a STEP file with load, starts a new "
                                   "project (omit project_id) and does not combine with load_cases or contact."}
            try:
                step_bytes, wording, simplified = simplify_for_setup(
                    step.read_bytes(), float(below_mm), inp["fix"], inp["load"])
            except UnclearPlace as exc:
                return {"status": "needs_user_input", "code": "place_unclear", "message": f"{exc} Nothing was left out or solved.",
                        "candidates": exc.hit.get("candidates")}
            except SimplifyError as exc:
                return {"status": "error", "code": "not_simplified",
                        "message": f"{exc} Nothing was solved. Try a smaller remove_below_mm or leave it out."}
            inp = {**inp, **wording}
        project_id = str(inp.get("project_id") or "").strip()
        if not project_id:
            project_id = _rt.invoke_tool("aieng.create_project", {"name": inp.get("name") or step.stem})["id"]
        # A retry after a refusal comes back with the same project and STEP. Its
        # import used to be refused ("package already exists"), so the one call
        # could not be called twice (H-CCX round 6, kit 038). The import is reused
        # only when it is exactly what this call would produce and what the mesher
        # will read: the same bytes, no later CAD build or edit (the mesher prefers
        # those members over the import's own), and real OCC topology (a refused
        # placeholder import must not slip past the guard below on a retry).
        # Anything else is refused; overwriting would discard the project's runs.
        reused_import = False
        try:
            existing = resolve_project_path(
                active_settings, project_id, get_project(active_settings, project_id).get("aieng_file"))
        except HTTPException:            # unknown project: the import reports it as before
            existing = None
        if existing is not None and existing.is_file():
            import json as _json
            import zipfile as _zf

            from ..simulation_runner import GEOMETRY_STEP_MEMBERS

            with _zf.ZipFile(existing) as zf:
                names = set(zf.namelist())
                meshed = next((m for m in GEOMETRY_STEP_MEMBERS if m in names), None)
                same = (meshed in ("geometry/normalized.step", "geometry/source.step")
                        and "geometry/source.step" in names
                        and zf.read("geometry/source.step") == step.read_bytes())
                topo_meta = (_json.loads(zf.read("geometry/topology_map.json")).get("metadata") or {}
                             if "geometry/topology_map.json" in names else {})
            if not same:
                return {"ok": False, "status": "error", "code": "project_has_other_geometry",
                        "tool": "cae.analyze_step", "stopped_at": "import", "project_id": project_id,
                        "message": (f"Project {project_id} holds geometry other than {step.name} "
                                    "(another file, or a CAD change since its import); importing over it "
                                    "would discard its runs."),
                        "next": "Omit project_id to analyse this STEP in a new project."}
            if topo_meta.get("extraction_backend") != "occ" or topo_meta.get("real_step_parsing") is not True:
                return {"ok": False, "status": "error", "code": "no_real_topology",
                        "tool": "cae.analyze_step", "stopped_at": "import", "project_id": project_id,
                        "message": (f"The earlier import of {step.name} in project {project_id} produced no "
                                    "real B-Rep topology, so no face can be named."),
                        "next": ("Repair the OCP / OpenCASCADE runtime in the backend environment, then "
                                 "call cae.analyze_step without project_id.")}
            reused_import = True
        stages: list[tuple[str, str, dict[str, Any]]] = []
        if not reused_import:
            stages.append(("import", "aieng.convert", {"project_id": project_id, "sourcePath": str(step), "thumbnail": False}))
        pipeline_input = {"project_id": project_id, **{k: inp[k] for k in ("mesh_size_mm",) if k in inp}}
        setup_input = {**pipeline_input, **{k: inp[k] for k in ("material", "fix", "load") if k in inp}}
        if not named and not contact:
            stages.append(("setup", "cae.setup_static", setup_input))
            stages.append(("analysis", "cae.run_simulation_pipeline", pipeline_input))
        results: dict[str, Any] = {}

        from ..step_import_summary import imported_summary as _imported_summary

        def _summarise_import() -> dict[str, Any] | None:
            try:
                package_now = resolve_project_path(
                    active_settings, project_id, get_project(active_settings, project_id).get("aieng_file"))
                return _imported_summary(package_now, step_bytes if simplified else step.read_bytes()) if package_now else None
            except (HTTPException, OSError):
                return None

        imported = _summarise_import() if reused_import else None
        for stage, tool, tool_input in stages:
            if stage == "import" and simplified:
                import tempfile as _tempfile

                with _tempfile.TemporaryDirectory(prefix="aieng-simplified-", ignore_cleanup_errors=True) as folder:
                    smaller = _Path(folder) / step.name
                    smaller.write_bytes(step_bytes)
                    out = _rt.invoke_tool(tool, {**tool_input, "sourcePath": str(smaller)})
                if out.get("status") == "completed" and is_users_file(active_settings, step):
                    save_project(active_settings, {**get_project(active_settings, project_id),
                                                   "original_file": str(step.resolve())})
            else:
                out = _rt.invoke_tool(tool, tool_input)
            results[stage] = out
            if stage == "import":
                # Real B-Rep faces or nothing: a placeholder topology would bind the
                # load to invented faces.
                enrichment = out.get("step_enrichment") or {}
                backend = enrichment.get("topology_backend")
                # The map must really be written: the enrichment can name "occ" after
                # both the OCC extraction and its fallback failed.
                ok = (out.get("status") != "error" and backend == "occ"
                      and "geometry/topology_map.json" in (enrichment.get("generated_resources") or []))
                if out.get("status") != "error" and not ok:
                    # Usually the backend's geometry runtime, not the file: say where to look.
                    return {**out, "ok": False, "status": "error", "code": "no_real_topology",
                            "tool": "cae.analyze_step", "stopped_at": stage, "project_id": project_id,
                            "message": (f"Importing {step} produced no real B-Rep topology "
                                        f"(topology backend: {backend or 'none'}), so no face can be named. "
                                        "The reason is in step_enrichment.warnings."),
                            "next": ("If the warnings show the OCP / OpenCASCADE runtime missing or failing, "
                                     "repair it in the backend environment and call cae.analyze_step again; "
                                     "a STEP that reads elsewhere is not the problem.")}
            else:
                ok = out.get("status") == "ok"
            if ok and stage == "import":
                imported = _summarise_import()
                if simplified:
                    package = resolve_project_path(
                        active_settings, project_id, get_project(active_settings, project_id).get("aieng_file"))
                    write_json_artifact_to_package(package, "geometry/simplification.json", simplified)
            if not ok:
                return {**out, "tool": "cae.analyze_step", "stopped_at": stage, "project_id": project_id,
                        **({"imported": imported} if imported else {}),
                        **({"simplified": simplified} if simplified else {}),
                        "next": (f"Fix the {stage} input, or continue step by step from {tool}."
                                 + (" If the part has many small holes or engraved text that do not matter here, ask the "
                                    "user whether they may be left out, then call again without project_id and with "
                                    "remove_below_mm." if out.get("code") == "mesh_failed" and below_mm is None and plain
                                    else ""))}
        if named or contact:
            package = resolve_project_path(
                active_settings, project_id, get_project(active_settings, project_id).get("aieng_file"))
            token = _counted_analysis.set(True)
            try:
                result = analyze_contact(inp, package) if contact else analyze_cases(inp, package, setup_input, pipeline_input)
            finally:
                _counted_analysis.reset(token)
            return {"tool": "cae.analyze_step", "project_id": project_id, "reused_import": reused_import,
                    "imported": imported, **result}
        setup = results["setup"]
        if simplified and results["analysis"].get("run_id"):
            simplified["stress_check"] = check_stress(package, results["analysis"]["run_id"], simplified)
            write_json_artifact_to_package(package, "geometry/simplification.json", simplified)
        return {
            **results["analysis"],
            **({"simplified": simplified} if simplified else {}),
            "tool": "cae.analyze_step",
            "project_id": project_id,
            "reused_import": reused_import,
            **({"imported": imported} if imported else {}),
            "setup": {k: setup.get(k) for k in ("summary", "resolved", "warnings", "load_share_basis")},
        }

    rt.register_tool(
        "cae.analyze_step",
        _tool_cae_analyze_step,
        requires_approval=True,
        read_only=False,
        description=(
            "[APPROVAL REQUIRED] Import absolute STEP into new or specified project, mesh and solve "
            "with CalculiX. Returns dimensions (mm), bodies, declared unit, bindings, metrics, "
            "accuracy, singularity and credibility checks. For planar frictionless assembly use "
            "mesh_size_mm and contact (per-solid materials/motions, optional bonded_pairs and "
            "bolt_preload): C3D4 engagement, gaps, pressure and reactions. No force fallback. Ordinary "
            "static loads (cae.setup_static syntax, quadratic tets) may tie touching solids via shared "
            "nodes. Replace load with load_cases for independent regional single-mesh screening only, "
            "never pass or permission to thin. Last setup persists. Ambiguity stops with face "
            "candidates: continue with cae.setup_static and cae.run_simulation_pipeline or reuse "
            "project_id with same STEP only."
        ),
        input_schema=_schema("cae.analyze_step"),
    )
    rt.register_tool(
        "cae.mesh_convergence",
        _tool_cae_mesh_convergence,
        description=(
            "[APPROVAL REQUIRED] Solve current static geometry at progressively finer sizes (recommend "
            "3+), save per-metric order, Richardson estimate, GCI, convergence and asymptotic checks. "
            "Six solves max including up to two local stress probes unless auto_local=false. Inspect "
            "local_probe, stress_diagnosis and region_strength before reinforcement. Re-solve changes. "
            "Displacement-only auto_order selects order by geometry/load/cost then refines, stops or "
            "switches to quadratic. GCI covers discretization here only, no validation or "
            "certification."
        ),
        input_schema=_schema("cae.mesh_convergence"),
        requires_approval=True,
        read_only=False,
    )

    return {}
