"""Write a partial list of measured changes between two STEP exports."""

import argparse
import math
import zipfile
from collections import defaultdict
from io import BytesIO
from itertools import combinations
from pathlib import Path

from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader

from .cylinder_changes import _walls, cylinder_changes
from .runtime_registry.step_pair import _bounds, _solids, _vertex_scope, _volume
from .step_bore import _sites, bore_site_difference, solid_faces


def _faces(path: Path | zipfile.Path, *, inspection: dict | None = None) -> dict:
    reader = STEPControl_Reader()
    if reader.ReadStream("part.step", BytesIO(path.read_bytes())) != IFSelect_RetDone:
        raise ValueError(f"Invalid STEP: {path}")
    reader.SetSystemLengthUnit(1.0)
    roots = reader.NbRootsForTransfer()
    if not roots or reader.TransferRoots() != roots:
        raise ValueError(f"Incomplete STEP transfer: {path}")
    shape = reader.OneShape()
    if shape.IsNull() or not BRepCheck_Analyzer(shape).IsValid():
        raise ValueError(f"Invalid STEP shape: {path}")
    solids = list(_solids(shape, inspection=inspection))
    for solid in solids:
        volume = _volume(solid)
        if inspection is not None and len(solids) == 1:
            inspection["volume_mm3"] = volume
            inspection["bounds_mm"] = _bounds(solids)
    faces = solid_faces(solids)
    if not faces:
        raise ValueError(f"No solid faces in {path}")
    return faces


def _chamfers(faces: dict, sites: dict, other: dict) -> dict:
    """Key unmatched bores by stationary end and measured 45-degree opening."""
    found = {}
    for site in sites.keys() - other.keys():
        if len(site) != 4 or site[0] != "inward":
            continue
        _, line, low, high = site
        i, center = line
        wall = sites[site]
        r = wall["radius"]
        if not math.isclose(wall.get("area", 0), math.tau * r * (high - low), abs_tol=1e-5):
            continue
        neighbors = [faces.get(f'{wall["body_id"]}:{n}') for n in wall.get("adjacent_entity_ids", ())]
        cones = [n for n in neighbors if n and n.get("surface_type") == "cone"]
        if len(cones) != 1 or not cones[0].get("bounding_box"):
            continue
        cone, = cones
        box = [round(v, 4) for v in cone["bounding_box"]]
        start, end = box[i], box[i + 3]
        if end == low:
            anchor, opening = high, start
        elif start == high:
            anchor, opening = low, end
        else:
            continue
        # A full 45-degree frustum gains one mm in radius per mm of height.
        height = end - start
        outer = r + height
        area = math.pi * (r + outer) * math.sqrt(2) * height
        transverse = [j for j in range(3) if j != i]
        if (height > 0 and math.isclose(cone.get("area", 0), area, abs_tol=1e-5)
                and all(abs(box[j] - (c - outer)) < 1e-5 and abs(box[j + 3] - (c + outer)) < 1e-5
                        for j, c in zip(transverse, center))):
            found[line, anchor, opening, round(outer, 4)] = site
    return found


