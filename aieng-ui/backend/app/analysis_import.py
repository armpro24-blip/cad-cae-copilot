"""Read the material, supports and loads of an Abaqus, CalculiX, Nastran or Ansys file onto a part's own faces."""
from __future__ import annotations

import math
import re
import tempfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

SUFFIXES = {".inp": "abaqus", ".bdf": "nastran", ".dat": "nastran", ".nas": "nastran", ".cdb": "ansys"}
_ANSYS = re.compile(r"^\s*(/prep7|nblock\s*,|/com\s*,\s*ansys)", re.I | re.M)
_MAX_BYTES = 200_000_000
# Corner nodes of each side, in Abaqus's side order, and the edges its mid-side nodes follow.
_SIDES = {
    4: ((0, 1, 2), (0, 3, 1), (1, 3, 2), (2, 3, 0)),
    5: ((0, 1, 2, 3), (0, 4, 1), (1, 4, 2), (2, 4, 3), (3, 4, 0)),
    6: ((0, 1, 2), (3, 5, 4), (0, 3, 4, 1), (1, 4, 5, 2), (2, 5, 3, 0)),
    8: ((0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)),
}
_EDGES = {
    4: ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)),
    5: ((0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)),
    6: ((0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)),
    8: ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)),
}
_MAX_POINTS = 12  # more loaded nodes than this are a line or a patch
_CORNERS = {4: 4, 10: 4, 5: 5, 13: 5, 6: 6, 15: 6, 8: 8, 20: 8}
# length in mm, stress in MPa, force in N, density in kg/m3, and the modulus range that fits the length unit
_UNITS = (
    ("mm, N, MPa, t", 1.0, 1.0, 1.0, 1e12, (0.1, 1.3e6)),
    ("m, N, Pa, kg", 1000.0, 1e-6, 1.0, 1.0, (1e5, 1.3e12)),
    ("in, lbf, psi", 25.4, 6.894757e-3, 4.4482216, 1.068689e7, (15.0, 1.9e8)),
)


