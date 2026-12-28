"""Measurements on single-step CalculiX static C3D10 results."""
from __future__ import annotations

import hashlib
import io
import re
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path

import numpy as np

from ..cae_run_comparison import _read_json, _stage_frd
from .deck_generator import _setup_bindings, _setup_nsets
from .field_region_extractor import _extract_node_coords_from_frd
from .frd_result_extractor import parse_frd_steps
from .surface_loads import facets_within, free_facets, parse_mesh


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _edge_controls(u):
    return 2 * u[:, 3:] - (u[:, :3] + u[:, [1, 2, 0]]) / 2


def bounds(u):
    """Nodal lower and Bernstein convex-hull upper for |U| on six-node faces."""
    lower = abs(u).max()
    controls = _edge_controls(u)
    return lower, max(lower, abs(controls).max())


def _load_set_bounds(elements, sets, names, values):
    """Reduce validated archived FE fields without mapping sets to CAD faces."""
    boundary = free_facets(elements)
    regions = {}
    for name in names:
        ids = set(sets[name])
        faces = [f.corners + f.midsides for f in facets_within(boundary, ids)]
        _require(faces and set().union(*faces) == ids, "incomplete face region")
        u = np.array([[values[i][:3] for i in face] for face in faces], dtype=float)
        with np.errstate(over="raise", invalid="raise"):
            controls = _edge_controls(u)
            upper = np.maximum(abs(u).max(axis=(0, 1)), abs(controls).max(axis=(0, 1)))
            # The norm is convex. Bound it on whole vectors, not separate axis peaks.
            lower = float(np.hypot.reduce(u, axis=-1).max())
            edge_max = float(np.hypot.reduce(controls, axis=-1).max())
        regions[name] = {
            "facets": len(faces),
            "bernstein_upper_bound": dict(zip(("Ux", "Uy", "Uz"), upper.tolist())),
            "euclidean_magnitude_mm": {
                "nodal_lower_bound": lower,
                "bernstein_upper_bound": max(lower, edge_max),
            },
        }
    return {"unit": "mm", "frame": "global", "reduction": "max_abs",
            "scope": "Archived C3D10 free facets, not current CAD or a convergence check",
            "sets": regions}


# CalculiX C3D10: one point toward each vertex, including curved edges.
_BARY = np.eye(4) * np.sqrt(0.2) + (1 - np.sqrt(0.2)) / 4
_EDGES = [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]


def _gauss_points(x):
    t = _BARY
    weights = np.column_stack([t * (2 * t - 1), *[4 * t[:, i] * t[:, j] for i, j in _EDGES]])
    return (weights @ x).reshape(-1, 3)


def _gauss_volumes(x):
    # Differentiate the same quadratic shape functions in reference coordinates.
    dt = np.vstack([-np.ones(3), np.eye(3)])
    gradients = np.array([
        [*((4 * t[:, None] - 1) * dt),
         *[4 * (t[i] * dt[j] + t[j] * dt[i]) for i, j in _EDGES]]
        for t in _BARY
    ])
    jac = gradients.transpose(0, 2, 1) @ x[:, None]  # elements x 4 IPs x 3 x 3
    volume = np.linalg.det(jac).ravel() / 24
    _require(np.isfinite(volume).all() and (volume > 0).all(), "invalid IP volume")
    return volume


def _printed_fields(data: bytes, element_ids, xyz):
    # Only the single full-load EALL S,COORD print, not extrapolated FRD stress.
    headers = [
        "stresses (elem, integ.pnt.,sxx,syy,szz,sxy,sxz,syz)",
        "global coordinates (elem, integ.pnt.,x,y,z)",
    ]
    text = data.decode("ascii").replace("\r\n", "\n")
    blocks = []
    for header, columns in zip(headers, (8, 5)):
        parts = text.split(header + " for set EALL and time")
        _require(len(parts) == 2, "missing or ambiguous EL PRINT " + header)
        time, _, body = parts[1].partition("\n")
        _require(float(time) == 1, "wrong load case")
        rows = np.loadtxt(io.StringIO(body.strip().split("\n\n")[0]), comments=None, ndmin=2)
        _require(
            rows.shape == (4 * len(element_ids), columns)
            and np.isfinite(rows).all()
            and np.array_equal(rows[:, 0], np.repeat(element_ids, 4))
            and np.array_equal(rows[:, 1], np.tile(np.arange(1, 5), len(element_ids))),
            "incomplete or misaligned integration points",
        )
        blocks.append(rows[:, 2:])
    stress, points = blocks
    _require(
        np.allclose(points, _gauss_points(xyz), rtol=6e-7, atol=1e-7), "COORD mesh or frame mismatch"
    )
    return stress, points


