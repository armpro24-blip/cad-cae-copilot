"""Cross-check a text-to-cad linear static export before project creation."""

import json
import math
import threading
from pathlib import Path

import gmsh
import numpy as np

from . import vtu_importer as vtu

_GMSH_LOCK = threading.Lock()
_EDGES = [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]
_FACES = [[0, 1, 2, 4, 5, 6], [0, 1, 3, 4, 8, 7],
          [1, 2, 3, 5, 9, 8], [2, 0, 3, 6, 7, 9]]


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _unique(items):
    result = dict(items)
    _check(len(items) == len(result), "Duplicate study key or VTU array")
    return result


def _number(value):
    _check(type(value) in (float, int) and math.isfinite(value), "Expected finite study number")
    return float(value)


def _study(path):
    spec = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
    _check(set(spec) == {"material", "fixtures", "loads", "mesh"}, "Unsupported study")
    mat = spec["material"]
    e, nu = _number(mat["E_MPa"]), _number(mat["nu"])
    _check(e > 0 and -1 < nu < .5 and _number(mat["yield_MPa"]) > 0
           and _number(spec["mesh"]["size_mm"]) > 0, "Invalid material or mesh")
    _check(set(mat) == {"E_MPa", "nu", "yield_MPa"} and set(spec["mesh"]) == {"size_mm"},
           "Unsupported material or mesh")
    fixed, = spec["fixtures"]
    load, = spec["loads"]
    _check(set(fixed) == {"type", "faces"} and fixed["type"] == "fixed"
           and set(load) == {"type", "faces", "vector_N"} and load["type"] == "force",
           "Expected one fixed face and one force")
    vector = load["vector_N"]
    _check(isinstance(vector, list) and len(vector) == 3, "Expected three force components")
    force = np.array([_number(x) for x in vector])
    _check(0 < np.linalg.norm(force) < math.inf, "Invalid total force")
    return [fixed["faces"], load["faces"]], [e, nu], force


def _deck(path, elastic, force):
    # Read only the exporter's card sequence; never ignore extra steps or directives.
    lines = iter(s.strip().upper() for s in path.read_text().splitlines()
                 if s.strip() and not s.lstrip().startswith("**"))
    card = next(lines)

    def block(keyword, *options):
        nonlocal card
        name, *params = map(str.strip, card.split(","))
        attrs = dict(p.split("=") for p in params)
        _check(name == "*" + keyword and sorted(attrs) == sorted(options)
               and len(params) == len(options), f"Expected *{keyword}")
        rows = []
        for card in lines:
            if card.startswith("*"):
                break
            rows.append(card.split(","))
        else:
            card = ""
        return attrs, rows

    nodes, rows = block("NODE", "NSET")
    coords = {int(i): list(map(float, xyz)) for i, *xyz in rows}
    _check(len(coords) == len(rows) and min(coords) > 0, "Invalid node IDs")
    ids = {n: i for i, n in enumerate(coords)}
    xyz = np.array(list(coords.values()))
    _check(xyz.shape == (len(ids), 3) and np.isfinite(xyz).all(), "Invalid coordinates")
    elements, rows = block("ELEMENT", "TYPE", "ELSET")
    tets = {int(i): [ids[int(n)] for n in ns] for i, *ns in rows}
    tet = np.array(list(tets.values()))
    _check(elements["TYPE"] == "C3D10" and len(tets) == len(rows) and min(tets) > 0
           and tet.shape == (len(rows), 10) and len(np.unique(tet)) == len(ids),
           "Expected C3D10 elements covering all nodes")
    material, empty = block("MATERIAL", "NAME")
    _, rows = block("ELASTIC")
    section, data = block("SOLID SECTION", "ELSET", "MATERIAL")
    _check(not empty and not data and section == {"ELSET": elements["ELSET"], "MATERIAL": material["NAME"]}
           and len(rows) == 1 and len(rows[0]) == 2
           and np.allclose(list(map(float, rows[0])), elastic, rtol=1e-10, atol=0),
           "Deck material mismatch")
    held, rows = block("NSET", "NSET")
    fixed = [ids[int(n)] for row in rows for n in row]
    _check(len(set(fixed)) == len(fixed) and held != nodes, "Ambiguous fixed set")
    _check(not block("STEP")[1] and not block("STATIC")[1], "Expected linear static step")
    _, rows = block("BOUNDARY")
    actual = sorted((ids[int(n)], int(i), int(j), float(v)) for n, i, j, v in rows)
    _check(actual == sorted((n, i, i, 0) for n in fixed for i in (1, 2, 3)),
           "Expected fixed translations")
    _, rows = block("CLOAD")
    loads = np.zeros_like(xyz)
    seen = set()
    for n, axis, value in rows:
        key = ids[int(n)], int(axis) - 1
        _check(0 <= key[1] < 3 and key not in seen, "Invalid or duplicate load")
        seen.add(key)
        loads[key] = float(value)
    _check(np.isfinite(loads).all() and np.allclose(loads.sum(0), force, atol=0, rtol=1e-9),
           "Force resultant mismatch")
    loaded = sorted({n for n, _ in seen})
    _check(block("NODE PRINT", "GLOBAL", "NSET") == ({**nodes, "GLOBAL": "YES"}, [["U"]])
           and block("NODE PRINT", "GLOBAL", "TOTALS", "NSET")
           == ({**held, "GLOBAL": "YES", "TOTALS": "NO"}, [["RF"]])
           and block("EL PRINT", "ELSET") == ({"ELSET": elements["ELSET"]}, [["S"]])
           and not block("END STEP")[1] and not card, "Unsupported output or extra step")
    corner_set = set(tet[:, :4].flat)
    corners = [ids[n] for n in sorted(coords) if ids[n] in corner_set]
    return xyz, tet, corners, [fixed, loaded], loads


