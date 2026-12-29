import subprocess
import sys

import pytest

pytest.importorskip("build123d")
from build123d import Box, Compound, Cone, Cylinder, Pos, Rot, Vertex, export_step
from build123d.topology import SkipClean


def run(original, edited):
    return subprocess.run(
        [sys.executable, "-m", "app.step_change_list", original, edited],
        capture_output=True, timeout=60,
    )


def compare(tmp_path, before, after):
    original = tmp_path / "source.step"
    edited = tmp_path / "new part.step"
    export_step(before, original)
    export_step(after, edited)
    result = run(original, edited)
    assert result.returncode == 0, result.stderr
    return (tmp_path / "new part.changes.md").read_text(encoding="utf-8")


def plate(radius=2, depth=3, positions=(-15, 0, 15)):
    part = Box(50, 20, 10)
    for x in positions:
        part -= Pos(x, 2, 0) * Cylinder(radius if x == 15 else 2, 12)
        d = depth if x == 15 else 3
        part -= Pos(x, 2, 5 - d / 2) * Cylinder(5, d)
    return part


def test_missing_stepped_walls(tmp_path):
    from app.step_change_list import render_changes

    report = compare(tmp_path, plate(), plate(positions=(0,)))
    assert report.count("\n- ") == 4
    for x in (-15, 15):
        location = f"Z axis at X={x:.4f}, Y=2.0000, original Z="
        for span, diameter in [("[-5.0000, 2.0000]", 4), ("[2.0000, 5.0000]", 10)]:
            assert f"{location}{span}: full inward diameter {diameter:.4f} mm" in report
    assert report.count("not measured at this site in edited STEP") == 4
    assert "closure and edit history unknown" in report
    reverse = render_changes(tmp_path / "new part.step", tmp_path / "source.step")
    assert "\n- " not in reverse


def test_missing_wall_limit(tmp_path):
    from app.step_change_list import render_changes

    stock = Box(140, 10, 10)
    edited = tmp_path / "edited.step"
    original = tmp_path / "original.step"
    export_step(stock, edited)
    part = stock
    for i in range(33):
        part -= Pos(4 * i - 64, 0, 0) * Cylinder(1, 12)
        if i >= 31:
            export_step(part, original)
            assert render_changes(original, edited).count("\n- ") == (32 if i == 31 else 0)


@pytest.mark.parametrize("cut_before", [True, False])
def test_interrupted_wall_not_reported_as_missing(tmp_path, cut_before):
    stock = Box(20, 20, 10)
    bore = stock - Cylinder(2, 12)
    interrupted = bore - Pos(2, 0, 0) * Rot(0, 90, 0) * Cylinder(1, 6)
    before, after = (interrupted, stock) if cut_before else (bore, interrupted)
    assert "\n- " not in compare(tmp_path, before, after)


def test_one_pilot_among_counterbored_peers(tmp_path):
    report = compare(tmp_path, plate(), plate(3))
    assert report.count("\n- ") == 1
    assert "Z axis at X=15.0000, Y=2.0000, Z=[-5.0000, 2.0000]" in report
    assert "inward diameter 4.0000 → 6.0000 mm" in report


def test_same_hole_change_with_extra_side_cut(tmp_path):
    from app.step_change_list import render_changes

    original, edited, relieved = (tmp_path / name for name in ("original.step", "edited.step", "relieved.step"))
    part = plate(3)
    export_step(plate(), original)
    export_step(part, edited)
    export_step(part - Pos(25, 0, 0) * Box(4, 4, 4), relieved)
    plain = render_changes(original, edited)
    cut = render_changes(original, relieved)
    assert "inward diameter 4.0000 → 6.0000 mm" in plain
    assert plain.split("\n- ")[1:] == cut.split("\n- ")[1:]
    # The larger pilot removes 35π mm³; the relief removes another 2 × 4 × 4.
    assert "Net solid volume change (edited minus original): -109.9557 mm³" in plain
    assert "-141.9557 mm³" in cut
    assert "cannot establish shape equivalence or locate edits" in cut
    reverse = render_changes(relieved, edited)
    assert "+32.0000 mm³" in reverse
    assert "No supported changes measured on matched walls." in reverse


