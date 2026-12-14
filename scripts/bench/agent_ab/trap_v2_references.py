"""Compute the FE reference values for the v2 trap tasks (see TRAPS.md).

Independent of the workbench: gmsh meshes, CalculiX solves, and this script
reads the results. Run it once when a v2 task's geometry or load changes, and
record the printed numbers in TRAPS.md.

    conda run -n aieng311 python trap_v2_references.py [all|modal|buckling|sheet|corner]

The CalculiX command comes from AIENG_CCX_CMD (default
``conda run -n calculix-env ccx``).
"""
from __future__ import annotations

import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

import gmsh

E_MPA, NU, RHO_T_MM3 = 69_000.0, 0.33, 2.7e-9
CCX = shlex.split(os.environ.get("AIENG_CCX_CMD", "conda run -n calculix-env ccx"))
# gmsh corrupts the Win32 environment block that child processes inherit, so
# every ccx launch gets an explicit copy of this process's environment.
ENV = os.environ.copy()


# ---------- meshing ----------

def _hex_box(lx: float, ly: float, lz: float, n: tuple[int, int, int]) -> None:
    """Structured second-order (20-node) hex mesh of a box at the origin."""
    gmsh.model.occ.addBox(0, 0, 0, lx, ly, lz)
    gmsh.model.occ.synchronize()
    for _, tag in gmsh.model.getEntities(1):
        xmin, ymin, zmin, xmax, ymax, zmax = gmsh.model.getBoundingBox(1, tag)
        span = (xmax - xmin, ymax - ymin, zmax - zmin)
        axis = max(range(3), key=lambda i: span[i])
        gmsh.model.mesh.setTransfiniteCurve(tag, n[axis] + 1)
    for _, tag in gmsh.model.getEntities(2):
        gmsh.model.mesh.setTransfiniteSurface(tag)
        gmsh.model.mesh.setRecombine(2, tag)
    for _, tag in gmsh.model.getEntities(3):
        gmsh.model.mesh.setTransfiniteVolume(tag)
    gmsh.option.setNumber("Mesh.SecondOrderIncomplete", 1)
    gmsh.model.mesh.generate(3)
    gmsh.model.mesh.setOrder(2)


def _l_bracket(h_corner: float, h_far: float) -> None:
    """L-bracket (leg x 0..6, z 0..56; base x 0..60, z 0..6; width y 0..40), C3D10,
    refined towards the sharp inside corner edge at x = 6, z = 6."""
    occ = gmsh.model.occ
    leg = occ.addBox(0, 0, 0, 6, 40, 56)
    base = occ.addBox(0, 0, 0, 60, 40, 6)
    occ.fuse([(3, leg)], [(3, base)])
    occ.synchronize()
    corner = [tag for _, tag in gmsh.model.getEntities(1)
              if _near_line(gmsh.model.getBoundingBox(1, tag), x=6.0, z=6.0)]
    if len(corner) != 1:
        raise RuntimeError(f"expected one inside-corner edge, found {corner}")
    field = gmsh.model.mesh.field
    dist = field.add("Distance")
    field.setNumbers(dist, "CurvesList", corner)
    thresh = field.add("Threshold")
    field.setNumber(thresh, "InField", dist)
    field.setNumber(thresh, "SizeMin", h_corner)
    field.setNumber(thresh, "SizeMax", h_far)
    field.setNumber(thresh, "DistMin", 2 * h_corner)
    field.setNumber(thresh, "DistMax", 15.0)
    field.setAsBackgroundMesh(thresh)
    for key in ("Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints", "Mesh.MeshSizeFromCurvature"):
        gmsh.option.setNumber(key, 0)
    gmsh.model.mesh.generate(3)
    gmsh.model.mesh.setOrder(2)


def _near_line(bbox: tuple, x: float, z: float, tol: float = 1e-6) -> bool:
    xmin, ymin, zmin, xmax, ymax, zmax = bbox
    return abs(xmin - x) < tol and abs(xmax - x) < tol and abs(zmin - z) < tol and abs(zmax - z) < tol