def _mesh(xyz, tet, corners):
    edges = np.sort(tet[:, _EDGES], axis=2).reshape(-1, 2)
    mids = tet[:, 4:].ravel()
    pairs = np.unique(np.column_stack((edges, mids)), axis=0)
    _check(len(pairs) == len(np.unique(edges, axis=0)) == len(np.unique(mids))
           and not np.intersect1d(corners, mids).size, "Inconsistent quadratic edges")
    a, b = xyz[edges.T]
    _check(np.all(np.linalg.norm(xyz[mids] - (a+b)/2, axis=1)
                  < .25 * np.linalg.norm(a-b, axis=1)), "Invalid midside geometry")
    vertices = xyz[tet[:, :4]]
    volumes = np.linalg.det(vertices[:, 1:] - vertices[:, :1]) / 6
    _check((volumes > 0).all(), "Degenerate or inverted tetrahedron")
    faces = tet[:, _FACES].reshape(-1, 6)
    _, index, count = np.unique(np.sort(faces[:, :3]), axis=0, return_index=True, return_counts=True)
    _check(max(count) <= 2, "Non-manifold mesh")
    return faces[index[count == 1]], volumes.sum()


def _results(path, xyz, tet, corners, fixed):
    content = path.read_bytes()
    parsed = vtu.parse_vtu(content)
    _check(parsed["available"], parsed.get("reason"))
    root = vtu.ET.fromstring(content)
    piece, = root.findall(".//Piece")
    points, = piece.findall("Points/DataArray")
    names = [a.get("Name") for a in piece.findall("PointData/DataArray")]
    _check(root.get("type") == "UnstructuredGrid" and int(piece.get("NumberOfPoints")) == len(corners)
           and int(piece.get("NumberOfCells")) == len(tet) and points.get("NumberOfComponents") == "3"
           and sorted(names) == ["displacement", "von_mises"], "Invalid VTU structure")
    for arr in piece.iter("DataArray"):
        if arr.get("format", "ascii").strip().lower() == "ascii":
            _check(all(math.isfinite(float(x)) for x in arr.text.split()), "Invalid ASCII data")
    # The viewer deliberately drops an incomplete trailing coordinate tuple.
    def decode(array):
        return vtu._parse_numeric_array(
            array, byte_order=vtu._byte_order_prefix(root.get("byte_order")),
            header_type=root.get("header_type", "UInt32"))

    _check(len(decode(points)) == 3 * len(corners)
           and np.allclose(parsed["points"], xyz[corners], atol=1e-8, rtol=0), "VTU point mismatch")
    cells = _unique([(a.get("Name"), decode(a)) for a in piece.findall("Cells/DataArray")])
    _check(set(cells) == {"types", "offsets", "connectivity"}, "Invalid VTU cell arrays")
    inverse = np.empty(len(xyz), dtype=int)
    inverse[corners] = np.arange(len(corners))
    _check(cells["types"] == [10] * len(tet) and cells["offsets"] == list(range(4, 4*len(tet)+1, 4))
           and np.array_equal(np.sort(np.reshape(cells["connectivity"], (-1, 4))),
                              np.sort(inverse[tet[:, :4]])), "VTU cell mismatch")

    def field(name, components):
        data = parsed["point_data"][name]
        values = np.asarray(data["values"])
        _check(data["num_components"] == components and len(values) == components * len(corners)
               and np.isfinite(values).all(), f"Invalid {name}")
        return values

    stress = field("von_mises", 1)
    disp = field("displacement", 3).reshape(-1, 3)
    _check(min(stress) >= 0 and not disp[np.isin(corners, fixed)].any(), "Invalid stress or fixed displacement")
    return float(max(stress)), float(np.linalg.norm(disp, axis=1).max())


