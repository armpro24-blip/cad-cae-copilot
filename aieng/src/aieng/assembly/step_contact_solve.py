"""Displacement-driven planar STEP assemblies in mm, N and MPa."""
from __future__ import annotations

import hashlib
import math
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from aieng.nafems_verification import _find_ccx, _run_ccx

from .step_contact import _model, _planes, _prepare, _read, _TOL


@dataclass(frozen=True)
class FaceMotion:
    """Select a plane by outward unit normal and a point on its plane. None frees a DOF."""

    part: int
    normal: tuple[float, float, float]
    point_mm: tuple[float, float, float]
    u_mm: tuple[float | None, float | None, float | None]


def _faces(solids):
    return [side for i, solid in enumerate(solids, 1) for _, side in _planes(solid, i)]


def planar_faces(path: Path) -> list[dict]:
    """List selectable planar faces in STEP traversal order with part IDs and geometry."""
    return _faces(_read(path))


def _number(x):
    return type(x) in (float, int) and math.isfinite(x)


def _select(faces, motion):
    if (type(motion.part) is not int or len(motion.u_mm) != 3
            or not any(x is not None for x in motion.u_mm)
            or not all(_number(x) for x in motion.u_mm if x is not None)
            or len(motion.point_mm) != 3 or len(motion.normal) != 3
            or not all(_number(x) for x in (*motion.point_mm, *motion.normal))):
        raise ValueError(f"Invalid face motion: {motion}")
    matches = [f for f in faces if f["part"] == motion.part
               and math.dist(f["normal"], motion.normal) < 1e-8
               and abs(np.dot(np.subtract(f["center_mm"], motion.point_mm),
                              f["normal"])) < _TOL]
    if len(matches) != 1:
        raise ValueError(f"Expected one planar face: {motion}")
    return matches[0]


def _constraints(selected, motions, nodes, xyz, parts):
    prescribed = {}
    per_part = {i: [] for i in parts}
    for face, motion in zip(selected, motions):
        for n in nodes[face["surface"]]:
            for axis, value in enumerate(motion.u_mm):
                if value is None:
                    continue
                key = n, axis
                if prescribed.setdefault(key, value) != value:
                    raise ValueError(f"Conflicting motions on node {n}")
                per_part[motion.part].append(key)
    for part, keys in per_part.items():
        if not keys:
            raise ValueError(f"No restraints on part {part}")
        # A rigid displacement is translation + rotation cross position.
        r = np.array([xyz[n] for n, _ in keys])
        e = np.eye(3)[[axis for _, axis in keys]]
        if np.linalg.matrix_rank(np.column_stack((e, np.cross(r-r.mean(0), e)))) < 6:
            raise ValueError(f"Unrestrained rigid motion of part {part}")
    return prescribed


def _deck(model, materials, prescribed, count):
    lines = [model.rstrip()]
    for part, (young, nu) in materials.items():
        lines.extend([f"*MATERIAL,NAME=M{part}", "*ELASTIC", f"{young:.12g},{nu:.12g}",
                      f"*SOLID SECTION,ELSET=PART{part},MATERIAL=M{part}"])
    lines.extend(["*NSET,NSET=ALLN,GENERATE", f"1,{count},1",
                  "*STEP,NLGEOM,INC=200", "*STATIC", "0.1,1.,1.e-7,0.1", "*BOUNDARY"])
    for (node, axis), value in prescribed.items():
        lines.append(f"{node},{axis+1},{axis+1},{value:.12g}")
    lines.extend(["*NODE PRINT,NSET=ALLN,FREQUENCY=9999", "U,RF",
                  "*CONTACT PRINT,FREQUENCY=9999", "CDIS,CSTR", "*END STEP", ""])
    return "\n".join(lines).encode("ascii")


def _results(data, sta, xyz, facets):
    if not sta.strip():
        raise ValueError('Missing load history')
    last = sta.strip().splitlines()[-1].split()
    if (len(last) != 7 or last[0] != "1" or not last[2].isdigit()
            or float(last[4]) != 1 or float(last[5]) != 1):
        raise ValueError("Incomplete load step")
    fields = {}
    for line in data.splitlines():
        if " and time " in line:
            header, time = line.split(" and time ")
            field = header.split()[0]
            if field in fields or float(time) != 1:
                raise ValueError("Unexpected or incomplete load output")
            fields[field] = {}
        elif fields and line.strip():
            *ids, x, y, z = line.split()
            v = tuple(map(float, (x, y, z)))
            if not all(map(math.isfinite, v)):
                raise ValueError("Nonfinite solver output")
            rows = fields[field]
            if field in ("forces", "displacements"):
                node, = map(int, ids)
                if node in rows:
                    raise ValueError("Repeated node")
                rows[node] = v
            else:
                element, side = ids
                name = facets[f"{element},S{side}"]
                rows.setdefault(name, []).append(v[0])
    if (fields.keys() != {"forces", "displacements", "relative", "contact"}
            or any(fields[k].keys() != xyz.keys() for k in ("forces", "displacements"))):
        raise ValueError("Incomplete solver output")
    return fields, int(last[1])