def _seats(faces: dict, sites: dict) -> dict:
    """Match each end independently: the cylinder limit moves with seat depth."""
    found = defaultdict(list)
    for site, wall in sites.items():
        if len(site) != 4 or site[0] != "inward":
            continue
        _, line, low, high = site
        i, center = line
        r = wall["radius"]
        # Keep more precision than the site keys for non-45-degree intersections.
        box = wall["bounding_box"]
        length = round(box[i+3], 6) - round(box[i], 6)
        if not math.isclose(wall.get("area", 0), math.tau * r * length, abs_tol=1e-4):
            continue
        transverse = [j for j in range(3) if j != i]
        for n in wall.get("adjacent_entity_ids", ()):
            cone = faces.get(f'{wall["body_id"]}:{n}')
            if not cone or cone.get("surface_type") != "cone" or not cone.get("bounding_box"):
                continue
            box = [round(v, 6) for v in cone["bounding_box"]]
            start, end = box[i], box[i+3]
            if round(start, 4) == high:
                side, mouth = "+", end
            elif round(end, 4) == low:
                side, mouth = "-", start
            else:
                continue
            depth = end - start
            j = transverse[0]
            outer = (box[j+3] - box[j]) / 2
            if depth <= 0 or outer <= r or any(
                abs(box[j] - (c - outer)) > 1e-4 or abs(box[j+3] - (c + outer)) > 1e-4
                for j, c in zip(transverse, center)
            ):
                continue
            area = math.pi * (r + outer) * math.hypot(depth, outer - r)
            if not math.isclose(cone.get("area", 0), area, abs_tol=1e-4):
                continue
            # A cone blending two cylindrical steps has no planar mouth.
            neighbors = (faces.get(f'{cone["body_id"]}:{k}') for k in cone.get("adjacent_entity_ids", ()))
            # STEP bounds can be symmetrically padded even for an aligned plane.
            normal = [0, 0, 0]
            normal[i] = 1 if side == "+" else -1
            if any(f and f.get("surface_type") == "plane" and (bounds := f.get("bounding_box"))
                   and f.get("normal") and math.dist(f["normal"], normal) < 1e-6
                   and round((bounds[i] + bounds[i+3]) / 2, 4) == round(mouth, 4)
                   for f in neighbors):
                angle = 2 * math.degrees(math.atan2(outer - r, depth))
                found[line, r, side, round(mouth, 4)].append(
                    (round(2 * outer, 4), round(angle, 4), round(depth, 4)))
    return {key: values[0] for key, values in found.items() if len(values) == 1}


def _outer_frame(faces: dict):
    boxes = [tuple(round(x, 4) for x in f["bounding_box"]) for f in faces.values()]
    bounds = tuple((min if j < 3 else max)(column) for j, column in enumerate(zip(*boxes)))
    # Interior planes (e.g. at the mouth) can change with the slot.
    planes = sorted(box for f, box in zip(faces.values(), boxes)
                    if f["surface_type"] == "plane" and any(
                        box[j] == box[j+3] and box[j] in (bounds[j], bounds[j+3]) for j in range(3)))
    return (bounds, planes) if len(planes) >= 2 else None


def _slot_ends(faces: dict):
    groups = defaultdict(list)
    for f in faces.values():
        if (f.get("cylinder_facing") != "inward"
                or not math.isclose(f["sweep_radians"], math.pi, abs_tol=1e-6)):
            continue
        axis = [round(abs(v), 5) for v in f["axis"]]
        if sorted(axis) != [0, 0, 1]:
            continue
        i = axis.index(1)
        box = f["bounding_box"]
        low, high = round(box[i], 4), round(box[i+3], 4)
        r = f["radius"]
        if r > 0 and high > low and math.isclose(f["area"], math.pi * r * (high-low), abs_tol=1e-5):
            center = tuple(round(v, 4) for j, v in enumerate(f["axis_point"]) if j != i)
            groups[i, 2*r, low, high].append((center, f))
    return groups


def _connected(faces, i, r, low, high, a, b, distance):
    start, left = a
    end, right = b
    shared = set(left["adjacent_entity_ids"]).intersection(right["adjacent_entity_ids"])
    dx, dy = ((v-u) / distance for u, v in zip(start, end))
    # Both tangent rectangles must actually border both ends, facing inward.
    sides = set()
    for n in shared:
        plane = faces.get(f"0:{n}")
        if (not plane or plane["surface_type"] != "plane" or not plane.get("normal")
                or not math.isclose(plane["area"], distance * (high-low), abs_tol=1e-5)):
            continue
        for sign in (-1, 1):
            normal = [-sign*dy, sign*dx]
            lo = [min(u, v)-r*w for u, v, w in zip(start, end, normal)]
            hi = [max(u, v)-r*w for u, v, w in zip(start, end, normal)]
            normal.insert(i, 0)
            lo.insert(i, low)
            hi.insert(i, high)
            if (math.dist(normal, plane["normal"]) < 1e-6
                    and math.dist(lo + hi, plane["bounding_box"]) < 1e-5):
                sides.add(sign)
    return len(sides) == 2


