"""Rebuild one drawing_sheet DXF: rectangular stock, optional end step and Z through holes.

Run python -m app.drawing_reconstruction drawing.dxf NEW_FOLDER. The datum is
the low XYZ corner. Only the dimensioned orthographic views define the part;
the illustrative PICTURE layer and descriptive title fields are not inputs.
For independent 1:1 mm drawings specify --projection first_angle or third_angle.
Place front at left, side at right, top below (first) or above (third) front.
Use continuous LINE or straight LWPOLYLINE outlines and measured linear DIMENSIONs.
"""
from __future__ import annotations

import argparse
import inspect
import json
import math
import re
import shutil
import tempfile
from collections import Counter
from pathlib import Path

import build123d as b
import ezdxf

from . import drawing_sheet


def _sheet(doc) -> dict:
    words = [e.dxf for e in doc.modelspace().query('TEXT[layer=="SHEET"]')]
    if any(w.text.startswith("Without a dimension") for w in words):
        raise ValueError("Provide a complete drawing without undimensioned features.")
    fields = {}
    for label in ("Sheet / unit", "Projection", "Scale"):
        # drawing_sheet puts the value directly under its 2 mm paper-height label.
        values = [v.text for w in words if w.text == label for v in words
                  if v.insert.isclose(w.insert - (0, 2.5 * w.height, 0), abs_tol=1e-6)]
        if len(values) != 1:
            raise ValueError(f"Provide an unambiguous {label} field.")
        fields[label] = values[0]
    sheet, _, unit = fields["Sheet / unit"].partition(" / ")
    if unit != "mm" or sheet not in drawing_sheet.SHEETS:
        raise ValueError("Confirm sheet size and mm units.")
    projection = {"First angle": "first_angle", "Third angle": "third_angle"}.get(fields["Projection"])
    if not projection:
        raise ValueError("Specify First angle or Third angle projection.")
    return {"sheet": sheet, "projection": projection, "scale": fields["Scale"]}


def _point(p):
    point = tuple(round(float(c), 6) for c in p)
    if not all(map(math.isfinite, point)):
        raise ValueError("Provide finite drawing coordinates.")
    return point


def _signature(doc) -> dict:
    """Compare actual model-space entities, including multiplicity and layer, without fitting."""
    if "WORKSHOP" not in doc.dimstyles:
        raise ValueError("Provide WORKSHOP linear dimensions.")
    style = doc.dimstyles.get("WORKSHOP")
    groups = _entity_signature(doc)
    groups["DIMENSIONS"]["style", tuple(sorted(style.dxfattribs(drop={"handle", "owner"}).items()))] += 1
    return groups


