"""Repack the published gripper study without launching CAD or a solver.

With the repository's aieng package on PYTHONPATH:
python package.py DESIGN_DIR carrier.aieng
DESIGN_DIR is the original design directory or an unpacked copy of carrier.aieng.
"""
import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from aieng import FORMAT_VERSION
from aieng.package import PACKAGE_DIRECTORIES, build_step_import_manifest
from aieng.simulation.frd_result_extractor import extract_computed_metrics


HERE = Path(__file__).resolve().parent
# Pin the screened preview, decks, fields and reactions to this reviewed study.
RAW_SHA256 = "f5917de8ddac2944dec2bcfc1acb58ffadf8fa9796b139810aeb149e5e0a6cf3"


def encode(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def add_interfaces(files: dict, geometry: dict, fine: dict) -> None:
    faces, features, rings, loads, fixed, mappings = [], [], [], [], [], []
    for i, (x, y, r, keep) in enumerate(geometry["bores_xy_r_keep_mm"]):
        face, feature = f"face_{i+1:03}", "hub" if not i else f"cup_{i}"
        faces.append(dict(id=face, type="face", surface_type="cylinder", center=[x, y, 6],
                          bounding_box=[x-r, y-r, 0, x+r, y+r, 12], area=24*math.pi*r,
                          axis=[0, 0, 1], radius=r))
        features.append(dict(id=feature, name=feature, type="bore", geometry_refs={"faces": [face]},
                             parameters=dict(center_xy_mm=[x, y], radius_mm=r, depth_mm=12,
                                             keep_radius_mm=keep)))
        rings.append(dict(feature_id=feature, reason=f"Keep the full 12 mm depth from radius {r} to {keep} mm.",
                          allowed_operations=[], forbidden_operations=["move", "resize", "remove"]))
        wall = fine["walls"][i]
        if [wall["x"], wall["y"]] != [x, y]:
            raise ValueError(f"Unmatched wall: {feature}")
        target = dict(target_feature=feature, target_face_ids=[face], target_pointers=[f"@face:{face}"])
        if i:
            loads.append(dict(id=f"load_{i:03}", type="force", value_n=-wall["Fz_N"],
                              direction=[0, 0, -1], **target))
        else:
            fixed.append(dict(id="bc_001", type="fixed", **target))
        mappings.append(dict(cae_entity=feature, cae_type="load_target" if i else "boundary_condition_target",
                             maps_to=dict(feature_id=feature, target_pointers=target["target_pointers"]),
                             mapping_method="resolved_from_pointer", mapping_status="mapped",
                             confidence="high", face_ids=[face]))
    topology = encode(dict(format_version=FORMAT_VERSION, entities=faces,
                           metadata={"scope": "Cylindrical bore walls only"}))
    files["geometry/topology_map.json"] = topology
    files["graph/feature_graph.json"] = encode(dict(format_version=FORMAT_VERSION, features=features))
    files["ai/protected_regions.json"] = encode(dict(format_version=FORMAT_VERSION, protected_regions=rings))
    # The elastic study has no yield strength. The legacy setup.yaml validator requires one.
    files["simulation/setup.json"] = encode(dict(
        schema_version="0.1", analysis_type="static_structural", loads=loads, boundary_conditions=fixed,
        materials={"AL": dict(youngs_modulus_mpa=fine["E_MPa"], poisson_ratio=fine["nu"],
                              density_kg_m3=geometry["density_kg_m3"])}))
    files["simulation/cae_mapping.json"] = encode(dict(
        format="aieng.cae_mapping", format_version=FORMAT_VERSION, mappings=mappings,
        topology_hash=sha256(topology).hexdigest(), source_files=["simulation/setup.json"],
        notes=["All four wall forces act together. The decks distribute them by quadratic face integration."]))


def build(design: Path, output: Path) -> None:
    """Build a deterministic archive from the original study or extracted members."""
    files = {}
    manifest = build_step_import_manifest("four_cup_gripper")
    # Use the model export timestamp rather than the time of repacking.
    manifest["created_by"] = dict(tool="robot_plate/package.py", created_at="2026-12-20T14:33:14")
    manifest["resources"]["simulation"]["setup"] = "simulation/setup.json"
    manifest["resources"]["results"].update(metrics="results/computed_metrics.json",
                                             review="results/design_review.json")
    files["manifest.json"] = encode(manifest)
    geometry = json.loads((HERE / "geometry.json").read_bytes())
    files["provenance/geometry.json"] = encode(geometry)
    for name, member in [("before", "geometry/blank.step"), ("after", "geometry/source.step")]:
        step = (HERE / f"{name}.step").read_bytes().replace(b"\r\n", b"\n")
        if sha256(step).hexdigest() != geometry[name]["sha256"]:
            raise ValueError(f"{name} STEP differs from screen")
        files[member] = step
    files["geometry/normalized.step"] = files["geometry/source.step"]

    raw = sha256()
    unpacked = (design / "manifest.json").is_file()

    def include(source: str, member: str) -> Path:
        path = design / (member if unpacked else source)
        files[member] = path.read_bytes()
        raw.update(files[member])
        return path

    include("after.stl", "geometry/preview.stl")
    coarse, fine = [json.loads((HERE / f"{name}.json").read_bytes()) for name in ("coarse", "fine")]
    for run, summary in [("run_001", coarse), ("run_002", fine)]:
        root = f"simulation/runs/{run}"
        base = f"h{summary['h_mm']}/plate"
        include(base + ".inp", root + "/solver_input.inp")
        member = root + "/outputs/result.frd"
        frd = include(base + ".frd", member)
        include(base + ".dat", root + "/outputs/result.dat")
        files[root + "/result.json"] = encode(summary)
        metrics = extract_computed_metrics(frd, source_files=[member], run_id=run)
        peak = metrics["load_cases"][0]["metrics"]["max_displacement"]["value"]
        if peak != round(summary["peak_mm"], 6) or summary["step_sha256"] != geometry["after"]["sha256"]:
            raise ValueError(f"{run} does not match the published study")
        if run == "run_002":
            files["results/computed_metrics.json"] = encode(metrics)
    if raw.hexdigest() != RAW_SHA256:
        raise ValueError("Expected the original screened preview and CalculiX files")
    add_interfaces(files, geometry, fine)
    files["provenance/study.json"] = encode(dict(
        model="carrier.py", simulation="solve.py", tools=["CadQuery", "Gmsh", "CalculiX 2.23"],
        source_directory="scripts/bench/agent_ab/step_handover/robot_plate",
        targets=dict(min_mass_reduction=0.4, peak_below_mm=0.1, min_web_mm=3, cutter_diameter_mm=6)))
    files["results/design_review.json"] = encode(dict(
        schema_version="1.0", title="Four-cup vacuum gripper", field="displacement",
        run_id="run_002", peak_mm=fine["peak_mm"],
        decision="Keep the crossed arms for the next design review. They meet both targets with a rigid hub.",
        details=[
            "The 38 mm arms preserve all five mounting rings. Mass falls from 698.332 to 399.282 g, a 42.8% cut against a 40% target.",
            "All four bore walls carry load together: 200 N each at +X and 100 N each at \u2212X, directed down along \u2212Z. The fixed hub reacts with 600 N.",
            "Reducing the mesh size cap from 4.5 to 3.2 mm raises peak displacement from 0.084089 to 0.084302 mm. The change is 0.000213 mm, with 0.015698 mm left to the 0.10 mm limit.",
        ],
        limitations=[
            "The mesh difference is not an error bound. Check mount flexibility, strength and fatigue before release.",
            "A 6 mm end mill had vertical access at all 3,044 samples. Check reach, holder clearance, fixturing and cut sequence on the machine.",
        ],
        evidence_sha256={path: sha256(data).hexdigest() for path, data in files.items()}))

    with ZipFile(output, "w") as archive:
        for path, data in sorted({**dict.fromkeys(PACKAGE_DIRECTORIES, b""), **files}.items()):
            info = ZipInfo(path)
            info.create_system = 3
            info.external_attr = (0o40755 << 16 | 16) if info.is_dir() else 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("design", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.design, args.output)