class _StaticResults:
    def __init__(self, deck, *, mesh=None):
        self._printed = re.search(r"(?im)^\*EL PRINT, *ELSET=EALL\s*\nS, *COORD\s*$", deck)
        cards = [
            s.strip().upper().replace(" ", "") for s in deck.splitlines() if s.strip().startswith("*")
        ]
        _require(
            sum(c.split(",")[0] == "*STEP" for c in cards) == 1
            and "*STATIC" in cards
            and not any(c.startswith(("*TRANSFORM", "*SYSTEM", "*INCLUDE")) for c in cards),
            "unsupported frame or load case",
        )
        self._nodes, self._elements, self._sets = mesh if mesh is not None else parse_mesh(deck)
        _require(
            self._elements
            and all(t == "C3D10" for _, t, _ in self._elements)
            and len({i for i, _, _ in self._elements}) == len(self._elements),
            "missing or unsupported C3D10 mesh",
        )
        self._evidence = dict(
            frame="global",
            load_case="static:step=1,time=1",
            deck_sha256=hashlib.sha256(deck.encode()).hexdigest(),
            element_count=len(self._elements),
        )

    def _face_displacement(self, frd, path, ids, target, face_ids, component):
        return self._archived_face(self._displacements(frd), path, ids, target, face_ids, component)

    def _displacements(self, frd):
        coords = _extract_node_coords_from_frd(frd)
        fields = parse_frd_steps(frd).get("DISP", [])
        _require(
            coords.keys() == self._nodes.keys()
            and np.allclose(
                [coords[i] for i in self._nodes], list(self._nodes.values()), rtol=6e-6, atol=1e-9
            ),
            "FRD mesh or frame mismatch",
        )
        _require(
            len(fields) == 1 and fields[0]["components"][:3] == ["D1", "D2", "D3"],
            "missing or ambiguous displacement field",
        )
        step = fields[0]["step"] or {}
        _require(
            step.get("analysis_code") == 0 and step.get("step_number") == step.get("value") == 1,
            "wrong load case",
        )
        return fields[0]["node_data"]

    def _archived_face(self, values, path, ids, target, face_ids, component):
        axis = ("Ux", "Uy", "Uz").index(component)
        _require(all(len(values.get(i, [])) > axis for i in ids), "missing face displacement")
        return dict(self._evidence, source=path, target=target, face_ids=face_ids,
                    component=component, **self._face_metrics({i: values[i][axis] for i in ids}))

    def _face_metrics(self, signed):
        ids = set(signed)
        facets = facets_within(free_facets(self._elements), ids)
        faces = [f.corners + f.midsides for f in facets]
        _require(faces and set().union(*faces) == ids, "incomplete face region")
        u = np.array([[signed[i] for i in face] for face in faces], dtype=float)
        _require(np.isfinite(u).all(), "missing face displacement")
        lower, upper = bounds(u)
        node = int(np.asarray(faces).flat[abs(u).argmax()])
        return dict(
            unit="mm",
            reduction="max_abs",
            sampling="nodes",
            sampled_max=float(lower),
            node=node,
            sampled_location_mm=self._nodes[node],
            bernstein_upper_bound=float(upper),
            facets=len(faces),
        )

    def _peak_stress(self, data, source, fixed, distance_mm, exclusion_mm, observe_ips=None):
        xyz = np.array([[self._nodes[i] for i in conn] for _, _, conn in self._elements])
        stress, points = _printed_fields(data, [i for i, _, _ in self._elements], xyz)
        distance = np.asarray(distance_mm(points))
        _require(
            distance.shape == (len(points),) and np.isfinite(distance).all() and (distance >= 0).all(),
            "invalid distances",
        )
        eligible = distance >= exclusion_mm
        _require(eligible.any(), "no eligible points")
        a, b, c, d, e, f = stress.T
        vm = np.sqrt(((a - b) ** 2 + (b - c) ** 2 + (c - a) ** 2) / 2 + 3 * (d * d + e * e + f * f))
        _require(np.isfinite(vm).all(), "invalid stress")
        i = int(np.where(eligible, vm, -1).argmax())
        if observe_ips is not None:
            observe_ips(points[eligible], vm[eligible], _gauss_volumes(xyz)[eligible])
        return dict(
            self._evidence,
            source=source,
            region="EALL",
            component="von_mises",
            unit="MPa",
            reduction="max",
            sampling="unaveraged_integration_points",
            fixed_faces=sorted(fixed),
            exclusion_mm=exclusion_mm,
            eligible=int(eligible.sum()),
            sampled_max=float(vm[i]),
            sampled_location_mm=points[i].tolist(),
            distance_mm=float(distance[i]),
            element=self._elements[i // 4][0],
            ip=i % 4 + 1,
        )


def measure_verified_static(
    deck: str,
    frd: Path,
    dat: Path,
    load_face: str,
    fixed_faces: set[str],
    distance_mm: Callable,
    exclusion_mm: float,
    *,
    observe_ips: Callable | None = None,
) -> dict:
    """Measure LOAD_001 |Uz| and EALL IP stress from a verified live static run.

    Caller verifies deck, face bindings, mm/N/MPa units and solver success.
    distance_mm maps global (N, 3) points to distances from the fixed patches.
    Reaction prints after S,COORD are not part of either measurement.
    Optional observe_ips receives eligible XYZ, von Mises and quadrature volumes in deck order.
    """
    run = _StaticResults(deck)
    _require(run._printed, "missing EALL EL PRINT S,COORD request")
    _require(load_face and fixed_faces and run._sets.get("BC_001"), "missing face bindings")
    _require(np.isfinite(exclusion_mm) and exclusion_mm >= 0, "invalid exclusion")
    ids = set(run._sets.get("LOAD_001", []))
    return {
        "displacement": run._face_displacement(
            frd, str(frd), ids, "load_001", [load_face], "Uz"
        ),
        "stress": run._peak_stress(
            dat.read_bytes(), str(dat), fixed_faces, distance_mm, exclusion_mm, observe_ips
        ),
    }


class SolvedProject(_StaticResults):
    """Read-only snapshot. Use inside a ZipFile context; do not modify the archive."""

    def __init__(self, package: zipfile.ZipFile, run_id: str, *, frame: str):
        _require(frame == "global" and re.fullmatch(r"run_\d+", run_id), "unsupported frame or run")
        _require(len(set(package.namelist())) == len(package.namelist()), "ambiguous package members")
        self._package = package
        prefix = f"simulation/runs/{run_id}/"
        self._prefix = prefix

        def record(member):
            value = _read_json(package, member)
            _require(isinstance(value, dict), "missing or invalid " + member)
            return value

        units = record("manifest.json").get("units")
        _require(
            isinstance(units, dict)
            and units.get("length") == "mm"
            and units.get("force") == "N"
            and units.get("stress") == "MPa",
            "expected explicit mm, N and MPa units",
        )
        status = record("state/revalidation_status.json")
        mesh = record("simulation/mesh/mesh_metadata.json")
        provenance = record(prefix + "deck_provenance.json")
        run = record(prefix + "solver_run.json")
        revision = provenance.get("geometry_revision")
        deck_path = prefix + "solver_input.inp"
        _require(
            type(revision) is int
            and revision >= 0
            and revision
            == mesh.get("geometry_revision")
            == status.get("current_geometry_revision")
            == status.get("last_validated_geometry_revision")
            and status.get("requires_revalidation") is False
            and status.get("geometry_modified") is False
            and status.get("validated_by_run_id")
            == provenance.get("run_id")
            == run.get("run_id")
            == run_id
            and provenance.get("solver_input") == deck_path
            and deck_path in run.get("input_files", [])
            and run.get("solver") == "CalculiX"
            and run.get("analysis_type") == "static"
            and run.get("state") == "completed"
            and run.get("solved") is True
            and run.get("return_code") == 0
            and run.get("converged") is not False,
            "stale or unsolved run",
        )
        self._outputs = run.get("output_files", [])
        self._bindings = provenance.get("setup_bindings")
        mapping = record("simulation/cae_mapping.json")
        self._nsets = provenance["setup_nsets"]
        _require(
            self._bindings
            and self._bindings == _setup_bindings(mapping)
            and self._nsets == _setup_nsets(mapping, []),
            "stale topology bindings",
        )
        self._fixed = provenance.get("restraint_dofs", {})
        raw = package.read(deck_path)
        deck = raw.decode()
        super().__init__(deck)
        _require(
            len(self._nodes) == mesh.get("node_count")
            and len(self._elements) == mesh.get("element_count"),
            "missing or unsupported C3D10 mesh",
        )
        self._evidence.update(run_id=run_id, geometry_revision=revision, deck=deck_path)

    def _output(self, extension):
        path = self._prefix + "outputs/result." + extension
        _require(path in self._outputs and path in self._package.namelist(), "missing " + path)
        return path

    def face_displacement(self, target: str, component: str, *, unit: str) -> dict:
        """Absolute nodal peak with location and a whole FE face upper bound, not its argmax."""
        _require(unit == "mm" and component in ("Ux", "Uy", "Uz"), "invalid component or unit")
        sets = [name for name, ids in self._nsets.items() if target in ids]
        _require(len(sets) == 1 and self._bindings.get(target), "ambiguous face region")
        ids = set(self._sets.get(sets[0], []))
        path = self._output("frd")
        with tempfile.TemporaryDirectory() as tmp:
            frd = _stage_frd(self._package, path, Path(tmp))
            return self._face_displacement(frd, path, ids, target, self._bindings[target], component)

    def peak_stress(
        self, fixed_faces: set[str], distance_mm: Callable, *, exclusion_mm: float, unit: str
    ) -> dict:
        """Maximum IP von Mises outside the fixed patches.

        Supply shortest distances to their union for an (N,3) global mm array,
        using the corresponding geometry (including holes), not nodal distances.
        """
        _require(self._printed, "missing EALL EL PRINT S,COORD request")
        path = self._output("dat")
        return self._stress(
            self._package.read(path), path, fixed_faces, distance_mm, exclusion_mm, unit
        )

    def _stress(self, data, source, fixed_faces, distance_mm, exclusion_mm, unit):
        _require(
            unit == "MPa" and np.isfinite(exclusion_mm) and exclusion_mm >= 0,
            "invalid unit or exclusion",
        )
        fixed = {
            face for key, dofs in self._fixed.items() if dofs == [1, 3] for face in self._bindings[key]
        }
        _require(fixed and fixed == fixed_faces, "fixed faces mismatch")
        return self._peak_stress(data, source, fixed, distance_mm, exclusion_mm)