class AnalysisImportError(ValueError):
    """The file cannot be read; the message says why. ``cases`` lists the load cases to choose from."""

    def __init__(self, message: str, cases: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.cases = cases or []


def unit_comment(text: str, kind: str) -> str | None:
    """Recognize only complete length/force/stress comments, not solver metadata."""
    supported = {" ".join(name.split(", ")[:3]) for name, *_ in _UNITS}
    found = None
    for line in text.removeprefix("\ufeff").splitlines():
        if kind == "nastran":
            comment = line.partition("$")[2]
        elif kind == "abaqus" and line.lstrip().startswith("**"):
            comment = line.lstrip()[2:]
        else:
            continue
        if comment:
            value = re.sub(r"^units?(?:\s+system)?\s*[:=]\s*", "", comment.strip(), flags=re.I)
            triplet = " ".join(re.split(r"\s*,\s*|\s+", value))
            if triplet in supported:
                if found and found != triplet:
                    raise AnalysisImportError("Conflicting unit comments in the deck.")
                found = triplet
    return found


class _File:
    """What a file states, in its own units."""

    def __init__(self) -> None:
        self.nodes: dict[Any, tuple[float, float, float]] = {}
        self.elements: dict[Any, list[Any]] = {}
        self.materials: dict[str, dict[str, float]] = {}
        self.used: set[str] = set()
        self.material_of: dict[Any, str] = {}
        self.sets: dict[tuple[str, str], set] = {}
        self.mesh_issues: list[str] = []
        self.element_surfaces: list[str] = []
        self.thermal_properties: set[str] = set()
        self.kinds: dict[Any, str] = {}  # Abaqus's element type, where the file is one of its own
        self.held: set[tuple[Any, int]] = set()
        self.moving: dict[tuple[Any, int], float] = {}  # nonzero translations only, separate from fixed axes
        self.forces: list[dict[Any, list[float]]] = []  # one per load: the force on each node
        self.pressures: list[dict[frozenset, float]] = []  # one per load: the pressure on each element side
        self.tractions: list[tuple[set[frozenset], list[float]]] = []  # sides, force per area
        self.gravity: list[list[float]] = []
        self.links: list[dict[tuple[Any, int], float]] = []  # equations between nodes, see mesh_links
        self.rigid: dict[Any, list] = {}
        self.distributed: dict[Any, list] = {}
        self.springs: dict[Any, tuple[Any, int, float]] = {}  # element: node, axis, stiffness to ground
        self.told: list[str] = []
        self.modes = 0
        self.unit: str | None = None  # the units, where the file names them
        self.unit_comment: str | None = None  # never used for scaling
        self.unread: list[str] = []

    def skip(self, what: str) -> None:
        if what not in self.unread:
            self.unread.append(what)

    def couple(self, name: str, ref: Any, nodes: list, *, distributed: bool) -> None:
        """Only free pilots and full translations of non-collinear solid nodes."""
        if (ref in self.rigid or ref in self.distributed or ref not in self.nodes or ref in nodes
                or len(nodes) < 3 or len(nodes) != len(set(nodes)) or not set(nodes) <= self.nodes.keys()):
            raise AnalysisImportError(f"{name} needs a separate reference and at least three distinct known nodes.")
        points = np.array([self.nodes[n] for n in nodes])
        if not np.isfinite(points).all() or np.linalg.matrix_rank(points - points[0]) < 2:
            raise AnalysisImportError(f"{name} needs non-collinear nodes.")
        if distributed and not np.allclose(points.mean(0), self.nodes[ref], rtol=0, atol=np.ptp(points, axis=0).max() * 1e-12):
            raise AnalysisImportError(f"{name} needs equal weights and a reference at the node centroid.")
        groups = self.distributed if distributed else self.rigid
        groups[ref] = sorted(nodes)
        self.told.append(f"{name} at {ref}: " + ("mean translation equations; rotations free." if distributed
                                                else "rigid body with free reference rotations."))

    def prescribe(self, node: Any, axis: int, value: float) -> None:
        """Store a translation without allowing a second support to change its value."""
        key = node, axis
        if not math.isfinite(value) or not 0 <= axis < 3:
            raise AnalysisImportError("Only finite prescribed translations on axes 1 to 3 are read.")
        if (key in self.held and value) or self.moving.get(key, value) != value:
            raise AnalysisImportError(f"Conflicting prescribed displacements on node {node}, axis {axis + 1}.")
        if value:
            self.moving[key] = value
        else:
            self.held.add(key)

    def side(self, element: Any, number: int) -> frozenset:
        ids = self.elements[element]
        return frozenset(ids[i] for i in _SIDES[_CORNERS[len(ids)]][number - 1])

    def free_sides(self, elements: Any) -> set[frozenset]:
        """The outside of these elements, without sides shared with any other element."""
        count = Counter(frozenset(ids[i] for i in side) for ids in self.elements.values() for side in _SIDES[_CORNERS[len(ids)]])
        return {k for e in elements for i in range(len(_SIDES[_CORNERS[len(self.elements[e])]]))
                if count[k := self.side(e, i + 1)] == 1}

    def bond(self, name: str, slaves: Any, masters: set[frozenset], reach: float | None = None, share: float = 0.05,
             over: float = float("inf")) -> None:
        """Make the slave nodes, or the nodes of the slave sides, follow the master sides."""
        from .mesh_links import bond

        rings = {}
        for ids in self.elements.values():
            corners = _CORNERS[len(ids)]
            between = dict(zip(map(frozenset, _EDGES[corners]), ids[corners:], strict=False))
            for side in _SIDES[corners]:
                ring = [ids[i] for i in side]
                if (key := frozenset(ring)) in masters or key in slaves:
                    pairs = zip(side, side[1:] + side[:1], strict=True)
                    rings[key] = (ring + ([between[frozenset(p)] for p in pairs] if between else []), len(ring))
        nodes = {n for s in slaves for n in (rings[s][0] if isinstance(s, frozenset) else [s])}
        rows, free, gap = bond(self.nodes, nodes, [rings[k] for k in masters], reach, share, over)
        if not rows and free:
            raise AnalysisImportError(f"The bonded surfaces of {name} do not touch, so nothing would be connected.")
        self.links += rows
        if free:
            self.told.append(f"{free} of {len(nodes)} nodes of the bond {name} are too far from the other surface and stay free.")
        if gap > 1e-6 * float(np.ptp(np.array(list(self.nodes.values())), axis=0).max()):
            self.told.append(f"The bond {name} spans a gap of up to {gap:.3g}. The gap stays in the mesh.")


# ── Abaqus and CalculiX ─────────────────────────────────────────────────────

_IGNORED = {
    "HEADING", "PREPRINT", "RESTART", "OUTPUT", "NODE OUTPUT", "ELEMENT OUTPUT", "CONTACT OUTPUT", "ENERGY OUTPUT",
    "NODE PRINT", "NODE FILE", "EL PRINT", "EL FILE", "SECTION PRINT", "FILE FORMAT", "MONITOR", "PRINT", "CONTROLS",
    "SECTION CONTROLS", "HOURGLASS STIFFNESS", "AMPLITUDE", "EXPANSION", "CONDUCTIVITY", "SPECIFIC HEAT", "DAMPING",
    "PHYSICAL CONSTANTS", "END PART", "END INSTANCE", "END ASSEMBLY", "END STEP", "STATIC", "ASSEMBLY", "NO PRINT",
}
_WORDS = {"ENCASTRE": (0, 1, 2), "PINNED": (0, 1, 2), "XSYMM": (0,), "YSYMM": (1,), "ZSYMM": (2,),
          "XASYMM": (1, 2), "YASYMM": (0, 2), "ZASYMM": (0, 1)}


def _abaqus_cards(text: str):
    """``(keyword, options, data rows)`` for each card."""
    card: tuple[str, dict[str, str], list[list[str]]] | None = None
    head = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*") or head:
            head += line
            if head.endswith(","):
                continue  # the options go on in the next line
            name, *options = head[1:].split(",")
            head = ""
            if card:
                yield card
            card = (" ".join(name.upper().split()), {
                k.strip().upper(): v.strip().strip('"').upper() for k, _, v in (o.partition("=") for o in options)}, [])
        elif card:
            card[2].append([v.strip().strip('"') for v in line.split(",")])
    if card:
        yield card


def _placed(points: dict, rows: list[list[str]]) -> dict:
    """An instance's nodes after its translation and rotation (Abaqus: translate first)."""
    if not rows or not points:
        return points
    xyz = np.array(list(points.values())) + [float(v or 0) for v in (rows[0] + ["", "", ""])[:3]]
    if len(rows) > 1:
        ax, ay, az, bx, by, bz, angle = (float(v) for v in rows[1][:7])
        a = np.array([ax, ay, az])
        k = np.array([bx, by, bz]) - a
        k /= np.linalg.norm(k)
        t, r = math.radians(angle), xyz - a
        xyz = a + r * math.cos(t) + np.cross(k, r) * math.sin(t) + np.outer(r @ k, k) * (1 - math.cos(t))
    return dict(zip(points, map(tuple, xyz.tolist()), strict=True))


def _global_axes(rows: list[list[str]]) -> bool:
    """Whether a *TRANSFORM only repeats the global axes, as Abaqus/CAE writes for a default datum."""
    ax, ay, az, bx, by, bz = (float(v or 0) for v in (rows[0] + [""] * 6)[:6])
    return ax > 0 and ay == az == bz == 0 and by > 0


def _read_abaqus(text: str, case: int | None = None) -> _File:
    """The state at the end of step ``case``. Only one step needs no ``case``."""
    file = _File()
    wanted = case or 1
    parts: dict[str, dict] = {}

    def scope() -> dict:
        return {"nodes": {}, "elements": {}, "nset": defaultdict(set), "elset": defaultdict(set),
                "skipped_elsets": {}, "sections": [], "kinds": {}}

    root = scope()  # a flat file, or the assembly
    has_assembly = False
    here, place = root, ""
    surfaces: dict[str, list[tuple[str, str]]] = {}
    material: dict[str, float] = {}
    steps: list[str] = []
    plain_static = False
    unresolved_node_set = False
    alone: set[int] = set()  # steps whose loads end with them (linear perturbation)
    late: list[tuple[int, str, dict, list]] = []
    bonds: list[tuple[str, list[str], float | None]] = []
    equations: list[list[str]] = []
    node_surfaces: dict[str, list[str]] = {}
    uniform: set[str] = set()
    couplings = []
    pending = None
    springs: dict[str, list] = {}
    stiffness: dict[str, tuple[int, float]] = {}

    def add_instance(name: str, part: dict, rows: list) -> None:
        file.nodes.update({(name, n): p for n, p in _placed(part["nodes"], rows).items()})
        file.elements.update({(name, e): [(name, n) for n in ids] for e, ids in part["elements"].items()})
        for kind in ("nset", "elset"):
            for label, ids in part[kind].items():
                root[kind][f"{name}.{label}" if name else label] |= {(name, i) for i in ids}
        if name:
            for label, kind in part["skipped_elsets"].items():
                root["skipped_elsets"][f"{name}.{label}"] = kind
        file.kinds.update({(name, e): kind for e, kind in part["kinds"].items()})
        assign(name, part, part["sections"])

    def assign(name: str, part: dict, sections: list[tuple[str, str]]) -> None:
        for label, given in sections:
            file.used.add(given)
            file.material_of.update({(name, e): given for e in part["elset"].get(label, ())})

    def members(kind: str, label: str) -> set:
        label = label.upper()
        if label in root[kind]:
            return root[kind][label]
        name, _, number = label.rpartition(".")
        if number.isdigit():
            found = {(name, int(number))} & (file.nodes if kind == "nset" else file.elements).keys()
            if found:
                return found
        details = f" Not read: {'; '.join(file.unread)}." if file.unread else ""
        if has_assembly and label.count(".") >= 2:
            raise AnalysisImportError(
                f"Assembly-qualified references such as {label} are not supported." + details)
        if label.isdigit() or (has_assembly and name and number.isdigit()):
            entity = "node" if kind == "nset" else "element"
            raise AnalysisImportError(f"Cannot resolve {entity} ID {label}." + details)
        if kind == "elset" and label in root["skipped_elsets"]:
            skipped = root["skipped_elsets"][label]
            raise AnalysisImportError(f"Cannot resolve ELSET {label}: unsupported element type {skipped}.")
        raise AnalysisImportError(f"The file uses the set {label} but does not define it.")

    instance: tuple[str, str, list] | None = None
    for name, options, rows in _abaqus_cards(text):
        if name != "STEP" and (len(steps) > wanted or len(steps) in alone - {wanted}):
            continue
        if name == "INCLUDE":
            raise AnalysisImportError("The file includes other files. Write it as one file.")
        if pending and name not in ("KINEMATIC", "DISTRIBUTING"):
            raise AnalysisImportError("*COUPLING needs *KINEMATIC or *DISTRIBUTING immediately after it.")
        if name == "PART":
            here = parts[options["NAME"]] = scope()
        elif name in ("END PART", "ASSEMBLY"):
            if name == "ASSEMBLY":
                has_assembly = True
            here = root
        elif name == "INSTANCE":
            instance = (options["NAME"], options["PART"], rows)
            here = scope()  # nodes may be given here instead of in the part
        elif name == "END INSTANCE" and instance:
            part = parts.get(instance[1], here)
            add_instance(instance[0], here if here["nodes"] else part, instance[2])
            if here["nodes"]:
                assign(instance[0], here if here["elset"] else part, part["sections"])
            here, instance = root, None
        elif name == "NODE":
            for row in rows:
                here["nodes"][int(row[0])] = tuple(float(v or 0) for v in (row[1:4] + ["", "", ""])[:3])
            if "SYSTEM" in options:
                raise AnalysisImportError("Nodes in cylindrical or spherical coordinates are not read.")
            if "NSET" in options:
                here["nset"][options["NSET"]] |= {int(row[0]) for row in rows}
        elif name == "SYSTEM":
            raise AnalysisImportError("Nodes in a local coordinate system (*SYSTEM) are not read.")
        elif name == "ELEMENT":
            kind = options.get("TYPE", "")
            if kind == "SPRING1":
                if here is not root or options.keys() != {"TYPE", "ELSET"} or not rows:
                    raise AnalysisImportError("SPRING1 needs explicit elements and an ELSET in a flat deck.")
                springs.setdefault(options["ELSET"], []).extend(rows)
                continue
            count = re.fullmatch(r"D?C3D(\d+)[A-Z]*", kind)
            if not count or int(count[1]) not in _CORNERS:
                if kind and "ELSET" in options:
                    here["skipped_elsets"].setdefault(options["ELSET"], kind)
                file.skip(f"{kind} elements (only solid elements are read)")
                continue
            values = [int(v) for row in rows for v in row if v]
            width = int(count[1]) + 1
            if len(values) % width:
                raise AnalysisImportError(f"The {kind} elements in the file are incomplete.")
            for i in range(0, len(values), width):
                here["elements"][values[i]] = values[i + 1:i + width]
                here["kinds"][values[i]] = kind
            if "ELSET" in options:
                here["elset"][options["ELSET"]] |= set(values[::width])
        elif name == "SPRING":
            label = options.get("ELSET", "")
            if (here is not root or options.keys() != {"ELSET"} or label in stiffness or len(rows) != 2
                    or any(len(row) != 1 for row in rows) or rows[0][0] not in ("1", "2", "3")):
                raise AnalysisImportError("*SPRING needs one translation axis and one constant stiffness for SPRING1.")
            stiffness[label] = int(rows[0][0]) - 1, float(rows[1][0])
        elif name in ("NSET", "ELSET"):
            kind = name.lower()
            if "UNSORTED" in options:
                file.mesh_issues.append(f"UNSORTED {name} {options[name]}")
            found: set = set()
            inside = options.get("INSTANCE", "")
            for row in rows:
                row = [v for v in row if v]
                if "GENERATE" in options:
                    first, last, step = (*map(int, row), 1)[:3]
                    found |= set(range(first, last + 1, step))
                else:
                    for v in row:
                        if not v.isdigit() and v.upper() not in here[kind]:
                            file.mesh_issues.append(f"unresolved {name} member {v}")
                            if kind == "nset":
                                unresolved_node_set = True
                        found |= {int(v)} if v.isdigit() else here[kind].get(v.upper(), set())
            if name == "NSET" and "ELSET" in options:
                file.skip("a node set made from an element set")
            # Sets of the assembly point at an instance; sets of a flat file at the file's own numbers.
            placed = {i if isinstance(i, tuple) else (inside, i) for i in found} if inside else found
            here[kind][options[name]] |= placed
        elif name == "SURFACE":
            file.mesh_issues.append(f"*SURFACE {options.get('NAME', '')}")
            prefix = f"{instance[0]}." if instance else ""
            if options.get("TYPE", "ELEMENT") == "NODE":
                if (here is root and options.keys() == {"TYPE", "NAME"} and options["NAME"] not in node_surfaces
                        and all(len(row) == 1 or len(row) == 2 and row[1] in ("", "1", "1.", "1.0") for row in rows)):
                    uniform.add(options["NAME"])
                else:
                    uniform.discard(options["NAME"])
                node_surfaces[prefix + options["NAME"]] = [row[0] for row in rows]
            elif options.get("TYPE", "ELEMENT") == "ELEMENT":
                file.element_surfaces.append(prefix + options["NAME"])
                surfaces[prefix + options["NAME"]] = [(row[0], (row + [""])[1].upper()) for row in rows]
        elif name == "COUPLING":
            if here is not root or steps or rows or options.keys() != {"CONSTRAINT NAME", "REF NODE", "SURFACE"}:
                raise AnalysisImportError("*COUPLING needs a reference node and a whole node surface without extra options.")
            pending = options
        elif name in ("KINEMATIC", "DISTRIBUTING"):
            if not pending or options or rows not in ([], [["1", "3"]], [["1", "6"]]):
                raise AnalysisImportError(f"*{name} needs *COUPLING with all translations and no extra options.")
            couplings.append((name, pending))
            pending = None
        elif name == "RIGID BODY":
            if here is not root or steps or rows or options.keys() not in ({"REF NODE", "NSET"}, {"REF NODE", "PIN NSET"}):
                raise AnalysisImportError("*RIGID BODY needs REF NODE and PIN NSET (CalculiX: NSET).")
            couplings.append((name, options))
        elif name == "SOLID SECTION":
            here["sections"].append((options.get("ELSET", ""), options["MATERIAL"]))
            if "ORIENTATION" in options:
                file.skip("a material orientation")
        elif name == "MATERIAL":
            material = file.materials[options["NAME"]] = {}
        elif name == "ELASTIC":
            if options.get("TYPE", "ISOTROPIC") not in ("ISOTROPIC", "ISO"):
                file.skip("a direction-dependent material")
            elif len(rows) > 1:
                file.skip("a modulus that changes with temperature")
            else:
                material.update(modulus=float(rows[0][0]), poisson=float(rows[0][1]))
        elif name == "DENSITY":
            material["density"] = float(rows[0][0])
        elif name == "PLASTIC":
            material["yield"] = float(rows[0][0])
        elif name == "STEP":
            steps.append(options.get("NAME", ""))
            if "PERTURBATION" in options:
                alone.add(len(steps))
            if len(steps) > wanted or len(steps) in alone - {wanted}:
                continue
            if options.get("NLGEOM") == "YES" or "NLGEOM" in options and not options["NLGEOM"]:
                file.skip("large deflection (NLGEOM): the analysis here is linear")
        elif name == "STATIC":
            plain_static = bool(steps) and not options
        elif name == "FREQUENCY":
            alone.add(len(steps))
            if len(steps) == wanted:
                file.modes = int(float(rows[0][0])) if rows and rows[0][0] else 10
        elif name == "TIE" and not options.keys() & {"CYCLIC SYMMETRY", "MULTISTAGE", "FLUID PERIODIC", "TIED NSET", "CONSTRAINT RATIO"}:
            bonds += [(options.get("NAME", ""), row, float(options.get("POSITION TOLERANCE") or 0) or None) for row in rows]
        elif name == "EQUATION" and here is root and "INPUT" not in options:
            values = [v for row in rows for v in row if v]
            while values:
                size = 3 * int(values[0])
                equations.append(values[1:1 + size])
                values = values[1 + size:]
        elif name in ("BOUNDARY", "CLOAD", "DLOAD", "DSLOAD"):
            late.append((len(steps), name, options, rows))
        elif name == "TRANSFORM" and options.get("TYPE", "R") == "R" and _global_axes(rows):
            pass
        elif name not in _IGNORED:
            file.skip(f"*{name}")
        elif name in ("EXPANSION", "CONDUCTIVITY", "SPECIFIC HEAT", "DAMPING", "AMPLITUDE"):
            file.mesh_issues.append(f"*{name}")
            if name in ("CONDUCTIVITY", "SPECIFIC HEAT"):
                file.thermal_properties.add(name)
    if material and not file.materials:
        file.mesh_issues.append("material properties without *MATERIAL")
    if len(steps) > 1 and case is None or case is not None and not 1 <= case <= len(steps):
        listed = ", ".join(f"{i} ({title})" if title else str(i) for i, title in enumerate(steps, 1)) or "none"
        raise AnalysisImportError(f"The file has these steps: {listed}. Name one with file_case.",
                                  [{"id": i, "title": title or ""} for i, title in enumerate(steps, 1)])
    # A flat file is one unnamed instance. An assembly's own sets already name their instance.
    flat = {**root, "nset": {}, "elset": {}}
    add_instance("", flat, [])
    for kind in ("nset", "elset"):
        for label, ids in root[kind].items():
            root[kind][label] = {i if isinstance(i, tuple) else ("", i) for i in ids}
            file.sets[kind.upper(), label] = root[kind][label]
    file.material_of.update({e: given for label, given in root["sections"] for e in root["elset"].get(label, ())})

    def sides(label: str) -> set[frozenset]:
        rows = surfaces.get(label.upper())
        if rows is None:
            raise AnalysisImportError(f"The file uses the surface {label}, which is not defined by element sides.")
        found = set()
        for where, side in rows:
            if members("elset", where) - file.elements.keys():
                raise AnalysisImportError(f"The surface {label} lies on elements that are not solid.")
            if not side:  # only the elements are named: their outside
                found |= file.free_sides(members("elset", where))
                continue
            if not re.fullmatch(r"S\d", side):
                raise AnalysisImportError(f"The surface {label} does not name its element sides.")
            found |= {file.side(e, int(side[1])) for e in members("elset", where)}
        return found

    if pending:
        raise AnalysisImportError("*COUPLING has no coupling type.")
    if springs.keys() != stiffness.keys():
        raise AnalysisImportError("Each SPRING1 set needs its own *SPRING.")
    for label, entries in springs.items():
        if label in root["elset"] or parts:
            raise AnalysisImportError("SPRING1 needs a dedicated ELSET in a flat deck.")
        for eid, node in entries:
            key = ("", int(eid))
            if key in file.elements or key in file.springs:
                raise AnalysisImportError("Duplicate SPRING1 element number.")
            file.springs[key] = (("", int(node)), *stiffness[label])
    for name, opts in couplings:
        refs = members("nset", opts["REF NODE"])
        if len(refs) != 1 or unresolved_node_set:
            raise AnalysisImportError(f"*{name} needs resolved sets and one reference node.")
        if name == "RIGID BODY":
            nodes = list(members("nset", opts.get("PIN NSET") or opts["NSET"]))
        else:
            label = opts["SURFACE"]
            if label not in uniform or label in surfaces:
                raise AnalysisImportError(f"*{name} needs a node surface with unit weights.")
            nodes = [n for group in node_surfaces[label] for n in members("nset", group)]
        file.couple(f"*{name}", next(iter(refs)), nodes, distributed=name == "DISTRIBUTING")
    for name, (slave, master, *_), reach in bonds:
        nodes = node_surfaces.get(slave.upper())
        try:
            file.bond(name, set().union(*(members("nset", v) for v in nodes)) if nodes else sides(slave), sides(master), reach)
        except AnalysisImportError as exc:
            file.skip(f"the bond {name} ({str(exc).rstrip('.')})")
    for values in equations:
        row: dict[tuple[Any, int], float] = {}
        for label, axis, factor in zip(values[::3], values[1::3], values[2::3], strict=True):
            found = members("nset", label)
            if len(found) != 1 or int(axis) > 3:
                file.skip("an equation between sets of nodes" if len(found) != 1 else "an equation with rotations")
                break
            entry = (next(iter(found)), int(axis) - 1)
            row[entry] = row.get(entry, 0.0) + float(factor)
        else:
            file.links.append(row)

    # A later step keeps what it does not restate, replaces what it does and drops everything with OP=NEW.
    spread: list[tuple[str, int, Any, str, Any]] = []  # keyword, step, what it acts on, kind, value
    force_steps: list[int] = []
    cleared: set[tuple[int, str]] = set()
    boundary_ops = {opts.get("OP", "MOD") for s, card, opts, _ in late if s and card == "BOUNDARY"}

    def spread_load(name: str, step: int, target: Any, kind: str, value: Any) -> None:
        spread[:] = [e for e in spread if not (e[0] == name and e[1] < step and e[2] == target)]
        spread.append((name, step, target, kind, value))

    for step, name, options, rows in late:
        if step in alone - {wanted} or name != "BOUNDARY" and wanted in alone and step != wanted:
            continue
        if options.get("OP") == "NEW" and (step, name) not in cleared:
            cleared.add((step, name))
            if name == "BOUNDARY":
                file.held.clear()
                file.moving.clear()
            elif name == "CLOAD":
                file.forces.clear()
                force_steps.clear()
            else:
                if any(e[0] != name for e in spread):
                    file.skip(f"*{name} with OP=NEW after loads given with the other keyword")
                spread[:] = [e for e in spread if e[0] != name]
        if options.get("AMPLITUDE"):
            file.skip(f"*{name} with an amplitude")
        # FOLLOWER only matters with large deflection, which is reported on its own.
        if "TYPE" in options or "LOAD CASE" in options:
            file.skip(f"*{name} with options {', '.join(sorted(options))}")
        pressed: dict[float, dict[frozenset, float]] = defaultdict(dict)  # often one row per element
        for row in rows:
            row = row + [""] * 4
            if name == "BOUNDARY":
                word = row[1].upper()
                value = float(row[3] or 0)
                axes = _WORDS.get(word)
                if value and (not plain_static or step != 1 or len(steps) != 1 or alone or not word.isdigit()
                              or options.keys() - {"OP"} or boundary_ops not in ({"MOD"}, {"NEW"})):
                    raise AnalysisImportError("Prescribed displacements need a plain numeric *BOUNDARY in one *STATIC step.")
                if axes is None:
                    if not word.isdigit():
                        file.skip(f"*BOUNDARY {word}")
                        continue
                    first, last = int(word), int(row[2] or word)
                    if last > 6:
                        file.skip("a temperature or other non-mechanical boundary condition")
                    if value and not 1 <= first <= last <= 3:
                        raise AnalysisImportError("Only prescribed translations on axes 1 to 3 are read.")
                    axes = [i - 1 for i in range(first, min(last, 3) + 1)]
                nodes = members("nset", row[0])
                if nodes & (file.rigid.keys() | file.distributed.keys()):
                    raise AnalysisImportError("A boundary on a coupling reference is not supported.")
                if value and unresolved_node_set:
                    raise AnalysisImportError("A node set has unresolved members. Cannot verify prescribed displacements.")
                if value and not nodes:
                    raise AnalysisImportError("A prescribed displacement names an empty node set.")
                for n in nodes:
                    for i in axes:
                        file.prescribe(n, i, value)
            elif name == "CLOAD":
                axis = int(row[1])
                if axis > 3:
                    file.skip("a moment or flux on nodes")
                    continue
                group = {n: [0.0, 0.0, 0.0] for n in members("nset", row[0])}
                for force in group.values():
                    force[axis - 1] = float(row[2])
                for old_step, old_group in zip(force_steps, file.forces, strict=True):
                    for n in group.keys() & old_group.keys() if old_step < step else ():
                        old_group[n][axis - 1] = 0.0
                if row[0].isdigit() and force_steps and force_steps[-1] == step and getattr(file, "loose", False):
                    for n, force in group.items():  # node by node: one load
                        old = file.forces[-1].setdefault(n, [0.0, 0.0, 0.0])
                        old[axis - 1] += force[axis - 1]
                    continue
                file.loose = row[0].isdigit()
                file.forces.append(group)
                force_steps.append(step)
            else:
                kind = row[1].upper()
                size = float(row[2] or 0)
                if kind == "GRAV":
                    if row[0] and members("elset", row[0]) != file.elements.keys():
                        file.skip("gravity on only a part of the model")
                    direction = np.array([float(v or 0) for v in (row[3:6] + ["", ""])[:3]])
                    direction /= np.linalg.norm(direction)
                    if any(e[1] < step and e[3] == "gravity" and np.dot(e[4], direction) < (1 - 1e-9) * np.linalg.norm(e[4])
                           for e in spread):
                        file.skip("gravity that changes its direction in a later step")
                    spread_load(name, step, "GRAV", "gravity", (direction * size).tolist())
                elif name == "DLOAD" and re.fullmatch(r"P\d", kind):
                    found = {file.side(e, int(kind[1])): size for e in members("elset", row[0])}
                    for by, old_step, _, old_kind, old in spread:
                        if by == name and old_step < step and old_kind == "pressure":
                            for side in found:
                                old.pop(side, None)
                    if found.keys() & pressed[size].keys():
                        spread_load(name, step, object(), "pressure", found)  # twice on the same sides: both act
                    else:
                        pressed[size].update(found)
                elif name == "DSLOAD" and kind == "P":
                    spread_load(name, step, (row[0], kind), "pressure", dict.fromkeys(sides(row[0]), size))
                elif name == "DSLOAD" and kind == "TRVEC":
                    direction = np.array([float(v or 0) for v in row[3:6]])
                    spread_load(name, step, (row[0], kind), "traction",
                                (sides(row[0]), (direction / np.linalg.norm(direction) * size).tolist()))
                else:
                    file.skip(f"*{name} {kind}")
        for found in pressed.values():
            spread_load(name, step, object(), "pressure", found)
    for _, _, _, kind, value in spread:
        {"gravity": file.gravity, "pressure": file.pressures, "traction": file.tractions}[kind].append(value)
    file.pressures = [p for p in file.pressures if p]
    return file


# ── Nastran ─────────────────────────────────────────────────────────────────

# Coordinate systems are only defined here; a node or load that uses one is refused.
_QUIET = {"CORD1R", "CORD1C", "CORD1S", "CORD2R", "CORD2C", "CORD2S", "PARAM", "ENDDATA", "EIGRL", "EIGR", "PSOLID", "MAT4", "MDLPRM", "SPCADD", "LOAD"}


def _real(text: str) -> float:
    """Nastran writes 1.5-3 for 1.5e-3."""
    return float(re.sub(r"(?<=[\d.])([+-]\d+)$", r"E\1", text.upper().replace("D", "E"))) if text else 0.0


def _nastran_cards(lines: list[str]):
    """``(name, fields)`` for each entry; fields[0] is the one after the name."""
    card: tuple[str, list[str]] | None = None
    for raw in lines:
        line = raw.split("$", 1)[0].rstrip().expandtabs(8)
        if not line:
            continue
        if "," in line:
            head, *cells = [c.strip() for c in line.split(",")]
            size = 4 if head.endswith("*") else 8
            current = card[0] if card and (not head or head[0] in "+*") else head.rstrip("*").upper()
            if current in ("RBE2", "RBE3") and any(cells[size:]):
                raise AnalysisImportError(f"{current} needs at most {size} fields per line and separate continuation lines.")
        else:
            head = line[:8].strip()
            width, size = (16, 4) if "*" in head else (8, 8)
            cells = [line[i:i + width].strip() for i in range(8, 8 + width * size, width)]
        cells = (cells + [""] * size)[:size]
        if card and (not head or head[0] in "+*"):
            card[1].extend(cells)
        else:
            if card:
                yield card
            card = (head.rstrip("*").upper(), cells)
    if card:
        yield card


def _read_nastran(text: str, case: int | None = None) -> _File:
    file = _File()
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if re.match(r"\s*BEGIN\b", line, re.I)), None)
    control = [line.split("$", 1)[0].strip().upper() for line in lines[:start or 0]]
    if any(re.match(r"\s*INCLUDE\b", line, re.I) for line in lines):
        raise AnalysisImportError("The file includes other files. Write it as one file.")
    solution = next((m[1] for line in control if (m := re.match(r"SOL\s+(\w+)", line))), "101")
    if solution not in ("1", "101", "SESTATIC", "SESTATICS", "3", "103", "SEMODES"):
        raise AnalysisImportError(f"Solution {solution} is not read. Static (101) and modes (103) are.")
    common: dict[str, str] = {}  # what stands before the first subcase holds for all of them
    cases: dict[str, dict[str, str]] = {}
    here = common
    for line in control:
        if re.match(r"SET\s+\d+", line):
            file.mesh_issues.append(line.split("=")[0].strip())
        if m := re.match(r"(SUBCASE|LOAD|SPC|MPC|METHOD|TEMP\w*)\s*(?:\([^)]*\))?\s*=?\s*(\d+)", line):
            if m[1] == "SUBCASE":
                here = cases.setdefault(m[2], {})
            else:
                here[m[1]] = m[2]
        elif m := re.match(r"(?:SUBTITLE|LABEL)\s*=\s*(.+)", line):
            here.setdefault("title", m[1])
    if case is None and len(cases) > 1 or case is not None and str(case) not in cases:
        listed = ", ".join(f"{n} ({c['title']})" if "title" in c else n for n, c in cases.items()) or "none"
        raise AnalysisImportError(f"The file has these load cases: {listed}. Name one with file_case.",
                                  [{"id": int(n), "title": c.get("title", "")} for n, c in cases.items()])
    chosen = {**common, **(cases[str(case)] if case is not None else next(iter(cases.values()), {}))}
    if any(k.startswith("TEMP") for k in chosen):
        file.skip("temperatures")

    cards: dict[str, list[list[str]]] = defaultdict(list)
    for name, fields in _nastran_cards(lines[start + 1:] if start is not None else lines):
        cards[name].append(fields + [""] * 8)  # trailing empty fields are often not written
    for f in cards["GRID"]:
        if f[1] not in ("", "0") or f[5] not in ("", "0"):
            raise AnalysisImportError("Nodes in a local coordinate system are not read.")
        file.nodes[int(f[0])] = (_real(f[2]), _real(f[3]), _real(f[4]))
        file.held |= {(int(f[0]), int(c) - 1) for c in f[6] if c in "123"}
    for name in ("RBE2", "RBE3"):
        for f in cards[name]:
            if name == "RBE2" and f[2] == "123":
                ref, ids = f[1], f[3:]
            elif name == "RBE3" and not f[1] and f[3] == f[5] == "123" and 0 < _real(f[4]) < math.inf:
                ref, ids = f[2], f[6:]
            else:
                raise AnalysisImportError(f"{name} needs translations 123 and one group of nodes.")
            if any(not v.isdigit() for v in ids if v):
                raise AnalysisImportError(f"{name} with extra options or multiple weights is not supported.")
            file.couple(name, int(ref), [int(v) for v in ids if v], distributed=name == "RBE3")
    refs = file.rigid.keys() | file.distributed.keys()
    if refs and (any(int(f[0]) in refs and f[6] for f in cards["GRID"])
                 or any(any(node and int(node) in refs for node in (f[1], f[4])) for f in cards["SPC"])
                 or any("THRU" in f or any(int(v) in refs for v in f[2:] if v) for f in cards["SPC1"])):
        raise AnalysisImportError("RBE2/RBE3 need free references and explicit SPC node lists.")
    properties = {f[0]: f[1] for f in cards["PSOLID"]}
    file.mesh_issues.extend(name for name in ("PSOLID", "MAT4") if cards[name])
    pids = {f[1] for name in ("CTETRA", "CPYRAM", "CPENTA", "CHEXA") for f in cards[name] if f[1]}
    if pids and not properties:
        file.mesh_issues.append("undefined property IDs " + ", ".join(sorted(pids)))
    for name, corners, full in (("CTETRA", 4, 10), ("CPYRAM", 5, 13), ("CPENTA", 6, 15), ("CHEXA", 8, 20)):
        for f in cards[name]:
            ids = [int(v) for v in f[2:2 + full] if v]
            if len(ids) not in (corners, full):
                raise AnalysisImportError(f"{name} {f[0]} has only some of its mid-side nodes.")
            if corners > 5 and len(ids) == full:  # Nastran lists the upright edges before the top ones
                n = corners // 2
                ids = ids[:corners + n] + ids[corners + 2 * n:] + ids[corners + n:corners + 2 * n]
            file.elements[int(f[0])] = ids
            file.material_of[int(f[0])] = properties.get(f[1], "")
            file.used.add(properties.get(f[1], ""))
    for f in cards["MAT1"]:
        modulus, shear, poisson = _real(f[1]), _real(f[2]), _real(f[3])
        if not f[3] and shear:
            poisson = modulus / (2 * shear) - 1
        file.materials[f[0]] = {"modulus": modulus, "poisson": poisson, **({"density": _real(f[4])} if f[4] else {})}
    if any(f[0].upper() == "WTMASS" and _real(f[1]) != 1 for f in cards["PARAM"]):
        file.skip("PARAM WTMASS, which rescales the density")

    def pick(kind: str, names: tuple[str, ...]) -> set[str]:
        if kind in chosen:
            return {chosen[kind]}
        found = {f[0] for name in names for f in cards[name]}
        if len(found) > 1:
            raise AnalysisImportError(f"The file has several {kind} sets and does not choose one: {', '.join(sorted(found))}.")
        return found

    spc = pick("SPC", ("SPCADD",) if cards["SPCADD"] else ("SPC", "SPC1"))
    spc = spc | {v for f in cards["SPCADD"] if f[0] in spc for v in f[1:] if v}
    for f in cards["SPC1"]:
        if f[0] in spc:
            ids = [v.upper() for v in f[2:] if v]
            if "THRU" not in ids and any(int(v) not in file.nodes for v in ids):
                file.mesh_issues.append(f"SPC1 {f[0]} refers to a missing node")
            nodes = range(int(ids[0]), int(ids[2]) + 1) if "THRU" in ids else map(int, ids)
            file.held |= {(n, int(c) - 1) for n in nodes for c in f[1] if c in "123" and n in file.nodes}
    for f in cards["SPC"]:
        for node, axes, value in (f[1:4], f[4:7]):
            if f[0] in spc and node:
                distance = _real(value)
                if distance and (axes not in ("1", "2", "3") or solution != "101" or "SPC" not in chosen):
                    raise AnalysisImportError("Prescribed displacements need a selected SOL 101 SPC on one translation.")
                for c in axes:
                    if c in "123":
                        file.prescribe(int(node), int(c) - 1, distance)

    ties = pick("MPC", ("MPCADD",) if cards["MPCADD"] else ("MPC",)) if "MPC" in chosen or start is None else set()
    ties = ties | {v for f in cards["MPCADD"] if f[0] in ties for v in f[1:] if v}
    for f in cards["MPC"]:
        if f[0] in ties:
            row: dict[tuple[Any, int], float] = {}
            for i in (j for first in range(1, len(f) - 5, 8) for j in (first, first + 3)):
                if f[i]:
                    if f[i + 1] not in ("1", "2", "3"):
                        file.skip("an MPC with rotations")
                        break
                    entry = (int(f[i]), int(f[i + 1]) - 1)
                    row[entry] = row.get(entry, 0.0) + _real(f[i + 2])
            else:
                file.links.append(row)

    load_cards = ("FORCE", "PLOAD4", "GRAV")
    modal = solution in ("3", "103", "SEMODES")
    if modal:
        wanted: set[str] = set()
        file.modes = next((int(f[3]) for f in cards["EIGRL"] if f[3]), 10)
    else:
        wanted = pick("LOAD", ("LOAD",) if cards["LOAD"] else load_cards)
    scale = dict.fromkeys(wanted, 1.0)
    for f in cards["LOAD"]:
        if f[0] in wanted:
            for factor, sid in zip(f[2::2], f[3::2], strict=False):
                if sid:
                    scale[sid] = scale.get(sid, 0.0) + _real(f[1]) * _real(factor)
    nodal: dict[Any, list[float]] = {}
    for f in cards["FORCE"]:
        if f[0] in scale:
            if f[2] not in ("", "0"):
                raise AnalysisImportError("Loads in a local coordinate system are not read.")
            force = nodal.setdefault(int(f[1]), [0.0, 0.0, 0.0])
            for i in range(3):
                force[i] += scale[f[0]] * _real(f[3]) * _real(f[4 + i])
    if nodal:
        file.forces.append(nodal)
    for f in cards["GRAV"]:
        if f[0] in scale:
            if f[1] not in ("", "0"):
                raise AnalysisImportError("Gravity in a local coordinate system is not read.")
            file.gravity.append([scale[f[0]] * _real(f[2]) * _real(v) for v in f[3:6]])
    pressed: dict[float, dict[frozenset, float]] = defaultdict(dict)
    for f in cards["PLOAD4"]:
        if f[0] not in scale:
            continue
        if any(f[9:12]) or any(v and _real(v) != _real(f[2]) for v in f[3:6]) or not f[6]:
            file.skip("a PLOAD4 with a direction, a varying pressure or a range of elements")
            continue
        ids = file.elements[int(f[1])]
        corners, first, other = _CORNERS[len(ids)], int(f[6]), int(f[7]) if f[7] else None
        hits = [s for i in range(len(_SIDES[corners])) if first in (s := file.side(int(f[1]), i + 1)) and (
            (other not in s) if corners == 4 else (len(s) == 3 if other is None else other in s and len(s) == 4))]
        # Two sides of a brick share an edge; only the diagonal names one.
        if len(hits) != 1:
            raise AnalysisImportError(f"The PLOAD4 on element {f[1]} does not name one side.")
        value = scale[f[0]] * _real(f[2])
        if hits[0] in pressed[value]:
            file.pressures.append({hits[0]: value})  # twice on the same side: both act
        pressed[value][hits[0]] = value
    file.pressures += pressed.values()
    known = {"GRID", "CTETRA", "CPYRAM", "CPENTA", "CHEXA", "MAT1", "SPC", "SPC1", "MPC", "MPCADD", *load_cards, *_QUIET}
    for name in cards.keys() - known - {"RBE2", "RBE3"}:
        if cards[name]:
            file.skip(name)
    return file