def _center_sets(old: set, new: set):
    missing, added = old - new, new - old
    if not 2 <= len(missing) == len(added) <= 32:
        return
    # A retained axis line may instead reflect a resize or changed stack.
    if {(i, c) for i, _, _, _, c in missing} & {(i, c) for i, _, _, _, c in added}:
        return

    def groups(sites):
        result = defaultdict(list)
        for site in sorted(sites):
            result[site[:-1]].append(site[-1])
        return result

    def centers(points):
        return "{" + ", ".join(f"({x:z.4f}, {y:z.4f})" for x, y in points) + "}"

    original, edited = groups(missing), groups(added)
    for key, points in original.items():
        if len(points) < 2 or len(points) != len(edited[key]):
            continue
        i, diameter, low, high = key
        axis = "XYZ"[i]
        axes = "XYZ".replace(axis, "")
        yield (f"- {axis} axis full inward walls, {axis}=[{low:z.4f}, {high:z.4f}], "
               f"diameter {diameter:.4f} mm: distinct {axes} centers in STEP coordinates, "
               f"original only {centers(points)}; edited only {centers(edited[key])}. "
               "No correspondence inferred.")


def _comparable_faces(faces: dict) -> bool:
    return (len(faces) <= 1024 and {f["body_id"] for f in faces.values()} == {0}
            and all(f.get("bounding_box") for f in faces.values()))


def _site_changes(before: dict, after: dict):
    if not _comparable_faces(before) or not _comparable_faces(after):
        return
    old, new = _sites(before), _sites(after)
    missing = old - new
    if not missing or not (frame := _outer_frame(before)) or not (other := _outer_frame(after)):
        return
    # Allow a one-ended extension, but not a translation of the entire solid.
    if sum(a != b for a, b in zip(frame[0], other[0])) <= 1:
        yield from _center_sets(old, new)
    if frame != other:
        return
    yield from _slots(after, missing)
    # Require pure loss: no replacement sites or unaccounted partial cylinders.
    if new - old or len(missing) > 32:
        return
    for faces, sites in ((before, old), (after, new)):
        if sum(f.get("cylinder_facing") == "inward" for f in faces.values()) != len(sites):
            return
    retained = {(i, center) for i, _, _, _, center in new}
    for i, diameter, low, high, center in missing:
        if (i, center) in retained:
            continue
        axis = "XYZ"[i]
        a, b = "XYZ".replace(axis, "")
        x, y = center
        yield (f"- {axis} axis at {a}={x:z.4f}, {b}={y:z.4f}, "
               f"original {axis}=[{low:z.4f}, {high:z.4f}]: full inward diameter {diameter:.4f} mm "
               "not measured at this site in edited STEP; closure and edit history unknown.")


def _slots(after: dict, missing: set):
    groups = _slot_ends(after)
    matches = defaultdict(list)
    for (i, width, low, high), ends in groups.items():
        for a, b in combinations(sorted(ends, key=lambda e: e[0]), 2):
            center = tuple(round((u+v)/2, 4) for u, v in zip(a[0], b[0]))
            site = i, width, low, high, center
            distance = math.dist(a[0], b[0])
            if (site in missing and distance > 0
                    and _connected(after, i, width/2, low, high, a, b, distance)):
                matches[site].append((a[0], b[0], distance))
    for (i, diameter, low, high, center), pairs in matches.items():
        if len(pairs) != 1:
            continue
        start, end, distance = pairs[0]
        axis = "XYZ"[i]
        axes = "XYZ".replace(axis, "")
        direction = ", ".join(f"{k}={(v-u)/distance:+z.4f}" for k, u, v in zip(axes, start, end))
        ends = " and ".join(f"({u:z.4f}, {v:z.4f})" for u, v in (start, end))
        x, y = center
        yield (f"- {axis} axis at {axes[0]}={x:z.4f}, {axes[1]}={y:z.4f}, "
               f"{axis}=[{low:z.4f}, {high:z.4f}]: inward diameter {diameter:.4f} → "
               f"centered obround slot width {diameter:.4f}, overall length {diameter+distance:.4f}, "
               f"end center separation {distance:.4f} mm, {axes} end centers {ends}, "
               f"unit direction ({direction}).")