def _verify(report, fields, prescribed, selected, motions, nodes, xyz):
    u, rf = fields["displacements"], fields["forces"]
    for (n, axis), value in prescribed.items():
        if not math.isclose(u[n][axis], value, rel_tol=1e-6, abs_tol=1e-10):
            raise ValueError("Prescribed motion not attained")
    reactions = [np.zeros(3) for _ in range(report["parts"])]
    seen = set()
    report["boundaries"] = []
    for side, motion in zip(selected, motions):
        ids = nodes[side["surface"]]
        force = np.zeros(3)
        for axis, value in enumerate(motion.u_mm):
            if value is not None:
                force[axis] = math.fsum(rf[n][axis] for n in ids if (n, axis) not in seen)
                seen.update((n, axis) for n in ids)
        reactions[motion.part-1] += force
        report["boundaries"].append(dict(**asdict(motion), surface=side["surface"],
                                         nodes=len(ids), reaction_N=force.tolist(),
                                         mean_u_mm=np.mean([u[n] for n in ids], 0).tolist()))
    residual = np.sum(reactions, 0)
    scale = max(map(np.linalg.norm, reactions))
    positions = np.array([xyz[n] + u[n] for n in u])
    origin = positions.mean(0)
    forces = np.array([[rf[n][i] if (n, i) in prescribed else 0. for i in range(3)]
                       for n in u])
    moment = np.cross(positions-origin, forces).sum(0)
    span = np.linalg.norm(np.ptp(positions, axis=0))
    limit = max(1e-5, .001*scale)
    if np.linalg.norm(residual) > limit or np.linalg.norm(moment) > span*limit:
        raise ValueError("Reaction imbalance")
    report.update(part_reactions_N=np.array(reactions).tolist(), residual_N=residual.tolist(),
                  moment_residual_Nmm=moment.tolist(), moment_origin_mm=origin.tolist(),
                  max_u_mm=max(math.hypot(*v) for v in u.values()))
    for pair in report["pairs"]:
        a, b = pair["a"], pair["b"]
        for side in (a, b):
            ids = nodes[side["surface"]]
            side["mean_u_mm"] = np.mean([u[n] for n in ids], 0).tolist()
        slave = min((a, b), key=lambda s: s["area_mm2"])["surface"]
        pressure = fields["contact"].get(slave, [])
        gaps = fields["relative"].get(slave, [])
        k = report["penalty_n_mm3"]
        if len(pressure) != len(gaps) or any(
                p < 0 or not math.isclose(p, -k*g, rel_tol=1e-4, abs_tol=1e-6)
                for p, g in zip(pressure, gaps)):
            raise ValueError("Inconsistent contact output")
        delta = np.subtract(b["mean_u_mm"], a["mean_u_mm"])
        pair.update(mean_plane_gap_mm=float(pair["gap_mm"] + np.dot(delta, a["normal"])),
                    peak_pressure_MPa=max(pressure, default=0.),
                    min_contact_gap_mm=min(gaps, default=None), contact_samples=len(gaps),
                    engaged=max(pressure, default=0.) > 1e-6)
    if not any(p["engaged"] for p in report["pairs"]) and scale > 1e-4:
        raise ValueError("Missing contact evidence for load transfer")


def solve_step_contact(path: Path, *, materials: dict[int, tuple[float, float]],
                       motions: list[FaceMotion], max_gap_mm: float, mesh_mm: float,
                       penalty_n_mm3: float) -> dict:
    """Solve a static ramp with explicit part (E in MPa, nu) and global face motions."""
    report, solids = _prepare(path, max_gap_mm, mesh_mm, penalty_n_mm3)
    if not report["pairs"]:
        raise ValueError("No planar contact candidates")
    if (materials.keys() != set(range(1, len(solids)+1))
            or any(type(i) is not int or not _number(e) or e <= 0 or not _number(nu)
                   or not -1 < nu < .5 for i, (e, nu) in materials.items())):
        raise ValueError("Require valid elastic materials for all parts")
    faces = _faces(solids)
    selected = [_select(faces, motion) for motion in motions]
    model, nodes, facets, xyz = _model(solids, report, selected)
    prescribed = _constraints(selected, motions, nodes, xyz, materials)
    deck = _deck(model, materials, prescribed, len(xyz))
    cmd = _find_ccx()
    if not cmd:
        raise RuntimeError("Set AIENG_CCX_CMD to a working CalculiX command")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "fit.inp").write_bytes(deck)
        run = _run_ccx(cmd, folder, "fit")
        if run["timed_out"]:
            raise RuntimeError("CalculiX timed out")
        if (run["returncode"] or "Job finished" not in run["stdout"]
                or "*ERROR" in run["stdout"] + run["stderr"]):
            raise RuntimeError("CalculiX did not finish cleanly")
        fields, increments = _results((folder / "fit.dat").read_text(),
                                      (folder / "fit.sta").read_text(), xyz, facets)
    report.update(scope="planar frictionless static ramp", materials=materials,
                  nodes=len(xyz), increments=increments, load_fraction=1.,
                  deck_sha256=hashlib.sha256(deck).hexdigest())
    _verify(report, fields, prescribed, selected, motions, nodes, xyz)
    return report