def test_standalone_vertices_excluded_per_side(tmp_path):
    before = Compound(children=[plate(), Vertex(30, 0, 0), Vertex(40, 0, 0)])
    after = Compound(children=[plate(3), Vertex(50, 0, 0)])
    report = compare(tmp_path, before, after)
    assert "standalone vertices excluded (original=2, edited=1)" in report
    assert "Point preservation not assessed" in report
    assert "Global solid" not in report
    assert "-109.9557 mm³" in report
    assert "inward diameter 4.0000 → 6.0000 mm" in report


@pytest.mark.parametrize("case", ["points", "edge", "face"])
def test_reject_unsupported_geometry_with_vertices(tmp_path, case):
    from app.step_change_list import render_changes

    box = Box(6, 4, 2)
    children = [Vertex(10, 0, 0)]
    if case != "points":
        children.extend([box, box.edges()[0] if case == "edge" else box.faces()[0]])
    path = tmp_path / "unsupported.step"
    export_step(Compound(children=children), path)
    error = "No solid faces" if case == "points" else "Unsupported non-solid"
    with pytest.raises(ValueError, match=error):
        render_changes(path, path)


def chamfered(r, opening=5):
    part = Box(20, 20, 12) - Cylinder(r, 14)
    return part - Pos(0, 0, 4) * Cone(opening - 4, opening, 4)


def test_fixed_opening_and_one_moving_limit(tmp_path):
    origin = Pos(-1e-6, 0, 0)
    report = compare(tmp_path, origin * chamfered(3.5), origin * chamfered(4))
    assert "Z axis at X=0.0000, Y=0.0000" in report
    assert "original Z=[-6.0000, 4.5000], edited Z=[-6.0000, 5.0000]" in report
    assert "inward diameter 7.0000 → 8.0000 mm" in report


def test_changed_opening_is_not_a_match(tmp_path):
    report = compare(tmp_path, chamfered(3.5), chamfered(4, 5.25))
    assert "No supported changes measured" in report


def seated(opening, depth):
    part = Box(20, 20, 12) - Cylinder(2, 14)
    part -= Pos(0, 0, -5.5) * Cone(3, 2, 1)
    return part - Pos(0, 0, 6 - depth / 2) * Cone(2, opening, depth)


@pytest.mark.parametrize("rotation, location", [
    (0, "Z axis at X=1.0000, Y=2.0000, +Z end, mouth Z=9.0000"),
    (-90, "X axis at Y=2.0000, Z=3.0000, -X end, mouth X=-5.0000"),
])
def test_conical_seat(tmp_path, rotation, location):
    loc = Pos(1, 2, 3) * Rot(0, rotation, 0)
    report = compare(tmp_path, loc * seated(4, 2), loc * seated(5, 1.5))
    assert report.count("\n- ") == 1
    assert location in report
    assert "conical seat mouth diameter 8.0000 → 10.0000 mm" in report
    assert "included angle 90.0000° → 126.8699°" in report
    assert "axial depth 2.0000 → 1.5000 mm" in report


@pytest.mark.parametrize("normal, offset, expected", [
    ([0, 0, 1], 0, True),
    ([0.0002, 0, 0.99999998], 0, False),
    ([0, 0, 1], 0.0001, False),
])
def test_padded_mouth_plane(tmp_path, normal, offset, expected):
    from app.step_change_list import _faces, _measurements

    export_step(seated(4, 2), tmp_path / "before.step")
    export_step(seated(5, 1.5), tmp_path / "after.step")
    before, after = _faces(tmp_path / "before.step"), _faces(tmp_path / "after.step")
    top, = [f for f in after.values() if f.get("normal") == [0, 0, 1]]
    top["normal"] = normal
    bounds = top["bounding_box"]
    bounds[2], bounds[5] = 5.9946297569 + offset, 6.0053702431 + offset
    assert any("conical seat" in row for row in _measurements(before, after)) == expected


@pytest.mark.parametrize("case", ["partial cone", "partial bore", "step", "transition",
                                  "duplicate", "moved"])
def test_no_conical_seat_match(tmp_path, case):
    from app.step_change_list import render_changes

    before, after = seated(4, 2), seated(5, 1.5)
    if case == "partial cone":
        after -= Pos(4, 0, 6) * Cylinder(0.5, 3)
    elif case == "partial bore":
        after -= Pos(2, 0, 0) * Rot(0, 90, 0) * Cylinder(1, 6)
    elif case == "step":
        after -= Pos(0, 0, 5) * Cylinder(5, 2)
    elif case == "transition":
        after += Pos(0, 0, 7) * (Box(20, 20, 2) - Cylinder(5, 2))
    elif case == "duplicate":
        after = Compound(children=[after, seated(6, 3)])
    elif case == "moved":
        after = Pos(0, 0, 1) * after
    export_step(before, tmp_path / "before.step")
    export_step(after, tmp_path / "after.step")
    assert "conical seat" not in render_changes(tmp_path / "before.step", tmp_path / "after.step")


