import hashlib
import json
import math
from zipfile import ZipFile

import pytest

from aieng.package import create_package
from app import runtime
from app.app_factory import create_app
from test_agent_context import _make_project, _make_settings


@pytest.fixture
def project(tmp_path):
    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, package = _make_project(settings, "pair", "part.aieng")
    create_package("pair", package, overwrite=True)

    def inspect(**args):
        return runtime.invoke_tool("aieng.inspect_package", {"project_id": pid, **args})

    return package, inspect


def _step(package, role, shape):
    path = package.with_suffix(".step")
    from build123d import export_step
    export_step(shape, path)
    data = path.read_bytes()
    with ZipFile(package, "a") as archive:
        archive.writestr(f"geometry/{role}.step", data)
    return hashlib.sha256(data).hexdigest()


def test_step_lands(project):
    pytest.importorskip("build123d")
    from build123d import Bezier, Cylinder, Face, Polyline, Pos, Wire, extrude

    package, inspect = project
    # Quadratic spline reaches y=8 at x=0, inside the y=10 envelope.
    sides = Polyline((-10, 10), (-10, -10), (10, -10), (10, 10))
    top = Bezier((10, 10), (0, 6), (-10, 10))
    plate = extrude(Face(Wire([*sides.edges(), top])), amount=2)
    for x, y in [(0, 5), (4, 0), (7, 0)]:
        plate -= Pos(x, y, 1) * Cylinder(1, 4)
    _step(package, "source", plate)
    before = package.read_bytes()
    query = dict(step_member="source")
    default = inspect(face_query=query)
    assert default == inspect(face_query=dict(query, measure_lands=False))
    assert all("lands" not in face for face in default["faces"])
    result = inspect(face_query=dict(query, measure_lands=True))
    assert package.read_bytes() == before
    assert "not wall thickness or fit" in result["scope"]
    opened = []
    for face in result["faces"]:
        if face["surface_type"] != "plane":
            assert "lands" not in face
        elif face["lands"]:
            z = face["bounding_box"][2]
            opened.append(z)
            lands = sorted(face["lands"], key=lambda item: item["center_xyz_mm"][0])
            assert len(lands) == 3
            for land, (x, y, gap) in zip(lands, [(0, 5, 2), (4, 0, 1), (7, 0, 1)]):
                assert land["center_xyz_mm"] == pytest.approx([x, y, z], abs=1e-5)
                assert land["diameter_mm"] == pytest.approx(2)
                assert land["min_land_mm"] == pytest.approx(gap)
    assert sorted(opened) == pytest.approx([0, 2], abs=1e-5)


def test_split_circle_lands(monkeypatch):
    pytest.importorskip("build123d")
    from build123d import Edge, Face, Plane, Pos, Rot, Wire
    from app.runtime_registry import step_pair

    # Opposite circle axes and a seam away from the coordinate axes.
    flipped = Plane((0, 0, 0), x_dir=(1, 0, 0), z_dir=(0, 0, -1))
    halves = Wire([Edge.make_circle(1, start_angle=37, end_angle=217),
                   Edge.make_circle(1, flipped, start_angle=-37, end_angle=143)])
    angles = [18, 83, 251, 378]
    thirds = Wire([Edge.make_circle(1, start_angle=a, end_angle=b)
                   for a, b in zip(angles, angles[1:])])
    flat = Wire([Edge.make_circle(1, start_angle=0, end_angle=180),
                 Edge.make_line((-1, 0), (1, 0))])
    # Four quarter turns total 360 degrees, but on different circles.
    oval = Wire([Edge.make_circle(r, Plane(center), a, a + 90) for r, center, a in [
        (2, (-0.5, 0), 0), (1, (-0.5, 1), 90), (2, (0.5, 1), 180), (1, (0.5, 0), 270),
    ]])
    outer = Wire.make_polygon([(-10, -10), (15, -10), (15, 10), (-10, 10)])
    face = Face(outer, [halves, Pos(5, 0) * thirds, Pos(0, 3) * flat, Pos(5, -6) * oval])
    row = dict(id="plate", surface_type="plane")
    sides = {"plate": (Rot(31, 0, 0) * face).wrapped}
    assert step_pair.BRepCheck_Analyzer(sides["plate"]).IsValid()
    step_pair.measure_lands([row], sides)
    lands = sorted(row["lands"], key=lambda land: land["center_xyz_mm"][0])
    assert len(lands) == 2
    # The flat limits the first rim; the first rim limits the second.
    for land, x, gap in zip(lands, [0, 5], [2, 3]):
        assert land["center_xyz_mm"] == pytest.approx([x, 0, 0])
        assert land["diameter_mm"] == pytest.approx(2)
        assert land["min_land_mm"] == pytest.approx(gap)

    monkeypatch.setattr(step_pair, "_LAND_BUDGET", 15)  # all edges, no exact checks
    with pytest.raises(ValueError, match="budget exceeded"):
        step_pair.measure_lands([row], sides)


def test_dense_plate_lands(monkeypatch):
    pytest.importorskip("build123d")
    from build123d import Face, Plane, Pos, Rot, Wire
    from app.runtime_registry import step_pair

    outer = Wire.make_polygon([(-10, -10), (260, -10), (260, 15), (-10, 15)])
    holes = [Wire.make_circle(1, Plane((x, 0, 0))) for x in range(0, 220, 10)]
    slot = Wire.make_polygon([(-1, 4), (1, 4), (2, 5), (2, 7), (1, 8), (-1, 8), (-2, 7), (-2, 5)])
    face = Face(outer, holes + [Pos(x, 0) * slot for x in range(0, 260, 10)])
    # Even one side requires 22 * 233 exhaustive checks. Both share the page budget.
    tilt = Rot(31, 23, 17)
    sides = {str(z): (tilt * Pos(0, 0, z) * face).wrapped for z in (0, 2)}
    rows = [dict(id=key, surface_type="plane") for key in sides]
    step_pair.measure_lands(rows, sides)
    for row in rows:
        # Each nearest slot starts 4 mm from the center, leaving 3 mm beyond the rim.
        assert [land["min_land_mm"] for land in row["lands"]] == pytest.approx([3] * 22)

    # Enough for all edge visits on one side, but not the first exact query.
    monkeypatch.setattr(step_pair, "_LAND_BUDGET", 234)
    with pytest.raises(ValueError, match="budget exceeded"):
        step_pair.measure_lands(rows[:1], sides)