def _entity_signature(doc) -> dict:
    groups = {name: Counter() for name in ("VISIBLE", "HIDDEN", "CENTRE", "DIMENSIONS", "SHEET")}
    arcs = {}
    for e in doc.modelspace():
        d, kind = e.dxf, e.dxftype()
        layer = d.layer
        if layer == "PICTURE" and kind in ("LINE", "ELLIPSE", "SPLINE", "ARC", "CIRCLE"):
            continue
        if layer not in groups or d.invisible or doc.layers.get(layer).is_off() or doc.layers.get(layer).is_frozen():
            raise ValueError(f"Unknown or suppressed drawing layer/entity: {layer} {kind}.")
        if d.is_supported("extrusion") and d.extrusion != (0, 0, 1):
            raise ValueError("Provide unrotated XY model space.")
        if kind == "LINE":
            key = tuple(sorted((_point(d.start), _point(d.end))))
        elif kind == "CIRCLE":
            key = _point(d.center), round(d.radius, 6)
        elif kind == "ARC" and layer in ("VISIBLE", "HIDDEN"):
            key = _point(d.center), round(d.radius, 6)
            angles = tuple(round(a % 360, 9) % 360 for a in (d.start_angle, d.end_angle))
            arcs.setdefault((layer, key), []).append(angles)
            continue
        elif kind == "SPLINE" and layer == "HIDDEN":
            # Edge-on circular rims project to straight, sometimes subdivided splines.
            points = [_point(p) for p in e.control_points]
            if not points or len({p[1:] for p in points}) != 1 or len(e.weights) or len(e.fit_points):
                raise ValueError("Only horizontal hidden rim splines are supported.")
            lo, hi = min(points), max(points)
            if lo == hi or points not in (sorted(points), sorted(points, reverse=True)):
                raise ValueError("Provide nonzero monotone hidden rim splines.")
            # Signed endpoints preserve coverage multiplicity but cancel internal splits.
            groups[layer][kind, lo] += 1
            groups[layer][kind, hi] -= 1
            continue
        elif kind == "DIMENSION" and layer == "DIMENSIONS":
            if d.text != "<>" or d.dimtype != 32 or d.dimstyle != "WORKSHOP" or e.override().dimstyle_attribs:
                raise ValueError("Resolve dimension overrides; use measured WORKSHOP dimensions.")
            block = e.get_geometry_block()
            if block is None:
                raise ValueError("Provide rendered dimensions.")
            rendered = tuple(t.dxf.text for t in block.query("TEXT MTEXT"))
            key = (_point(d.defpoint2), _point(d.defpoint3), _point(d.defpoint),
                   d.angle, round(e.get_measurement(), 6), rendered)
        elif kind == "LEADER" and layer == "DIMENSIONS":
            key = tuple(map(_point, e.vertices))
        elif kind == "TEXT" and layer == "DIMENSIONS":
            if not re.fullmatch(r"(?:[1-9]\d*x )?%%c\d+(?:\.\d+)? THRU", d.text):
                raise ValueError("Clarify hole depth/type: only explicit straight THRU callouts are supported.")
            key = _point(d.insert), d.text
        elif kind == "TEXT" and layer == "SHEET":
            continue  # title fields checked separately
        elif kind == "LWPOLYLINE" and layer == "SHEET":
            key = tuple(map(_point, e))
        else:
            raise ValueError(f"Unsupported {layer} entity: {kind}.")
        groups[layer][kind, key] += 1
    for (layer, key), spans in arcs.items():
        if len(spans) != 2 or spans[0][0] == spans[0][1] or spans[0] != spans[1][::-1]:
            raise ValueError("Provide a complete circle or two complementary arcs per rim.")
        groups[layer]["CIRCLE", key] += 1
    return groups


def _bands(lines, axis):
    """Intervals of connected projection on one axis; no thresholds based on paper scale."""
    bands = []
    for lo, hi in sorted(sorted((a[axis], b[axis])) for a, b in lines):
        if not bands or bands[-1][1] < lo:
            bands.append([lo, hi])
        else:
            bands[-1][1] = max(bands[-1][1], hi)
    if len(bands) != 2:
        raise ValueError("Separate and align the front, top and right-hand column views.")
    return bands


def _parameters(lines, circles, third: bool) -> tuple[dict, dict]:
    (x, right), (side, end) = _bands(lines, 0)
    left = [(a, b) for a, b in lines if a[0] <= right]
    rows = _bands(left, 1)
    (z, high), (y, back) = rows if third else reversed(rows)
    width, depth, height = _point((right - x, back - y, high - z))
    if abs(end - side - depth) > 1e-6 or not all(0.01 <= v <= 10000 for v in (width, depth, height)):
        raise ValueError("Check aligned view extents and absolute mm scale (0.01–10000 mm).")
    params = dict(WIDTH=width, DEPTH=depth, HEIGHT=height)
    front = [(a, b) for a, b in left if z <= a[1] <= high]
    levels = sorted({p[1] for line in front for p in line})
    if len(levels) == 3:
        runs = [sorted((a[0], b[0])) for a, b in front if a[1] == b[1] == high]
        if len(runs) != 1 or (runs[0][0] == x) == (runs[0][1] == right):
            raise ValueError("Specify a single left or right full-depth step.")
        lo, hi = runs[0]
        params["BASE_HEIGHT"] = round(levels[1] - z, 6)
        params["LEFT_WIDTH" if lo == x else "RIGHT_WIDTH"] = round(hi - lo, 6)
    elif len(levels) != 2:
        raise ValueError("Only a block or one full-depth end step is supported.")
    holes = []
    for center, radius in circles:
        u, v, r = _point((center[0] - x, center[1] - y, radius))
        if not 0 < r < min(u, v, width - u, depth - v):
            raise ValueError("Place through holes strictly inside the top outline.")
        if any(math.hypot(u - a, v - b) <= r + radius for a, b, radius in holes):
            raise ValueError("Separate overlapping holes or specify bore depths.")
        holes.append((u, v, r))
    if len(holes) > 32:
        raise ValueError("At most 32 through holes are supported.")
    for n, (u, v, r) in enumerate(sorted(holes), 1):
        params.update({f"X{n}": u, f"Y{n}": v, f"D{n}": 2 * r})
    return params, {"front": (x, z), "top": (x, y), "side": (side, z)}