def _measurements(before: dict, after: dict):
    yield from _site_changes(before, after)
    site = bore_site_difference(before, after)
    if site:
        axis = site["axis"]
        low, high = site["axial_span_mm"]
        original, edited, offset = (
            ", ".join(f"{k}={v:{fmt}}" for k, v in site[field].items())
            for field, fmt in (("original_mm", "z.4f"), ("edited_mm", "z.4f"), ("offset_mm", "+z.4f"))
        )
        yield (f'- {axis} axis inward wall sites, {axis}=[{low:z.4f}, {high:z.4f}], '
               f'diameter {site["diameter_mm"]:.4f}: original {original} → edited {edited}; '
               f'offset {offset}, distance {site["distance_mm"]:.4f} mm. '
               'Site difference only; identity, edit history and through status unknown.')
    original, original_stacks = _walls(before)
    sites, stacks = _walls(after)
    old_seats, new_seats = _seats(before, original), _seats(after, sites)
    for key in old_seats.keys() & new_seats.keys():
        if old_seats[key] == new_seats[key]:
            continue
        (i, (x, y)), _, side, mouth = key
        axis = "XYZ"[i]
        a, b = "XYZ".replace(axis, "")
        d0, angle0, depth0 = old_seats[key]
        d1, angle1, depth1 = new_seats[key]
        yield (f"- {axis} axis at {a}={x:z.4f}, {b}={y:z.4f}, {side}{axis} end, "
               f"mouth {axis}={mouth:z.4f}: conical seat mouth diameter {d0:.4f} → {d1:.4f} mm, "
               f"included angle {angle0:.4f}° → {angle1:.4f}°, "
               f"axial depth {depth0:.4f} → {depth1:.4f} mm")
    locations = {face["id"]: site for site, face in sites.items() if len(site) == 4}
    facts = cylinder_changes("model", before, after)
    old = _chamfers(before, original, sites)
    new = _chamfers(after, sites, original)
    for key in old.keys() & new.keys():
        a, b = original[old[key]], sites[new[key]]
        if a["radius"] != b["radius"]:
            facts.append(dict(kind="diameter", before=2 * a["radius"], after=2 * b["radius"],
                              face_ids=[b["id"]], original_span=old[key][2:]))
    for fact in facts:
        for fid in fact["face_ids"]:
            if fid not in locations:  # Oblique sites lack an axial interval.
                continue
            facing, line, low, high = locations[fid]
            i, (x, y) = line
            axis = "XYZ"[i]
            a, b = "XYZ".replace(axis, "")
            where = f"{axis} axis at {a}={x:z.4f}, {b}={y:z.4f}"
            span = f"{axis}=[{low:z.4f}, {high:z.4f}]"
            prior = fact.get("original_span")
            if fact["kind"] == "diameter":
                label = "outer" if facing == "outward" else "inward"
                measure = f"{label} diameter"
            elif fact["kind"] == "counterbore_depth":
                # Touching parts can mimic a stepped bore.
                if (len({before[w.face_id]["body_id"] for w in original_stacks[line]}) != 1
                        or len({after[w.face_id]["body_id"] for w in stacks[line]}) != 1):
                    continue
                # The stationary end of this stack locates the original mouth.
                at_low = stacks[line][0].face_id == fid
                first = original_stacks[line][0 if at_low else -1]
                prior = first.low, first.high
                where += f", mouth {axis}={low if at_low else high:z.4f}"
                measure = f'counterbore depth (diameter {fact["diameter_mm"]:.4f})'
            else:
                continue
            if prior:
                span = f"original {axis}=[{prior[0]:z.4f}, {prior[1]:z.4f}], edited {span}"
            yield f'- {where}, {span}: {measure} {fact["before"]:.4f} → {fact["after"]:.4f} mm'


def _inward_surfaces(faces: dict):
    # Ignore face seams and axial splits when checking for an existing cylinder.
    groups = defaultdict(list)
    for f in faces.values():
        if f.get("cylinder_facing") != "inward":
            continue
        axis = [round(abs(v), 9) for v in f["axis"]]
        if sorted(axis) != [0, 0, 1]:
            continue
        i = axis.index(1)
        center = tuple(round(v, 4) for j, v in enumerate(f["axis_point"]) if j != i)
        groups[i, center, f["radius"]].append(f)
    return groups


