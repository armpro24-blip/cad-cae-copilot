"""Preflight the static recipe dialect before launching ccx."""
import json
import math
import zipfile
from pathlib import Path

from aieng.simulation.cae_setup_writer import authored_setup_document
from aieng.simulation.deck_generator import _LoadSurfaces, _fmt_card_number, _step_block
from aieng.simulation.surface_loads import _t6_nodal_integrals, facet_area, outward_normal

from . import simulation_runner as sr
from .cae_setup_intent import face_signature


def _direction(draft: dict) -> list[int]:
    sign, axis = draft["direction"]
    vector = [0, 0, 0]
    vector["XYZ".index(axis)] = 1 if sign == "+" else -1
    return vector


def selectors(draft: dict, bindings: dict) -> tuple[str, list[dict]]:
    """Translate geometric extrema into explicit setup pointers after unique binding."""
    fix = draft["fix"]
    if fix == "two_bottom":
        fix = " ".join("@face:" + bindings[k]["id"] for k in ("fix", "fix2"))
    elif isinstance(fix, dict):
        fix = "@face:" + bindings["fix"]["id"]
    loads = []
    for i, spec in enumerate(draft.get("loads", [draft]), 1):
        role = f"load_{i:03d}" if "loads" in draft else "load"
        at = spec.get("load_at")
        if at in (None, "highest_top"):
            at = "@face:" + bindings[role]["id"]
        loads.append(dict(at=at, force_n=spec["force_n"], direction=spec["direction"]))
    return fix, loads


def verify_authored_setup(package: Path, intent: dict) -> None:
    """Check original records before normalization can discard units, frames or targets."""
    draft, bindings = intent["draft"], intent["bindings"]
    with zipfile.ZipFile(package) as source:
        topology = json.loads(source.read("geometry/topology_map.json"))
        settings = json.loads(source.read("simulation/solver_settings.json"))
        if settings != {"analysis_type": "static", "solver": "CalculiX"} or "simulation/setup.yaml" in source.namelist():
            raise ValueError("Unexpected recipe solver settings or setup override")
        material = sr._canonical_material({"name": draft["material"], **intent["properties"]})
        fix, loads = selectors(draft, bindings)

        def target(role, selector):
            face = bindings[role]["id"]
            return dict(target=f"@face:{face}", target_selector=selector,
                        target_signature=face_signature(topology, face))

        supports = [dict(target(role, fix), id=f"bc_{i:03d}", type="fixed", dof_start=1, dof_end=3, value=0)
                    for i, role in enumerate(("fix", "fix2"), 1) if role in bindings]
        forces = [dict(target(f"load_{i:03d}" if "loads" in draft else "load", load["at"]),
                       id=f"load_{i:03d}", type="force", value_n=load["force_n"], direction=_direction(load))
                  for i, load in enumerate(loads, 1)]
        expected = {"materials": [material], "boundary_conditions": supports, "loads": forces}
        for key, records in expected.items():
            actual = json.loads(source.read(f"simulation/cae_imports/parsed_{key}.json"))
            if key == "loads":
                # Single-face area sharing can round-trip through force * area / area.
                for force, item in zip(forces, actual["loads"], strict=True):
                    if math.isclose(item["value_n"], force["value_n"], rel_tol=1e-12):
                        force["value_n"] = item["value_n"]
            if actual != authored_setup_document(key, records, authored_by="cae.setup_static"):
                raise ValueError(f"Recipe {key} differ from approved setup")


def _verify_face(surfaces: _LoadSurfaces, name: str, face: dict) -> None:
    facets = surfaces.facets(name)
    nodes = surfaces.nodes
    ids = {n for f in facets for n in (*f.corners, *f.midsides)}
    box = face["bbox"]
    normal = face["normal"]
    if not facets or ids != set(surfaces.nsets[name]) or not math.isclose(
        sum(sum(_t6_nodal_integrals(f, nodes).values()) if f.midsides else facet_area(f, nodes)
            for f in facets), face["area_mm2"], rel_tol=sr._AREA_MATCH_RTOL
    ):
        raise ValueError(f"Incomplete recipe surface {name}")
    if not all(sr._within_bbox(nodes[n], box, 1e-4) for n in ids) or not all(
        math.dist(outward_normal(f, nodes), normal) < 1e-4 for f in facets
    ):
        raise ValueError(f"Recipe surface {name} outside approved physical face")