# ── Onto the part's faces ───────────────────────────────────────────────────

class _Part:
    """The mesh's outside, and which face of the part each piece of it lies on."""

    def __init__(self, file: _File, scale: float, solid: Any, topology: dict[str, Any]) -> None:
        self.at = {n: np.array(p) * scale for n, p in file.nodes.items()}
        mids: dict[frozenset, tuple] = {}
        seen: dict[frozenset, int] = defaultdict(int)
        loop: dict[frozenset, tuple] = {}
        for ids in file.elements.values():
            corners = _CORNERS[len(ids)]
            between = dict(zip(map(frozenset, _EDGES[corners]), ids[corners:], strict=False))
            for side in _SIDES[corners]:
                key = frozenset(ids[i] for i in side)
                seen[key] += 1
                loop[key] = tuple(ids[i] for i in side)
                if between:
                    mids[key] = tuple(between[frozenset(e)] for e in zip(side, side[1:] + side[:1], strict=True))
        self.loop = {k: loop[k] for k, n in seen.items() if n == 1}
        self.mids = {k: mids.get(k, ()) for k in self.loop}
        self.area = {}
        volume = 0.0
        for key, ring in self.loop.items():
            p = [self.at[n] for n in ring]
            normal = sum(np.cross(p[i] - p[0], p[i + 1] - p[0]) for i in range(1, len(p) - 1)) / 2
            self.area[key] = float(np.linalg.norm(normal))
            volume += float(normal @ np.mean(p, axis=0)) / 3
        self.volume = abs(volume)
        self.faces = _face_records(solid, topology)
        self._near: dict[tuple[Any, str], bool] = {}
        self._on: dict[str, set[frozenset]] = {}

    def nodes(self, side: frozenset) -> set:
        return {*side, *self.mids[side]}

    def _touches(self, node: Any, face: dict) -> bool:
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        from OCP.gp import gp_Pnt

        key = (node, face["id"])
        if key not in self._near:
            p, tol = self.at[node], face["tol"]
            inside = bool(np.all(p >= face["low"] - tol) and np.all(p <= face["high"] + tol))
            if inside:
                vertex = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()
                gap = BRepExtrema_DistShapeShape(vertex, face["shape"])
                inside = gap.IsDone() and gap.Value() <= tol
            self._near[key] = inside
        return self._near[key]

    def _pieces(self, face: dict) -> set[frozenset]:
        """The element sides that make up one face of the part."""
        if face["id"] not in self._on:
            found = {k for k in self.loop if all(self._touches(n, face) for n in k)}
            if face["plane"] is None:
                # A flat side across the end of a groove also has its corners on the wall.
                found = {k for k in found if not any(
                    other["plane"] is not None and other is not face and all(self._touches(n, other) for n in k)
                    for other in self.faces)}
            self._on[face["id"]] = found
        return self._on[face["id"]]

    def cover(self, sides: set[frozenset]) -> tuple[dict[str, set[frozenset]], float]:
        """The faces fully made of ``sides``, and the share of the area that is on no such face."""
        whole, left = {}, set(sides)
        for face in self.faces:
            if any(all(self._touches(n, face) for n in k) for k in sides):
                pieces = self._pieces(face)
                if pieces and pieces <= sides:
                    whole[face["id"]] = pieces
                    left -= pieces
        # A narrow face between two loaded ones has all its nodes on them. It is not loaded itself.
        for name in sorted(whole, key=lambda n: sum(self.area[k] for k in whole[n])):
            others = {n for other, pieces in whole.items() if other != name for k in pieces for n in self.nodes(k)}
            if all(self.nodes(k) <= others for k in whole[name]):
                del whole[name]
        covered = {n for pieces in whole.values() for k in pieces for n in self.nodes(k)}
        left = {k for k in left if not self.nodes(k) <= covered}
        total = sum(self.area[k] for k in sides)
        return whole, sum(self.area[k] for k in left) / total if total else 1.0

    def weights(self, sides: set[frozenset]) -> dict[Any, float]:
        """How an even load of 1 per area on ``sides`` splits over their nodes."""
        out: dict[Any, float] = defaultdict(float)
        for k in sides:
            mids, n = self.mids[k], len(k)
            corner, mid = ((0.0, 1 / 3) if n == 3 else (-1 / 12, 1 / 3)) if mids else (1 / n, 0.0)
            for node in k:
                out[node] += corner * self.area[k]
            for node in mids:
                out[node] += mid * self.area[k]
        return out