def test_land_errors(project, monkeypatch):
    pytest.importorskip("build123d")
    from build123d import Box, Cylinder
    from app.runtime_registry import step_pair

    package, inspect = project
    _step(package, "source", Box(10, 10, 2) - Cylinder(1, 4))
    for invalid in [dict(measure_lands=True), dict(step_member="source", measure_lands=1)]:
        assert "measure_lands" in inspect(face_query=invalid)["message"]

    query = dict(step_member="source", measure_lands=True)
    original = step_pair.BRepExtrema_DistShapeShape
    calls = 0

    def fail_second(*args):
        nonlocal calls
        calls += 1
        return original() if calls == 2 else original(*args)

    monkeypatch.setattr(step_pair, "BRepExtrema_DistShapeShape", fail_second)
    error = inspect(face_query=query)
    assert "Incomplete land distance" in error["message"] and "faces" not in error
    monkeypatch.setattr(step_pair, "_LAND_BUDGET", 1)
    assert "budget exceeded" in inspect(face_query=query)["message"]


def test_shifted_equal_volume_and_empty(project):
    pytest.importorskip("build123d")
    from build123d import Box, Pos

    package, inspect = project
    box = Box(6, 4, 2)
    source = _step(package, "source", box)
    generated = _step(package, "generated", Pos(2, 0, 0) * box)
    before = package.read_bytes()
    result = inspect(compare_step_pair=True)
    assert package.read_bytes() == before
    for role, digest in (("source", source), ("generated", generated)):
        assert result[role] == dict(member=f"geometry/{role}.step", sha256=digest, volume_mm3=pytest.approx(48))
    for role, x in (("added", 3), ("removed", -3)):
        assert result[role]["volume_mm3"] == pytest.approx(16)
        assert result[role]["bounds_xyz_mm"]["min"] == pytest.approx([x, -2, -1])
        assert result[role]["bounds_xyz_mm"]["max"] == pytest.approx([x + 2, 2, 1])
    assert result["boolean_fuzzy_mm"] > 0
    assert "recorded_last_edit" not in result

    create_package("pair", package, overwrite=True)
    for role in ("source", "generated"):
        _step(package, role, box)
    result = inspect(compare_step_pair=True)
    assert result["added"] == result["removed"] == dict(volume_mm3=0, bounds_xyz_mm=None)


def test_standalone_vertices_excluded_only_for_inspection(project):
    pytest.importorskip("build123d")
    from build123d import Box, Compound, Vertex
    from app.runtime_registry.step_pair import _read

    package, inspect = project
    points = Compound(children=[Vertex(10, 0, 0), Vertex(20, 0, 0)])
    _step(package, "source", Compound(children=[points, Box(6, 4, 2)]))
    _step(package, "generated", Box(6, 4, 2))
    before = package.read_bytes()
    faces = inspect(face_query={"step_member": "source"})
    assert faces["total"] == 6 and faces["volume_mm3"] == pytest.approx(48)
    assert faces["excluded_vertex_count"] == 2
    pair = inspect(compare_step_pair=True)
    assert pair["source"]["excluded_vertex_count"] == 2
    assert "excluded_vertex_count" not in pair["generated"]
    assert pair["added"]["volume_mm3"] == pair["removed"]["volume_mm3"] == 0
    for result in (faces, pair):
        assert "standalone vertices excluded (source=2)" in result["scope"]
        assert "Point preservation not assessed" in result["scope"]
    with ZipFile(package) as archive, pytest.raises(ValueError, match="Unsupported non-solid"):
        _read(archive, "geometry/source.step")
    assert package.read_bytes() == before


@pytest.mark.parametrize("case", ["points", "edge", "wire"])
def test_reject_unsupported_step_members(project, case):
    pytest.importorskip("build123d")
    from build123d import Box, Compound, Vertex

    package, inspect = project
    box = Box(6, 4, 2)
    children = [Vertex(10, 0, 0)]
    if case != "points":
        children.extend([box, box.edges()[0] if case == "edge" else box.wires()[0]])
    _step(package, "source", Compound(children=children))
    _step(package, "generated", Box(6, 4, 2))
    reason = "No solids" if case == "points" else "Unsupported non-solid"
    assert reason in inspect(face_query={"step_member": "source"})["message"]
    assert reason in inspect(compare_step_pair=True)["message"]


@pytest.mark.parametrize("case", ["single", "rotation", "multiple", "size", "depth", "interrupted"])
def test_inward_wall_sites(project, case):
    pytest.importorskip("build123d")
    from build123d import Box, Cylinder, Pos, Rot

    def part(edited):
        x = 3 if edited else (-3 if case == "rotation" else 1)
        radius = 3 if edited and case == "size" else 2
        depth = 4 if edited and case == "depth" else 5
        stock = Box(30, 20, 10) - Pos(x, 0, 5 - depth / 2) * Cylinder(radius, depth)
        if case == "interrupted":
            stock -= Pos(0, 0, 2) * Rot(0, 90, 0) * Cylinder(1, 32)
        if case != "rotation":
            stock -= Pos(-10 if edited and case == "multiple" else -8, 0, 2.5) * Cylinder(2, 5)
        return stock

    package, inspect = project
    _step(package, "source", part(False))
    _step(package, "generated", part(True))
    result = inspect(compare_step_pair=True)
    if case == "single":
        assert result["bore_site_difference"] == dict(
            axis="Z", diameter_mm=4, axial_span_mm=[0, 5],
            original_mm={"X": 1, "Y": 0}, edited_mm={"X": 3, "Y": 0},
            offset_mm={"X": 2, "Y": 0}, distance_mm=2,
        )
    else:
        assert "bore_site_difference" not in result


def test_curved_step_pair(project):
    pytest.importorskip("build123d")
    from build123d import Sphere

    package, inspect = project
    _step(package, "source", Sphere(2))
    _step(package, "generated", Sphere(3))
    result = inspect(compare_step_pair=True)
    assert result["added"]["volume_mm3"] == pytest.approx(4 * math.pi * (27 - 8) / 3)
    assert result["removed"] == dict(volume_mm3=0, bounds_xyz_mm=None)


@pytest.mark.parametrize("spans, removed", [(10, 25.10648535647), (40, 100.8446334891)])
def test_translated_spline_pocket(project, spans, removed):
    pytest.importorskip("build123d")
    from build123d import Box, Face, Line, Pos, Spline, Wire, extrude

    # Independent reference: one mm depth times integral of -(y+3) dx along
    # the reversed cubic spline. Five-point Boole quadrature on each knot
    # span is exact for the degree-five integrand -(y(t)+3) x'(t).
    pts = [(i / 2 - 10, 2 + 0.6 * math.sin(i * 0.7), 0) for i in range(spans + 1)]
    b, c = (-10, -3, 0), (pts[-1][0], -3, 0)
    profile = Face(Wire([Line(b, c), Line(c, pts[-1]), Spline(*pts[::-1]), Line(pts[0], b)]))
    stock = Box(24, 12, 2)
    package, inspect = project
    _step(package, "source", Pos(0, 0, 500) * stock)
    _step(package, "generated", Pos(0, 0, 500) * (stock - extrude(profile, 2)))
    result = inspect(compare_step_pair=True)
    assert result["source"]["volume_mm3"] == pytest.approx(576, abs=1e-6)
    assert result["generated"]["volume_mm3"] == pytest.approx(576 - removed, abs=1e-6)
    assert result["removed"]["volume_mm3"] == pytest.approx(removed, abs=1e-6)
    assert result["added"] == dict(volume_mm3=0, bounds_xyz_mm=None)