def _build(p: dict):
    width, depth, height = p["WIDTH"], p["DEPTH"], p["HEIGHT"]
    base = p.get("BASE_HEIGHT", height)
    with b.BuildPart() as part:
        b.Box(width, depth, base, align=(b.Align.MIN,) * 3)
        if "BASE_HEIGHT" in p:
            run = p.get("LEFT_WIDTH") or p["RIGHT_WIDTH"]
            x = 0 if "LEFT_WIDTH" in p else width - run
            with b.Locations((x, 0, base)):
                b.Box(run, depth, height - base, align=(b.Align.MIN,) * 3)
        for name in p:
            if name.startswith("X"):
                n = name[1:]
                with b.Locations((p[name], p[f"Y{n}"], height / 2)):
                    b.Cylinder(p[f"D{n}"] / 2, height + 2, mode=b.Mode.SUBTRACT)
    return part.part


def _source(params: dict) -> str:
    assignments = "\n".join(f"{name} = {value!r}" for name, value in params.items())
    arguments = ", ".join(f"{name}={name}" for name in params)
    return (f"import build123d as b\n\n{assignments}\n\n\n{inspect.getsource(_build)}"
            f"\n\nresult = _build(dict({arguments}))\n")


def _external_entities(doc):
    lines, dimensions = [], []
    for entity in doc.modelspace():
        d = entity.dxf
        layer = doc.layers.get(d.layer)
        if (d.invisible or layer.is_off() or layer.is_frozen()
                or (d.is_supported("extrusion") and d.extrusion != (0, 0, 1))):
            raise ValueError("Provide unsuppressed XY views.")
        if entity.dxftype() == "DIMENSION":
            dimensions.append(entity)
            continue
        if entity.dxftype() == "LWPOLYLINE" and not entity.has_arc and not entity.has_width:
            edges = entity.virtual_entities()
        elif entity.dxftype() == "LINE":
            edges = [entity]
        else:
            raise ValueError(f"Unsupported external {entity.dxftype()}: no holes or unspecified depths.")
        linetype = layer.dxf.linetype if d.linetype.upper() == "BYLAYER" else d.linetype
        if linetype.upper() != "CONTINUOUS" or d.thickness or d.layer.upper() == "HIDDEN":
            raise ValueError("Use only continuous, zero-thickness visible edges.")
        for edge in edges:
            a, end = _point(edge.dxf.start), _point(edge.dxf.end)
            if a[2] or end[2] or (a[0] == end[0]) == (a[1] == end[1]):
                raise ValueError("External edges must be axis-aligned nonzero XY segments.")
            lines.append((a[:2], end[:2]))
    return lines, dimensions


def _segments(lines):
    """Canonical axis-aligned segments; allow adjacent pieces but not overdraw."""
    merged = []
    for a, end in lines:
        axis = int(a[0] == end[0])
        lo, hi = sorted((a[axis], end[axis]))
        merged.append((axis, a[1-axis], lo, hi))
    result = []
    for axis, offset, lo, hi in sorted(merged):
        if result and result[-1][:2] == (axis, offset):
            last = result[-1]
            if lo < last[3]:
                raise ValueError("Remove overlapping drawing edges.")
            if lo == last[3]:
                lo = result.pop()[2]
        result.append((axis, offset, lo, hi))
    return result