def _weights(xyz, triangles):
    """Integrate six quadratic shape functions, including curved hole rims."""
    points = xyz[triangles]
    weights = np.zeros(len(xyz))
    # Degree-four triangle rule for shape times planar Jacobian.
    for q, w in [(0.445948490915965, 0.223381589678011),
                 (0.091576213509771, 0.109951743655322)]:
        r = 1 - 2*q
        for a, b, c in [(q, q, r), (q, r, q), (r, q, q)]:
            db = np.array([1-4*a, 4*b-1, 0, 4*(a-b), 4*c, -4*c]) @ points
            dc = np.array([1-4*a, 0, 4*c-1, -4*b, 4*b, 4*(a-c)]) @ points
            shape = np.array([a*(2*a-1), b*(2*b-1), c*(2*c-1), 4*a*b, 4*b*c, 4*c*a])
            jac = np.linalg.norm(np.cross(db, dc), axis=1)
            np.add.at(weights, triangles, (w/2) * jac[:, None] * shape)
    return weights


def _box(xyz):
    return np.r_[xyz.min(0), xyz.max(0)]


def _surface(xyz, exterior, group, faces):
    model = gmsh.model
    box = _box(xyz[group])
    matches = [t for d, t in model.getEntities(2)
               if model.getType(d, t) == "Plane"
               and np.allclose(model.getBoundingBox(d, t), box, atol=1e-5, rtol=0)]
    _check(len(matches) == 1 and faces == [f"face {matches[0]}"], "Missing or ambiguous STEP face")
    tag = matches[0]
    normal = model.getNormal(tag, [0, 0])
    center = model.occ.getCenterOfMass(2, tag)
    area = model.occ.getMass(2, tag)
    on_plane = np.abs((xyz - center) @ normal) < 1e-7
    triangles = exterior[on_plane[exterior].all(axis=1)]
    _check(set(triangles.flat) == set(group), "Incomplete or ambiguous planar surface")
    points = xyz[np.unique(triangles[:, :3])]
    _check(model.isInside(2, tag, points.ravel()) == len(points), "Vertices outside trimmed face")
    weights = _weights(xyz, triangles)
    _check(np.isclose(weights.sum(), area, rtol=1e-3)
           and np.allclose(weights @ xyz / weights.sum(), center, atol=1e-3, rtol=0),
           "Surface area or centroid mismatch")
    return dict(box_mm=box.tolist(), area_mm2=area, centroid_mm=list(center)), weights


def validate_study(step: Path, study: Path, deck: Path, vtu: Path) -> dict:
    """Validate a single-solid C3D10 export and return STEP surfaces and VTU peaks."""
    try:
        with np.errstate(over="raise", invalid="raise", divide="raise"):
            faces, elastic, force = _study(study)
            xyz, tet, corners, groups, loads = _deck(deck, elastic, force)
            exterior, mesh_volume = _mesh(xyz, tet, corners)
            stress, displacement = _results(vtu, xyz, tet, corners, groups[0])
            with _GMSH_LOCK:
                _check(not gmsh.isInitialized(), "Gmsh already in use")
                gmsh.initialize([], readConfigFiles=False, interruptible=False)
                try:
                    model = gmsh.model
                    gmsh.option.setNumber("General.Terminal", 0)
                    model.occ.importShapes(str(step), format="step")
                    model.occ.synchronize()
                    (_, solid), = model.getEntities(3)
                    volume = model.occ.getMass(3, solid)
                    # Chordal tetrahedra approximate curved STEP surfaces.
                    _check(np.isclose(mesh_volume, volume, rtol=.01, atol=0)
                           and np.allclose(_box(xyz), model.getBoundingBox(3, solid), atol=1e-5, rtol=0)
                           and model.isInside(3, solid, xyz[corners].ravel()) == len(corners),
                           "STEP and mesh disagree")
                    fixed, _ = _surface(xyz, exterior, groups[0], faces[0])
                    loaded, weights = _surface(xyz, exterior, groups[1], faces[1])
                finally:
                    gmsh.finalize()
            expected = weights[:, None] / weights.sum() * force
            _check(np.allclose(loads, expected, rtol=1e-7, atol=np.abs(force)*1e-11),
                   "Inconsistent quadratic face traction")
            return dict(fixed=fixed, loaded=loaded, peak_mpa=stress, peak_mm=displacement,
                        volume_mm3=volume, force_n=force.tolist())
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Invalid static study: {exc}") from exc