@pytest.mark.parametrize("error", [-1, math.nan, math.inf, 1e-7])
def test_unreliable_volume_integration(project, monkeypatch, error):
    pytest.importorskip("build123d")
    from build123d import Box
    from app.runtime_registry import step_pair

    package, inspect = project
    _step(package, "source", Box(6, 4, 2))
    _step(package, "generated", Box(3, 4, 2))
    integrate = step_pair.BRepGProp.VolumePropertiesGK_s

    def unreliable(*args, **kwargs):
        integrate(*args, **kwargs)
        return error

    monkeypatch.setattr(step_pair.BRepGProp, "VolumePropertiesGK_s", unreliable)
    result = inspect(compare_step_pair=True)
    assert result["status"] == "error"
    assert "Unreliable closed solid volume integration" in result["message"]


@pytest.mark.parametrize("cuts", [(8, 24), (25, 49), None], ids=["unbalanced", "oversized", "invalid"])
def test_unreliable_cuts_report_only_net_change(project, monkeypatch, cuts):
    pytest.importorskip("build123d")
    from build123d import Box
    from app.runtime_registry import step_pair

    package, inspect = project
    _step(package, "source", Box(6, 4, 2))
    _step(package, "generated", Box(3, 4, 2))
    volumes = iter(cuts or ())

    def faulty_difference(left, right):
        if cuts is None:
            raise ValueError("Invalid closed solid volume")
        return dict(volume_mm3=next(volumes), bounds_xyz_mm={"min": [0] * 3, "max": [4] * 3})

    monkeypatch.setattr(step_pair, "_difference", faulty_difference)
    error = inspect(compare_step_pair=True)
    assert error["status"] == "error" and error["message"].startswith("422:")
    assert "before=48 mm3, after=24 mm3, net=-24 mm3" in error["message"]
    assert "added and removed volumes and locations unknown" in error["message"]
    assert "added" not in error and "removed" not in error
    assert "Local OCC" not in error["message"]


@pytest.mark.parametrize("case", ["mixed", "invalid_check", "failed_direction", "bounded"])
def test_invalid_cut_local_evidence(project, monkeypatch, case):
    pytest.importorskip("build123d")
    from build123d import Box, Pos
    from OCP.BRep import BRep_Builder
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS_Compound, TopoDS_Shell, TopoDS_Solid
    from app.runtime_registry import step_pair

    package, inspect = project
    _step(package, "source", Box(6, 4, 2))  # x = [-3, 3]
    _step(package, "generated", Pos(2, 0, 0) * Box(6, 4, 2))
    builder = BRep_Builder()
    invalid, shell, mixed = TopoDS_Solid(), TopoDS_Shell(), TopoDS_Compound()
    builder.MakeSolid(invalid)
    builder.MakeShell(shell)
    builder.Add(invalid, shell)
    builder.MakeCompound(mixed)
    builder.Add(mixed, invalid)
    # Partial inclusion, shared material, then one candidate exclusive to each side.
    for x in ([4] * 12 if case == "bounded" else [4.5, 0, 4, -3]):
        builder.Add(mixed, BRepPrimAPI_MakeBox(gp_Pnt(x, 0, 0), 1, 1, 1).Solid())

    class BadCut:
        def IsDone(self):
            return True

        def Shape(self):
            return mixed

    cut, boolean = step_pair.BRepAlgoAPI_Cut, step_pair._boolean
    monkeypatch.setattr(step_pair, "BRepAlgoAPI_Cut", lambda *args: BadCut() if args else cut())
    directions = 0

    def inject(op, left, right):
        nonlocal directions
        if isinstance(op, cut) and step_pair._volume(left) > 40:
            directions += 1
            if case == "failed_direction" and directions == 1:
                raise RuntimeError("no candidates")
            return mixed
        if case == "invalid_check" and isinstance(op, cut):
            return invalid
        return boolean(op, left, right)

    monkeypatch.setattr(step_pair, "_boolean", inject)
    error = inspect(compare_step_pair=True)
    message = error["message"]
    assert directions == 2
    assert error["status"] == "error" and message.startswith("422:")
    assert "net=+0 mm3; added and removed volumes and locations unknown." in message
    if case == "invalid_check":
        assert "Local OCC" not in message
        return
    assert "incomplete, may overlap; do not sum; no approval" in message
    assert message.count("XYZ mm") == {"mixed": 2, "failed_direction": 1, "bounded": 3}[case]
    if case != "failed_direction":
        assert "added 1 mm3 XYZ mm [4,0,0] to [5,1,1]" in message
    if case != "bounded":
        assert "removed 1 mm3 XYZ mm [-3,0,0] to [-2,1,1]" in message


def test_invalid_cut_wall_changes(project, monkeypatch):
    pytest.importorskip("build123d")
    from build123d import Box, Compound, Cylinder, Pos, Vertex
    from app import step_bore
    from app.runtime_registry import step_pair

    package, inspect = project

    def plate(radius):
        return Box(90, 10, 5).cut(*(Pos(x, 0, 0) * Cylinder(radius, 8) for x in range(-40, 41, 10)))

    _step(package, "source", Compound(children=[Vertex(50, 0, 0), plate(2)]))
    _step(package, "generated", plate(3))
    result = inspect(compare_step_pair=True)
    assert result["removed"]["volume_mm3"] == pytest.approx(225 * math.pi)
    assert "wall changes" not in result["scope"]

    def invalid(*args):
        raise step_pair._InvalidCut("Invalid cut")

    monkeypatch.setattr(step_pair, "_difference", invalid)
    error = inspect(compare_step_pair=True)
    message = error["message"]
    assert error["status"] == "error" and message.startswith("422: Invalid cut. Net change only:")
    assert "added and removed volumes and locations unknown" in message
    assert "standalone vertices excluded (source=1)" in message
    assert "incomplete, may overlap; do not sum; no approval" in message
    assert "source (original) → generated (edited)" in message
    assert "Matched axis-aligned walls only; no preservation, fit or approval inferred" in message
    assert message.count("inward diameter 4.0000 → 6.0000 mm") == 8
    assert "1 more omitted." in message

    with monkeypatch.context() as patch:
        patch.setattr(step_pair, "_boolean", invalid)
        message = inspect(compare_step_pair=True)["message"]
        assert "Local OCC" not in message and "inward diameter 4.0000 → 6.0000 mm" in message

    monkeypatch.setattr(step_bore, "solid_faces", invalid)
    message = inspect(compare_step_pair=True)["message"]
    assert "wall changes" not in message and "Local OCC checks only" in message