def _views(third):
    return {"front": ("XZ", drawing_sheet.FRONT), "top": ("XY", drawing_sheet.TOP),
             "side": ("YZ", drawing_sheet.FROM_RIGHT if third else drawing_sheet.FROM_LEFT)}


def _project(solid, views, sizes, origins):
    """Reproject reopened STEP onto the supplied three origins; never scale or rotate to fit."""
    center = tuple(v / 2 for v in sizes.values())
    for view, (axes, (direction, up)) in views.items():
        eye = tuple(c - 10 * max(sizes.values()) * d for c, d in zip(center, direction))
        shift = tuple(x + sizes[axis] / 2 for x, axis in zip(origins[view], axes))
        yield shift, solid.project_to_viewport(eye, up, center)


def _legacy_hidden(solid, views, sizes, origins, path):
    """Older sheets exported every hidden edge, even those behind visible outlines."""
    exporter = b.ExportDXF()
    exporter.add_layer("HIDDEN")
    for shift, (_, hidden) in _project(solid, views, sizes, origins):
        move = b.Location((*shift, 0))
        for edge in hidden:
            exporter.add_shape(edge.moved(move), layer="HIDDEN")
    exporter.write(str(path))
    return _entity_signature(ezdxf.readfile(path))["HIDDEN"]


def _external_check(doc, dimensions, lines, origins, views, sizes, params, solid):
    projected = []
    for shift, (visible, _) in _project(solid, views, sizes, origins):
        for edge in visible:
            projected.append([_point((p.X + shift[0], p.Y + shift[1]))
                              for p in (edge.start_point(), edge.end_point())])
    if _segments(lines) != _segments(projected):
        raise ValueError("Visible linework disagrees with STEP: check all three views and alignment.")

    required = set("XYZ")
    if "BASE_HEIGHT" in params:
        required.update(("step X", "step Z"))
    measured = {}
    for dim in dimensions:
        d = dim.dxf
        style = doc.dimstyles.get(d.dimstyle).dxf
        if (d.dimtype not in (0, 32) or d.angle not in (0, 90) or d.text not in ("", "<>")
                or dim.override().dimstyle_attribs or style.dimlfac != 1 or style.dimalt
                or style.dimrnd or style.dimpost or style.dimlunit != 2 or style.dimtol or style.dimlim):
            raise ValueError("Use measured, unscaled decimal linear dimensions without overrides.")
        i = int(d.angle == 90)
        a, end = _point(d.defpoint2), _point(d.defpoint3)
        value = round(dim.get_measurement(), 6)
        block = dim.get_geometry_block()
        text = [e.dxf.text for e in block.query("TEXT MTEXT")] if block is not None else []
        if (a[2] or end[2] or not value > 0 or len(text) != 1
                or not re.fullmatch(r"\d+(?:\.\d+)?", text[0]) or float(text[0]) != value):
            raise ValueError("Require a positive rendered mm dimension matching each measurement.")
        for view, (axes, _) in views.items():
            origin = origins[view]
            if not all(0 <= round(p[j] - origin[j], 6) <= sizes[axes[j]] for p in (a, end) for j in (0, 1)):
                continue
            axis = axes[i]
            lo, hi = sorted(round(p[i] - origin[i], 6) for p in (a, end))
            if lo == 0 and hi == sizes[axis]:
                required.discard(axis)
            elif "BASE_HEIGHT" in params and axis in ("X", "Z"):
                step = params["BASE_HEIGHT"] if axis == "Z" else params.get(
                    "LEFT_WIDTH", round(sizes["X"] - params.get("RIGHT_WIDTH", 0), 6))
                if (lo, hi) not in ((0, step), (step, sizes[axis])):
                    raise ValueError("Dimension does not match the step.")
                required.discard("step " + axis)
            else:
                raise ValueError("Dimension does not span a verified feature.")
            measured.setdefault(view, []).append(value)
            break
        else:
            raise ValueError("Locate both dimension definition points in the same view.")
    if required:
        raise ValueError("Missing overall or step dimensions: " + ", ".join(sorted(required)))
    return {"dimensions_mm": measured, "callouts": []}