def _resultant(step, surfaces, expected) -> list[float]:
    # Independently sum emitted CLOADs, including rounding at eight significant digits.
    rows = iter(step[step.index("*CLOAD") + 1:step.index("*NODE FILE")])
    resultant = [0.0, 0.0, 0.0]
    for force in expected:
        shares = surfaces.nodal_shares(force["target"])
        if not shares:
            raise ValueError("Missing surface traction weights")
        values = []
        for node in sorted(shares):
            number, dof, value = next(rows, "").split(",")
            if int(number) != node or int(dof) != force["dof"]:
                raise ValueError("Wrong recipe load node or DOF")
            values.append(float(value))
        total = math.fsum(values)
        if not math.isclose(total, force["value"], rel_tol=1e-7):
            raise ValueError("Recipe resultant differs from approved force")
        resultant[force["dof"] - 1] += total
    if next(rows, None) is not None:
        raise ValueError("Unexpected additional recipe load")
    return resultant


def retained_resultant(deck: str, draft: dict, bindings: dict) -> list[float]:
    """Recheck the recorded faces and emitted traction step without building a new mesh."""
    surfaces = _LoadSurfaces(deck)
    _verify_face(surfaces, "BC_001", bindings["fix"])
    expected = []
    for i, load in enumerate(draft["loads"], 1):
        role = f"load_{i:03d}"
        _verify_face(surfaces, role.upper(), bindings[role])
        direction = _direction(load)
        axis = next(j for j, value in enumerate(direction) if value)
        expected.append(dict(target=role.upper(), dof=axis + 1, value=direction[axis] * load["force_n"]))
    step = _step_block("static", None, expected, [], surfaces)
    lines = [s.strip() for s in deck.splitlines() if s.strip() and not s.strip().startswith("**")]
    if lines[lines.index(step[0]):] != step[:-1] + ["*NODE PRINT,NSET=BC_001,TOTALS=ONLY", "RF", "*END STEP"]:
        raise ValueError("Retained loads differ from recorded recipe")
    return _resultant(step, surfaces, expected)


