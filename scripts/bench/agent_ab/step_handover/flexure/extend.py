"""Extend a guarded R22 trial in empty scratch with at most two local solves."""
from functools import partial
import json
from pathlib import Path
from shutil import copyfile
import sys
import time
from unittest.mock import patch

import numpy as np

import run
from app import cae_recipe, recipe_deck, recipe_hotspots, recipe_mesh
from app.recipe_distance import support_distance
from redesign import build_tapered
from surface import NODE_PRINT, verified_field


def targets(points, vm):
    """Cover both 135 MPa IP clouds, including ties, with padded sizing balls."""
    result = []
    for sign in (1, -1):
        core = points[(points[:, 2] >= 8) & (sign * points[:, 0] > 0) & (vm >= 135)]
        if not len(core):
            raise ValueError("Missing shoulder core")
        center = core.mean(0)
        radius = np.linalg.norm(core - center, axis=1).max() + .5
        if radius > 3:
            raise ValueError("Core spread exceeds local sizing budget")
        result.append((center.tolist(), float(radius)))
    return result


def inspect_field(index, row):
    """Verify retained tensors before using them to size the next mesh."""
    _, _, printed, points, error = verified_field(index, row, (69000, .33))
    a, b, c, d, e, f = printed.T
    vm = np.sqrt(((a-b)**2 + (b-c)**2 + (a-c)**2)/2 + 3*(d*d + e*e + f*f))
    peak = vm[points[:, 2] >= 8].max()
    np.testing.assert_allclose(peak, row["stress"]["sampled_max"])
    active = (points[:, 2] >= 8) & (vm >= .9 * peak)
    row.update(competitor_ips=int(active.sum()), max_component_error_mpa=float(error[active].max()))
    return points, vm


def plan(index, row):
    """Stop sizing if displacement recovery disagrees with competing printed tensors."""
    points, vm = inspect_field(index, row)
    if row["max_component_error_mpa"] > .2 or not row["competitors_covered"]:
        raise ValueError("Unverified or uncovered competitors")
    return targets(points, vm)


def install(field, local, size):
    """Combine the fixed guard field and two tighter adaptive balls."""
    balls = []
    for centers, radius, target, thickness in [
        (local["centers_mm"], local["rules"]["core_radius_mm"], local["outer"], local["rules"]["transition_mm"]),
        *[([center], r, local["inner"], 2) for center, r in local["balls"]],
    ]:
        for center in centers:
            ball = field.add("Ball")
            balls.append(ball)
            for axis, value in zip("XYZ", center, strict=True):
                field.setNumber(ball, axis + "Center", value)
            for key, value in dict(Radius=radius, Thickness=thickness, VIn=target, VOut=size).items():
                field.setNumber(ball, key, value)
    minimum = field.add("Min")
    field.setNumbers(minimum, "FieldsList", balls)
    field.setAsBackgroundMesh(minimum)


def solve(index, local, draft, record, step, topo, tools, distance):
    row = dict(level=index, outer_mm=local["outer"], inner_mm=local["inner"], balls=local["balls"])
    started = time.monotonic()

    def screen():
        if row["elements"] > 30000 or tools != cae_recipe._scoped_tools() or row.get("reserved"):
            raise ValueError("Mesh, solver or budget changed")
        row["reserved"] = True

    def archive(deck, frd, dat, *args, **kwargs):
        Path(f"{index}.inp").write_bytes(deck.encode())
        copyfile(frd, f"{index}.frd")
        copyfile(dat, f"{index}.dat")
        return run.measure_verified_static(deck, frd, dat, *args, **kwargs)

    verify = recipe_deck.verify_deck

    def precise_deck(*args, **kwargs):
        deck = verify(*args, **kwargs)
        return deck.removesuffix("*END STEP\n") + NODE_PRINT + "*END STEP\n"

    intent = {k: record[k] for k in ("draft", "properties", "bindings")}
    intent.update(local=local, evidence=row, distance_mm=distance, reserve=screen)
    # Benchmark only: retain the production probe and its thresholds at each new size.
    factors = (*recipe_mesh._TARGET[:2], local["outer"]/draft.mesh_size_mm)
    with patch.object(recipe_mesh, "_TARGET", factors), patch.object(recipe_mesh, "install_field", install), \
            patch.object(recipe_deck, "verify_deck", precise_deck), \
            patch("aieng.simulation.scoped_measurements.measure_verified_static", archive):
        result = cae_recipe._solve(partial(run.runtime.invoke_tool, "cae.setup_static"),
                                   draft, step, topo, intent)
    if result["status"] != "success" or not result.get("solver_executed"):
        raise ValueError(result.get("error") or result["status"])
    row.update(elapsed_s=time.monotonic()-started, accuracy=result["mesh_accuracy"])
    Path(f"{index}.json").write_text(json.dumps(row, allow_nan=False))
    if row["accuracy"]["band"] != "reliable" or not row["competitors_covered"]:
        raise ValueError("Unreliable mesh or lost competitor")
    return row


