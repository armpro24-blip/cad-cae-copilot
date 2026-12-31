"""Files for another CAD or CAE program, checked by reading them back.

The check covers the files, not the other program: nothing here has been opened
in SolidWorks, Abaqus, Ansys or Nastran, and the notes in every handoff say so.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import tempfile
import zipfile
from collections import Counter
from io import BytesIO
from pathlib import Path
from typing import Any

from .config import Settings, ensure_aieng_on_path
from .simulation_runner import GEOMETRY_STEP_MEMBERS
from .step_export import _destination, _validated_snapshot

TARGETS = {"cad": "your CAD program", "abaqus": "Abaqus", "ansys": "Ansys Mechanical", "nastran": "Nastran"}
_RUN_DECK = re.compile(r"simulation/runs/(run_\d+)/solver_input\.inp")
# Cards that mean the same in Abaqus and CalculiX. *BUCKLE does not: its second
# value is a maximum eigenvalue in Abaqus and a tolerance in CalculiX.
_SHARED_CARDS = {
    "*HEADING", "*NODE", "*ELEMENT", "*NSET", "*ELSET", "*MATERIAL", "*ELASTIC", "*DENSITY", "*SOLID SECTION",
    "*BOUNDARY", "*EQUATION", "*STEP", "*STATIC", "*FREQUENCY", "*CLOAD", "*DLOAD", "*END STEP",
}
_PRINT_CARDS = {"*NODE FILE", "*EL FILE", "*NODE PRINT", "*EL PRINT"}
_SMALL_MM = 0.01


class HandoffError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _keyword(line: str) -> str:
    return line.split(",")[0].strip().upper()


# ── geometry ─────────────────────────────────────────────────────────────────


def _measure_step(data: bytes) -> dict[str, Any]:
    """Read a STEP file with OpenCASCADE and measure what another program should find in it."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.ShapeAnalysis import ShapeAnalysis_ShapeTolerance
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TColStd import TColStd_SequenceOfAsciiString
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    reader = STEPControl_Reader()
    if reader.ReadStream("model.step", BytesIO(data)) != IFSelect_RetDone:
        raise HandoffError("invalid_step", "The project's STEP file cannot be read back.")
    lengths, angles, solid_angles = (TColStd_SequenceOfAsciiString() for _ in range(3))
    reader.FileUnits(lengths, angles, solid_angles)
    reader.SetSystemLengthUnit(1.0)
    reader.TransferRoots()
    shape = reader.OneShape()

    def found(kind) -> list:
        shapes = TopTools_IndexedMapOfShape()
        if not shape.IsNull():
            TopExp.MapShapes_s(shape, kind, shapes)
        return [shapes.FindKey(i) for i in range(1, shapes.Extent() + 1)]

    solids = found(TopAbs_SOLID)
    if not solids:
        raise HandoffError("no_solids", "The STEP file holds no solid bodies.")

    def length(edge) -> float:
        props = GProp_GProps()
        BRepGProp.LinearProperties_s(edge, props)
        return props.Mass()

    volume = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, volume)
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    low_high = box.Get()
    # Seams and poles have zero length in every sphere and cone; they are not slivers.
    short = [x for x in map(length, found(TopAbs_EDGE)) if 1e-7 < x < _SMALL_MM]
    names = re.findall(r"\bPRODUCT\s*\(\s*'((?:[^']|'')*)'", data.decode("latin-1"))
    return {
        "length_unit": lengths.Value(1).ToCString() if lengths.Length() else "unknown",
        "solids": len(solids),
        "faces": len(found(TopAbs_FACE)),
        "volume_mm3": volume.Mass(),
        "bounds_mm": [list(low_high[:3]), list(low_high[3:])],
        "part_names": sorted({name for name in names if name} - {"ASSEMBLY", "COMPOUND", "SOLID"}),
        "valid": BRepCheck_Analyzer(shape).IsValid(),
        "largest_gap_tolerance_mm": ShapeAnalysis_ShapeTolerance().Tolerance(shape, 1),
        "short_edges": len(short),
    }