def _face_records(solid: Any, topology: dict[str, Any]) -> list[dict[str, Any]]:
    """The STEP file's faces under the ids the workbench gave them."""
    from build123d import GeomType

    known = [e for e in topology.get("entities") or [] if e.get("type") == "face" and e.get("bounding_box")]
    records, free = [], list(solid.faces())
    size = max(tuple(solid.bounding_box().size))
    boxes = [np.array([*face.bounding_box().min, *face.bounding_box().max]) for face in free]
    for entity in known:
        box = np.array(entity["bounding_box"], dtype=float)
        hits = [i for i, face in enumerate(free) if face is not None and np.abs(boxes[i] - box).max() < 1e-3 * size
                and abs(face.area - entity["area"]) < 1e-3 * entity["area"] + 1e-6]
        if not hits:
            raise AnalysisImportError("The project's face list does not match its geometry. Import the part again.")
        i = min(hits, key=lambda i: float(np.abs(boxes[i] - box).max()))
        face, free[i] = free[i], None
        records.append({"id": entity["id"], "shape": face.wrapped, "area": face.area, "low": box[:3], "high": box[3:],
                        "tol": 2e-4 * size, "axis": (np.array(entity["axis_point"]), np.array(entity["axis"]))
                        if entity.get("surface_type") == "cylinder" and entity.get("axis_point") else None,
                        "plane": np.array(entity["normal"], dtype=float) if face.geom_type == GeomType.PLANE else None})
    return records