def main(source):
    """Use a fresh project and the original geometry, bindings and gates."""
    base = Path.cwd()
    if any(base.iterdir()) or not __debug__:
        raise SystemExit("Use empty scratch and enable assertions")
    trial = json.loads((source / "result.json").read_text())
    levels = trial["evidence"]["levels"]
    assert trial["status"] == "completed" and len(levels) == 3
    for suffix in ("inp", "dat", "frd"):
        copyfile(source / f"2.{suffix}", f"0.{suffix}")
    rows = [levels[-1]]
    balls = plan(0, rows[0])
    step_path = Path("spring.step")
    copyfile(source / step_path, step_path)
    build_tapered(Path("reference.step"), 22)
    assert step_path.read_bytes().split(b"DATA;")[1] == Path("reference.step").read_bytes().split(b"DATA;")[1]
    shape = run.cq.importers.importStep(str(step_path)).val()
    assert shape.isValid() and len(shape.Solids()) == 1
    run.create_app(run.Settings(platform_root=base, workspace_root=base, data_root=base / "data",
                                aieng_root=run.ROOT / "aieng", sample_step=step_path.resolve()))
    package = base / "spring.aieng"
    run.import_step_package(step_path, package, overwrite=False)
    run.extract_topology_package(package, backend="occ")
    draft = cae_recipe._Draft.model_validate(trial["draft"])
    preview, record, step, topo, _ = cae_recipe._prepare(package, "extension", draft)
    for key in ("bindings", "properties", "step_sha256"):
        assert trial[key] == json.loads(json.dumps(preview[key]))
    assert trial["tools"] == cae_recipe._scoped_tools() and trial["local_rules"] == record["local_rules"]
    assert draft.force_n == 9600 and draft.direction == "+Z" and draft.fix == "bottom"
    assert draft.load_at == "highest_top" and draft.material == "Al6061-T6" and draft.mesh_size_mm == 2.65
    assert draft.local_hotspot == "competing_peaks" and draft.checks[-1].exclusion_mm == 8
    assert [c.limit for c in draft.checks] == [.4, 150]
    distance = support_distance(step, [record["bindings"]["fix"]])
    probe = rows[0]["mesh_probe"]
    rules = record["local_rules"]
    local = dict(level=2, rules=rules, centers_mm=probe["centers_mm"],
                 regions_mm=[h["ball_centers_mm"] for h in rows[0]["hotspots"]],
                 _baseline=probe["baseline"], _previous=probe["current"])
    assert local["centers_mm"] == [c for region in local["regions_mm"] for c in region]
    for i, (outer, inner) in enumerate(((.535, .425), (.44, .345)), 1):
        local.update(outer=outer, inner=inner, balls=balls)
        row = solve(i, local, draft, record, step, topo, trial["tools"], distance)
        rows.append(row)
        if i == 1:
            balls = plan(i, row)
    report(rows, record)


def report(rows, record):
    """Retain the final diagnostic even when further sizing is blocked."""
    rules = record["local_rules"]
    inspect_field(2, rows[2])
    metrics = [dict(displacement=r["displacement"]["bernstein_upper_bound"],
                    stress=r["stress"]["sampled_max"], peak_mm=r["stress"]["sampled_location_mm"]) for r in rows]
    summary = dict(levels=rows, final_sizing_check=rows[2]["max_component_error_mpa"] <= .2,
                   sensitivity=cae_recipe._local_decision(metrics, rules),
                   hotspot_trends=recipe_hotspots.summarize(rows, rules, 150),
                   design_limits_met=all(m["displacement"] <= .4 and m["stress"] <= 150 for m in metrics))
    Path("result.json").write_text(json.dumps(dict(status="completed", evidence=summary, local_rules=rules,
                                                   properties=record["properties"]), allow_nan=False))
    print(summary["sensitivity"], summary["hotspot_trends"], "Final sizing check:", summary["final_sizing_check"])


if __name__ == "__main__":
    main(Path(sys.argv[1]))