@pytest.mark.parametrize("case", ["current", "missing", "invalid", "stale", "gap", "duplicate", "malformed", "oversize"])
def test_pair_separates_recorded_edit_from_step_delta(project, case):
    pytest.importorskip("build123d")
    from build123d import Box, Pos
    from app.project_io import REVALIDATION_STATUS_PATH, compute_topology_hash

    package, inspect = project
    box = Box(6, 4, 2)
    _step(package, "source", box)
    _step(package, "generated", Pos(2, 0, 0) * box)
    topology = {"format_version": "0.1.0", "entities": []}
    fact = dict(kind="position", part="body_001", count=1, unit="mm", before=[1, 0, 0], after=[2, 0, 0])
    payload = {
        "format": "aieng.last_edit_diff.v1", "certainty": "partial", "tool": "cad.redo",
        "from_revision_id": "1" if case == "gap" else "2", "to_revision_id": "3",
        "to_geometry_id": "stale" if case == "stale" else compute_topology_hash(topology),
        "facts": [dict(fact, extra="untrusted"), dict(fact, count=-1)],
    }
    if case != "missing":
        payload["from_geometry_id"] = ["bad"] if case == "invalid" else "a" * 64
    record = json.dumps(payload)
    if case == "duplicate":
        record = '{"to_revision_id":"4",' + record[1:]
    elif case == "malformed":
        record = "{"
    elif case == "oversize":
        record += " " * 1024**2
    with ZipFile(package, "a") as archive:
        archive.writestr("geometry/topology_map.json", json.dumps(topology))
        archive.writestr(REVALIDATION_STATUS_PATH, '{"current_geometry_revision":3}')
        archive.writestr("state/last_edit_diff.json", record)
    result = inspect(compare_step_pair=True)
    assert result["added"]["volume_mm3"] == result["removed"]["volume_mm3"] == pytest.approx(16)
    if case not in ("current", "missing", "invalid"):
        assert "recorded_last_edit" not in result
        return
    edit = result["recorded_last_edit"]
    if case == "current":
        assert edit["from_geometry_id"] == "a" * 64
        assert "geometry_id" in edit["provenance"]
    else:
        assert "from_geometry_id" not in edit
    assert (edit["from_revision_id"], edit["to_revision_id"]) == ("2", "3")
    assert edit["tool"] == "cad.redo" and edit["facts"] == [fact] and edit["facts_omitted"] == 1
    assert edit["certainty"] == "partial" and "not independently verified" in edit["provenance"]
    assert "not necessarily the previous revision" in result["scope"]


def test_compare_step_to_excludes_standalone_vertices(tmp_path, project):
    pytest.importorskip("build123d")
    from build123d import Box, Compound, Vertex

    package, inspect = project
    other, delivery = _make_project(_make_settings(tmp_path), "delivery", "part.aieng")
    create_package("delivery", delivery, overwrite=True)
    ref = _step(package, "source", Compound(children=[Box(6, 4, 2), Vertex(10, 0, 0)]))
    got = _step(delivery, "source", Box(6, 4, 2))
    target = dict(project_id=other, reference_member="source")
    result = inspect(compare_step_to=target)
    assert result["added"]["volume_mm3"] == result["removed"]["volume_mm3"] == 0
    assert result["reference"]["excluded_vertex_count"] == 1
    assert "excluded_vertex_count" not in result["delivered"]
    assert "standalone vertices excluded (reference=1)" in result["scope"]
    assert "Point preservation not assessed" in result["scope"]
    reverse = inspect(project_id=other, compare_step_to=dict(target, project_id=package.parent.name))
    assert reverse["delivered"]["excluded_vertex_count"] == 1
    assert "standalone vertices excluded (delivered=1)" in reverse["scope"]
    mapping = dict(reference_sha256=ref, delivered_sha256=got,
                   pairs=[dict(reference="body_001", delivered="body_001")])
    assert "Unsupported non-solid" in inspect(compare_step_to=dict(target, body_map=mapping))["message"]


def test_compare_step_to(tmp_path, project):
    pytest.importorskip("build123d")
    from build123d import Box, Pos

    package, inspect = project
    pid = package.parent.name
    other, delivery = _make_project(_make_settings(tmp_path), "delivery", "part.aieng")
    create_package("delivery", delivery, overwrite=True)
    target = dict(project_id=other, reference_member="generated")
    box = Box(6, 4, 2)
    _step(package, "source", box)
    revised = _step(delivery, "generated", Pos(2, 0, 0) * box)
    assert "Missing geometry/generated.step" in inspect(compare_step_to=target)["message"]
    reverse = dict(project_id=pid, reference_member="generated", delivered_member="generated")
    assert "Missing geometry/generated.step" in inspect(project_id=other, compare_step_to=reverse)["message"]
    generated = _step(package, "generated", Pos(-2, 0, 0) * box)
    assert "Missing geometry/source.step" in inspect(compare_step_to=target)["message"]
    digest = _step(delivery, "source", box)
    before = package.read_bytes(), delivery.read_bytes()
    same = inspect(compare_step_to=dict(target, reference_member="source"))
    assert same["added"] == same["removed"] == dict(volume_mm3=0, bounds_xyz_mm=None)
    assert "not proof of identity" in same["scope"]
    assert "wall changes" not in same["scope"]
    changed = inspect(compare_step_to=target)
    assert inspect(compare_step_to=dict(target, delivered_member="source")) == changed
    for role, project_id, member, sha in (("reference", pid, "generated", generated),
                                           ("delivered", other, "source", digest)):
        assert changed[role] == dict(project_id=project_id, member=f"geometry/{member}.step",
                                     sha256=sha, volume_mm3=pytest.approx(48))
    for role, x in (("added", 1), ("removed", -5)):
        assert changed[role]["volume_mm3"] == pytest.approx(16)
        assert changed[role]["bounds_xyz_mm"]["min"] == pytest.approx([x, -2, -1])
        assert changed[role]["bounds_xyz_mm"]["max"] == pytest.approx([x + 2, 2, 1])
    revisions = inspect(compare_step_to=dict(target, delivered_member="generated"))
    assert revisions["reference"] == changed["reference"]
    assert revisions["delivered"] == dict(project_id=other, member="geometry/generated.step",
                                         sha256=revised, volume_mm3=pytest.approx(48))
    for role, x in (("added", 1), ("removed", -5)):
        assert revisions[role]["volume_mm3"] == pytest.approx(32)
        assert revisions[role]["bounds_xyz_mm"]["min"] == pytest.approx([x, -2, -1])
        assert revisions[role]["bounds_xyz_mm"]["max"] == pytest.approx([x + 4, 2, 1])
    assert before == (package.read_bytes(), delivery.read_bytes())
    with pytest.warns(UserWarning, match="Duplicate"):
        _step(delivery, "source", box)
    assert "duplicate" in inspect(compare_step_to=target)["message"]