def _geometry_warnings(step: dict[str, Any]) -> list[str]:
    found = []
    if not step["valid"]:
        found.append("The solid does not pass OpenCASCADE's validity check. Expect an import repair.")
    if step["largest_gap_tolerance_mm"] > _SMALL_MM:
        found.append(f"Faces meet only to within {step['largest_gap_tolerance_mm']:.3g} mm. "
                     "A stricter program may import surfaces instead of a solid.")
    if step["short_edges"]:
        found.append(f"{step['short_edges']} edge(s) are shorter than {_SMALL_MM} mm. They can cause import or mesh errors.")
    return found


# ── analysis ─────────────────────────────────────────────────────────────────


def _choose_run(archive: zipfile.ZipFile, step_sha256: str, wanted: str | None) -> tuple[str, str]:
    """The requested run, or the newest one, that solved the geometry and setup being handed over."""
    from aieng.simulation.deck_generator import _current_geometry_revision, deck_setup_changed

    members = {m[1]: name for name in archive.namelist() if (m := _RUN_DECK.fullmatch(name))}
    if wanted is not None and wanted not in members:
        raise HandoffError("run_not_found", f"{wanted} has no solver input. Runs: {', '.join(sorted(members)) or 'none'}.")
    if not members:
        raise HandoffError("no_analysis", "No analysis to hand over yet. Run cae.run_simulation_pipeline first, "
                                          "or use target 'cad' for the geometry alone.")
    run_id = wanted or max(members, key=lambda name: int(name[4:]))
    member = members[run_id]
    record = member.replace("solver_input.inp", "deck_provenance.json")
    provenance = json.loads(archive.read(record)) if record in archive.namelist() else {}
    solved = (provenance.get("geometry_link") or {}).get("step_sha256")
    same = solved == step_sha256 if solved else provenance.get("geometry_revision") == _current_geometry_revision(archive)
    if not same:
        raise HandoffError("stale_run", f"{run_id} is not recorded as an analysis of the current geometry. "
                                        "Run cae.run_simulation_pipeline again.")
    if deck_setup_changed(archive, provenance, member):
        raise HandoffError("setup_changed", f"The loads, supports or material changed after {run_id}. "
                                            "Run cae.run_simulation_pipeline again.")
    return run_id, member


def _expected_results(archive: zipfile.ZipFile, member: str, deck: bytes) -> dict[str, Any]:
    """This run's own results, or nothing when they do not belong to this exact solver input."""
    from aieng.simulation.frd_result_extractor import extract_computed_metrics

    folder = member.rsplit("/", 1)[0]
    names = set(archive.namelist())
    if not {f"{folder}/solver_run.json", f"{folder}/outputs/result.frd"} <= names:
        return {}
    run = json.loads(archive.read(f"{folder}/solver_run.json"))
    hashes = run.get("artifact_sha256") or {}
    frd = archive.read(f"{folder}/outputs/result.frd")
    if (run.get("state") != "completed" or hashes.get("solver_input.inp") != hashlib.sha256(deck).hexdigest()
            or hashes.get("outputs/result.frd") != hashlib.sha256(frd).hexdigest()):
        return {}
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / "result.frd"
        path.write_bytes(frd)
        cases = extract_computed_metrics(path, analysis_type=run.get("analysis_type")).get("load_cases") or []
    if len(cases) != 1:
        return {}
    return {name: {"value": entry["value"], "unit": entry.get("unit")}
            for name, entry in cases[0]["metrics"].items() if entry.get("value") is not None}