def _pointer(names: Any) -> str:
    return " ".join(f"@face:{name}" for name in names)


def _supports(part: _Part, held: set[tuple[Any, int]]) -> tuple[list[dict], list[str]]:
    by_axis = [{n for n, i in held if i == axis} for axis in range(3)]
    fixed_nodes = set.intersection(*by_axis)
    sides = lambda nodes: {k for k in part.loop if part.nodes(k) <= nodes}  # noqa: E731
    fixed, _ = part.cover(sides(fixed_nodes))
    fix, unread = [], []
    if fixed:
        fix.append({"at": _pointer(fixed), "type": "fixed"})
    done = {(n, i) for pieces in fixed.values() for k in pieces for n in part.nodes(k) for i in range(3)}
    normal = {face["id"]: face["plane"] for face in part.faces}
    whole = [part.cover(sides(nodes))[0] if any((n, axis) not in done for n in nodes) else {}
             for axis, nodes in enumerate(by_axis)]
    along: dict[str, set[int]] = defaultdict(set)
    # Faces held across themselves come first. They often hold every node of a thin neighbour too.
    for across in (True, False):
        for axis in range(3):
            for name, pieces in whole[axis].items():
                nodes = {(n, axis) for k in pieces for n in part.nodes(k)}
                is_normal = normal[name] is not None and abs(normal[name][axis]) > 1 - 1e-6
                if name not in fixed and is_normal == across and nodes - done:
                    along[name].add(axis)
                    done |= nodes
    groups: dict[str, list[str]] = defaultdict(list)
    for name, axes in along.items():
        is_normal = normal[name] is not None and abs(normal[name][min(axes)]) > 1 - 1e-6
        groups["" if len(axes) == 1 and is_normal else "".join("xyz"[i] for i in sorted(axes))].append(name)
    for axes, names in groups.items():
        fix.append({"at": _pointer(names), "axes": axes} if axes else {"at": _pointer(names), "type": "sliding"})
    if rest := {n for n, i in held - done}:
        middle = np.mean([part.at[n] for n in rest], axis=0)
        unread.append(f"supports on {len(rest)} nodes near {np.round(middle, 2).tolist()} mm: they hold an edge, a point "
                      "or a part of a face. Only whole faces can be held here")
    return fix, unread