@pytest.mark.parametrize("density, expected_kg, percent", [
    (2e-9, 0.001, -50),
    (6e-9, 0.003, 50),  # Less volume but more mass.
    (3.9999999e-9, 0.00199999995, 0),
    *[(bad, None, None) for bad in (0, -1, math.inf, "missing",
                                    "duplicate", "import", "parts", "multiple", "units",
                                    "summary", "override", "normalized", "old", "topology")],
])
def test_compare_step_to_nominal_mass(tmp_path, project, density, expected_kg, percent):
    pytest.importorskip("build123d")
    from build123d import Box
    from aieng.simulation.cae_setup_writer import authored_setup_document

    reference, inspect = project
    other, delivery = _make_project(_make_settings(tmp_path), "delivery", "part.aieng")
    create_package("delivery", delivery, overwrite=True)
    for package, width, role, rho in ((reference, 10, "source", 2e-9),
                                      (delivery, 5, "generated", density)):
        _step(package, role, Box(width, 10, 10))
        mat = dict(name=role, density=2e-9 if isinstance(rho, str) else rho)
        if rho == "missing":
            del mat["density"]
        doc = authored_setup_document("materials", [mat], authored_by="cae.setup_static")
        if rho == "parts":
            doc["part_materials"] = {"part": role}
        if rho == "multiple":
            doc["materials"].append(dict(mat, name="other"))
        if rho == "import":
            doc.update(parser=dict(format="calculix", scope="phase_10a_minimal_cards"),
                       source_file="simulation/cae_imports/source_solver_deck.inp")
        record = json.dumps(doc)
        if rho == "duplicate":
            record = record.replace('"density":', '"density": 1, "density":')
        with ZipFile(package, "a") as z:
            solid = dict(id="body_001", type="solid", volume=1 if rho == "topology" else width * 100,
                         bounding_box=[-width / 2, -5, -5, width / 2, 5, 5])
            topology = dict(format_version="0.1.0", entities=[solid])
            if role == "source":
                topology["metadata"] = dict(source_geometry="geometry/normalized.step", real_step_parsing=True)
                z.writestr("geometry/normalized.step", b"other" if density == "normalized" else z.read("geometry/source.step"))
            z.writestr("geometry/topology_map.json", json.dumps(topology))
            settings = dict(solver="CalculiX", analysis_type="static")
            if rho == "units":
                settings["units"] = "SI"
            z.writestr("simulation/solver_settings.json", json.dumps(settings))
            z.writestr("simulation/cae_imports/parsed_materials.json", record)
            if rho == "summary":
                z.writestr("simulation/preprocessing_summary.json", '{"artifacts":{"materials":[]}}')
            if rho == "override":
                z.writestr("graph/feature_graph.json", '{"format_version":"0.1.0","features":[]}')
                z.writestr("simulation/setup.yaml", "materials: {other: {youngs_modulus_mpa: 70000, "
                           "poisson_ratio: 0.3, density_kg_m3: 2700, yield_strength_mpa: 200}}")

    if density == "old":
        _step(reference, "generated", Box(9, 10, 10))
    result = inspect(compare_step_to=dict(project_id=other, reference_member="source", delivered_member="generated"))
    assert "removed" in result, result
    assert result["removed"]["volume_mm3"] == pytest.approx(500)
    if expected_kg is None:
        assert "nominal_mass" not in result
        return
    mass = result["nominal_mass"]
    assert mass["reference"]["mass_kg"] == pytest.approx(0.002)
    assert mass["delivered"] == dict(material="generated", density_tonne_mm3=density,
                                      mass_kg=pytest.approx(expected_kg))
    assert mass["change_kg"] == pytest.approx(percent * 0.002 / 100)
    assert mass["change_percent"] == pytest.approx(percent)
    assert "parsed_materials.json" in mass["scope"] and "acceptance" in mass["scope"]