def _abaqus_deck(deck: str) -> str:
    """Our solver input with CalculiX's result requests replaced by Abaqus's own."""
    lines, skipping = [], False
    for line in deck.splitlines():
        text = line.strip()
        if text.startswith("*") and not text.startswith("**"):
            card = _keyword(text)
            skipping = card in _PRINT_CARDS
            if not skipping and card not in _SHARED_CARDS:
                raise HandoffError("unsupported_analysis", f"{card} means something else, or nothing, in Abaqus. "
                                                           "Handoff supports static and modal analyses.")
            if card == "*FREQUENCY":
                line = "*FREQUENCY"  # STORAGE=YES is CalculiX only.
            elif card == "*STATIC":
                line = "*STATIC"
            elif card == "*END STEP":
                lines.append("*OUTPUT, FIELD, VARIABLE=PRESELECT")
        if not skipping:
            lines.append(line)
    return "\n".join(lines) + "\n"


def _sections(deck: str) -> tuple[dict[str, dict[str, float]], dict[str, str], dict[str, set[int]]]:
    """Material constants, the material of each element set, and the elements in each set."""
    materials: dict[str, dict[str, float]] = {}
    sections: dict[str, str] = {}
    members: dict[str, set[int]] = {}
    card, options, name = "", {}, ""
    element_row: list[str] = []
    for raw in deck.splitlines():
        line = raw.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            card, element_row = _keyword(line), []
            options = {k.strip().upper(): v.strip() for k, _, v in (p.partition("=") for p in line.split(",")[1:])}
            if card == "*MATERIAL":
                name = options["NAME"].upper()
                materials[name] = {}
            elif card == "*SOLID SECTION":
                sections[options["ELSET"].upper()] = options["MATERIAL"].upper()
            continue
        values = [v.strip() for v in line.split(",") if v.strip()]
        if card == "*ELASTIC":
            materials[name].update(modulus=float(values[0]), poisson=float(values[1]))
        elif card == "*DENSITY":
            materials[name]["density"] = float(values[0])
        elif card == "*ELSET":
            ids = [int(v) for v in values]
            ids = range(ids[0], ids[1] + 1, *ids[2:]) if "GENERATE" in options else ids
            members.setdefault(options["ELSET"].upper(), set()).update(ids)
        elif card == "*ELEMENT" and "ELSET" in options:
            if not element_row:
                members.setdefault(options["ELSET"].upper(), set()).add(int(values[0]))
            element_row = values if line.endswith(",") else []
    return materials, sections, members


def _setup(deck: str) -> tuple[dict, dict, dict, dict, list, int]:
    """Nodes, supports, nodal forces, equations, elements and mode count (0 = static) of one step."""
    from aieng.simulation.force_balance import _loads_and_supports

    modal = re.search(r"^\*FREQUENCY.*\n\s*(\d+)", deck, re.M)
    if modal:
        # The reader accepts static steps only: give it one with a stand-in force, dropped below.
        node = re.search(r"^\*NODE\b.*\n\s*(\d+)", deck, re.M)
        deck = f"{deck[:deck.index('*STEP')]}*STEP\n*STATIC\n*CLOAD\n{node[1] if node else 0}, 1, 1.0\n*END STEP\n"
    nodes, supports, forces, equations, _, _, elements = _loads_and_supports(deck, strict_nsets=True)
    return nodes, supports, {} if modal else forces, equations, elements, int(modal[1]) if modal else 0


def _model(deck: str) -> dict[str, Any]:
    """Nodes, elements, materials, supports and nodal forces of one static or modal step."""
    try:
        nodes, supports, forces, equations, elements, modes = _setup(deck)
    except (ValueError, KeyError) as exc:
        raise HandoffError("unsupported_analysis", f"Nastran export needs one static step with supports and "
                                                   f"forces, or one modal step with supports ({exc}).") from exc
    if unknown := {kind for _, kind, _ in elements} - {"C3D4", "C3D10"}:
        raise HandoffError("unsupported_analysis", f"Nastran export does not support {', '.join(sorted(unknown))}.")

    materials, sections, members = _sections(deck)
    material_of = {eid: material for elset, material in sections.items() for eid in members.get(elset, ())}
    if any(eid not in material_of or "modulus" not in materials.get(material_of[eid], {}) for eid, _, _ in elements):
        raise HandoffError("unsupported_analysis", "Some elements have no elastic material.")
    if modes and any("density" not in materials[name] for name in set(material_of.values())):
        raise HandoffError("unsupported_analysis", "A modal analysis needs a density for every material.")
    tied = {(node, axis) for node, rows in equations.items() for row in rows for axis in row}
    held = Counter()
    for node, axis in set().union(*supports.values()) - tied:
        held[node] |= 1 << axis
    return {"nodes": nodes, "elements": elements, "materials": materials, "material_of": material_of,
            "held": dict(held), "forces": {key: value for key, value in forces.items() if value}, "modes": modes,
            "ties": [(node, dict(row)) for node, rows in equations.items() for row in rows]}