def split_socket():
    socket = Box(20, 20, 12) - Pos(0, 0, 2) * Cone(2, 6, 8)
    return socket - Pos(0, 0, 2) * Box(18, 1, 8)


def test_partial_wall_at_split_socket(tmp_path):
    from app.step_change_list import render_changes

    loc = Pos(1, 2, 3) * Rot(0, 90, 0)
    socket = split_socket()
    # The cone reaches radius 4 at local Z=2, well before the cutter ends.
    relief = socket - Pos(0, 0, 3) * Cylinder(4, 6)
    report = compare(tmp_path, loc * socket, loc * relief)
    assert report.count("\n- ") == 1
    assert ("X axis at Y=2.0000, Z=3.0000, edited X=[1.0000, 3.0000]: "
            "partial inward cylindrical wall, diameter 8.0000 mm" in report)
    original, edited = tmp_path / "source.step", tmp_path / "new part.step"
    assert "\n- " not in render_changes(edited, edited)
    assert "\n- " not in render_changes(edited, original)


@pytest.mark.parametrize("case", ["oblique", "outward", "full", "unrelated", "resize", "split"])
def test_no_partial_wall_fallback(tmp_path, case):
    from app.step_change_list import render_changes

    socket = split_socket()
    cut = Pos(0, 0, 3) * Cylinder(4, 6)
    before, after = socket, socket - cut
    if case == "oblique":
        before, after = Rot(0, 15, 0) * before, Rot(0, 15, 0) * after
    elif case == "outward":
        base = Pos(0, 0, -4) * Box(20, 20, 4)
        before = base + Pos(0, 0, 2) * (Cone(6, 2, 8) - Box(18, 1, 8))
        after = before - Pos(0, 0, 2) * (Box(18, 18, 4) - Cylinder(4, 4))
    elif case == "full":
        before = Box(20, 20, 12) - Pos(0, 0, 2) * Cone(2, 6, 8)
        after = before - cut
    elif case == "unrelated":
        before = Box(20, 20, 12) - Pos(0, 0, 2) * Box(18, 1, 8)
    elif case == "resize":
        before -= Pos(7, 7, 0) * Cylinder(1, 14)
        after -= Pos(7, 7, 0) * Cylinder(1.5, 14)
    elif case == "split":
        before = Box(20, 20, 12) - Pos(0, 0, 2) * Cone(2, 6, 8) - cut
    original, edited = tmp_path / "before.step", tmp_path / "after.step"
    export_step(before, original)
    export_step(after, edited)
    report = render_changes(original, edited)
    assert "partial inward cylindrical wall" not in report
    if case == "resize":
        assert "inward diameter 2.0000 → 3.0000 mm" in report


def test_two_seams_to_one_wall(tmp_path):
    part = Box(20, 20, 10)
    with SkipClean():
        for y in (-5, 5):
            part -= Cylinder(2, 12) & (Pos(0, y, 0) * Box(20, 10, 20))
    report = compare(tmp_path, part, Box(20, 20, 10) - Cylinder(3, 12))
    assert report.count("\n- ") == 1
    assert "Z=[-5.0000, 5.0000]: inward diameter 4.0000 → 6.0000 mm" in report


def test_split_to_full_site_difference(tmp_path):
    part = Box(20, 20, 10)
    with SkipClean():
        for y in (-5, 5):
            part -= Cylinder(2, 12) & (Pos(0, y, 0) * Box(20, 10, 20))
    report = compare(tmp_path, part, Box(20, 20, 10) - Pos(-3, 4, 0) * Cylinder(2, 12))
    assert report.count("\n- ") == 1
    assert "Z=[-5.0000, 5.0000], diameter 4.0000" in report
    assert "original X=0.0000, Y=0.0000 → edited X=-3.0000, Y=4.0000" in report
    assert "offset X=-3.0000, Y=+4.0000, distance 5.0000 mm" in report
    assert "identity, edit history and through status unknown" in report