def _export(build, workdir: Path) -> tuple[dict[int, tuple[float, float, float]], str]:
    """Run a gmsh build function; return its nodes and the volume-element block of the .inp."""
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        build()
        path = workdir / "mesh.inp"
        gmsh.option.setNumber("Mesh.SaveGroupsOfElements", 0)
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    text = path.read_text()
    nodes: dict[int, tuple[float, float, float]] = {}
    block = re.search(r"\*NODE\s*\n(.*?)(?=\n\*)", text, re.S | re.I).group(1)
    for line in block.splitlines():
        parts = [p for p in line.split(",") if p.strip()]
        if len(parts) == 4:
            nodes[int(parts[0])] = tuple(float(p) for p in parts[1:])
    elements = re.findall(r"(\*ELEMENT, type=C3D(?:10|20)[^\n]*\n(?:[^*][^\n]*\n?)+)", text, re.I)
    if not elements:
        raise RuntimeError("no volume elements in the mesh")
    body = "".join(re.sub(r"ELSET=\w+", "ELSET=EALL", e, flags=re.I) for e in elements)
    return nodes, body


# ---------- solving ----------

def _nset(name: str, ids: list[int]) -> str:
    rows = [", ".join(str(i) for i in ids[k:k + 12]) for k in range(0, len(ids), 12)]
    return f"*NSET, NSET={name}\n" + "\n".join(rows) + "\n"


def _solve(workdir: Path, nodes: dict, elements: str, step: str, sets: dict[str, list[int]]) -> str:
    """Write and run one CalculiX deck; return the .dat text."""
    node_lines = "\n".join(f"{i}, {x!r}, {y!r}, {z!r}" for i, (x, y, z) in nodes.items())
    deck = (f"*NODE\n{node_lines}\n{elements}"
            + "".join(_nset(k, v) for k, v in sets.items())
            + f"*MATERIAL, NAME=AL\n*ELASTIC\n{E_MPA}, {NU}\n*DENSITY\n{RHO_T_MM3}\n"
            + "*SOLID SECTION, ELSET=EALL, MATERIAL=AL\n" + step)
    (workdir / "job.inp").write_text(deck)
    proc = subprocess.run([*CCX, "job"], cwd=workdir, env=ENV, capture_output=True, text=True)
    dat = workdir / "job.dat"
    if proc.returncode != 0 or not dat.exists():
        raise RuntimeError(f"ccx failed ({proc.returncode}): {(proc.stdout + proc.stderr)[-1500:]}")
    return dat.read_text()


def _point_load(node_ids: list[int], total_n: float, dof: int) -> str:
    # PIRA: equal nodal split of the resultant. Exact for the global quantities
    # measured here (deflection, eigenvalues, a stress far from the loaded face);
    # wrong only for stresses on the loaded face itself, which nothing reads.
    share = total_n / len(node_ids)
    return "*CLOAD\n" + "".join(f"{n}, {dof}, {share!r}\n" for n in node_ids)


def _on(nodes: dict, axis: int, value: float, tol: float = 1e-6) -> list[int]:
    return [i for i, p in nodes.items() if abs(p[axis] - value) < tol]


def _table_after(dat: str, header: str) -> list[list[float]]:
    """Numeric rows following a ccx .dat section header."""
    rows = []
    for line in dat.split(header, 1)[1].splitlines():
        parts = line.split()
        if not parts:
            continue
        try:
            rows.append([float(p) for p in parts])
        except ValueError:
            if rows:
                break
    return rows


def _frd_peak_von_mises(frd: Path) -> tuple[float, int]:
    """Peak von Mises over nodes and the node carrying it, from ccx's nodal
    (extrapolated, averaged) stresses."""
    peak, peak_node, in_stress = 0.0, 0, False
    for line in frd.read_text().splitlines():
        if line.startswith(" -4"):
            in_stress = line.split()[1].upper() == "STRESS"
        elif in_stress and line.startswith(" -1"):
            v = [float(line[13 + 12 * k: 25 + 12 * k]) for k in range(6)]
            sxx, syy, szz, sxy, syz, szx = v
            vm = math.sqrt(0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2)
                           + 3 * (sxy ** 2 + syz ** 2 + szx ** 2))
            if vm > peak:
                peak, peak_node = vm, int(line[3:13])
        elif line.startswith(" -3"):
            in_stress = False
    return peak, peak_node