def _nodal_load(part: _Part, forces: dict[Any, list[float]], unit: float) -> tuple[list[dict], list[str], list[str]]:
    """Forces on nodes as an even load on whole faces with the same total and moment."""
    loaded = {n for n, f in forces.items() if any(f)}
    # Corner nodes carry nothing of an even load on quadratic sides, so the mid-side nodes decide.
    # One of them may carry nothing either: a torque leaves its centre free.
    sides = {k for k in part.loop if (sum(n in loaded for n in part.mids[k]) >= len(k) - 1 if part.mids[k]
                                      else k <= forces.keys())}
    whole, _ = part.cover(sides)
    nodes = {n for pieces in whole.values() for k in pieces for n in part.nodes(k)}
    total = np.sum([np.array(f) for f in forces.values()], axis=0) * unit
    if not whole or loaded - nodes:
        rest = loaded - nodes
        # A few single nodes are points. A whole edge is a line load, which has no counterpart.
        touched = {n: next((f["id"] for f in part.faces if part._touches(n, f)), None) for n in loaded} \
            if len(loaded) <= _MAX_POINTS else {}
        if touched and all(touched.values()):
            points = []
            for n in sorted(loaded, key=repr):
                force, at = np.array(forces[n]) * unit, _pointer([touched[n]])
                size = float(np.linalg.norm(force))
                points.append({"type": "point_force", "at": at, "force_n": size, "point_mm": part.at[n].tolist(),
                               "direction": (force / size).tolist()})
            return points, [], ["The file loads single nodes. They are kept as forces on points; the stress right there "
                                "has no finite value, so read it away from them."]
        middle = np.mean([part.at[n] for n in rest], axis=0)
        return [], [f"a force of {np.round(total, 4).tolist()} N on {len(rest)} nodes near {np.round(middle, 2).tolist()} mm: "
                    "it acts on an edge, a point or a part of a face. Only whole faces can be loaded here"], []
    if len(whole) == 1 and (axis := next(f["axis"] for f in part.faces if f["id"] in whole)):
        # On a hole or a pin, forces that all point across its wall are a bearing load.
        around = {n: part.at[n] - axis[0] for n in loaded}
        across = [abs(np.dot(forces[n], v := r - (r @ axis[1]) * axis[1])) / np.linalg.norm(v) for n, r in around.items()]
        sizes = [np.linalg.norm(forces[n]) for n in loaded]
        size = float(np.linalg.norm(total))
        if math.fsum(across) > 0.99 * math.fsum(sizes) and size > 0.5 * math.fsum(sizes) * unit:
            return [{"type": "bearing", "at": _pointer(whole), "force_n": size, "direction": (total / size).tolist()}], [], [
                f"The forces on {_pointer(whole)} press across the wall and are read as a bearing load."]
    order = sorted(nodes, key=repr)
    names = list(whole)
    weights = [part.weights(whole[name]) for name in names]
    a = np.array([[w.get(n, 0.0) for w in weights] for n in order])
    b = np.array([forces.get(n, [0.0, 0.0, 0.0]) for n in order]) * unit
    areas = np.array([sum(w.values()) for w in weights])
    traction = np.linalg.lstsq(a, b, rcond=None)[0]
    traction += (total - areas @ traction) / areas.sum()
    even = a @ traction
    xyz = np.array([part.at[n] for n in order])
    moment = np.cross(xyz, b - even).sum(axis=0)
    size = float(np.ptp(xyz, axis=0).max())
    strength = float(np.linalg.norm(b, axis=1).sum())
    loads, notes = [], []
    for name, area, t in zip(names, areas, traction, strict=True):
        force = area * t
        if np.linalg.norm(force) > 1e-6 * strength:
            loads.append({"at": _pointer([name]), "force_n": float(np.linalg.norm(force)),
                          "direction": (force / np.linalg.norm(force)).tolist()})
    turning = float(np.linalg.norm(moment))
    if turning > 1e-3 * strength * size:
        loads.append({"at": _pointer(names), "torque_n_m": turning / 1000, "direction": (moment / turning).tolist()})
        share = a.sum(axis=1)
        arm = xyz - share @ xyz / share.sum()
        inertia = (share @ (arm ** 2).sum(axis=1)) * np.eye(3) - (arm.T * share) @ arm
        even = even + share[:, None] * np.cross(np.linalg.solve(inertia, moment), arm)
    uneven = float(np.linalg.norm(b - even) / np.linalg.norm(b))
    if uneven > 0.1:
        notes.append(f"The file spreads the load on {_pointer(names)} unevenly over its nodes. Here it is spread evenly, "
                     "with the same total force and moment, so stresses right at this face differ.")
    return loads, [], notes