def verify_deck(intent: dict, deck: str, mesh: str, setup: dict, mapping: dict,
                nsets: dict, methods: dict, size: float) -> str:
    """Require the canonical model and traction step before adding approved output requests."""
    draft, bindings = intent["draft"], intent["bindings"]
    props = intent["properties"]
    name = draft["material"]
    loads = draft.get("loads", [draft])
    supports = {"BC_001": bindings["fix"]}
    if "fix2" in bindings:
        supports["BC_002"] = bindings["fix2"]
    material = setup["materials"][name]
    if (size != draft["mesh_size_mm"] or setup["material_name"] != name
            or set(setup) != {"materials", "material_name", "loads", "boundary_conditions", "synthesized_from"}
            or set(setup["materials"]) != {name}
            or set(material) != {"youngs_modulus_mpa", "poisson_ratio", "density_kg_m3"}
            or any(not math.isclose(material[k], props[k], rel_tol=1e-7)
                   for k in ("youngs_modulus_mpa", "poisson_ratio", "density_kg_m3"))
            or setup["boundary_conditions"] != [dict(target_feature=k.lower(), type="fixed",
                                                     dof_start=1, dof_end=3, value=0) for k in supports]
            or len(setup["loads"]) != len(loads)):
        raise ValueError("Normalized recipe setup differs from approval")
    targets = dict(supports)
    expected = []
    for i, (load, spec) in enumerate(zip(setup["loads"], loads), 1):
        key = f"load_{i:03d}"
        direction = _direction(spec)
        if (set(load) != {"target_feature", "value_n", "direction"}
                or load["target_feature"] != key or load["direction"] != direction
                or not math.isclose(load["value_n"], spec["force_n"], rel_tol=1e-12)):
            raise ValueError("Normalized recipe load differs from approval")
        targets[key.upper()] = bindings[key if "loads" in draft else "load"]
        axis = next(j for j, value in enumerate(direction) if value)
        expected.append(dict(target=key.upper(), dof=axis + 1, value=direction[axis] * load["value_n"]))
    if (len(mapping["mappings"]) != len(targets)
            or {m["cae_entity"] for m in mapping["mappings"]} != targets.keys() or set(nsets) != targets.keys()
            or any(m["face_ids"] != [targets[m["cae_entity"]]["id"]] for m in mapping["mappings"])
            or any(methods[k] != "mesh_surface" for k in targets)):
        raise ValueError("Recipe requires exact face bindings")

    # Exact card comparison also excludes local transforms, extra steps, loads or restraints.
    lines = [s.strip() for s in deck.splitlines() if s.strip() and not s.strip().startswith("**")]
    source, _ = sr.build_source_deck_from_mesh(mesh, setup, nsets)
    model = [s.strip() for s in source.splitlines()] + [
        f"*MATERIAL, NAME={name.upper()}", "*ELASTIC",
        f"{_fmt_card_number(props['youngs_modulus_mpa'])}, {_fmt_card_number(props['poisson_ratio'])}",
        "*DENSITY", _fmt_card_number(props["density_kg_m3"] * 1e-12),
        "*BOUNDARY", *(f"{k}, 1, 3, 0" for k in supports),
    ]
    if (lines[0] != "*HEADING" or any(s.startswith("*") for s in lines[1:3])
            or lines[3:3 + len(model)] != model):
        raise ValueError("Recipe deck mesh, material or restraints differ from approval")
    surfaces = _LoadSurfaces(deck)
    for target, face in targets.items():
        _verify_face(surfaces, target, face)
    step = lines[3 + len(model):]
    if step != _step_block("static", None, expected, [], surfaces):
        raise ValueError("Recipe deck step or distributed force differs from approval")

    resultant = _resultant(step, surfaces, expected)
    intent["evidence"].update(units="mm-N-MPa-tonne", frame="global", resultant_n=resultant,
                              fix_nodes=sum(len(nsets[k]) for k in supports),
                              load_nodes=len(set().union(*(nsets[f["target"]] for f in expected))))
    if not deck.rstrip().endswith("\n*END STEP"):
        raise ValueError("Unexpected recipe step ending")
    prints = ""
    if "distance_mm" in intent:
        import numpy as np
        from aieng.simulation.scoped_measurements import _gauss_points
        from aieng.simulation.surface_loads import parse_mesh

        nodes, elements, _ = parse_mesh(deck)
        if not elements or any(kind != "C3D10" for _, kind, _ in elements):
            raise ValueError("Scoped checks require a C3D10 mesh")
        coordinates = np.array([[nodes[n] for n in conn] for _, _, conn in elements])
        if intent.get("local") is not None:
            from .recipe_mesh import probe_mesh

            fixed = set().union(*(surfaces.nsets[k] for k in supports))
            intent["evidence"].update(elements=len(elements), free_dofs=3 * (len(nodes) - len(fixed)))
            probe_mesh(intent["local"], intent["evidence"], size, coordinates)
        points = _gauss_points(coordinates)
        if not (intent["distance_mm"](points) >= draft["checks"][-1]["exclusion_mm"]).any():
            raise ValueError("No eligible integration points. Review exclusion_mm and supports.")
        prints = "*EL PRINT,ELSET=EALL\nS,COORD\n"
    prints += "".join(f"*NODE PRINT,NSET={k},TOTALS=ONLY\nRF\n" for k in supports)
    return deck.rstrip().removesuffix("*END STEP") + prints + "*END STEP\n"


_PEAK_NODE_LIMIT = 8


