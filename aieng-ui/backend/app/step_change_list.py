"""Write a partial list of measured changes between two STEP exports."""

import argparse
import math
from io import BytesIO
from pathlib import Path

from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader

from .cylinder_changes import _walls, cylinder_changes
from .runtime_registry.step_pair import _solids, _volume
from .step_bore import bore_site_difference, solid_faces


def _faces(path: Path) -> dict:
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
    solids = list(_solids(shape))
    for solid in solids:
        _volume(solid)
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


def _measurements(before: dict, after: dict):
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


def main() -> None:
    """Compare two STEP files and exclusively create the edited file's sidecar."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("edited", type=Path)
    args = parser.parse_args()
    try:
        output = args.edited.with_suffix(".changes.md")
        rows = sorted(_measurements(_faces(args.original), _faces(args.edited)))
        report = (
            "# Measured STEP changes\n\n"
            "Partial comparison in STEP coordinates (mm), original → edited. "
            "Only matched axis-aligned cylindrical walls are listed. "
            "Other changes are unmeasured.\n\n"
        )
        with output.open("x", encoding="utf-8") as stream:
            stream.write(report + "\n".join(rows or ["No supported changes measured."]) + "\n")
    except Exception as exc:
        parser.error(str(exc))
    print(output)


if __name__ == "__main__":
    main()
