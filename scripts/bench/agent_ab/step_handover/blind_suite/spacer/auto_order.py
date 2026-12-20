"""From an empty directory with aieng311 active: python -B <path>/auto_order.py --solve."""
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile

STEP = Path(__file__).resolve().with_name("final.step")
sys.path.insert(0, str(STEP.parent.parent))
import common

common.single_thread("CCX_NPROC_STIFFNESS", "NUMBER_OF_CPUS")
from aieng.geometry.backend import OCCGeometryBackend
from app import project_io
from app.mesh_convergence_runner import run_mesh_convergence


def prepare(settings):
    """Package the frozen STEP with the same aluminum and end-face loading."""
    step = STEP.read_bytes()
    topology = OCCGeometryBackend().extract_topology(step)
    assert [e["volume"] for e in topology["entities"] if e["type"] == "solid"] == [89856]

    def end_face(z):
        face, = (e for e in topology["entities"] if e["type"] == "face"
                 and e["area"] == 1920 and all(abs(v - z) < 1e-6 for v in e["bounding_box"][2::3]))
        return face["id"]

    mapping = {"mappings": [
        {"cae_entity": "BASE", "face_ids": [end_face(0)],
         "maps_to": {"feature_id": "base", "role": "fixed_support"}},
        {"cae_entity": "TOP", "face_ids": [end_face(60)],
         "maps_to": {"feature_id": "top", "role": "load_application"}},
    ]}
    setup = {
        "material_name": "Al",
        "materials": {"Al": {"youngs_modulus_mpa": 69000, "poisson_ratio": 0.33, "density_kg_m3": 2700}},
        "boundary_conditions": [{"target_feature": "base", "type": "fixed", "dof_start": 1, "dof_end": 3}],
        "loads": [{"target_feature": "top", "type": "force", "value_n": 3500, "direction": [0, 0, -1]}],
    }
    project = project_io.default_project("Spacer")
    project["aieng_file"] = "packages/spacer.aieng"
    project_io.save_project(settings, project)
    package = project_io.project_dir(settings, project["id"]) / project["aieng_file"]
    with ZipFile(package, "x") as archive:
        archive.writestr("geometry/model.step", step)
        archive.writestr("geometry/topology_map.json", json.dumps(topology))
        archive.writestr("simulation/setup.yaml", json.dumps(setup))
        archive.writestr("simulation/cae_mapping.json", json.dumps(mapping))
    return project["id"]


def main():
    if sys.argv[1:] != ["--solve"] or not __debug__ or any(Path.cwd().iterdir()):
        raise SystemExit("Use --solve in an empty directory with assertions enabled")
    from app import simulation_runner as sim

    reference = json.loads(STEP.with_name("quadratic.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256(STEP.read_bytes()).hexdigest()
    assert digest == reference["step_sha256"]
    sizes = reference["schedule_mm"]
    assert sizes == [8, 5, 3.3, 2.1]

    # Count actual launches, including any crash retries, and check the emitted loads.
    launch = sim._run_calculix
    attempts = []

    def checked_launch(inp, *args, **kwargs):
        assert len(attempts) < 6
        deck = inp.read_text()
        assert "69000, 0.33" in deck and "BASE, 1, 3, 0.0" in deck
        kind = deck.split("*ELEMENT, TYPE=")[1].split(",")[0]
        assert kind in ("C3D4", "C3D10")
        loads = deck.split("*CLOAD")[1].split("*")[0].strip().splitlines()
        forces = []
        for line in loads:
            _, dof, force = line.split(",")
            assert int(dof) == 3
            forces.append(float(force))
        total = sum(forces)
        assert abs(total + 3500) < 0.001
        attempts.append(dict(element_type=kind, loaded_nodes=len(forces), force_z_N=total))
        return launch(inp, *args, **kwargs)

    with TemporaryDirectory() as tmp:
        settings = SimpleNamespace(projects_root=Path(tmp))
        project_id = prepare(settings)
        sim._run_calculix = checked_launch
        try:
            result = run_mesh_convergence(settings, project_id, mesh_sizes=sizes, auto_order=True)
        finally:
            sim._run_calculix = launch

    assert result["status"] == "ok" and result["auto_order"]
    assert result["solved_count"] == len(result["solves"]) > 0, result
    assert result["initial_order"]["element_order"] == result["action_trace"][0]["element_order"]
    assert list(result["convergence"]) == [common.PEAK]
    report = dict(step_sha256=digest, model=reference["model"], cached_solves=0,
                  solver_attempts=attempts, solves=[])
    for key in ("auto_order", "initial_order", "mesh_sizes", "solved_count", "action_trace", "overall_verdict", "convergence"):
        report[key] = result[key]
    for row in result["solves"]:
        accuracy = row["mesh_accuracy"]
        assert accuracy["element_order"] == row["element_order"]
        assert not row["assumed_properties"] and row["element_count"] <= 90000
        report["solves"].append(dict(size_mm=row["size"], element_type=accuracy["element_type"],
                                     band=accuracy["band"], element_count=row["element_count"],
                                     node_count=row["node_count"],
                                     max_displacement_mm=row["metrics"][common.PEAK], warnings=row["warnings"]))
    with Path("initial_order.json").open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2, allow_nan=False)
        out.write("\n")
    print(result["overall_verdict"], result["action_trace"])


if __name__ == "__main__":
    main()
