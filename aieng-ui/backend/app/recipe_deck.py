"""Preflight the narrow, single-face static recipe dialect before launching ccx."""
import json
import math
import zipfile
from pathlib import Path

from aieng.simulation.cae_setup_writer import authored_setup_document
from aieng.simulation.deck_generator import _LoadSurfaces, _fmt_card_number, _step_block
from aieng.simulation.surface_loads import outward_normal, surface_area

from . import simulation_runner as sr
from .cae_setup_intent import face_signature


def _direction(draft: dict) -> list[int]:
    sign, axis = draft["direction"]
    vector = [0, 0, 0]
    vector["XYZ".index(axis)] = 1 if sign == "+" else -1
    return vector


def verify_authored_setup(package: Path, intent: dict) -> None:
    """Check original records before normalization can discard units, frames or targets."""
    draft, bindings = intent["draft"], intent["bindings"]
    with zipfile.ZipFile(package) as source:
        topology = json.loads(source.read("geometry/topology_map.json"))
        settings = json.loads(source.read("simulation/solver_settings.json"))
        if settings != {"analysis_type": "static", "solver": "CalculiX"} or "simulation/setup.yaml" in source.namelist():
            raise ValueError("Unexpected recipe solver settings or setup override")
        material = sr._canonical_material({"name": draft["material"], **intent["properties"]})
        expected = {"materials": material}
        for role, key, selector in (("fix", "boundary_conditions", "fix"), ("load", "loads", "load_at")):
            face = bindings[role]["id"]
            item = dict(target=f"@face:{face}", target_selector=draft[selector],
                        target_signature=face_signature(topology, face))
            if role == "fix":
                item.update(id="bc_001", type="fixed", dof_start=1, dof_end=3, value=0)
            else:
                item.update(id="load_001", type="force", value_n=draft["force_n"], direction=_direction(draft))
            expected[key] = item
        for key, record in expected.items():
            actual = json.loads(source.read(f"simulation/cae_imports/parsed_{key}.json"))
            if key == "loads" and math.isclose(actual["loads"][0]["value_n"], draft["force_n"], rel_tol=1e-12):
                # Single-face area sharing can round-trip through force * area / area.
                record["value_n"] = actual["loads"][0]["value_n"]
            if actual != authored_setup_document(key, [record], authored_by="cae.setup_static"):
                raise ValueError(f"Recipe {key} differ from approved setup")


def _verify_face(surfaces: _LoadSurfaces, name: str, face: dict) -> None:
    facets = surfaces.facets(name)
    nodes = surfaces.nodes
    ids = {n for f in facets for n in (*f.corners, *f.midsides)}
    box = face["bbox"]
    normal = face["normal"]
    if not facets or ids != set(surfaces.nsets[name]) or not math.isclose(
        surface_area(facets, nodes), face["area_mm2"], rel_tol=sr._AREA_MATCH_RTOL
    ):
        raise ValueError(f"Incomplete recipe surface {name}")
    if not all(sr._within_bbox(nodes[n], box, 1e-4) for n in ids) or not all(
        math.dist(outward_normal(f, nodes), normal) < 1e-4 for f in facets
    ):
        raise ValueError(f"Recipe surface {name} outside approved physical face")


def verify_deck(intent: dict, deck: str, mesh: str, setup: dict, mapping: dict,
                nsets: dict, methods: dict, size: float) -> str:
    """Require the canonical model and traction step; add only support reaction output."""
    draft, bindings = intent["draft"], intent["bindings"]
    props = intent["properties"]
    name = draft["material"]
    direction = _direction(draft)
    force = draft["force_n"]
    load, = setup["loads"]
    material = setup["materials"][name]
    if (size != draft["mesh_size_mm"] or setup["material_name"] != name
            or set(setup) != {"materials", "material_name", "loads", "boundary_conditions", "synthesized_from"}
            or set(setup["materials"]) != {name}
            or set(material) != {"youngs_modulus_mpa", "poisson_ratio", "density_kg_m3"}
            or set(load) != {"target_feature", "value_n", "direction"}
            or any(not math.isclose(material[k], props[k], rel_tol=1e-7)
                   for k in ("youngs_modulus_mpa", "poisson_ratio", "density_kg_m3"))
            or setup["boundary_conditions"] != [dict(target_feature="bc_001", type="fixed",
                                                     dof_start=1, dof_end=3, value=0)]
            or load["target_feature"] != "load_001" or load["direction"] != direction
            or not math.isclose(load["value_n"], force, rel_tol=1e-12)):
        raise ValueError("Normalized recipe setup differs from approval")
    targets = {"BC_001": bindings["fix"], "LOAD_001": bindings["load"]}
    if (len(mapping["mappings"]) != 2 or set(nsets) != targets.keys()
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
        "*BOUNDARY", "BC_001, 1, 3, 0",
    ]
    if (lines[0] != "*HEADING" or any(s.startswith("*") for s in lines[1:3])
            or lines[3:3 + len(model)] != model):
        raise ValueError("Recipe deck mesh, material or restraints differ from approval")
    surfaces = _LoadSurfaces(deck)
    for target, face in targets.items():
        _verify_face(surfaces, target, face)
    axis = next(i for i, value in enumerate(direction) if value)
    expected = dict(target="LOAD_001", dof=axis + 1, value=direction[axis] * load["value_n"])
    step = lines[3 + len(model):]
    if step != _step_block("static", None, [expected], [], surfaces):
        raise ValueError("Recipe deck step or distributed force differs from approval")

    # Independently sum emitted CLOADs, including rounding at eight significant digits.
    loaded = set(surfaces.nsets["LOAD_001"])
    values = []
    for row in step[step.index("*CLOAD") + 1:step.index("*NODE FILE")]:
        node, dof, value = row.split(",")
        if int(node) not in loaded or int(dof) != axis + 1:
            raise ValueError("Wrong recipe load node or DOF")
        values.append(float(value))
    resultant = [0.0, 0.0, 0.0]
    resultant[axis] = math.fsum(values)
    if not math.isclose(resultant[axis], force * direction[axis], rel_tol=1e-7):
        raise ValueError("Recipe resultant differs from approved force")
    intent["evidence"].update(units="mm-N-MPa-tonne", frame="global", resultant_n=resultant,
                              fix_nodes=len(nsets["BC_001"]), load_nodes=len(nsets["LOAD_001"]))
    if not deck.rstrip().endswith("\n*END STEP"):
        raise ValueError("Unexpected recipe step ending")
    return deck.rstrip().removesuffix("*END STEP") + "*NODE PRINT,NSET=BC_001,TOTALS=ONLY\nRF\n*END STEP\n"


def read_reaction(path: Path) -> list[float]:
    """Read the fixed set's total force at the end of the single static step."""
    rows = [line.split() for line in path.read_text().splitlines() if line.strip()]
    header, data = rows[-2:]
    if header[:-1] != "total force (fx,fy,fz) for set BC_001 and time".split() or float(header[-1]) != 1:
        raise ValueError("Missing final recipe support reaction")
    vector = list(map(float, data))
    if len(vector) != 3 or not all(map(math.isfinite, vector)):
        raise ValueError("Invalid recipe support reaction")
    return vector