def _setup_summary(deck: str) -> dict[str, Any]:
    """What to enter by hand if the other program drops a support, load or material."""
    materials, sections, _ = _sections(deck)
    summary: dict[str, Any] = {"materials": {name: materials[name] for name in sorted(set(sections.values()))}}
    try:
        _, supports, forces, equations, _, modes = _setup(deck)
    except (ValueError, KeyError):
        return summary  # A load whose total this reader cannot state exactly.
    if modes:
        summary["modes"] = modes
    else:
        summary["total_force_n"] = _total(forces)
    summary["slanted_supports"] = bool(equations)
    if not equations:
        summary["held_directions"] = {
            name: "".join("XYZ"[i] for i in sorted({axis for _, axis in held})) for name, held in supports.items()}
    return summary


def _wide(name: str, *fields: Any) -> str:
    """One large-field Nastran entry: 16 columns a value, so nothing is rounded to 8."""
    cells = [f"{x:.9E}" if isinstance(x, float) else str(x) for x in fields]
    if any(len(cell) > 16 for cell in cells):
        raise HandoffError("export_failed", f"A {name} value does not fit Nastran's 16-column field.")
    rows = [cells[i:i + 4] for i in range(0, len(cells), 4)]
    return "\n".join(f"{name + '*' if not i else '*':<8}" + "".join(f"{c:>16}" for c in row)
                     for i, row in enumerate(rows))


def _narrow(name: str, *fields: Any) -> str:
    rows = [fields[i:i + 8] for i in range(0, len(fields), 8)]
    return "\n".join(f"{name if not i else '+':<8}" + "".join(f"{f:>8}" for f in row) for i, row in enumerate(rows))


