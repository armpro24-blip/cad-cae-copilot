"""Screen saved cae.analyze_step results for the redesign plate brief.

Assumes linear static response (not recorded in the JSON), unchanged geometry
and mesh per candidate, full -X clamp, and only the uniform +X face load
scaling along -Z. Predictions are for peak displacement only, not strength
or safety. Different mesh targets and thin walls limit comparison accuracy.
"""

import argparse
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
MATERIAL = {"name": "Al", "youngs_modulus_mpa": 69000, "poisson_ratio": 0.33,
            "density_kg_m3": 2700}


def positive(value, name):
    """Require a positive finite number, not a JSON boolean or string."""
    if type(value) not in (int, float) or not 0 < value < math.inf:
        raise ValueError(f"{name} must be a positive finite number")
    return value


def baseline(path):
    """Read a single successful solve matching the demo's physical setup."""
    data = json.loads(path.read_text(encoding="utf-8"))
    args, result = data["args"], data["result"]
    if (result["tool"] != "cae.analyze_step" or result["status"] != "ok"
            or result["ok"] is not True or result["solver_execution_performed"] is not True
            or result["large_deformation"]["large"] is not False):
        raise ValueError("expected a successful small-displacement solve")

    force = positive(args["load"]["force_n"], "force_n")
    mesh = positive(args["mesh_size_mm"], "mesh_size_mm")
    if args != {"step_path": args["step_path"], "material": MATERIAL, "fix": "-X",
                "load": {"at": "+X", "direction": "-Z", "force_n": force},
                "mesh_size_mm": mesh}:
        raise ValueError("expected demo material, clamp and load only")
    setup = result["setup"]
    resolved = setup["resolved"]
    load = resolved["load"]
    direction = load["direction"]
    if (setup["load_share_basis"] != "single_face"
            or not resolved["fix"]["why"].startswith("-x:")
            or not load["why"].startswith("+x:")
            or positive(load["total_force_n"], "total_force_n") != force
            or direction != [0, 0, -1] or any(isinstance(v, bool) for v in direction)
            or resolved["material"] != {
                "name": "Al", "elastic": {"youngs_modulus": 69000, "poisson_ratio": 0.33},
                "density": 2.7e-9}
            or positive(result["mesh"]["target_size_mm"], "target_size_mm") != mesh):
        raise ValueError("resolved setup or mesh differs from demo inputs")

    case = result["load_case_id"]
    metrics = result["metrics"]
    if not case or list(metrics) != [case]:
        raise ValueError("expected exactly the reported load case")
    peak = metrics[case]["max_displacement"]
    if peak["unit"] != "mm":
        raise ValueError("expected maximum displacement in mm")
    displacement = positive(peak["value"], "max_displacement")
    if displacement != result["large_deformation"]["max_displacement_mm"]:
        raise ValueError("inconsistent peak displacement")
    return force, displacement, mesh


def main():
    """Compare one or more result files without running a solver."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path,
                        default=[HERE / "lighter.json", HERE / "copilot.json"])
    parser.add_argument("--loads-n", nargs="+", type=float, default=[100, 105])
    parser.add_argument("--limit-mm", type=float, default=0.65)
    options = parser.parse_args()
    rows = []
    for path in options.files:
        try:
            force, displacement, mesh = baseline(path)
            limit = positive(options.limit_mm, "limit_mm")
            for load in options.loads_n:
                predicted = positive(displacement * (positive(load, "load") / force),
                                     "predicted displacement")
                verdict = "within" if predicted <= limit else "over"
                rows.append(f"{path.name} (mesh {mesh:g} mm, reference {force:g} N): "
                            f"{load:g} N -> {predicted:.9g} mm, {verdict} {limit:g} mm")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
            parser.error(f"{path}: invalid input: {exc}")
    print(__doc__, *rows, sep="\n")


if __name__ == "__main__":
    main()