def _bind(file: _File, solid: Any, topology: dict[str, Any]) -> dict[str, Any]:
    if not file.elements:
        raise AnalysisImportError("The file has no solid elements.")
    used = {n for ids in file.elements.values() for n in ids}
    if missing := used - file.nodes.keys():
        raise AnalysisImportError(f"{len(missing)} nodes used by elements are not in the file.")
    points = np.array([file.nodes[n] for n in used])
    box = solid.bounding_box()
    low, high = np.array(tuple(box.min)), np.array(tuple(box.max))
    size = float((high - low).max())
    fitting = [u for u in _UNITS if file.unit in (None, u[0]) and max(np.abs(points.min(0) * u[1] - low).max(), np.abs(points.max(0) * u[1] - high).max())
               < 5e-3 * size]
    if not fitting:
        raise AnalysisImportError(
            f"The mesh does not lie on this part. In the file's own unit it runs from {np.round(points.min(0), 4).tolist()} "
            f"to {np.round(points.max(0), 4).tolist()}, the part from {np.round(low, 3).tolist()} to "
            f"{np.round(high, 3).tolist()} mm. Use the geometry the mesh was made from, in the same position.")
    name, length, stress, force, density, moduli = fitting[0]
    unread, notes = list(file.unread), []
    if file.links:
        unread.append("bonded or coupled parts")
    kinds = file.used  # an empty name is an element whose property gives no material
    if len(kinds) != 1 or not {"modulus", "poisson"} <= file.materials.get(next(iter(kinds)), {}).keys():
        material = None
        unread.append(f"the material: the solid elements use {len(kinds)}" if len(kinds) != 1 else "the material's modulus")
    else:
        label = next(iter(kinds))
        given = file.materials[label]
        if not moduli[0] <= given["modulus"] <= moduli[1]:
            raise AnalysisImportError(f"The mesh fits the part in the units {name}, but a Young's modulus of "
                                      f"{given['modulus']:g} does not. The file's units are unclear.")
        material = {"name": label if not label.isdigit() else f"material {label}",
                    "youngs_modulus_mpa": given["modulus"] * stress, "poisson_ratio": given["poisson"]}
        if "yield" in given:
            material["yield_strength_mpa"] = given["yield"] * stress
            notes.append("The material's plastic curve is not used, only its first yield stress.")
        if "density" in given:
            value = given["density"] * density
            if 100 <= value <= 25000:
                material["density_kg_m3"] = value
            elif file.gravity or file.modes:
                unread.append(f"the density {given['density']:g}, which is no usual value in the units {name}")
            else:
                notes.append(f"The density {given['density']:g} is no usual value in the units {name} and was left out.")
    part = _Part(file, length, solid, topology)
    if abs(part.volume - solid.volume) > 0.05 * solid.volume:
        raise AnalysisImportError(f"The mesh has a volume of {part.volume:.6g} mm3, the part {solid.volume:.6g} mm3. "
                                  "They are not the same geometry.")
    fix, missed = _supports(part, file.held)
    unread += missed
    loads: list[dict] = []
    for nodal in (g for g in file.forces if any(map(any, g.values()))):  # Abaqus/CAE writes zero forces too
        more, missed, told = _nodal_load(part, nodal, force)
        loads, unread, notes = loads + more, unread + missed, notes + told
    pressed = [(set(p), next(iter(p.values())) * stress, None) for p in file.pressures if any(p.values())]
    pressed += [(sides, 1.0, np.array(t) * stress) for sides, t in file.tractions]
    for sides, value, traction in pressed:
        whole, rest = part.cover(sides & part.loop.keys())
        if not whole or rest > 1e-6 or not sides <= part.loop.keys():
            unread.append("a pressure or traction on a part of a face. Only whole faces can be loaded here")
        elif traction is None:
            loads.append({"at": _pointer(whole), "pressure_mpa": value})
        else:
            total = float(np.linalg.norm(traction)) * sum(part.area[k] for k in sides)
            loads.append({"at": _pointer(whole), "force_n": total,
                          "direction": (traction / np.linalg.norm(traction)).tolist()})
    for vector in file.gravity:
        size_g = float(np.linalg.norm(vector)) * length / 9806.65
        loads.append({"type": "gravity", "acceleration_g": size_g, "direction": (np.array(vector) / np.linalg.norm(vector)).tolist()})
    if not fix and not missed:
        unread.append("supports: the file holds nothing")
    setup: dict[str, Any] = {"analysis_type": "modal" if file.modes else "static", "fix": fix}
    if material:
        setup["material"] = material
    if file.modes:
        setup["num_modes"] = min(file.modes, 100)
    elif loads:
        setup["load"] = loads
    else:
        unread.append("loads: the file has none that could be read")
    return {"setup": setup, "units": name, "elements": len(file.elements), "nodes": len(used),
            "not_read": list(dict.fromkeys(unread)), "notes": list(dict.fromkeys(notes))}