def _nastran_deck(model: dict[str, Any]) -> str:
    """A static (SOL 101) or modal (SOL 103) bulk data file. C3D10 and CTETRA share one node order."""
    largest = max(max(model["nodes"]), max(eid for eid, _, _ in model["elements"]))
    if largest > 99_999_999:
        raise HandoffError("export_failed", "Node or element numbers exceed Nastran's 8 digits.")
    numbers = {name: i for i, name in enumerate(sorted(set(model["material_of"].values())), 1)}
    modes = model["modes"]
    gravity = [] if modes else model.get("gravity", [])
    moving = model.get("moving", {})
    load = model["forces"] or model.get("pressures") or gravity
    equations = [{(node, axis): factor for axis, factor in row.items()} for node, row in model["ties"]] + model.get("links", [])
    lines = [f"SOL {103 if modes else 101}", "CEND", f"TITLE = {model.get('title', 'CAD-CAE-Copilot handoff (mm, N, MPa, tonne)')}",
             *(["SPC = 1"] if model["held"] or moving else []), *(["MPC = 3"] if equations else []),
             *(["METHOD = 4"] if modes else ["LOAD = 2"] if load else []), "DISPLACEMENT(PLOT) = ALL",
             *([] if modes else ["SPCFORCES(PLOT) = ALL", "STRESS(PLOT) = ALL"]), "BEGIN BULK", "PARAM,POST,-1"]
    if modes:  # Consistent mass, as CalculiX uses. Nastran's default lumps it at the nodes.
        lines += ["PARAM,COUPMASS,1", _narrow("EIGRL", 4, "", "", modes)]
    lines += [_wide("GRID", node, "", *map(float, xyz)) for node, xyz in model["nodes"].items()]
    names = {4: "CTETRA", 10: "CTETRA", 5: "CPYRAM", 13: "CPYRAM", 6: "CPENTA", 15: "CPENTA", 8: "CHEXA", 20: "CHEXA"}
    for eid, _, ids in model["elements"]:
        if len(ids) in (15, 20):  # Nastran lists the upright edges before the top ones.
            n = len(ids) // 5
            ids = [*ids[:3 * n], *ids[4 * n:], *ids[3 * n:4 * n]]
        pid = "" if model.get("mesh_only") else numbers[model["material_of"][eid]]
        lines.append(_narrow(names[len(ids)], eid, pid, *ids))
    for name, number in numbers.items():
        material = model["materials"][name]
        lines.append(_narrow("PSOLID", number, number))
        lines.append(_wide("MAT1", number, material["modulus"], "", material["poisson"],
                           *([material["density"]] if "density" in material else [])))
    for bits in sorted(set(model["held"].values())):
        axes = "".join(str(i + 1) for i in range(3) if bits >> i & 1)
        lines.append(_narrow("SPC1", 1, axes, *sorted(n for n, b in model["held"].items() if b == bits)))
    lines += [_wide("SPC", 1, n, axis + 1, value) for (n, axis), value in moving.items()]
    for row in equations:
        terms = [(node, axis + 1, float(factor)) for (node, axis), factor in row.items()]
        first, *others = terms
        cells = [3, *first]
        for i, term in enumerate(others):
            cells += [*term, ""] if i % 2 == 0 else ["", *term]
        lines.append(_wide("MPC", *cells))
    for node in sorted({node for node, _ in model["forces"]}):
        vector = [float(model["forces"].get((node, axis), 0.0)) for axis in range(3)]
        lines.append(_wide("FORCE", 3 if gravity else 2, node, "", 1.0, *vector))
    corners = {eid: ids[:4] for eid, _, ids in model["elements"] if len(ids) in (4, 10)}
    for (eid, side), value in model.get("pressures", {}).items():
        ring = model["rings"][eid, side]
        # A side of a tetrahedron is named by the corner that is not on it, a square side by its diagonal.
        other = next(n for n in corners[eid] if n not in ring) if eid in corners else ring[2] if len(ring) == 4 else ""
        lines.append(_wide("PLOAD4", 3 if gravity else 2, eid, float(value), "", "", "", ring[0], other))
    if gravity:  # GRAV may not share its number with other loads.
        others = bool(model["forces"] or model.get("pressures"))
        lines += [_wide("GRAV", 11 + i, "", float(max(map(abs, g))), *(float(v / max(map(abs, g))) for v in g))
                  for i, g in enumerate(gravity)]
        lines.append(_narrow("LOAD", 2, 1.0, *([1.0, 3] if others else []), *(v for i in range(len(gravity)) for v in (1.0, 11 + i))))
    return "\n".join([*lines, "ENDDATA"]) + "\n"