@pytest.mark.parametrize("left,right,x,depth,unique", [
    pytest.param(1, 4, 15, 12, True, id="independent"),
    pytest.param(1.5, 3, 15, 12, False, id="swap"),
    pytest.param(2, 4, 15, 12, False, id="two-possible-destinations"),
    pytest.param(1, 1.5, 14, 12, False, id="two-offsets"),
    pytest.param(1, 4, 14, 12, False, id="off-center-resize"),
    pytest.param(1, 4, 15, 8, False, id="changed-span"),
])
def test_site_difference_among_resizes(tmp_path, left, right, x, depth, unique):
    from app.step_change_list import render_changes

    def part(y, left, right, x, depth):
        stock = Box(50, 20, 10)
        stock -= Pos(0, y, 0) * Cylinder(2, 12)
        stock -= Pos(-15, 0, 0) * Cylinder(left, depth)
        return stock - Pos(x, 0, 0) * Cylinder(right, 12)

    original, edited = tmp_path / "source.step", tmp_path / "edited.step"
    export_step(part(1, 3, 1.5, 15, 12), original)
    export_step(part(3, left, right, x, depth), edited)
    report = render_changes(original, edited)
    if unique:
        assert report.count("inward diameter") == 2
        assert report.count("inward wall sites") == 1
        assert "offset X=+0.0000, Y=+2.0000, distance 2.0000 mm" in report
    else:
        assert "inward wall sites" not in report


def test_wall_center_sets_on_extension(tmp_path):
    from app.step_change_list import render_changes

    def sheet(length, y, radius=2):
        stock = Pos((length - 50) / 2, 0, 0) * Box(length, 20, 4) - Cylinder(2, 6)
        for x in (15, -15):
            stock -= Pos(x, y, 0) * Cylinder(radius, 6)
        return stock

    original, edited = tmp_path / "original.step", tmp_path / "edited.step"
    before = sheet(50, -2)
    export_step(before, original)
    shifted = sheet(60, 3)
    export_step(shifted, edited)
    report = render_changes(original, edited)
    assert report.count("\n- ") == 1
    assert ("Z axis full inward walls, Z=[-2.0000, 2.0000], diameter 4.0000 mm: "
            "distinct XY centers in STEP coordinates, original only {(-15.0000, -2.0000), "
            "(15.0000, -2.0000)}; edited only {(-15.0000, 3.0000), (15.0000, 3.0000)}"
            in report)
    assert "offset" not in report

    for control in (sheet(60, -2), Pos(0, 5, 0) * before, sheet(60, -2, 3), sheet(60, 9)):
        export_step(control, edited)
        assert "distinct XY centers" not in render_changes(original, edited)

    extra = Pos(50, 0, 0) * Box(5, 5, 5)
    export_step(Compound([before, extra]), original)
    export_step(Compound([shifted, extra]), edited)
    assert "distinct XY centers" not in render_changes(original, edited)


def test_one_sided_extension(tmp_path):
    report = compare(tmp_path, Box(20, 20, 10), Pos(0, 0, 2) * Box(20, 20, 14))
    assert report.count("Global solid") == 1
    assert ("Global solid Z range [min, max]: [-5.0000, 5.0000] → [-5.0000, 9.0000] mm; "
            "changed span: 10.0000 → 14.0000 mm.") in report
    assert "\n- " not in report


def test_body_translation_is_not_a_site_difference(tmp_path):
    part = Box(20, 20, 10) - Cylinder(2, 12)
    report = compare(tmp_path, part, Pos(1, 0, 0) * part)
    assert report.count("Global solid") == 1
    assert ("Global solid X range [min, max]: [-10.0000, 10.0000] → [-9.0000, 11.0000] mm; "
            "unchanged span: 20.0000 → 20.0000 mm.") in report
    assert "No supported changes measured" in report
    assert "+0.0000 mm³" in report


def slot():
    return Box(8, 4, 12) + Pos(4, 0, 0) * Cylinder(2, 12) + Pos(-4, 0, 0) * Cylinder(2, 12)