def read_file(source: Path, case: int | None = None) -> tuple[_File, str]:
    """What ``source`` states, and whether it is an Abaqus, Nastran or Ansys file."""
    kind = SUFFIXES.get(source.suffix.lower())
    if kind is None or not source.is_absolute() or not source.is_file():
        raise AnalysisImportError("from_file must be the absolute path of an Abaqus or CalculiX .inp file, a "
                                  "Nastran .bdf, .dat or .nas file, or Ansys's ds.dat or .cdb. Save a SolidWorks study in "
                                  "one of these.")
    if source.stat().st_size > _MAX_BYTES:
        raise AnalysisImportError("The file is larger than 200 MB.")
    text = source.read_text(encoding="utf-8", errors="replace")
    if _ANSYS.search(text):
        kind = "ansys"
    try:
        if kind == "ansys":
            from .ansys_import import read_ansys

            return read_ansys(text, case), kind
        file = (_read_abaqus if kind == "abaqus" else _read_nastran)(text, case)
        file.unit_comment = unit_comment(text, kind)
        return file, kind
    except AnalysisImportError:
        raise
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AnalysisImportError(f"The file is not laid out as expected ({type(exc).__name__}: {exc}).") from exc


def read_analysis(package: Path, source: Path, case: int | None = None) -> dict[str, Any]:
    """The arguments for ``cae.setup_static`` that say what ``source`` says, and what could not be read."""
    import json

    from build123d import import_step

    from .simulation_runner import GEOMETRY_STEP_MEMBERS

    file, kind = read_file(source, case)
    if file.rigid or file.distributed or file.springs:
        raise AnalysisImportError("Use file conversion for rigid bodies, distributing couplings or grounded springs.")
    if file.moving:
        file.skip("a support that moves by a given distance")
    with zipfile.ZipFile(package) as archive, tempfile.TemporaryDirectory() as folder:
        names = set(archive.namelist())
        member = next((m for m in GEOMETRY_STEP_MEMBERS if m in names), None)
        if member is None or "geometry/topology_map.json" not in names:
            raise AnalysisImportError("The project has no geometry yet. Import the part first.")
        step = Path(folder) / "part.step"
        step.write_bytes(archive.read(member))
        topology = json.loads(archive.read("geometry/topology_map.json"))
        solid = import_step(step)
    return {**_bind(file, solid, topology), "format": kind}