def _read_nastran(text: str) -> dict[str, Any]:
    """Read the columns back as Nastran would, not the values we meant to write."""
    entries: list[tuple[str, list[str]]] = []
    for line in text.split("BEGIN BULK\n", 1)[1].splitlines():
        name, width = line[:8].strip(), 16 if "*" in line[:8] else 8
        if "," in line or name == "ENDDATA":
            continue
        cells = [line[i:i + width].strip() for i in range(8, len(line), width)]
        if name in ("+", "*"):
            entries[-1][1].extend(cells)
        else:
            entries.append((name.rstrip("*"), cells))
    held: dict[int, int] = {}
    ties = []
    for name, cells in entries:
        if name == "MPC":
            terms = [cells[i:i + 3] for i in (1, 4, 9) if len(cells) > i]
            ties.append((int(terms[0][0]), {int(axis) - 1: float(factor) for _, axis, factor in terms}))
        elif name == "SPC1":
            held.update((int(n), sum(1 << int(a) - 1 for a in cells[1])) for n in cells[2:])
    return {
        "nodes": {int(c[0]): tuple(map(float, c[2:5])) for n, c in entries if n == "GRID"},
        "elements": {int(c[0]): [int(x) for x in c[2:]] for n, c in entries if n == "CTETRA"},
        "held": held,
        "ties": ties,
        "modes": next((int(c[3]) for n, c in entries if n == "EIGRL"), 0),
        "forces": {int(c[1]): [float(c[3]) * float(x) for x in c[4:7]] for n, c in entries if n == "FORCE"},
    }


def _total(forces: dict) -> list[float]:
    return [math.fsum(value for (_, axis), value in forces.items() if axis == i) for i in range(3)]


def _checked(name: str, expected: Any, found: Any, same: bool) -> dict[str, Any]:
    if not same:
        raise HandoffError("handoff_check_failed", f"{name} changed in the exported file: expected {expected}, "
                                                   f"read back {found}. Nothing was exported.")
    return {"check": name, "value": found}


def _check_analysis(deck: str, written: str, target: str, bounds: list[list[float]]) -> list[dict[str, Any]]:
    """Compare the written file with the solved one, and its size with the STEP."""
    from aieng.simulation.force_balance import _cards
    from aieng.simulation.surface_loads import parse_mesh

    nodes, elements, _ = parse_mesh(deck, strict_nsets=True)
    size = max(b - a for a, b in zip(*bounds))
    if target == "nastran":
        model, back = _model(deck), _read_nastran(written)
        found_nodes, found_elements = back["nodes"], back["elements"]
        want, got = _total(model["forces"]), [math.fsum(f[i] for f in back["forces"].values()) for i in range(3)]
        scale = max(math.fsum(map(abs, model["forces"].values())), 1e-30)
        rest = [
            _checked("supported nodes", len(model["held"]), len(back["held"]), back["held"] == model["held"]),
            _checked("modes requested", model["modes"], back["modes"], back["modes"] == model["modes"])
            if model["modes"] else
            _checked("total force (N)", want, [round(x, 6) for x in got],
                     all(abs(a - b) <= 1e-8 * scale for a, b in zip(want, got))),
        ]
        if model["ties"]:
            same = len(model["ties"]) == len(back["ties"]) and all(
                a == b and u.keys() == v.keys() and all(abs(u[i] - v[i]) <= 1e-8 * max(map(abs, u.values())) for i in u)
                for (a, u), (b, v) in zip(model["ties"], back["ties"]))
            rest.append(_checked("slanted support equations", len(model["ties"]), len(back["ties"]), same))
    else:
        found_nodes, listed, _ = parse_mesh(written, strict_nsets=True)
        found_elements = {eid: ids for eid, _, ids in listed}
        want, got = list(_cards(deck)), list(_cards(written))
        rest = [_checked("support and load lines", len(want), len(got), want == got)]
    close = found_nodes.keys() == nodes.keys() and all(
        math.dist(xyz, found_nodes[n]) <= 1e-8 * size for n, xyz in nodes.items())
    used = {n for _, _, ids in elements for n in ids}
    spans = [[pick(nodes[n][i] for n in used) for i in range(3)] for pick in (min, max)]
    # A curved outline meshed with coarse elements falls slightly inside the CAD face.
    apart = max(abs(a - b) for mesh, cad in zip(spans, bounds) for a, b in zip(mesh, cad))
    return [
        _checked("nodes", len(nodes), len(found_nodes), close),
        _checked("elements", len(elements), len(found_elements),
                 found_elements == {eid: list(ids) for eid, _, ids in elements}),
        *rest,
        _checked("mesh and STEP outline (mm apart)", "at most 2% of the part", round(apart, 4), apart <= 0.02 * size),
    ]


