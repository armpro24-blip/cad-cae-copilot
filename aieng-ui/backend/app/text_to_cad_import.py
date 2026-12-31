"""Import a local text-to-cad static study into a new Workbench project."""

import argparse
import json
import math
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from .config import Settings
from .external_study import METRICS, STAMP, SUMMARY, VTU, current_study, study_stamp


def _previous(settings: Settings, project_id: str) -> dict:
    from .project_io import require_project_package

    with ZipFile(require_project_package(settings, project_id)) as archive:
        if not current_study(archive):
            raise ValueError("Previous project has no current external study")
        study = json.loads(archive.read(SUMMARY))
        if study["source"] != "text-to-cad":
            raise ValueError("Expected a text-to-cad project")
        return {"project_id": project_id, **{key: study[key] for key in METRICS}}


def _face(entities: list[dict], surface: dict) -> str:
    # STEP face numbers are not stable across geometry kernels.
    matches = [
        item["id"] for item in entities
        if item["type"] == "face" and item["surface_type"] == "plane"
        and math.isclose(item["area"], surface["area_mm2"], rel_tol=1e-5)
        and all(abs(x - y) <= 1e-5 for x, y in zip(item["bounding_box"], surface["box_mm"], strict=True))
    ]
    if len(matches) != 1:
        raise ValueError(f"Expected one matching Workbench face; found {len(matches)}")
    return "@face:" + matches[0]


def _setup(package: Path, spec: dict, result: dict) -> None:
    from .runtime import invoke_tool

    with ZipFile(package) as archive:
        entities = json.loads(archive.read("geometry/topology_map.json"))["entities"]
    vector = result["force_n"]
    force = math.hypot(*vector)
    material = spec["material"]
    setup = invoke_tool("cae.setup_static", {
        "package_path": str(package),
        "fix": _face(entities, result["fixed"]),
        "load": {"at": _face(entities, result["loaded"]), "force_n": force,
                 "direction": [component / force for component in vector]},
        "mesh_size_mm": spec["mesh"]["size_mm"],
        "material": {"youngs_modulus_mpa": material["E_MPa"], "poisson_ratio": material["nu"],
                     "yield_strength_mpa": material["yield_MPa"]},
    })
    if setup["status"] != "ok":
        raise ValueError(setup["message"])


def _stage(settings: Settings, prefix: Path, previous: dict | None) -> str:
    from .main import convert_asset, import_aieng_file, validate_aieng_file
    from .project_io import default_project, project_dir, require_project_package, save_project
    from .text_to_cad_validation import validate_study
    from .vtu_importer import extract_vtu_field

    project = default_project(prefix.name)
    pid = project["id"]
    project["source_step"] = "source/model.step"
    save_project(settings, project)
    source = project_dir(settings, pid) / "source"
    # Validate exactly the bytes to be imported, even if the original files change.
    step = shutil.copyfile(str(prefix) + ".step", source / "model.step")
    study = shutil.copyfile(str(prefix) + ".json", source / "study.json")
    deck = shutil.copyfile(prefix / "ccx.inp", settings.data_root / "ccx.inp")
    vtu = shutil.copyfile(prefix / "result.vtu", settings.data_root / "result.vtu")
    result = validate_study(step, study, deck, vtu)
    if import_aieng_file(settings, pid)["topology_backend"] != "occ":
        raise ValueError("Real STEP topology required; install the Workbench CAD dependencies")
    package = require_project_package(settings, pid)
    _setup(package, json.loads(study.read_bytes()), result)

    summary = {"source": "text-to-cad", "previous": previous, **{key: result[key] for key in METRICS}}
    with ZipFile(package, "a", compression=ZIP_DEFLATED) as archive:
        archive.write(study, "simulation/study.json")
        archive.write(deck, "simulation/ccx.inp")
        archive.write(vtu, VTU)
        archive.writestr(SUMMARY, json.dumps(summary, allow_nan=False))
    with ZipFile(package, "a") as archive:
        archive.writestr(STAMP, study_stamp(archive))
    for field, peak in (("von_mises", "peak_mpa"), ("disp_magnitude", "peak_mm")):
        display = extract_vtu_field(package, field)
        if not display or display["warnings"] or not math.isclose(display["max_value"], result[peak], abs_tol=1e-6):
            raise ValueError(f"Workbench cannot display the validated {field} field")
    if not validate_aieng_file(settings, pid)["ok"]:
        raise ValueError("Imported package failed Workbench format validation")
    preview = convert_asset(settings, pid)
    if preview["status"] != "ok":
        raise ValueError(preview["message"])
    return pid


def _import(prefix: Path, previous_id: str | None, cad: str | None) -> str:
    from .project_io import project_dir

    settings = Settings.from_env()
    previous = _previous(settings, previous_id) if previous_id is not None else None
    if cad is not None:
        for suffix in (".step", ".json"):
            if not Path(str(prefix) + suffix).is_file():
                raise ValueError(f"Missing input: {prefix}{suffix}")
        prefix.mkdir(exist_ok=False)
        subprocess.run([cad, "step", "solve", str(prefix) + ".step", "--study",
                        str(prefix) + ".json", "--out", str(prefix), "--deck"],
                       stdin=subprocess.DEVNULL, check=True, timeout=600)

    settings.projects_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=settings.data_root) as tmp:
        staged = replace(settings, data_root=Path(tmp))
        pid = _stage(staged, prefix, previous)
        destination = project_dir(settings, pid)
        if destination.exists():
            raise FileExistsError(destination)
        project_dir(staged, pid).rename(destination)
    return pid


def main() -> None:
    """Run the local import CLI without a running Workbench server."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", type=Path, help="PREFIX.step, PREFIX.json and PREFIX/{ccx.inp,result.vtu}")
    parser.add_argument("--previous", metavar="PROJECT_ID", help="Include a prior project's metrics")
    parser.add_argument("--solve", action="store_true", help="Run cad first; PREFIX directory must not exist")
    parser.add_argument("--cad", metavar="PATH", help="Trusted cad executable for --solve (default: cad)")
    args = parser.parse_args()
    if args.cad is not None and not args.solve:
        parser.error("--cad requires --solve")
    try:
        pid = _import(args.prefix.expanduser().absolute(), args.previous, (args.cad or "cad") if args.solve else None)
    except Exception as exc:
        parser.exit(1, f"Import failed: {exc}\n")
    print(f"Imported external study. Open Workbench with ?project={pid} (project {pid}).")


if __name__ == "__main__":
    main()