def test_centered_slot_across_x_axis(tmp_path):
    part = Box(30, 20, 10)
    loc = Pos(1, 2, 3) * Rot(0, 90, 0)
    report = compare(tmp_path, loc * (part - Cylinder(2, 12)), loc * (part - slot()))
    assert report.count("\n- ") == 1
    assert "X axis at Y=2.0000, Z=3.0000, X=[-4.0000, 6.0000]" in report
    assert "inward diameter 4.0000 → centered obround slot width 4.0000" in report
    assert "overall length 12.0000, end center separation 8.0000 mm" in report
    assert "YZ end centers (2.0000, -1.0000) and (2.0000, 7.0000)" in report
    assert "unit direction (Y=+0.0000, Z=+1.0000)" in report


@pytest.mark.parametrize("case", ["offset", "diameter", "span", "interrupted side",
                                  "partial end", "partial bore", "shifted frame", "assembly"])
def test_not_a_centered_slot(tmp_path, case):
    from app.step_change_list import _faces, _measurements

    part = Box(30, 20, 10)
    before = part - Cylinder(2, 12)
    after = part - slot()
    if case == "offset":
        after = part - Pos(1, 0, 0) * slot()
    elif case == "diameter":
        before = part - Cylinder(3, 12)
    elif case == "span":
        before = part - Pos(0, 0, 3) * Cylinder(2, 12)
    elif case == "interrupted side":
        after -= Pos(0, 2, 0) * Cylinder(1, 12)
    elif case == "partial end":
        after -= Pos(6, 0, 0) * Rot(0, 90, 0) * Cylinder(1, 6)
    elif case == "partial bore":
        before -= Pos(2, 0, 0) * Rot(0, 90, 0) * Cylinder(1, 6)
    elif case == "shifted frame":
        after = Pos(1, 0, 0) * part - slot()
    elif case == "assembly":
        after = Compound(children=[after, Pos(25, 0, 0) * Box(2, 2, 2)])
    export_step(before, tmp_path / "before.step")
    export_step(after, tmp_path / "after.step")
    assert not list(_measurements(_faces(tmp_path / "before.step"), _faces(tmp_path / "after.step")))


def test_half_walls_on_separate_solids_are_not_a_match(tmp_path):
    parts = [Pos(0, y, 0) * Box(20, 10, 10) - Cylinder(2, 12) for y in (-5, 5)]
    report = compare(tmp_path, Compound(children=parts), Box(20, 20, 10) - Cylinder(3, 12))
    assert "volume" not in report
    assert "No supported changes measured" in report


def test_counterbore_depth(tmp_path):
    report = compare(tmp_path, plate(), plate(depth=4))
    assert report.count("\n- ") == 1
    assert "mouth Z=5.0000, original Z=[2.0000, 5.0000], edited Z=[1.0000, 5.0000]" in report
    assert "counterbore depth (diameter 10.0000) 3.0000 → 4.0000 mm" in report


def test_stacked_washers_are_not_a_counterbore(tmp_path):
    def washers(d):
        return Compound(children=[
            Pos(0, 0, d / 2) * (Cylinder(8, d) - Cylinder(5, d)),
            Pos(0, 0, 5 + d / 2) * (Cylinder(8, 10 - d) - Cylinder(2, 10 - d)),
        ])

    assert "No supported changes measured" in compare(tmp_path, washers(3), washers(4))


def test_outer_x_and_exclusive_output(tmp_path):
    def shaft(r):
        return Pos(8, 3, 7) * Rot(0, 90, 0) * Cylinder(r, 10)

    report = compare(tmp_path, shaft(7), shaft(5))
    assert "X axis at Y=3.0000, Z=7.0000, X=[3.0000, 13.0000]" in report
    assert "outer diameter 14.0000 → 10.0000 mm" in report
    result = run(tmp_path / "new part.step", tmp_path / "new part.step")
    assert result.returncode != 0
    assert (tmp_path / "new part.changes.md").read_text(encoding="utf-8") == report


@pytest.mark.parametrize("after", [Cylinder(3.0000001, 10), Box(6, 6, 10)])
def test_noise_or_unsupported(tmp_path, after):
    report = compare(tmp_path, Cylinder(3, 10), after)
    assert "Partial" in report and "No supported changes measured" in report
    assert "Global solid" not in report
    assert "\n- " not in report


def test_invalid_step(tmp_path):
    original = tmp_path / "original.step"
    edited = tmp_path / "edited.step"
    export_step(Box(2, 3, 4), original)
    edited.write_bytes(b"not STEP")
    assert run(original, edited).returncode != 0
    assert not edited.with_suffix(".changes.md").exists()
