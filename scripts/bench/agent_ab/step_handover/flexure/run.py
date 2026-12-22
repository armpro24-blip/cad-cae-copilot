"""Generate and screen a compressor suspension flexure in an empty scratch directory."""
import json
import argparse
from math import sqrt
from pathlib import Path
import sys
from functools import wraps
from shutil import copyfile
from unittest.mock import patch

import cadquery as cq

ROOT = Path(__file__).resolve().parents[5]
sys.path[:0] = [str(ROOT / "aieng-ui/backend"), str(ROOT / "aieng/src")]

from aieng.geometry.step_importer import import_step_package
from aieng.geometry.topology_extractor import extract_topology_package
from aieng.simulation.scoped_measurements import measure_verified_static
from app import runtime
from app.app_factory import create_app
from app.config import Settings
from app.project_io import default_project, project_dir, save_project


def build(step):
    """Use tangent 7 and 18 mm arcs on both sides of the spring."""
    dz = sqrt(25**2 - 21**2)
    a, b = 85 - dz, 85 + dz
    x, h = 3 + 7 * 21 / 25, dz * 18 / 25
    part = (cq.Workplane("XZ").moveTo(-16, 0).lineTo(16, 0)
            .lineTo(16, 20).lineTo(10, 20).lineTo(10, a)
            .radiusArc((x, 85-h), -7).threePointArc((6, 85), (x, 85+h))
            .radiusArc((10, b), -7).lineTo(10, 140).lineTo(-10, 140)
            .lineTo(-10, b).radiusArc((-x, 85+h), -7)
            .threePointArc((-6, 85), (-x, 85-h)).radiusArc((-10, a), -7)
            .lineTo(-10, 20).lineTo(-16, 20).close().extrude(2, both=True))
    assert part.val().isValid()
    cq.exporters.export(part, str(step))


def main():
    """Run one preview and at most three CalculiX attempts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uniform", action="store_true", help="Separate uniform 1.5 mm comparison")
    revision = parser.add_mutually_exclusive_group()
    revision.add_argument("--edited", action="store_true", help="Use the first widened flexure STEP")
    revision.add_argument("--tapered", action="store_true", help="Use the lighter R13 revision")
    revision.add_argument("--r22", action="store_true", help="Generate the longer R22 shoulder")
    options = parser.parse_args()
    uniform = options.uniform
    base = Path.cwd()
    if any(base.iterdir()):
        raise SystemExit("Run in an empty directory")
    step = base / "spring.step"
    if options.r22:
        from redesign import build_tapered

        build_tapered(step, 22)
    elif options.edited or options.tapered:
        copyfile(Path(__file__).with_name("edited.step" if options.edited else "tapered.step"), step)
    else:
        build(step)
    settings = Settings(platform_root=base, workspace_root=base, data_root=base / "data",
                        aieng_root=ROOT / "aieng", sample_step=step)
    create_app(settings)
    pid = save_project(settings, {**default_project("spring"), "aieng_file": "part.aieng"})["id"]
    path = project_dir(settings, pid) / "part.aieng"
    import_step_package(step, path, overwrite=True)
    extract_topology_package(path, backend="occ")
    draft = dict(material="Al6061-T6", fix="bottom", load_at="highest_top", force_n=9600,
                 direction="+Z", mesh_size_mm=2.65, local_hotspot="competing_peaks",
                 checks=[dict(metric="loaded_face_abs_uz_bound_mm", limit=.4),
                         dict(metric="peak_ip_mises_mpa", exclusion_mm=8, limit=150)])
    if uniform:
        draft.pop("local_hotspot")
        draft["mesh_size_mm"] = 1.5
    budget = 1 if uniform else 3
    args = dict(project_id=pid, draft=draft, solver_budget=budget, total_solver_budget=budget)
    result = runtime.invoke_tool("cae.preview_recipe", args)
    if result["status"] == "ready":
        levels = iter(range(3))

        @wraps(measure_verified_static)
        def archive(deck, frd, dat, *args, **kwargs):
            level = next(levels)
            copyfile(dat, base / f"{level}.dat")
            if options.tapered or options.r22:
                (base / f"{level}.inp").write_bytes(deck.encode())
                copyfile(frd, base / f"{level}.frd")
            return measure_verified_static(deck, frd, dat, *args, **kwargs)

        with patch("aieng.simulation.scoped_measurements.measure_verified_static", archive):
            result = runtime.invoke_tool("cae.run_recipe", dict(args, action="trial", token=result["token"]))
    (base / "result.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    print(result["status"], result.get("message"), result.get("solver_calls"))


if __name__ == "__main__":
    main()