def read_results(intent: dict, deck: str, frd: Path, dat: Path, *, peak_nodes: dict | None = None) -> None:
    """Check balance and optionally collect comparison-only peaks outside logged evidence."""
    evidence = intent["evidence"]
    bindings = intent["bindings"]
    fixed = {bindings[k]["id"] for k in ("fix", "fix2") if k in bindings}
    with dat.open() as stream:
        rows = (line.split() for line in stream if line.strip())
        totals = [(header, next(rows, [])) for header in rows if header[:2] == ["total", "force"]]
    if len(totals) != len(fixed):
        raise ValueError("Missing or duplicate recipe support reaction")
    vectors = []
    for i, (header, data) in enumerate(totals, 1):
        if header[:-1] != f"total force (fx,fy,fz) for set BC_{i:03d} and time".split() or float(header[-1]) != 1:
            raise ValueError("Missing final recipe support reaction")
        vector = list(map(float, data))
        if len(vector) != 3 or not all(map(math.isfinite, vector)):
            raise ValueError("Invalid recipe support reaction")
        vectors.append(vector)
    reaction = [math.fsum(axis) for axis in zip(*vectors)]
    draft = intent["draft"]
    if "loads" in draft:
        from aieng.simulation.force_balance import _loads_and_supports

        # DAT RF includes applied loads on restrained DOFs. Subtract their
        # emitted (rounded and superposed) values, not the whole face force.
        _, supports, applied, *_ = _loads_and_supports(deck)
        held = set().union(*supports.values())
        for axis in range(3):
            reaction[axis] -= math.fsum(v for dof, v in applied.items() if dof in held and dof[1] == axis)
    residual = math.dist(reaction, [-x for x in evidence["resultant_n"]])
    tolerance = sum(load["force_n"] for load in draft.get("loads", [draft])) * 1e-5
    evidence.update(reaction_n=reaction, residual_n=residual, balance_tolerance_n=tolerance)
    if residual > tolerance:
        raise ValueError("Recipe support reactions do not balance the applied force")
    if "loads" in draft:
        from aieng.simulation.force_balance import force_balance
        from aieng.simulation.frd_result_extractor import parse_frd_steps
        from aieng.simulation.scoped_measurements import _StaticResults

        # A duplicate FRD node can otherwise overwrite its first value in the face sampler.
        datasets = parse_frd_steps(frd)
        fields = datasets.get("DISP", [])
        if len(fields) != 1 or fields[0].get("invalid_block") or not frd.read_bytes().rstrip().endswith(b"9999"):
            raise ValueError("Missing, ambiguous or incomplete displacement results")
        # A force total cannot detect a missing couple. Require the complete
        # nodal RF field from the same static step as the displacement.
        forces = datasets.get("FORC", [])
        if len(forces) != 1 or forces[0].get("invalid_block") or forces[0]["step"] != fields[0]["step"]:
            raise ValueError("Missing, ambiguous or incomplete nodal forces")
        balance = force_balance(deck, forces)
        evidence["nodal_balance"] = balance
        if balance["status"] != "balanced":
            raise ValueError("Recipe nodal force and moment balance not verified")
        run = _StaticResults(deck)
        samples = {}
        for i, load in enumerate(draft["loads"], 1):
            role = f"load_{i:03d}"
            ids = set(run._sets[role.upper()])
            samples[role] = run._face_displacement(
                frd, frd.name, ids, role, [bindings[role]["id"]], load["component"]
            )
            if peak_nodes is not None:
                axis = ("Ux", "Uy", "Uz").index(load["component"])
                values = fields[0]["node_data"]
                maximum = samples[role]["sampled_max"]
                winners = sorted(n for n in ids if abs(values[n][axis]) == maximum)
                peak_nodes[role] = dict(
                    face_node_count=len(ids), peak_node_count=len(winners),
                    nodes=[dict(node=n, sampled_location_mm=list(run._nodes[n])) for n in winners[:_PEAK_NODE_LIMIT]],
                    truncated=len(winners) > _PEAK_NODE_LIMIT,
                )
        evidence["loads"] = samples
        if "retain_results" in intent:
            intent["retain_results"](deck, frd, dat)
    if "distance_mm" in intent:
        from aieng.simulation.scoped_measurements import measure_verified_static

        options = {}
        if intent["draft"].get("local_hotspot") == "competing_peaks":
            from functools import partial
            from .recipe_hotspots import observe

            options["observe_ips"] = partial(observe, intent["local"], evidence)
        evidence.update(measure_verified_static(
            deck, frd, dat, bindings["load"]["id"], fixed, intent["distance_mm"],
            intent["draft"]["checks"][-1]["exclusion_mm"], **options))
