"""Read-only preflight for automatic displacement studies."""

import math
import zipfile
import zlib
from pathlib import Path

from aieng.simulation.cae_mapping_writer import mapping_target_id

from . import simulation_runner as sr
from .package_inspection import read_package_json, read_package_yaml


def _number(value: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError
    return float(value)


def _vector(values: list, length: int = 3) -> list[float]:
    if not isinstance(values, list) or len(values) != length:
        raise ValueError
    return [_number(v) for v in values]


def _center(face: dict) -> list[float]:
    if "center" in face:
        return _vector(face["center"])
    # OCC pads each bound slightly. Only infer the midpoint when an
    # axis-aligned planar face fills the rectangle to CAD tolerance.
    if face["surface_type"] != "plane":
        raise ValueError
    box = _vector(face["bounding_box"], 6)
    normal = _vector(face["normal"])
    tol = 1e-6
    dims = [b - a for a, b in zip(box, box[3:])]
    axis, = [i for i, d in enumerate(dims) if 0 <= d <= tol]
    if any(abs(abs(n) - int(i == axis)) > tol for i, n in enumerate(normal)):
        raise ValueError
    dims.pop(axis)
    width, height = dims
    if min(dims) <= tol or not math.isclose(
        _number(face["area"]), width * height, rel_tol=0, abs_tol=tol * (width + height)
    ):
        raise ValueError
    return [_number((a + b) / 2) for a, b in zip(box, box[3:])]


def _path(pkg: Path) -> tuple[dict, dict]:
    with zipfile.ZipFile(pkg) as archive:
        topology = read_package_json(archive, sr._TOPOLOGY_PATH)
        mapping = read_package_json(archive, sr._CAE_MAPPING_PATH)
        setup = read_package_yaml(archive, "simulation/setup.yaml")
        # Match solve_package_static: never blend a nonempty setup with
        # potentially stale parsed records when a binding is uncertain.
        if setup:
            bc, = setup["boundary_conditions"]
            force, = setup["loads"]
        else:
            bc, = read_package_json(archive, sr._PARSED_BCS_PATH)["boundary_conditions"]
            force, = read_package_json(archive, sr._PARSED_LOADS_PATH)["loads"]

    entities = topology["entities"]
    body, = [e for e in entities if e["type"] == "solid" and not e.get("assembly")]
    box = _vector(body["bounding_box"], 6)
    volume = _number(body["volume"])
    if not isinstance(body["id"], str) or not body["id"] or volume <= 0:
        raise ValueError
    if any(a >= b for a, b in zip(box, box[3:])):
        raise ValueError
    if "area" in body and _number(body["area"]) <= 0:
        raise ValueError
    thickness, _ = sr.thinnest_body_extent(topology)
    faces = [e for e in entities if e["type"] == "face"]
    face_ids = {f["id"] for f in faces}

    def resolve(item: dict) -> dict:
        target = item["target_feature" if setup else "target"]
        if not isinstance(target, str) or not target.strip():
            raise ValueError
        fid = None if setup else sr._face_ref_from_target(target, face_ids)
        if not fid:
            rows = mapping["mappings"]
            if setup:
                match, = [m for m in rows if mapping_target_id(m) == target]
                if match["maps_to"].get("feature_id", target) != target:
                    raise ValueError
                target = match["cae_entity"]
                if not isinstance(target, str) or not target.strip():
                    raise ValueError
            row, = [m for m in rows if m["cae_entity"] == target]
            if not isinstance(row["face_ids"], list):
                raise ValueError
            fid, = row["face_ids"]
        face, = [f for f in faces if f["id"] == fid]
        if not isinstance(fid, str) or not fid or face.get("body_id", body["id"]) != body["id"]:
            raise ValueError
        return face

    if (bc["type"] != "fixed" or bc.get("dof_start", 1) != 1 or bc.get("dof_end", 3) != 3
            or bc.get("value", 0) != 0 or force["type"] != "force" or _number(force["value_n"]) <= 0):
        raise ValueError
    support, loaded = resolve(bc), resolve(force)
    start, end = _center(support), _center(loaded)
    span = _number(math.dist(start, end))
    direction = _vector(force["direction"])
    norm = _number(math.hypot(*direction))
    unit = [d / norm for d in direction]
    axial = sum((b - a) * d for a, b, d in zip(start, end, unit))
    offset = _number(math.hypot(*(b - a - axial * d for a, b, d in zip(start, end, unit))))
    # On a straight prism both end areas match the mean area V / span.
    areas = [_number(support["area"]), _number(loaded["area"]), _number(volume / span)]
    if min(areas) <= 0:
        raise ValueError
    return (
        {"volume_mm3": volume, "thickness_mm": _number(thickness),
         "section_area_ratio": _number(max(areas) / min(areas))},
        {"support_face": support["id"], "force_face": loaded["id"], "unit_direction": unit,
         "span_mm": span, "moment_arm_mm": offset},
    )


def choose_initial_order(pkg: Path, sizes: list[float], *, max_elements: int, max_solves: int) -> dict:
    """Choose C3D4 or C3D10 from recorded metadata, before meshing any grid."""
    result = {
        "element_order": 1,
        "limitations": [
            "One solid, one fixed face and one force; recorded bindings may change at deck time.",
            "Box thickness, face centers and areas can miss local features or distributed moments.",
            "Estimated tets and local node counts are cost proxies, not time or convergence estimates.",
        ],
    }
    try:
        geometry, load = _path(pkg)
    except (OSError, EOFError, zipfile.BadZipFile, zlib.error, RuntimeError, KeyError, TypeError,
            ValueError, ArithmeticError, AttributeError, sr._BboxContradicted, sr.yaml.YAMLError):
        return dict(result, reason="Keep linear: missing, invalid or unsupported topology or face loading.")

    try:
        if (len(sizes) < 3 or type(max_elements) is not int or _number(max_elements) < 1
                or type(max_solves) is not int or _number(max_solves) < 3):
            raise ValueError
        coarse, middle, fine = _vector(sizes[:3])
        if not coarse > middle > fine > 0:
            raise ValueError
        through = _number(geometry["thickness_mm"] / coarse)
        # The third grid is the first opportunity for a same-order GCI.
        tets = math.ceil(geometry["volume_mm3"] / (sr._TET_VOLUME_FACTOR * fine**3))
        quadratic_cost = _number((10 / 4) * tets / max_elements)
    except (TypeError, ValueError, ArithmeticError):
        return dict(result, reason="Keep linear: insufficient or invalid three-grid sizes or budget.")

    geometry["coarse_layers"] = through
    result.update(geometry=geometry, load=load, cost={
        "third_grid_estimated_tets": tets, "max_elements": max_elements, "max_solves": max_solves,
        "quadratic_local_nodes_vs_linear_cap": quadratic_cost,
    })
    # A force line outside the middle third of a rectangular section produces
    # bending stress comparable to axial stress. Use thickness as a screening scale.
    linear_viable = through >= sr._ELEMENTS_THROUGH_THICKNESS_BANDS[1][1]
    if load["moment_arm_mm"] > geometry["thickness_mm"] / 6:
        risk = "bending or eccentric loading"
    elif geometry["section_area_ratio"] > 1.1:
        risk = "possible section change"
    elif not linear_viable:
        risk = "too few coarse layers for linear elements"
    else:
        return dict(result, reason="Start linear: resolved direct axial path with similar sections.")

    # Local nodes are not unique DOFs. Compare their footprint at equal tet
    # counts only when a linear trial and three fresh grids are both viable.
    if tets > max_elements:
        return dict(result, reason=f"Keep linear despite {risk}: third grid may exceed the element cap.")
    if quadratic_cost > 1 and max_solves >= 6 and linear_viable:
        return dict(result, reason=f"Try linear despite {risk}: high quadratic cost and room to restart.")
    return dict(result, element_order=2, reason=f"Start quadratic for {risk}; avoid spending solves on a restart.")