def _borders_shortened_cone(f, after, cones, i, low, high):
    for n in f["adjacent_entity_ids"]:
        neighbor = after.get(f"0:{n}")
        if not neighbor or neighbor["surface_type"] != "cone":
            continue
        # Only the limit touching this patch moves; the original cone spanned it.
        box = [round(v, 4) for v in neighbor["bounding_box"]]
        if box[i] != high and box[i+3] != low:
            continue
        end = i if box[i] == high else i+3
        for original in cones:
            if original[i] <= low and original[i+3] >= high:
                shortened = original.copy()
                shortened[end] = box[end]
                if shortened == box:
                    return True
    return False


def _partial_wall(before: dict, after: dict):
    """Report one new partial cylinder bordering a shortened cone."""
    if not _comparable_faces(before) or not _comparable_faces(after):
        return
    if not (frame := _outer_frame(before)) or frame != _outer_frame(after):
        return
    old, new = _inward_surfaces(before), _inward_surfaces(after)
    if not old.keys() < new.keys() or len(new) != len(old) + 1:
        return
    key, = new.keys() - old.keys()
    i, (x, y), r = key
    patches = new[key]
    if r <= 0 or not 0 < sum(f["sweep_radians"] for f in patches) < math.tau - 1e-6:
        return
    cones = [[round(v, 4) for v in f["bounding_box"]]
             for f in before.values() if f["surface_type"] == "cone"]
    spans = set()
    for f in patches:
        box = f["bounding_box"]
        length = box[i+3] - box[i]
        if not math.isclose(f["area"], r * f["sweep_radians"] * length, abs_tol=1e-4):
            return
        low, high = round(box[i], 4), round(box[i+3], 4)
        spans.add((low, high))
        if high <= low or len(spans) != 1:
            return
        if not _borders_shortened_cone(f, after, cones, i, low, high):
            return
    axis = "XYZ"[i]
    a, b = "XYZ".replace(axis, "")
    yield (f"- {axis} axis at {a}={x:z.4f}, {b}={y:z.4f}, edited {axis}=[{low:z.4f}, {high:z.4f}]: "
           f"partial inward cylindrical wall, diameter {2*r:.4f} mm, measured only in edited STEP.")


def _range_changes(before: tuple, after: tuple):
    for i, axis in enumerate("XYZ"):
        low, high = before[i], before[i + 3]
        new_low, new_high = after[i], after[i + 3]
        original = f"[{low:z.4f}, {high:z.4f}]"
        edited = f"[{new_low:z.4f}, {new_high:z.4f}]"
        if original == edited:
            continue
        span, new_span = f"{high - low:z.4f}", f"{new_high - new_low:z.4f}"
        label = "unchanged span" if span == new_span else "changed span"
        yield (f"Global solid {axis} range [min, max]: {original} → {edited} mm; "
               f"{label}: {span} → {new_span} mm.\n\n")


def render_changes(original: Path | zipfile.Path, edited: Path | zipfile.Path) -> str:
    """Render the measured changes between two STEP files or archive members."""
    original_info, edited_info = {}, {}
    before = _faces(original, inspection=original_info)
    after = _faces(edited, inspection=edited_info)
    rows = sorted(_measurements(before, after)) or list(_partial_wall(before, after))
    report = (
        "# Measured STEP changes\n\n"
        "Partial comparison in STEP coordinates (mm), original → edited. "
        "Feature measurements cover only axis-aligned wall sites. "
        "These dimensions do not establish edit history, fit or travel."
        f"{_vertex_scope(original=original_info, edited=edited_info)}\n\n"
    )
    if "volume_mm3" in original_info and "volume_mm3" in edited_info:
        delta = edited_info["volume_mm3"] - original_info["volume_mm3"]
        report += (
            f"Net solid volume change (edited minus original): {delta:+z.4f} mm³. "
            "Net volume change cannot establish shape equivalence or locate edits.\n\n"
        )
        report += "".join(_range_changes(original_info["bounds_mm"], edited_info["bounds_mm"]))
    return report + "\n".join(rows or ["No supported changes measured on matched walls."]) + "\n"


def main() -> None:
    """Compare two STEP files and exclusively create the edited file's sidecar."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("edited", type=Path)
    args = parser.parse_args()
    try:
        output = args.edited.with_suffix(".changes.md")
        report = render_changes(args.original, args.edited)
        with output.open("x", encoding="utf-8") as stream:
            stream.write(report)
    except Exception as exc:
        parser.error(str(exc))
    print(output)


if __name__ == "__main__":
    main()