def reconstruct(dxf: Path, output: Path, *, projection: str | None = None) -> dict:
    """Write model.py and model.step to a new directory only after a checked STEP round trip."""
    if output.exists():
        raise FileExistsError(f"Choose a new output directory: {output}")
    doc = ezdxf.readfile(dxf)
    if doc.header.get("$INSUNITS") != 4:
        raise ValueError("Confirm model-space millimetres ($INSUNITS=4).")
    space = doc.modelspace()
    if space.query('*[layer=="SHEET"]'):
        info = _sheet(doc)
        if projection and projection != info["projection"]:
            raise ValueError("Projection conflicts with the drawing.")
        expected = _signature(doc)
        lines = [(_point(e.dxf.start), _point(e.dxf.end)) for e in space.query('LINE[layer=="VISIBLE"]')]
        circles = [key for kind, key in expected["VISIBLE"].elements() if kind == "CIRCLE"]
    else:
        if projection not in ("first_angle", "third_angle"):
            raise ValueError("Specify --projection first_angle or third_angle for an independent DXF.")
        info = {"projection": projection, "scale": "1:1", "sheet": None}
        lines, dimensions = _external_entities(doc)
        circles = []
    third = info["projection"] == "third_angle"
    params, origins = _parameters(lines, circles, third)
    views = _views(third)
    sizes = dict(zip("XYZ", (params["WIDTH"], params["DEPTH"], params["HEIGHT"])))
    if "BASE_HEIGHT" in params and not info["sheet"] and ("LEFT_WIDTH" in params) != third:
        raise ValueError("External step must be on the far end of the side view; hidden edges unsupported.")
    if "X1" in params and not space.query('TEXT[layer=="DIMENSIONS"]'):
        raise ValueError("Specify hole depth: a circle alone does not establish THRU.")
    source = _source(params)
    shape = _build(params)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        step, check = folder / "model.step", folder / "check.dxf"
        if not b.export_step(shape, step):
            raise ValueError("STEP export failed.")
        solid = b.import_step(step)
        if len(solid.solids()) != 1 or not solid.is_valid or not math.isclose(solid.volume, shape.volume, rel_tol=1e-7):
            raise ValueError("STEP did not preserve a single valid solid and volume.")
        if info["sheet"]:
            report = drawing_sheet.draw(step, check, folder / "check.pdf", info)
            if report["scale"] != info["scale"] or report["not_dimensioned"]:
                raise ValueError("Check paper scale and missing dimensions.")
            actual = _signature(ezdxf.readfile(check))
            mismatches = [layer for layer in expected if expected[layer] != actual[layer]]
            if mismatches == ["HIDDEN"] and expected["HIDDEN"] == _legacy_hidden(
                    solid, views, sizes, origins, folder / "legacy.dxf"):
                mismatches = []
            if mismatches:
                raise ValueError("Resolve drawing vs STEP reprojection mismatch: " + ", ".join(mismatches))
        else:
            report = _external_check(doc, dimensions, lines, origins, views, sizes, params, solid)
        output.mkdir()
        (output / "model.py").write_text(source, encoding="utf-8")
        shutil.copyfile(step, output / step.name)
    return {"status": "matched", **info, "parameters_mm": params, "volume_mm3": solid.volume,
            "dimensions_mm": report["dimensions_mm"], "callouts": report["callouts"]}


def main() -> int:
    """Emit a machine-readable result; no geometry on ambiguous input."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("drawing", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--projection", choices=("first_angle", "third_angle"))
    args = parser.parse_args()
    try:
        print(json.dumps(reconstruct(args.drawing, args.output, projection=args.projection)))
    except Exception as exc:
        print(json.dumps({"status": "rejected", "message": str(exc)}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
