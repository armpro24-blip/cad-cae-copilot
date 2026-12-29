"""Unfold quadratic elements with gmsh's high-order optimizer, in a child process.

The optimizer moves nodes along the CAD surfaces and keeps every element, so the
mesh stays the size that was asked for. When it cannot reach a valid mesh it ends
the process with an uncaught C++ exception, which is why it never runs in this one.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

#: It took at most 4 s where it worked (122,503 elements) and 50 s on a torus where it did not.
TIME_LIMIT_S = 30.0

_SAVE_OPTIONS = {"Mesh.SaveAll": 1, "Mesh.SaveParametric": 1, "Mesh.Binary": 1}


def heal_geometry(gmsh: Any) -> None:
    """Join vertices that lie on each other, keeping every solid and its volume."""
    def volumes() -> list[float]:
        return sorted(gmsh.model.occ.getMass(*volume) for volume in gmsh.model.occ.getEntities(3))

    before = volumes()
    gmsh.model.occ.healShapes()
    gmsh.model.occ.synchronize()
    after = volumes()
    if len(after) != len(before) or any(abs(a - b) > 1e-4 * abs(b) for a, b in zip(after, before, strict=True)):
        raise RuntimeError("Healing the geometry would change its solids")


def load_geometry(gmsh: Any, step_path: Path, heal: bool = False) -> None:
    """The STEP as the mesher loads it, touching solids joined; tags repeat from run to run."""
    gmsh.model.add("model")
    gmsh.merge(str(step_path))
    gmsh.model.occ.synchronize()
    volumes = gmsh.model.occ.getEntities(3)
    if len(volumes) > 1:
        gmsh.model.occ.fragment(volumes, [])
        gmsh.model.occ.synchronize()
    if heal:
        heal_geometry(gmsh)


def _entity_boxes(gmsh: Any) -> list:
    return [(*entity, *(round(v, 6) for v in gmsh.model.getBoundingBox(*entity)))
            for entity in gmsh.model.getEntities()]


def optimized_nodes(gmsh: Any, step_path: Path, work_dir: Path, heal: bool = False,
                    timeout_s: float = TIME_LIMIT_S) -> dict[int, list[float]]:
    """New coordinates of the nodes that moved. Raises when the optimizer fails; the mesh here is untouched."""
    import numpy as np

    mesh_path, reply = work_dir / "folded.msh", work_dir / "unfolded.npz"
    previous = {name: gmsh.option.getNumber(name) for name in _SAVE_OPTIONS}
    try:
        for name, value in _SAVE_OPTIONS.items():
            gmsh.option.setNumber(name, value)
        gmsh.write(str(mesh_path))
    finally:
        for name, value in previous.items():
            gmsh.option.setNumber(name, value)
    backend = str(Path(__file__).resolve().parents[1])
    done = subprocess.run(
        [sys.executable, "-m", "app.mesh_fold_optimizer", str(step_path), str(mesh_path), str(reply),
         "heal" if heal else "as_is"],
        # An explicit environment: gmsh corrupts the one a child would inherit on Windows.
        env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, (backend, os.environ.get("PYTHONPATH"))))},
        stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=timeout_s)
    if done.returncode or not reply.exists():
        detail = (done.stderr.strip().splitlines() or ["no message"])[-1]
        raise RuntimeError(f"The high-order optimizer gave no mesh (exit code {done.returncode}: {detail})")
    with np.load(reply) as result:
        tags, xyz, boxes = result["tags"], result["xyz"].reshape(-1, 3), result["boxes"]
    own = np.array(_entity_boxes(gmsh))
    if own.shape != boxes.shape or not np.allclose(own, boxes, atol=1e-5):
        raise RuntimeError("The high-order optimizer loaded the geometry in another order")
    own_tags, own_xyz, _ = gmsh.model.mesh.getNodes()
    order, new_order = np.argsort(own_tags), np.argsort(tags)
    if not np.array_equal(own_tags[order], tags[new_order]):
        raise RuntimeError("The high-order optimizer returned other nodes")
    before, after = own_xyz.reshape(-1, 3)[order], xyz[new_order]
    moved = np.abs(after - before).max(axis=1) > 1e-9
    return dict(zip(own_tags[order][moved].tolist(), after[moved].tolist(), strict=True))


def _main(step_path: str, mesh_path: str, reply: str, heal: str) -> None:
    import gmsh
    import numpy as np

    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    load_geometry(gmsh, Path(step_path), heal == "heal")
    boxes = _entity_boxes(gmsh)
    gmsh.merge(mesh_path)
    gmsh.model.mesh.optimize("HighOrder")
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    np.savez(reply, tags=tags, xyz=xyz, boxes=np.array(boxes))


if __name__ == "__main__":
    _main(*sys.argv[1:5])