# ── notes ────────────────────────────────────────────────────────────────────

_CAD_NOTES = [
    "Open model.step. It holds solid geometry in the unit above.",
    "Sketches, features and constraints do not travel in STEP: edit it as an imported solid.",
    "Material does not travel. Assign it again before you read a mass.",
]
_TARGET_NOTES = {
    "cad": _CAD_NOTES,
    "abaqus": [
        "In Abaqus/CAE use File > Import > Model and choose analysis.inp, or run it as a job.",
        "The .inp format records no unit. Every number is in mm, N, MPa, tonne and second.",
        "It is a flat model without parts or instances, and asks for Abaqus's default output.",
    ],
    "ansys": [
        "In Workbench add an External Model system, choose analysis.inp and set its unit system to mm, tonne, N, s.",
        "Check every support and load after the import. Ansys documents partial support for Abaqus loads and reads "
        "the first step only.",
        "If a load is missing, apply it again from the values below. The node sets keep the names BC_... and LOAD_...",
    ],
    "nastran": [
        "analysis.bdf is a static (SOL 101) or modal (SOL 103) model with mesh, material, supports and loads.",
        "The format records no unit. Every number is in mm, N, MPa and tonne.",
        "Test models written this way were solved in MYSTRAN 20.0.0, a free solver for Nastran files, with the same "
        "displacements and frequencies as CalculiX.",
        "Pressure and gravity are written as the equal forces on nodes, so they do not follow a later change of shape.",
    ],
}


def _notes(target: str, record: dict[str, Any]) -> str:
    step, size = record["geometry"], record["geometry"]["size_mm"]
    lines = [
        f"# Handoff for {TARGETS[target]}", "",
        f"**Not opened in {TARGETS[target]} yet.** The files were read back and match the project. "
        "Compare the values below after the import.", "",
        "## After the import you should see", "",
        "| | |", "|---|---|",
        f"| Size | {' × '.join(f'{x:.4g}' for x in size)} mm |",
        f"| Volume | {step['volume_mm3']:.6g} mm³ |",
        f"| Solid bodies | {step['solids']} |",
        f"| Faces | {step['faces']} |",
        f"| STEP length unit | {step['length_unit']} |",
    ]
    if step["part_names"]:
        lines.append(f"| Names in the file | {', '.join(n.replace('|', '/') for n in step['part_names'][:12])} |")
    for item in record["checks"]:
        value = item["value"]
        lines.append(f"| {item['check'][0].upper()}{item['check'][1:]} | "
                     f"{', '.join(f'{x:.6g}' for x in value) if isinstance(value, list) else value} |")
    if setup := record.get("setup"):
        for name, m in setup["materials"].items():
            density = f", density {m['density']:.4g} tonne/mm³" if "density" in m else ""
            lines.append(f"| Material {name} | E {m['modulus']:.6g} MPa, Poisson {m['poisson']:.4g}{density} |")
        for name, axes in setup.get("held_directions", {}).items():
            lines.append(f"| Support {name} | holds {', '.join(axes)} |")
        if "modes" in setup:
            lines.append(f"| Vibration modes requested | {setup['modes']} |")
        if "total_force_n" in setup:
            lines.append(f"| Total load (X, Y, Z) | {', '.join(f'{x:.6g}' for x in setup['total_force_n'])} N |")
    if record["expected_results"]:
        lines += ["", f"## Results to compare with ({record['run_id']}, CalculiX)", "", "| | |", "|---|---|"]
        for name, entry in record["expected_results"].items():
            value = entry["value"]
            text = ", ".join(f"{x:.5g}" for x in value) if isinstance(value, list) else f"{value:.5g}"
            lines.append(f"| {name.replace('_', ' ').capitalize()} | {text} {entry['unit'] or ''} |")
        lines += ["", "With the same mesh, displacement should agree closely. Peak stress can differ, "
                      "because programs average it at nodes in different ways."]
    lines += ["", "## Notes", "", *(f"- {note}" for note in _TARGET_NOTES[target])]
    if target != "cad":
        lines.append("- model.step is the matching geometry, for a new mesh or a drawing.")
    if record["warnings"]:
        lines += ["", "## Check these", "", *(f"- {warning}" for warning in record["warnings"])]
    return "\n".join(lines) + "\n"