def test_compare_step_to_wall_changes(tmp_path, project, monkeypatch):
    pytest.importorskip("build123d")
    from build123d import Box, Cylinder
    from app import step_bore
    from app.runtime_registry import step_pair

    package, inspect = project
    other, delivery = _make_project(_make_settings(tmp_path), "delivery", "part.aieng")
    create_package("delivery", delivery, overwrite=True)
    box = Box(20, 20, 5)
    _step(package, "source", box)
    _step(package, "generated", box - Cylinder(2, 8))
    _step(delivery, "source", box)
    _step(delivery, "generated", box - Cylinder(3, 8))
    target = dict(project_id=other, reference_member="generated", delivered_member="generated")
    result = inspect(compare_step_to=target)
    assert result["removed"]["volume_mm3"] == pytest.approx(25 * math.pi)
    assert "Partial measured wall changes" in result["scope"]
    assert "reference (original) → delivered (edited)" in result["scope"]
    assert "inward diameter 4.0000 → 6.0000 mm" in result["scope"]
    assert "no preservation, fit or approval" in result["scope"]

    def fail(*args):
        raise RuntimeError("unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(step_bore, "solid_faces", fail)
        fallback = inspect(compare_step_to=target)
        assert fallback["removed"] == result["removed"]
        assert "wall changes" not in fallback["scope"]

    monkeypatch.setattr(step_pair, "_difference", fail)
    reverse = dict(target, project_id=package.parent.name)
    error = inspect(project_id=other, compare_step_to=reverse)
    assert error["status"] == "error" and error["message"].startswith("422: OCC Boolean difference failed")
    assert "added and removed volumes and locations unknown" in error["message"]
    assert "inward diameter 6.0000 → 4.0000 mm" in error["message"]
    assert "no preservation, fit or approval" in error["message"]


@pytest.mark.parametrize("role", ["source", "generated"])
@pytest.mark.parametrize("delivered", ["source", "generated"])
def test_compare_assembly(tmp_path, project, role, delivered):
    pytest.importorskip("build123d")
    from build123d import Box, Compound, Pos

    package, inspect = project
    other, delivery = _make_project(_make_settings(tmp_path), "delivery", "part.aieng")
    create_package("delivery", delivery, overwrite=True)
    box = Box(6, 4, 2)
    fixed = Pos(15, 0, 0) * box
    _step(package, role, Pos(3, 0, 0) * Compound(children=[box, fixed]))
    _step(delivery, delivered, Pos(3, 0, 0) * Compound(children=[fixed, Pos(2, 0, 0) * box]))
    before = package.read_bytes(), delivery.read_bytes()
    target = dict(project_id=other, reference_member=role, delivered_member=delivered)
    assert "body_map" in inspect(compare_step_to=target)["message"]
    ref = inspect(face_query=dict(step_member=role))
    got = runtime.invoke_tool("aieng.inspect_package", dict(project_id=other, face_query=dict(step_member=delivered)))

    def left_to_right(query):
        faces = sorted(query["faces"], key=lambda face: face["bounding_box"][0])
        return list(dict.fromkeys(face["body_id"] for face in faces))

    ids = left_to_right(ref)
    assert ids == left_to_right(got)[::-1]
    pairs = [dict(reference=a, delivered=b) for a, b in zip(ids, reversed(ids))]
    mapping = dict(reference_sha256=ref["sha256"], delivered_sha256=got["sha256"], pairs=pairs)
    result = inspect(compare_step_to=dict(target, body_map=mapping))
    assert result["reference"]["sha256"] == ref["sha256"]
    assert result["delivered"]["sha256"] == got["sha256"]
    assert "added" not in result and "no inferred correspondence" in result["scope"]
    moved, unchanged = result["body_pairs"]
    assert unchanged["added"] == unchanged["removed"] == dict(volume_mm3=0, bounds_xyz_mm=None)
    assert pairs[0].items() <= moved.items()
    assert moved["reference_volume_mm3"] == pytest.approx(48)
    assert moved["delivered_volume_mm3"] == pytest.approx(48)
    for direction, x in (("added", 6), ("removed", 0)):
        assert moved[direction]["volume_mm3"] == pytest.approx(16)
        assert moved[direction]["bounds_xyz_mm"]["min"] == pytest.approx([x, -2, -1])
        assert moved[direction]["bounds_xyz_mm"]["max"] == pytest.approx([x + 2, 2, 1])

    def reject(bad, reason):
        error = inspect(compare_step_to=dict(target, body_map=bad))
        assert error["message"].startswith("422:") and reason in error["message"]

    reject(dict(mapping, pairs=pairs[:1]), "exactly once")
    for side in ("reference", "delivered"):
        reject(dict(mapping, **{side + "_sha256": "0" * 64}), "Stale " + side)
        for invalid in ("body_003", pairs[1][side]):
            reject(dict(mapping, pairs=[dict(pairs[0], **{side: invalid}), pairs[1]]), side)
    assert before == (package.read_bytes(), delivery.read_bytes())


def test_compare_assembly_limit(tmp_path, project, monkeypatch):
    pytest.importorskip("build123d")
    from build123d import Box, Compound, Pos

    package, inspect = project
    other, delivery = _make_project(_make_settings(tmp_path), "delivery", "part.aieng")
    boxes = [Pos(5 * i, 0, 0) * Box(1, 1, 1) for i in range(16)]
    ref = _step(package, "source", Compound(children=boxes))
    pairs = [dict(reference=f"body_{i:03d}", delivered=f"body_{17-i:03d}") for i in range(1, 17)]
    for width in (1, 3):
        create_package("delivery", delivery, overwrite=True)
        boxes[0] = Box(width, 1, 1)
        got = _step(delivery, "source", Compound(children=boxes[::-1]))
        mapping = dict(reference_sha256=ref, delivered_sha256=got, pairs=pairs)
        target = dict(project_id=other, reference_member="source", body_map=mapping)
        results = inspect(compare_step_to=target)["body_pairs"]
        assert len(results) == 16
        assert results[0]["added"]["volume_mm3"] == pytest.approx(width - 1)
        assert all(r["removed"]["volume_mm3"] == 0 for r in results)
        assert all(r["added"]["volume_mm3"] == 0 for r in results[1:])

    from app.runtime_registry import step_pair

    def failed_cut(left, right):
        raise RuntimeError("OCC failure")

    monkeypatch.setattr(step_pair, "_difference", failed_cut)
    message = inspect(compare_step_to=target)["message"]
    assert message.startswith("422:") and "reference body_001 -> delivered body_016" in message
    assert "before=1 mm3, after=3 mm3, net=+2 mm3" in message


def test_compare_step_to_errors(project):
    package, inspect = project
    pid = package.parent.name
    target = dict(project_id="000000000000", reference_member="source")
    for invalid in (None, False, [], {}, "normalized", "geometry/generated.step", "../source"):
        error = inspect(compare_step_to=dict(target, delivered_member=invalid))
        assert error["message"].startswith("422: delivered_member")
    pair = dict(reference="body_001", delivered="body_001")
    mapping = dict(reference_sha256="a" * 64, delivered_sha256="b" * 64, pairs=[pair])
    for bad in (None, {}, dict(mapping, extra=True), dict(mapping, reference_sha256=None),
                dict(mapping, delivered_sha256="xyz"), dict(mapping, pairs=[]), dict(mapping, pairs=[pair] * 17),
                dict(mapping, pairs=[dict(pair, extra=True)]), dict(mapping, pairs=[dict(pair, reference=[])])):
        assert inspect(compare_step_to=dict(target, body_map=bad))["message"].startswith("422:")
    for bad in (None, [], {}, {"project_id": pid}, dict(target, path="x.step"),
                dict(target, reference_member="normalized"), dict(target, project_id=pid),
                dict(target, project_id=[])):
        assert inspect(compare_step_to=bad)["message"].startswith("422:")
    for conflict in ("compare_step_pair", "face_query", "displacement_peak_run"):
        assert "Cannot combine" in inspect(compare_step_to=target, **{conflict: True})["message"]
    for missing in ("../part.step", target["project_id"]):
        assert inspect(compare_step_to=dict(target, project_id=missing))["message"].startswith("404:")
    scoped = runtime.invoke_tool("aieng.inspect_package", dict(project_id=pid, compare_step_to=target),
                                 {"project_id": pid})
    assert scoped["message"].startswith("403:")


@pytest.fixture
def combined_step(project, tmp_path):
    pytest.importorskip("build123d")
    from build123d import Cylinder, Pos, export_step
    from app.step_pair_import import combine_step_pair

    package, inspect = project
    first, second = tmp_path / "first.step", tmp_path / "second.step"
    export_step(Pos(3, 0, 0) * Cylinder(2, 10), first)
    export_step(Pos(13, 0, 0) * Cylinder(2, 10), second)
    pair = combine_step_pair(first, second)
    with ZipFile(package, "a") as archive:
        archive.writestr("geometry/source.step", pair)
        archive.writestr("geometry/normalized.step", pair)
    return inspect


def test_partial_step_transfer(combined_step, monkeypatch):
    from app.runtime_registry import step_pair

    class PartialReader(step_pair.STEPControl_Reader):
        def TransferRoots(self):
            return int(self.TransferRoot(1))

    monkeypatch.setattr(step_pair, "STEPControl_Reader", PartialReader)
    error = combined_step(face_query={"step_member": "source"})
    assert "Incomplete STEP root transfer" in error["message"]
    assert "faces" not in error


def test_combined_step_faces(combined_step):
    inspect = combined_step
    for role in ("source", "normalized"):
        result = inspect(face_query=dict(step_member=role, surface_type="cylinder"))
        assert result["solid_count"] == result["total"] == 2
        sides = {f["body_id"]: f for f in result["faces"]}
        for owner, x in (("body_001", 3), ("body_002", 13)):
            assert sides[owner]["id"].startswith(f"step:{role}:{owner}:")
            assert sides[owner]["axis_point"][0] == pytest.approx(x)
        assert ("body_map" in result["scope"]) == (role == "source")
    assert "Expected one transferable STEP root" in inspect(compare_step_pair=True)["message"]


def test_compare_paired_import_to_reordered_assembly(combined_step, tmp_path):
    from build123d import Compound, Cylinder, Pos

    inspect = combined_step
    other, delivery = _make_project(_make_settings(tmp_path), "delivery", "part.aieng")
    create_package("delivery", delivery, overwrite=True)
    got = _step(delivery, "generated", Compound(children=[
        Pos(13, 0, 0) * Cylinder(2, 10), Pos(3, 0, 0) * Cylinder(1, 10),
    ]))
    target = dict(project_id=other, reference_member="source", delivered_member="generated")
    assert "body_map" in inspect(compare_step_to=target)["message"]
    ref = inspect(face_query=dict(step_member="source"))
    pairs = [dict(reference="body_001", delivered="body_002"), dict(reference="body_002", delivered="body_001")]
    mapping = dict(reference_sha256=ref["sha256"], delivered_sha256=got, pairs=pairs)
    changed, unchanged = inspect(compare_step_to=dict(target, body_map=mapping))["body_pairs"]
    assert changed["removed"]["volume_mm3"] == pytest.approx(30 * math.pi)
    assert changed["added"]["volume_mm3"] == 0
    assert unchanged["added"]["volume_mm3"] == unchanged["removed"]["volume_mm3"] == 0
    stale = dict(mapping, delivered_sha256="0" * 64)
    assert "Stale" in inspect(compare_step_to=dict(target, body_map=stale))["message"]


def test_paired_identity_includes_placement(combined_step, project, tmp_path):
    package, inspect = project
    other, delivery = _make_project(_make_settings(tmp_path), "delivery", "part.aieng")
    delivery.write_bytes(package.read_bytes())
    ref = combined_step(face_query=dict(step_member="source"))
    ids = ["body_001", "body_002"]

    def compare(order):
        pairs = [dict(reference=a, delivered=b) for a, b in zip(ids, order)]
        mapping = dict(reference_sha256=ref["sha256"], delivered_sha256=ref["sha256"], pairs=pairs)
        return inspect(compare_step_to=dict(project_id=other, reference_member="source", body_map=mapping))

    same = compare(ids)["body_pairs"]
    assert len(same) == 2 and all(p["method"] == "identical_occt_binary_brep" for p in same)
    for pair in compare(reversed(ids))["body_pairs"]:
        assert pair["added"]["volume_mm3"] == pytest.approx(40 * math.pi)
        assert pair["removed"]["volume_mm3"] == pytest.approx(40 * math.pi)


def test_reject_non_solid_second_root(project, tmp_path):
    pytest.importorskip("OCP.STEPControl")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from test_step_pair_import import write

    package, inspect = project
    box = BRepPrimAPI_MakeBox(1, 2, 3)
    path = write(tmp_path / "mixed.step", box.Shape(), BRepPrimAPI_MakeBox(4, 5, 6).TopFace())
    with ZipFile(package, "a") as archive:
        archive.writestr("geometry/source.step", path.read_bytes())
    error = inspect(face_query={"step_member": "source"})
    assert "Unsupported non-solid" in error["message"]
    assert "faces" not in error


def test_invalid_step_root_returns_no_validity_claim(project):
    pytest.importorskip("build123d")
    from build123d import Box, Shell
    from unittest.mock import patch

    package, inspect = project
    box = Box(1, 2, 3)
    _step(package, "source", box)
    _step(package, "generated", Shell(list(box.faces())[:-1]))
    with patch("app.runtime_registry.step_pair.BRepCheck_Analyzer") as check:
        check.return_value.IsValid.return_value = False
        invalid = inspect(face_query={"step_member": "source"})
    shell = inspect(face_query={"step_member": "generated"})
    assert "Invalid STEP shape" in invalid["message"]
    assert "Unsupported non-solid" in shell["message"]
    for error in (invalid, shell):
        assert "brep_validity" not in error and "faces" not in error


def test_step_faces_ignore_stored_topology(project):
    pytest.importorskip("build123d")
    from build123d import Cylinder

    from aieng.geometry.backend import MockGeometryBackend

    package, inspect = project
    topology = MockGeometryBackend().extract_topology(b"")
    with ZipFile(package, "a") as archive:
        archive.writestr("geometry/topology_map.json", json.dumps(topology))
    source = _step(package, "source", Cylinder(2, 10))
    generated = _step(package, "generated", Cylinder(3, 10))
    before = package.read_bytes()
    assert inspect(face_query={"surface_type": "cylinder"})["faces"][0]["radius"] == 5
    for role, digest, radius in (("source", source, 2), ("generated", generated, 3)):
        result = inspect(face_query=dict(step_member=role, surface_type="cylinder"))
        assert result["member"] == f"geometry/{role}.step" and result["sha256"] == digest
        assert result["volume_mm3"] == pytest.approx(10 * math.pi * radius**2)
        assert "geometry_id" not in result and "revision_id" not in result
        assert "not project selections" in result["scope"]
        assert result["provenance"]["real_step_parsing"] is True
        assert result["brep_validity"] == {
            "status": "pass", "method": "OCP BRepCheck_Analyzer", "scope": "whole transferred STEP root",
        }
        face, = result["faces"]
        assert face["radius"] == pytest.approx(radius)
        assert face["id"].startswith(f"step:{role}:")
        query = dict(step_member=role, surface_type="plane", body_id=face["body_id"], limit=1)
        first = inspect(face_query=query)
        second = inspect(face_query=dict(query, offset=first["next_offset"]))
        assert first["total"] == 2 and first["next_offset"] == 1 and second["next_offset"] is None
        assert first["faces"][0]["id"] != second["faces"][0]["id"]
        assert inspect(face_query=dict(query, body_id="other"))["total"] == 0
    assert package.read_bytes() == before


@pytest.mark.parametrize("case", ["missing", "identical", "different", "edited"])
def test_import_pair_faces(project, case):
    pytest.importorskip("build123d")
    from build123d import Cylinder
    from aieng.geometry.backend import MockGeometryBackend

    package, inspect = project
    source = _step(package, "source", Cylinder(2, 10))
    with ZipFile(package, "a") as archive:
        archive.writestr("geometry/topology_map.json", json.dumps(MockGeometryBackend().extract_topology(b"")))
        if case == "identical":
            archive.writestr("geometry/normalized.step", archive.read("geometry/source.step"))
    if case in ("different", "edited"):
        normalized = _step(package, "normalized", Cylinder(3, 10))
    if case == "edited":
        _step(package, "generated", Cylinder(4, 10))

    before = package.read_bytes()
    query = dict(surface_type="cylinder")
    stored = inspect(face_query=query)
    assert stored["faces"][0]["radius"] == 5
    if case == "different":
        warning, = stored["warnings"]
        assert "not necessarily geometry" in warning and "withhold project-level acceptance" in warning
    else:
        assert "warnings" not in stored
    for role in ("source", "normalized"):
        result = inspect(face_query=dict(query, step_member=role))
        if case == "missing" and role == "normalized":
            assert "Missing geometry/normalized.step" in result["message"]
            continue
        different = role == "normalized" and case in ("different", "edited")
        assert result["member"] == f"geometry/{role}.step"
        assert result["sha256"] == (normalized if different else source)
        assert result["faces"][0]["radius"] == pytest.approx(3 if different else 2)
        assert result["faces"][0]["id"].startswith(f"step:{role}:")
        assert result.get("warnings") == stored.get("warnings")
    assert package.read_bytes() == before

    if case == "identical":
        with pytest.warns(UserWarning, match="Duplicate"), ZipFile(package, "a") as archive:
            archive.writestr("geometry/normalized.step", b"duplicate")
        for query in ({}, {"step_member": "normalized"}, {"step_member": "source"}):
            assert "duplicate" in inspect(face_query=query)["message"]


def test_step_pair_errors(project):
    package, inspect = project
    for member in (False, None, [], {}, "geometry/source.step", "../generated", "geometry/normalized.step"):
        error = inspect(face_query={"step_member": member})
        assert error["status"] == "error" and "step_member" in error["message"]
    for selector in (False, None, 1, "true", {}):
        error = inspect(compare_step_pair=selector)
        assert error["status"] == "error" and "must be true" in error["message"]
    for conflict in (dict(face_query={}), dict(displacement_peak_run="run_001")):
        error = inspect(compare_step_pair=True, **conflict)
        assert error["status"] == "error" and "Cannot combine" in error["message"]

def test_missing_cad_support(project, monkeypatch):
    import sys

    _, inspect = project
    monkeypatch.setitem(sys.modules, "app.runtime_registry.step_pair", None)
    error = inspect(compare_step_pair=True)
    assert error["status"] == "error" and "CAD" in error["message"]


def test_step_pair_invalid_members(project):
    pytest.importorskip("build123d")
    from build123d import Box, Compound, Pos

    package, inspect = project
    box = Box(6, 4, 2)
    _step(package, "source", box)
    assert "Missing geometry/generated.step" in inspect(compare_step_pair=True)["message"]
    query = dict(step_member="generated")
    assert "Missing geometry/generated.step" in inspect(face_query=query)["message"]
    assert inspect(face_query={"step_member": "source"})["total"] == 6
    with ZipFile(package, "a") as archive:
        archive.writestr("geometry/generated.step", b"invalid")
    assert inspect(face_query=query)["status"] == "error"
    assert inspect(compare_step_pair=True)["status"] == "error"
    with pytest.warns(UserWarning, match="Duplicate"):
        _step(package, "generated", box)
    assert "duplicate" in inspect(compare_step_pair=True)["message"]
    assert "duplicate" in inspect(face_query=query)["message"]

    create_package("pair", package, overwrite=True)
    _step(package, "source", box)
    _step(package, "generated", Compound(children=[box, Pos(10, 0, 0) * box.faces()[0]]))
    assert inspect(compare_step_pair=True)["status"] == "error"
    assert inspect(face_query=query)["status"] == "error"


@pytest.mark.parametrize("role", ["source", "generated"])
def test_assembly_face_readback(project, role):
    pytest.importorskip("build123d")
    from build123d import Compound, Cylinder, Pos

    package, inspect = project
    pin = Cylinder(2, 10)
    pins = Compound(children=[pin, Pos(10, 0, 0) * pin])
    digest = _step(package, role, Pos(3, 0, 0) * pins)
    _step(package, "generated" if role == "source" else "source", pin)
    before = package.read_bytes()
    result = inspect(face_query={"step_member": role})
    assert result["sha256"] == digest and result["solid_count"] == 2
    assert "volume_mm3" not in result
    assert result["total"] == len({f["id"] for f in result["faces"]}) == 6
    query = dict(step_member=role, surface_type="cylinder", limit=1)
    first = inspect(face_query=query)
    second = inspect(face_query=dict(query, offset=first["next_offset"]))
    assert first["total"] == 2 and first["next_offset"] == 1 and second["next_offset"] is None
    sides = first["faces"] + second["faces"]
    assert sorted(f["axis_point"][0] for f in sides) == pytest.approx([3, 13])
    assert len({f["body_id"] for f in sides}) == 2
    for side in sides:
        body = inspect(face_query=dict(step_member=role, body_id=side["body_id"]))
        assert body["total"] == 3 and side in body["faces"]
        for face in body["faces"]:
            assert face["bounding_box"][0] == pytest.approx(side["axis_point"][0] - 2, abs=1e-5)
    assert "exactly one solid" in inspect(compare_step_pair=True)["message"]
    assert package.read_bytes() == before


@pytest.mark.parametrize("failure", ["missing_face", "missing_owner"])
def test_assembly_rejects_partial_page(project, monkeypatch, failure):
    pytest.importorskip("build123d")
    from build123d import Box, Compound, Pos
    from aieng.geometry import backend

    package, inspect = project
    box = Box(1, 1, 1)
    _step(package, "source", Compound(children=[box, Pos(2, 0, 0) * box]))
    extract = backend._build_entities_ocp

    def incomplete(solid):
        entities = extract(solid)
        face = next(e for e in entities if e["type"] == "face")
        if face["bounding_box"][0] > 1:
            if failure == "missing_face":
                entities.remove(face)
            else:
                del face["body_id"]
        return entities

    monkeypatch.setattr(backend, "_build_entities_ocp", incomplete)
    result = inspect(face_query={"step_member": "source", "limit": 1})
    assert result["status"] == "error" and "faces" not in result
