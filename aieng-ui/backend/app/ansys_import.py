"""Read a static or modal Ansys Mechanical APDL file: Workbench's ``ds.dat`` or a ``.cdb`` archive.

Of several load steps one is chosen. Loads stay from step to step until they are changed or deleted.

The file is a program. Only the commands these files consist of are followed; every other one that could change
the analysis is named as not read.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

import numpy as np

from .analysis_import import _CORNERS, _EDGES, _SIDES, AnalysisImportError, _File

_UNITS = {"MKS": "m, N, Pa, kg", "SI": "m, N, Pa, kg", "MPA": "mm, N, MPa, t", "BIN": "in, lbf, psi"}
_TETS, _BRICKS = {"92", "187", "285"}, {"45", "95", "185", "186"}
_OTHERS = {
    "14": "springs", "21": "point masses", "153": "loads on an edge", "156": "loads on an edge", "181": "shells",
    "281": "shells", "188": "beams", "189": "beams", "180": "links", "182": "plane elements", "183": "plane elements",
    "184": "joints", "170": "contact or a remote point", "173": "contact or a remote point",
    "174": "contact or a remote point", "175": "contact or a remote point",
}
# Nodes of each numbered side, as SOLID185/186 and SOLID187 list them under "Surface Loads".
_BRICK_SIDES = ((0, 1, 2, 3), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7), (4, 5, 6, 7))
_TET_SIDES = ((0, 1, 2), (0, 1, 3), (1, 2, 3), (2, 0, 3))
_AXES = {"X": 0, "Y": 1, "Z": 2}
# Output, solver control and numbering: nothing here changes a linear result. Four letters decide in Ansys.
_QUIET = {
    "SHPP", "ETCO", "KEYW", "SECN", "SECT", "SECD", "SECO", "SECB", "SECC", "RLBL", "R", "ESYS", "TOFF",
    "TREF", "MPTE", "FINI", "EQSL", "CNTR", "CNCH", "NLDI", "RESC", "NSUB", "DELT", "AUTO", "KBC", "KUSE", "OUTR", "OUTP",
    "DMPO", "XMLO", "NUMO", "DOF", "EXTO", "CRPL", "TIME", "NCNV", "NEQI", "ERES", "CGLO", "TSHA", "THOP", "TRNO", "LUMP",
    "MODC", "QRDO", "MXPA", "CSCI", "FC", "END", "SAVE", "SOLC", "NROP", "PRED", "LNSR", "CNVT", "EMAT", "LVSC", "KEEP",
}
_QUIET_AT_ZERO = {"OMEG", "DOME", "CGOM", "DCGO", "IRLF", "ALPH", "BETA", "DMPR", "DMPS", "CSYS", "PSTR", "SSTI"}
_UNKNOWN = object()  # a selection this reader does not follow


def _widths(form: str) -> int:
    match = re.search(r"i(\d+)", form, re.I)
    if not match:
        raise AnalysisImportError(f"A data block has the format {form.strip()}, which is not read.")
    return int(match[1])


def _ints(line: str, width: int) -> list[int]:
    cells = [line[i:i + width].strip() for i in range(0, len(line.rstrip()), width)]
    return [int(c) if c else 0 for c in cells]


def _solid(kind: str, raw: list[int]) -> list[int]:
    """The element without the repeated nodes by which Ansys writes a brick as a wedge, a pyramid or a tetrahedron."""
    if kind in _TETS:
        corners, keep = raw[:4], list(range(4, min(len(raw), 10)))
    else:
        i, j, k, l, m, n, o, p = raw[:8]
        if m == n == o == p:
            corners, keep = ([i, j, k, m], [8, 9, 11, 16, 17, 18]) if k == l else ([i, j, k, l, m], [8, 9, 10, 11, 16, 17, 18, 19])
        elif k == l and o == p:
            corners, keep = [i, j, k, m, n, o], [8, 9, 11, 12, 13, 15, 16, 17, 18]
        else:
            corners, keep = raw[:8], list(range(8, 20))
    mids = [raw[i] for i in keep if i < len(raw)]
    if len(set(corners)) != len(corners):
        raise AnalysisImportError("A solid element has a collapsed shape that is not read.")
    if not any(mids):
        return corners
    if not all(mids) or len(mids) != len(_EDGES[len(corners)]):
        raise AnalysisImportError("A solid element has only some of its mid-side nodes.")
    return corners + mids


class _Reader:
    def __init__(self, text: str, case: int | None = None) -> None:
        self.file = _File()
        self.lines = text.splitlines()
        self.row = 0
        solves = [i for i, line in enumerate(self.lines) if re.match(r"\s*solve\b", line, re.I)]
        if len(solves) > 1 and case is None or case is not None and not 1 <= case <= max(len(solves), 1):
            raise AnalysisImportError(f"The file has load steps 1 to {max(len(solves), 1)}. Name one with file_case.",
                                      [{"id": i, "title": ""} for i in range(1, len(solves) + 1)])
        self.left = case or 1  # solutions still to come, the wanted one included
        before = self.lines[:solves[self.left - 1]] if solves else self.lines
        times = [m[1] for line in before if (m := re.match(r"\s*time\s*,\s*([\d.eE+-]+)", line, re.I))]
        self.end = float(times[-1]) if times else float(self.left)
        self.post = False
        self.types: dict[str, str] = {}
        self.options: dict[tuple[str, int], str] = {}
        self.now = {"TYPE": "1", "MAT": "1", "ESYS": "0", "REAL": "1"}
        self.raw: dict[int, tuple[str, str, str, list[int]]] = {}  # element: type, material, axes, nodes as written
        self.real: dict[int, str] = {}  # element: its set of real constants, which names a contact pair
        self.reach: dict[str, float] = {}  # by contact pair; negative is a distance, positive a share of the element
        self.sets: dict[str, tuple[str, set[int]]] = {}
        self.nodes: Any = None  # selected nodes and elements; None is all
        self.elements: Any = None
        self.turned: dict[str, bool] = {"0": False}
        self.values: dict[str, str] = {}
        self.tables: dict[str, dict[str, Any]] = {}
        self.names: dict[str, str] = {}
        self.r5_materials: bool | None = None
        self.r5_temperature_pending = False
        self.control: list[str] = []
        self.pushed: dict[tuple[int, int, tuple], float] = {}  # by element, side and SFCONTROL; the last one counts
        self.pressure: dict[frozenset, float] = defaultdict(float)
        self.traction: dict[frozenset, np.ndarray] = defaultdict(lambda: np.zeros(3))
        self.force: dict[int, list[float]] = {}
        self.acceleration = [0.0, 0.0, 0.0]
        self.depth = 0
        self.solution = "0"
        self.constants: dict[str, list[str]] = {}
        self.modified: set[str] = set()
        self.pilot = False
        self.pilots: dict[str, tuple[str, int]] = {}
        self.cerig: dict[int, list[int]] = defaultdict(list)
        self.rotations: set[int] = set()

    # ── The text ────────────────────────────────────────────────────────────

    def block(self, count: int | None = None):
        """The rows of a data block, up to its closing -1 or the first line that is no data."""
        taken = 0
        while self.row < len(self.lines) and (count is None or taken < count):
            line = self.lines[self.row]
            if re.match(r"\s*-1\s*$", line):
                self.row += 1
                return
            if not re.match(r"\s*[-+.\d]", line):
                return
            self.row += 1
            taken += 1
            yield line

    def form(self) -> str:
        self.row += 1
        return self.lines[self.row - 1]

    def number(self, text: str) -> float:
        text = self.values.get(text.strip().lower(), text).strip()
        if not text:
            return 0.0
        if text.startswith("%"):
            table = self.tables.get(text.strip("%").lower())
            if table is None or table["axes"] != ["TIME"] or not table["value"]:
                self.file.skip("a load or support that varies over the part")
                return 0.0
            if table["time"].keys() != table["value"].keys():
                self.file.skip("a load or support given by an incomplete table")
                return 0.0
            points = sorted((table["time"][i], v) for i, v in table["value"].items())
            return float(np.interp(self.end, *zip(*points, strict=True)))
        try:
            return float(text.upper().replace("D", "E"))
        except ValueError:
            self.file.skip(f"the value {text}")
            return 0.0

    def key(self, text: str) -> str:
        text = self.values.get(text.strip().lower(), text).strip().lower()
        return text[:-2] if text.endswith(".0") else text.rstrip(".")

    def assign(self, name: str, value: str) -> None:
        if match := re.match(r"(\w+)\(([^)]*)\)$", name):
            table = self.tables.get(match[1].lower())
            place = [int(v) for v in match[2].split(",") if v.strip().isdigit()] + [1, 1]
            if table is not None:
                try:
                    table["time" if place[1] == 0 else "value"][place[0]] = float(value)
                except ValueError:
                    table["axes"] = ["?"]
        else:
            self.values[name.lower()] = value.strip()

    # ── Mesh ────────────────────────────────────────────────────────────────

    def read_nodes(self, a: list[str]) -> None:
        form = self.form()
        match = re.search(r"(\d*)i(\d+),\s*(\d+)[eg](\d+)", form, re.I)
        if not match:
            raise AnalysisImportError(f"The nodes have the format {form.strip()}, which is not read.")
        start, wide = int(match[1] or 1) * int(match[2]), int(match[4])
        for line in self.block():
            cells = [line[i:i + wide].strip() for i in range(start, len(line.rstrip()), wide)]
            place = [float(c) if c else 0.0 for c in cells] + [0.0] * 3
            if any(place[3:]):
                self.file.skip("nodes with turned axes")
            self.file.nodes[int(line[:int(match[2])])] = (place[0], place[1], place[2])

    def read_elements(self, a: list[str]) -> None:
        style = a[1].strip().upper() if len(a) > 1 else ""
        wide = _widths(self.form())
        rows = self.block()
        for line in rows:
            f = _ints(line, wide)
            if style == "SOLID":
                name, nodes = f[10], f[11:]
                if f[8] > 8:
                    nodes = nodes + _ints(next(rows), wide)
                nodes = (nodes + [0] * f[8])[:f[8]]
                kind, material, axes = str(f[1]), str(f[0]), str(f[4])
            elif style == "COMPACT":
                name, nodes = f[0], f[1:]
                kind, material, axes = self.now["TYPE"], self.now["MAT"], self.now["ESYS"]
                if self.types.get(kind) in ("95", "186") and 8 < len(nodes) < 20:
                    nodes = nodes + _ints(next(rows, ""), wide)
            elif not style:
                name, nodes, kind, material, axes = f[0], f[5:], str(f[1]), str(f[3]), str(f[4])
            else:
                raise AnalysisImportError(f"An element block of the kind {style} is not read.")
            self.raw[name] = (kind, material, axes, nodes)
            self.real[name] = self.now["REAL"] if style == "COMPACT" else str(f[2])

    def read_component(self, a: list[str]) -> None:
        wide, items = _widths(self.form()), []
        for line in self.block():
            items += _ints(line, wide)
        found: set[int] = set()
        last = 0
        for item in items:
            found |= {item} if item > 0 else set(range(last, -item + 1))
            last = item
        self.sets[a[0].strip().upper()] = (a[1].strip().upper()[:4], found)

    # ── Selections ──────────────────────────────────────────────────────────

    def select(self, name: str, a: list[str]) -> None:
        how, by = a[0].strip().upper() or "S", (a + ["", ""])[1].strip().upper()
        if name == "CMSE":
            if how == "ALL":
                self.nodes = self.elements = None
                return
            kind, found = self.sets.get(by, ("", _UNKNOWN))
            if kind.startswith("NODE"):
                self.nodes = found if how == "S" else self.joined(self.nodes, found) if how == "A" else _UNKNOWN
            elif kind.startswith("ELEM"):
                self.elements = found if how == "S" else self.joined(self.elements, found) if how == "A" else _UNKNOWN
            else:
                self.nodes = self.elements = _UNKNOWN
        elif name == "NSEL":
            self.nodes = None if how == "ALL" else _UNKNOWN
        elif name == "NSLE":
            self.nodes = {n for e in self.chosen() for n in self.raw[e][3] if n} if how == "S" and \
                self.elements is not _UNKNOWN else _UNKNOWN
        elif how == "ALL":
            self.elements = None
        elif by == "TYPE" and how in ("S", "A"):
            first = self.key((a + [""] * 4)[3])
            last = self.key((a + [""] * 5)[4]) or first
            if first.isdigit() and last.isdigit():
                found = {e for e, r in self.raw.items() if int(first) <= int(r[0]) <= int(last)}
                self.elements = found if how == "S" else self.joined(self.elements, found)
            else:
                self.elements = _UNKNOWN
        else:
            self.elements = _UNKNOWN

    @staticmethod
    def joined(old: Any, new: set[int]) -> Any:
        return old if old is None or old is _UNKNOWN else old | new

    def chosen(self, what: str = "ALL") -> set[int]:
        """The elements a load command names."""
        what = what.strip().upper()
        if what not in ("", "ALL"):
            if self.key(what).isdigit():
                return {int(self.key(what))}
            kind, found = self.sets.get(what, ("", set()))
            if kind.startswith("ELEM"):
                return found
        elif self.elements is not _UNKNOWN:
            return set(self.raw) if self.elements is None else self.elements & self.raw.keys()
        self.file.skip("a load or support on a selection that could not be followed")
        return set()

    def places(self, a: list[str]) -> set[int]:
        """The nodes a D or F command names."""
        what = a[0].strip().upper()
        if self.key(what).isdigit():
            first, last, step = (int(self.key(v) or 0) for v in (what, (a + [""] * 6)[4], (a + [""] * 6)[5]))
            return set(range(first, last + 1, step or 1)) if last else {first}
        if what == "ALL" and self.nodes is not _UNKNOWN:
            return set(self.file.nodes) if self.nodes is None else self.nodes
        kind, found = self.sets.get(what, ("", set()))
        if not kind.startswith("NODE"):
            self.file.skip("a load or support on a selection that could not be followed")
        return found if kind.startswith("NODE") else set()

    # ── Supports and loads ──────────────────────────────────────────────────

    def hold(self, nodes: set[int], label: str, value: float) -> None:
        label = label.strip().upper()
        if label.startswith("ROT"):
            self.rotations.update(nodes)
        axes = (0, 1, 2) if label == "ALL" else (_AXES[label[1]],) if label in ("UX", "UY", "UZ") else ()
        if not axes:
            if not label.startswith("ROT") or value:
                self.file.skip(f"a support or value of the kind {label}")
            return
        if value:
            self.file.skip("a support that moves by a given distance")
        self.file.held |= {(n, i) for n in nodes for i in axes}

    def push(self, nodes: set[int], label: str, value: float) -> None:
        label = label.strip().upper()
        if label not in ("FX", "FY", "FZ"):
            if value:
                self.file.skip(f"a load on nodes of the kind {label}")
            return
        for n in nodes:
            self.force.setdefault(n, [0.0, 0.0, 0.0])[_AXES[label[1]]] = value

    def press(self, elements: set[int], number: int, value: float) -> None:
        self.pushed.update({(e, number, tuple(self.control)): value for e in elements})

    def spread(self) -> None:
        for (e, number, control), value in self.pushed.items():
            if not value:
                continue
            if e not in self.raw:
                self.file.skip("a load on an element the file does not hold")
                continue
            kind, _, axes, nodes = self.raw[e]
            name = self.types.get(kind, "")
            if name == "154":
                side = frozenset(nodes[:4])
                if self.options.get((kind, 2), "0") == "1" and number <= 3:
                    self.pull(side, axes, number - 1, value)
                elif self.options.get((kind, 2), "0") == "0" and number == 1:
                    self.pressure[side] += value * self.inward(nodes)
                else:
                    self.file.skip("a load along a face or in a free direction")
            elif name in _TETS | _BRICKS:
                sides = _TET_SIDES if name in _TETS else _BRICK_SIDES
                if not 1 <= number <= len(sides):
                    self.file.skip(f"a load on side {number} of a solid element")
                    continue
                side = frozenset(nodes[i] for i in sides[number - 1])
                system, part, axis = ([self.key(v) or "0" for v in control] + ["0"] * 3)[:3]
                if system == "1" and part in ("0", "1", "2"):
                    self.pull(side, axis, int(part), value)
                elif system == "0" and part == "0":
                    self.pressure[side] += value
                else:
                    self.file.skip("a load along a face or in a free direction")
            else:
                self.file.skip(_OTHERS.get(name, f"elements of the type {name or kind}"))

    def pull(self, side: frozenset, axes: str, axis: int, value: float) -> None:
        if self.turned.get(axes, True):
            self.file.skip("a load in a turned coordinate system")
        else:
            self.traction[side][axis] += value

    def inward(self, nodes: list[int]) -> float:
        """1 if a positive pressure on this surface element presses into the solid it covers."""
        side = set(nodes[:4])
        owner = self.owners.get(frozenset(side))
        if owner is None:
            self.file.skip("a pressure on a surface that no solid element has")
            return 0.0
        at = {n: np.array(self.file.nodes[n]) for n in side | owner}
        ring = [at[n] for n in dict.fromkeys(nodes[:4])]
        normal = np.cross(ring[1] - ring[0], ring[2] - ring[0])
        outward = np.mean(ring, axis=0) - np.mean([at[n] for n in owner], axis=0)
        return 1.0 if normal @ outward > 0 else -1.0

    @property
    def owners(self) -> dict[frozenset, set[int]]:
        if not hasattr(self, "_owners") or self._owners[0] != len(self.raw):
            found = {}
            for kind, _, _, nodes in self.raw.values():
                name = self.types.get(kind, "")
                if name in _TETS | _BRICKS:
                    corners = nodes[:4] if name in _TETS else nodes[:8]
                    for side in _TET_SIDES if name in _TETS else _BRICK_SIDES:
                        found[frozenset(corners[i] for i in side)] = set(corners)
            self._owners = (len(self.raw), found)
        return self._owners[1]

    def surface(self, a: list[str]) -> None:
        """SF: a pressure on the sides whose nodes are all selected."""
        if a[0].strip().upper() != "ALL" or self.nodes is _UNKNOWN or a[1].strip().upper()[:4] != "PRES":
            self.file.skip("a load or support on a selection that could not be followed")
            return
        value, elements = self.number(a[2]), self.chosen()
        inside = set(self.file.nodes) if self.nodes is None else self.nodes
        kinds = {self.types.get(self.raw[e][0], "") for e in elements}
        if kinds <= {"154"}:
            self.press({e for e in elements if set(filter(None, self.raw[e][3])) <= inside}, 1, value)
        elif kinds <= _TETS | _BRICKS:
            count: dict[frozenset, list[tuple[int, int]]] = defaultdict(list)
            for e in elements:
                tet, nodes = self.types[self.raw[e][0]] in _TETS, self.raw[e][3]
                for i, side in enumerate(_TET_SIDES if tet else _BRICK_SIDES):
                    count[frozenset(nodes[j] for j in side)].append((e, i + 1))
            for side, owners in count.items():
                if len(owners) == 1 and len(side) > 2 and side <= inside:
                    self.press({owners[0][0]}, owners[0][1], value)
        else:
            self.file.skip("a pressure on several kinds of elements at once")

    # ── Commands ────────────────────────────────────────────────────────────

    def material(self, label: str, number: str, values: list[str]) -> None:
        label = label.strip().upper()
        given = [self.number(v) for v in values if v.strip()] if label in (
            "EX", "EY", "EZ", "NUXY", "PRXY", "DENS") else []
        if not given:
            self.file.mesh_issues.append(f"MP {label}")
            return
        record = self.file.materials.setdefault(self.key(number), {})
        if any(v != given[0] for v in given[1:]) and label != "DENS":
            self.file.skip("a stiffness that changes with temperature")
        if label in ("EY", "EZ"):
            if given[0] != record.get("modulus"):
                self.file.skip("a material whose stiffness depends on the direction")
        else:
            record[{"EX": "modulus", "DENS": "density"}.get(label, "poisson")] = given[0]

    def r5_material(self, name: str, fields: list[str]) -> None:
        # R5.0 archives prefix each property with its own temperature table and point count.
        args = [v.strip().upper() for v in fields]
        while args and not args[-1]:
            args.pop()
        if name == "MPTE":
            if (self.r5_temperature_pending or len(args) != 4 or args[1:3] != ["1", "1"]
                    or not re.fullmatch(r"[+-]?(?:0+(?:\.0*)?|\.0+)(?:[ED][+-]?[0-9]+)?", args[3])):
                raise AnalysisImportError("MPTEMP R5.0 requires one temperature of zero at slot 1 per property.")
            self.r5_temperature_pending = True
            return
        if not self.r5_temperature_pending:
            raise AnalysisImportError("MPDATA R5.0 requires a preceding MPTEMP R5.0 for each property.")
        self.r5_temperature_pending = False
        if len(args) != 6 or args[1] != "1" or args[4] != "1" or not re.fullmatch("[1-9][0-9]*", args[3]):
            raise AnalysisImportError("MPDATA R5.0 requires a positive material ID and one value at slot 1.")
        label, number, _, raw = args[2:]
        key = {"EX": "modulus", "PRXY": "poisson", "NUXY": "poisson", "DENS": "density"}.get(label)
        if not key:
            raise AnalysisImportError(f"MPDATA R5.0 supports only isotropic EX, PRXY or NUXY, and DENS; got {label}.")
        record = self.file.materials.setdefault(number, {})
        if key in record:
            raise AnalysisImportError(f"MPDATA R5.0 repeats {key} for material {number}.")
        raw = raw.replace("D", "E")
        if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:E[+-]?[0-9]+)?", raw):
            raise AnalysisImportError(f"MPDATA R5.0 {label} needs a numeric value.")
        value = float(raw)
        valid = -1 < value < 0.5 if key == "poisson" else value > 0
        if not valid or not np.isfinite(value) or (value == 0 and re.search("[1-9]", raw.partition("E")[0])):
            raise AnalysisImportError(f"Invalid MPDATA R5.0 {label}: {raw}.")
        record[key] = value

    def command(self, name: str, a: list[str]) -> None:
        a = a or [""]
        if name in ("MP", "MPDA", "MPTE"):
            r5 = name != "MP" and a[0].strip().upper() == "R5.0"
            if self.r5_materials is not None and r5 != self.r5_materials:
                raise AnalysisImportError("Cannot mix R5.0 material tables with other MP, MPDATA or MPTEMP records.")
            self.r5_materials = r5
            if r5:
                self.r5_material(name, a)
                return
        padded = a + [""] * 12
        if name == "NBLO":
            self.read_nodes(a)
        elif name == "EBLO":
            self.read_elements(a)
        elif name == "CMBL":
            self.read_component(a)
        elif name == "ETBL":
            self.form()
            for line in self.block():
                f = _ints(line, 9)
                self.types[str(f[0])] = str(f[1])
                self.options.update({(str(f[0]), i): str(v) for i, v in enumerate(f[2:], 1)})
        elif name == "ET":
            digits = re.search(r"(\d+)\s*$", padded[1])
            self.types[self.key(a[0])] = digits[1] if digits else padded[1].strip()
            self.options.update({(self.key(a[0]), i): self.key(v) for i, v in enumerate(a[2:], 1) if v.strip()})
        elif name == "KEYO":
            self.options[self.key(a[0]), int(self.key(padded[1]) or 0)] = self.key(padded[2]) or "0"
        elif name in ("TYPE", "MAT", "ESYS", "REAL"):
            self.now[name] = self.key(a[0])
        elif name == "R":
            self.constants[self.key(a[0])] = [v.strip() for v in a[1:]]
        elif name == "RMOD":
            self.modified.add(self.key(a[0]))
            if self.key(padded[1]) == "6":
                self.reach[self.key(a[0])] = self.number(padded[2])
        elif name == "TSHA":
            self.pilot = a[0].strip().upper() in ("PILO", "PILOT")
        elif name == "N":
            if any(self.number(v) for v in a[4:]):
                self.file.skip("nodes with turned axes")
            if self.key(a[0]).isdigit():
                self.file.nodes[int(self.key(a[0]))] = tuple(self.number(v) for v in padded[1:4])
        elif name in ("E", "EN"):
            if a[0].strip().upper() != "UNBL":
                kind = self.types.get(self.now["TYPE"], "")
                if kind == "170" and self.pilot and name == "EN" and len(a) == 2:
                    number = self.now["REAL"]
                    if number in self.pilots:
                        raise AnalysisImportError("Multiple pilots on one contact pair.")
                    self.pilots[number] = self.now["TYPE"], int(self.key(a[1]))
                    return
                if kind == "14" and name == "EN" and len(a) == 3:
                    eid = int(self.key(a[0]))
                    if eid in self.raw:
                        raise AnalysisImportError("Duplicate spring element number.")
                    self.raw[eid] = self.now["TYPE"], self.now["MAT"], self.now["ESYS"], [int(self.key(v)) for v in a[1:]]
                    self.real[eid] = self.now["REAL"]
                    return
                self.file.skip(_OTHERS.get(kind, f"single elements of the type {kind or self.now['TYPE']}"))
        elif name == "LOCA":
            straight = self.key(padded[1]) in ("", "0") and not any(self.number(v) for v in padded[5:8])
            self.turned[self.key(a[0])] = not straight
        elif name in ("CMSE", "NSEL", "ESEL", "NSLE"):
            self.select(name, a)
        elif name == "CM":
            kind = padded[1].strip().upper()[:4]
            found = self.nodes if kind == "NODE" else self.elements
            if found is not _UNKNOWN:
                found = found if found is not None else set(self.file.nodes if kind == "NODE" else self.raw)
                self.sets[a[0].strip().upper()] = (kind, found)
            else:
                self.file.mesh_issues.append(f"unresolved CM {a[0]}")
        elif name == "MP":
            self.material(a[0], padded[1], a[2:])
        elif name == "MPDA":
            rest = a[2:] if a[0].strip().upper() == "UNBL" else a
            self.material(rest[0], rest[1], rest[3:])
        elif name in ("D", "F"):
            nodes, value = self.places(a), self.number(padded[2])
            for label in [padded[1], *(v for v in a[6:] if v.strip())]:
                (self.hold if name == "D" else self.push)(nodes, label, value)
        elif name == "DBLO":
            self.form()
            for line in self.block():
                self.hold({int(line[:9])}, line[9:15], float(line[15:].split()[0]))
        elif name == "SFCO":
            word = a[0].strip().upper()
            self.control = [] if word in ("NONE", "") else a
            if word and word != "NONE" and (not self.key(word).isdigit() or any(self.key(v) not in ("", "0") for v in (
                    padded[6], padded[8]))):
                self.control = ["?"]
        elif name == "SFE":
            if self.key(a[0]).isdigit() or a[0].strip().upper() not in ("UNBL", "END"):
                if padded[2].strip().upper()[:4] != "PRES":
                    self.file.skip(f"a surface load of the kind {padded[2].strip()}")
                    return
                values = next(self.block(1), "").split() if padded[4].strip().upper().startswith("R") else a[4:]
                self.side_load(self.chosen(a[0]), padded[1], padded[3], [self.number(v) for v in values if v.strip()])
        elif name == "SFEB":
            self.form()
            for line in self.block():
                self.side_load({int(line[:9])}, line[9:13], line[13:17], [float(v) for v in line[17:].split()])
        elif name == "SF":
            self.surface(padded)
        elif name in ("FDEL", "DDEL", "SFDE", "SFED"):
            picked = self.elements if name == "SFED" else self.nodes
            if picked is not None or any(v.strip().upper() not in ("", "ALL") for v in a) or a[0].strip() == "":
                self.file.skip(f"{name}, which removes a part of the loads or supports")
            elif name in ("FDEL", "DDEL"):
                (self.force if name == "FDEL" else self.file.held).clear()
            else:
                self.pushed.clear()
        elif name == "ACEL":
            self.acceleration = [self.number(v) for v in padded[:3]]
        elif name == "ANTY":
            self.solution = {"STATIC": "0", "": "0", "MODAL": "2", "NEW": "0"}.get(a[0].strip().upper(), self.key(a[0]))
        elif name == "MODO":
            self.file.modes = int(self.number(padded[1])) or 6
        elif name == "NLGE":
            if self.key(a[0]) in ("on", "1"):
                self.file.skip("large deflection (NLGEOM)")
        elif name in ("BFUN", "TUNI"):
            if padded[1 if name == "BFUN" else 0].strip().upper() != "_TINY":
                self.file.skip("temperatures")
        elif name in ("BF", "BFE", "BFBL", "BFEB", "LDRE"):
            self.file.skip("temperatures or other loads on the volume")
        elif name == "CERI":
            if len(a) != 3 or a[2].strip().upper() != "UXYZ":
                raise AnalysisImportError("CERIG needs UXYZ and explicit nodes or a known ALL selection.")
            ref = int(self.key(a[0]))
            self.cerig[ref].extend(self.places([a[1]]) - {ref})
        elif name == "RBE3":
            # Only a complete literal array immediately before this command. Never evaluate APDL.
            lines = [line.split("!", 1)[0].replace(" ", "").upper() for line in self.lines[self.row - 3:self.row]]
            vector = re.fullmatch(r"(\w+)\(1\)=(\d+(?:,\d+)+)", lines[1]) if len(lines) == 3 else None
            ids = vector[2].split(",") if vector else []
            if (not vector or len(ids) > 10 or lines[0] != f"*DIM,{vector[1]},ARRAY,{len(ids)}"
                    or lines[2] != f"RBE3,{a[0].strip()},ALL,{vector[1]}(1)" or not a[0].strip().isdigit()):
                raise AnalysisImportError("Ansys RBE3 needs ALL and a literal *DIM node array with equal weights.")
            self.file.couple("Ansys RBE3", int(a[0]), list(map(int, ids)), distributed=True)
        elif name in ("CE", "CP", "CEIN", "CPIN"):
            self.file.skip("coupled nodes")
        elif name in _QUIET_AT_ZERO:
            if any(self.key(v) not in ("", "0", "no", "off") and re.search(r"[1-9]", v) for v in a):
                self.file.skip(name)
        elif name not in _QUIET:
            self.file.skip(",".join([name, *(v.strip() for v in a[:1])]) if name.startswith("TB") else name)

    def side_load(self, elements: set[int], number: str, part: str, values: list[float]) -> None:
        if self.key(part) == "2" or not values:  # the imaginary part, of harmonic analyses only
            if any(values):
                self.file.skip("a load with a phase")
        elif any(v != values[0] for v in values[1:]):
            self.file.skip("a pressure that varies over a side")
        else:
            self.press(elements, int(self.key(number) or 1), values[0])

    def connect(self, pairs: dict[str, tuple[list, list]]) -> None:
        """Bonded contact pairs as equations between nodes. Other contact is only named."""
        solid = {self.file.side(e, i + 1) for e, ids in self.file.elements.items() for i in range(len(_SIDES[_CORNERS[len(ids)]]))}
        done: list[tuple[set, set]] = []
        if self.pilots.keys() - pairs.keys():
            raise AnalysisImportError("A remote pilot has no contact surface.")
        for number, (targets, contacts) in pairs.items():
            if number in self.pilots:
                tid, ref = self.pilots[number]
                if (targets or not contacts or self.options.get((tid, 2)) != "1"
                        or any(frozenset(ids[:4]) not in solid for _, ids in contacts)
                        or any(v != "0" and i not in (2, 4) for (t, i), v in self.options.items() if t == tid)
                        or any(v != "0" and i not in (2, 4, 12) for (t, i), v in self.options.items()
                               if t in {kind for kind, _ in contacts})
                        or number in self.modified or self.constants.get(number)
                        or self.options.get((tid, 4), "0") not in ("0", "111111")
                        or any(self.options.get((kind, i)) != value for kind, _ in contacts
                               for i, value in ((2, "2"), (4, "2"), (12, "5")))):
                    self.file.skip(f"remote pilot {ref}: only rigid bonded MPC on solid faces without extra options is supported")
                else:
                    self.file.couple("Rigid remote pilot", ref, sorted({n for _, ids in contacts for n in ids if n}),
                                     distributed=False)
                continue
            target, contact = ({frozenset(nodes[:4]) for _, nodes in side} for side in (targets, contacts))
            if not target or not contact or not target | contact <= solid:
                self.file.skip("contact or a remote point")
            elif any(self.options.get((kind, 12), "0") not in ("5", "6") for kind, _ in contacts):
                self.file.skip("contact that can open or slide")
            elif not any(target <= old and contact <= new for new, old in done):  # Ansys can write a pair from both sides
                done.append((target, contact))
                reach = self.reach.get(number, 0.0)
                try:
                    self.file.bond(f"of contact pair {number}", contact, target, -reach if reach < 0 else None,
                                   reach if reach > 0 else 0.25, over=0.02)
                except AnalysisImportError as exc:
                    self.file.skip(f"bonded contact ({str(exc).rstrip('.')})")

    def run(self) -> _File:
        file = self.file
        while self.row < len(self.lines):
            line = self.lines[self.row]
            self.row += 1
            if match := re.match(r"\s*!\s*(.+?),\s*(.+?),\s*matid,\s*(\d+)", line):
                self.names[match[3]] = match[2]
            for piece in line.split("!", 1)[0].split("$"):
                piece = piece.strip()
                if not piece or not re.match(r"[A-Za-z_/*]", piece):
                    continue
                if re.match(r"solve\b", piece, re.I):
                    self.left -= 1
                    if not self.left:
                        return self.finish()
                    continue
                if match := re.match(r"(\w+(?:\([^)]*\))?)\s*=\s*(.*)$", piece):
                    self.assign(match[1], match[2])
                    continue
                word, *a = piece.split(",")
                word = word.split()[0].upper()
                if word[0] == "*":
                    self.control_word(word[:4], piece, a)
                elif word[0] == "/":
                    if word[:4] in ("/POS", "/SOL", "/PRE"):
                        self.post = word[:4] == "/POS"
                    if word[:4] == "/INP":
                        raise AnalysisImportError("The file includes other files. Write it as one file.")
                    if word[:4] == "/UNI" and a[0].strip().upper() not in ("USER", "0", ""):
                        if a[0].strip().upper() not in _UNITS:
                            raise AnalysisImportError(f"The units {a[0].strip()} are not read. Write the file in mm, m or inches.")
                        file.unit = _UNITS[a[0].strip().upper()]
                elif self.post:
                    continue  # looks at results only
                elif self.depth:
                    if word[:4] not in _QUIET | _QUIET_AT_ZERO:
                        file.skip(f"{word} inside a condition or loop")
                else:
                    self.command(word[:4], a)
        return self.finish()

    def control_word(self, word: str, piece: str, a: list[str]) -> None:
        if word == "*IF":
            self.depth += piece.replace(" ", "").upper().endswith(",THEN")
        elif word == "*DO" or word == "*DOW":
            self.depth += 1
        elif word == "*END":
            self.depth = max(0, self.depth - 1)
        elif word == "*DIM" and len(a) > 1 and a[1].strip().upper()[:4] == "TABL":
            axes = [v.strip().upper() for v in a[5:8] if v.strip()]
            self.tables[a[0].strip().lower()] = {"axes": axes, "value": {}, "time": {}}
        elif word == "*TAX":
            match = re.match(r"\*taxis\s*,\s*(\w+)\(([^)]*)\)\s*,(.*)", piece, re.I)
            table = self.tables.get(match[1].lower()) if match else None
            if table is not None:
                axis, *times = [v.strip() for v in match[3].split(",")]
                start = int(match[2].split(",")[0])
                if axis == "1":
                    table["time"].update({start + i: float(v) for i, v in enumerate(times) if v})
        elif word == "*SET" and len(a) > 1 and not self.depth:
            self.assign(a[0].strip(), a[1])
        elif word in ("*USE", "*CRE", "*ULI"):
            self.file.skip("a macro")

    def finish(self) -> _File:
        file = self.file
        if self.r5_temperature_pending:
            raise AnalysisImportError("MPTEMP R5.0 has no matching MPDATA R5.0.")
        if self.solution not in ("0", "2"):
            raise AnalysisImportError("Only static and modal Ansys analyses are read.")
        if self.solution == "0":
            file.modes = 0
        elif not file.modes:
            file.modes = 6
        pairs: dict[str, tuple[list, list]] = defaultdict(lambda: ([], []))  # target elements, contact elements
        solid_types = {kind for kind, *_ in self.raw.values() if self.types.get(kind) in _TETS | _BRICKS}
        for (kind, index), value in sorted(self.options.items()):
            if kind in solid_types and value not in ("", "0"):
                file.told.append(f"SOLID{self.types[kind]} (type {kind}): KEYOPT({index})={value} "
                                 "is not transferred. Check the target element formulation.")
        for name, (kind, material, _, nodes) in self.raw.items():
            sort = self.types.get(kind, "")
            if sort in _TETS | _BRICKS:
                file.elements[name] = _solid(sort, nodes)
                file.material_of[name] = self.names.get(material, material)
                file.used.add(file.material_of[name])
            elif sort in ("170", "173", "174"):
                pairs[self.real[name]][sort != "170"].append((kind, nodes))
            elif sort not in ("14", "154", "200"):
                file.skip(_OTHERS.get(sort, f"elements of the type {sort or kind}"))
        if not file.elements:
            if any(self.types.get(kind) == "14" for kind, *_ in self.raw.values()):
                file.skip("springs")
            raise AnalysisImportError(f"The file has no solid elements, only {', '.join(file.unread) or 'other ones'}.")
        file.materials = {self.names.get(k, k): v for k, v in file.materials.items()}
        for label, (kind, members) in self.sets.items():
            if kind in ("NODE", "ELEM"):
                file.sets["NSET" if kind == "NODE" else "ELSET", label] = members
            else:
                file.mesh_issues.append(f"{kind} component {label}")
        for ref, group in self.cerig.items():
            file.couple("CERIG", ref, group, distributed=False)
        self.connect(pairs)
        self.spread()
        inside = {n for ids in file.elements.values() for n in ids}
        grounds = set()
        refs = file.rigid.keys() | file.distributed.keys()
        for name, (kind, _, _, nodes) in self.raw.items():
            if self.types.get(kind) != "14":
                continue
            number = self.real[name]
            values = self.constants.get(number, [])
            axis = self.options.get((kind, 2), "0")
            ground = set(nodes) - inside
            if (len(nodes) != 2 or len(ground) != 1 or not inside.intersection(nodes) or axis not in ("1", "2", "3")
                    or not values or number in self.modified or any(float(v or 0) for v in values[1:])
                    or any(v != "0" for (t, i), v in self.options.items() if t == kind and i != 2)):
                raise AnalysisImportError("COMBIN14 needs a grounded translation (KEYOPT(2)=1, 2 or 3) and only K on R.")
            point = ground.pop()
            i = int(axis) - 1
            if point not in file.nodes or (point, i) not in file.held or point in refs or point in self.force:
                raise AnalysisImportError("COMBIN14 needs a fixed, unloaded ground node.")
            file.springs[name] = next(iter(inside.intersection(nodes))), i, float(values[0])
            file.told.append(f"COMBIN14 {name}: fixed node {point} becomes SPRING1 ground; its reaction is K times extension.")
            grounds.add(point)
        if self.rotations & refs:
            raise AnalysisImportError("A remote pilot with restrained rotations is not supported.")
        inside.update(refs)
        inside.update(grounds)
        if any(n not in inside and any(f) for n, f in self.force.items()):
            file.skip("a force on a remote point")
        if any(n not in inside for n, _ in file.held):
            file.mesh_issues.append("a support on a remote point")
            if not {n for n, _ in file.held} >= set(file.nodes):
                file.skip("a support on a remote point")
        file.held = {(n, i) for n, i in file.held if n in inside}
        if force := {n: f for n, f in self.force.items() if n in inside and any(f)}:
            file.forces.append(force)
        pressed: dict[float, dict[frozenset, float]] = defaultdict(dict)
        for side, value in self.pressure.items():
            pressed[value][side] = value
        file.pressures = [sides for value, sides in pressed.items() if value]
        pulled: dict[tuple, set[frozenset]] = defaultdict(set)
        for side, vector in self.traction.items():
            pulled[tuple(float(v) for v in vector)].add(side)
        file.tractions = [(sides, list(vector)) for vector, sides in pulled.items() if any(vector)]
        if any(self.acceleration):  # Ansys accelerates the part, which acts like gravity the other way
            file.gravity.append([-v for v in self.acceleration])
        return file


def read_ansys(text: str, case: int | None = None) -> _File:
    return _Reader(text, case).run()