# ── entry points ─────────────────────────────────────────────────────────────


def build_handoff(settings: Settings, project_id: str, target: str,
                  run_id: str | None = None) -> tuple[dict[str, bytes], dict[str, Any]]:
    """The files for ``target`` and what was checked. Writes nothing."""
    ensure_aieng_on_path()
    if target not in TARGETS:
        raise HandoffError("invalid_target", f"Use one of {', '.join(TARGETS)}.")
    with _validated_snapshot(settings, project_id) as archive:
        names = set(archive.namelist())
        member = next((m for m in GEOMETRY_STEP_MEMBERS if m in names and archive.getinfo(m).file_size), None)
        if member is None:
            raise HandoffError("no_geometry", "The project has no STEP geometry to hand over.")
        data = archive.read(member)
        step = _measure_step(data)
        bounds = step.pop("bounds_mm")
        step["size_mm"] = [b - a for a, b in zip(*bounds)]
        record: dict[str, Any] = {"target": target, "opened_in_target": False, "geometry": step, "checks": [],
                                  "expected_results": {}, "warnings": _geometry_warnings(step)}
        files = {"model.step": data}
        if target != "cad":
            run_id, deck_member = _choose_run(archive, hashlib.sha256(data).hexdigest(), run_id)
            raw = archive.read(deck_member)
            deck = raw.decode("utf-8")
            written = _nastran_deck(_model(deck)) if target == "nastran" else _abaqus_deck(deck)
            files["analysis.bdf" if target == "nastran" else "analysis.inp"] = written.encode("ascii", "replace")
            record.update(run_id=run_id, setup=_setup_summary(deck), checks=_check_analysis(deck, written, target, bounds),
                          expected_results=_expected_results(archive, deck_member, raw))
            if target == "ansys" and record["setup"].get("slanted_supports"):
                record["warnings"].append("Supports on slanted or curved faces are written as *EQUATION, which is not in "
                                          "Ansys's list of imported Abaqus commands. Apply them again in Mechanical.")
            if target == "ansys" and record["setup"].get("modes"):
                record["warnings"].append("Ansys ignores the analysis type in this file. Connect the External Model to a "
                                          "Modal system.")
            if not record["expected_results"]:
                record["warnings"].append(f"{run_id} has no verified results to compare with.")
    files["README.md"] = _notes(target, record).encode("utf-8")
    return files, record


def handoff_zip(settings: Settings, project_id: str, target: str) -> bytes:
    files, _ = build_handoff(settings, project_id, target)
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def export_handoff(settings: Settings, inp: dict[str, Any]) -> dict[str, Any]:
    """Write a new folder under exports/. An earlier handoff is never replaced."""
    project_id = str(inp.get("project_id") or "")
    target = str(inp.get("target") or "")
    try:
        files, record = build_handoff(settings, project_id, target, inp.get("run_id"))
        # Same link and junction rules as cad.export_step.
        exports = _destination(settings, project_id, "handoff.step").parent
        exports.mkdir(exist_ok=True)
        number = 1
        while True:
            folder = exports / (f"for-{target}" if number == 1 else f"for-{target}-{number}")
            try:
                folder.mkdir()
                break
            except FileExistsError:
                number += 1
        for name, content in files.items():
            (folder / name).write_bytes(content)
    except HandoffError as exc:
        return {"status": "error", "code": exc.code, "message": str(exc)}
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        return {"status": "error", "code": "export_failed", "message": str(exc)}
    return {"status": "completed", "path": str(folder), "files": sorted(files), **record}
