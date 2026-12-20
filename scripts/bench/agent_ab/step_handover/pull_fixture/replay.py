"""Rebuild the four CAD models and replay archived fields. No solver launch."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile

import trial
from app.edit_review import review_edits


def replay():
    archive = json.loads(Path(__file__).with_name("result.json").read_text(encoding="utf-8"))
    assert archive["setup"] == trial.SETUP and archive["limits"] == trial.LIMITS
    assert archive["tool_diameter_mm"] == trial.ACCESS["tool_diameter_mm"]
    records = {}
    with TemporaryDirectory() as tmp:
        settings = SimpleNamespace(projects_root=Path(tmp))
        for name, depth in trial.DEPTHS.items():
            case = archive["cases"][name]
            step, _, pkg, evidence = trial.prepare(settings, name, depth)
            assert depth == case["depth_mm"] and abs(evidence["mass_g"] - case["mass_g"]) < 1e-6
            access = trial.screen(step)
            with ZipFile(pkg) as z:
                topology = json.loads(z.read("geometry/topology_map.json"))
                mapping = json.loads(z.read("simulation/cae_mapping.json"))
            rows = [dict(row, mesh_size_mm=row["size"], status=row["solve_status"])
                    for row in case["solves"]]
            records[name] = dict(value=depth, topology=topology, setup=trial.SETUP,
                                 mapping=mapping, cnc_access=access, solves=rows)
    limits = dict(density=2700, stress_limit=trial.LIMITS["max_von_mises_stress"],
                  displacement_limit=trial.LIMITS["max_displacement"])
    baseline = records.pop("stock")
    review = review_edits(baseline, list(records.values()), **limits)
    assert review["solve_count"] == len(archive["attempts"])
    print("Paired review:", review["baseline"]["reason"], "verified:", review["verified"])
    for name, raw in records.items():
        # Show independent screening results even if the baseline blocks the paired decision.
        screen = review_edits(raw, [], **limits)["baseline"]
        print(name, raw["cnc_access"]["status"], screen["reason"], screen.get("margins"))
    assert not review["verified"] and review["recommended"] is None
    return review


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions for replay")
    replay()