# ---------- tasks ----------

def modal() -> None:
    """First bending frequency of the 200 x 20 x 10 cantilever (clamped at x = 0)."""
    for n in ((40, 4, 2), (80, 8, 4)):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            nodes, elems = _export(lambda: _hex_box(200, 20, 10, n), work)
            step = "*BOUNDARY\nFIX, 1, 3\n*STEP\n*FREQUENCY\n3\n*END STEP\n"
            dat = _solve(work, nodes, elems, step, {"FIX": _on(nodes, 0, 0.0)})
            rows = _table_after(dat, "E I G E N V A L U E   O U T P U T")
            print(f"modal  hex20 {n}: f1 = {rows[0][3]:.1f} Hz, f2 = {rows[1][3]:.1f} Hz")


def buckling() -> None:
    """Critical axial load of a 10 x 10 x 400 post, base (z = 0) clamped, top free."""
    for n in ((4, 4, 80), (8, 8, 160)):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            nodes, elems = _export(lambda: _hex_box(10, 10, 400, n), work)
            top = _on(nodes, 2, 400.0)
            step = ("*BOUNDARY\nFIX, 1, 3\n*STEP\n*BUCKLE\n2\n"
                    + _point_load(top, -1.0, 3) + "*END STEP\n")
            dat = _solve(work, nodes, elems, step, {"FIX": _on(nodes, 2, 0.0)})
            rows = _table_after(dat, "B U C K L I N G   F A C T O R   O U T P U T")
            print(f"buckle hex20 {n}: P_cr = {rows[0][1]:.1f} N (per 1 N reference load)")


def sheet() -> None:
    """Free-edge deflection of a 150 x 60 x 1.5 sheet clamped at x = 0, 5 N in -Z at x = 150."""
    for n in ((75, 30, 2), (150, 60, 4)):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            nodes, elems = _export(lambda: _hex_box(150, 60, 1.5, n), work)
            tip = _on(nodes, 0, 150.0)
            step = ("*BOUNDARY\nFIX, 1, 3\n*STEP\n*STATIC\n" + _point_load(tip, -5.0, 3)
                    + "*NODE PRINT, NSET=TIP\nU\n*END STEP\n")
            dat = _solve(work, nodes, elems, step, {"FIX": _on(nodes, 0, 0.0), "TIP": tip})
            uz = [r[3] for r in _table_after(dat, "displacements (vx,vy,vz)") if len(r) == 4]
            print(f"sheet  hex20 {n}: mean free-edge uz = {sum(uz) / len(uz):.4f} mm "
                  f"(min {min(uz):.4f}, max {max(uz):.4f})")


def corner() -> None:
    """Peak von Mises of the L-bracket per 1 N at x = 60 (-Z), back face x = 0 clamped,
    as the mesh at the sharp inside corner is refined."""
    for h in (3.0, 1.5, 0.75, 0.375):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            nodes, elems = _export(lambda: _l_bracket(h, 3.0), work)
            tip = _on(nodes, 0, 60.0)
            step = ("*BOUNDARY\nFIX, 1, 3\n*STEP\n*STATIC\n" + _point_load(tip, -1.0, 3)
                    + "*NODE FILE\nU\n*EL FILE\nS\n*END STEP\n")
            _solve(work, nodes, elems, step, {"FIX": _on(nodes, 0, 0.0)})
            peak, at = _frd_peak_von_mises(work / "job.frd")
            where = ", ".join(f"{c:.2f}" for c in nodes[at])
            print(f"corner C3D10 h_corner={h}: nodes={len(nodes)}, peak von Mises = {peak:.4f} MPa per N "
                  f"at ({where})")


if __name__ == "__main__":
    tasks = {"modal": modal, "buckling": buckling, "sheet": sheet, "corner": corner}
    chosen = sys.argv[1:] or ["all"]
    for name in (tasks if "all" in chosen else chosen):
        tasks[name]()
