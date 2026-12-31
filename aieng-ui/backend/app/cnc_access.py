"""Sampled straight flat-end cutter access on a millimetre STL."""

from __future__ import annotations

import io
import math
from collections.abc import Callable

import numpy as np
import trimesh


def _finite(value: object) -> bool:
    try:
        return type(value) in (float, int) and math.isfinite(value)
    except OverflowError:
        return False


def validate_cnc_access(config: object) -> None:
    """Raise ValueError unless config specifies a diameter and spindle directions."""
    if not isinstance(config, dict) or set(config) != {"tool_diameter_mm", "directions"}:
        raise ValueError("cnc_access requires exactly tool_diameter_mm and directions")
    diameter = config["tool_diameter_mm"]
    if not _finite(diameter) or diameter <= 0:
        raise ValueError("tool_diameter_mm must be a positive finite number")
    directions = config["directions"]
    if not isinstance(directions, list) or not 1 <= len(directions) <= 16:
        raise ValueError("directions must contain 1 to 16 vectors")
    for d in directions:
        if not (isinstance(d, list) and len(d) == 3 and all(map(_finite, d)) and any(d)):
            raise ValueError("directions must be nonzero finite numeric 3-vectors")


def _project(triangles: np.ndarray, direction: np.ndarray) -> tuple:
    # Local +Z points toward the spindle.
    x = np.cross(np.eye(3)[np.argmin(abs(direction))], direction)
    x /= np.linalg.norm(x)
    basis = np.column_stack((x, np.cross(direction, x), direction))
    local = triangles @ basis
    return basis, local, local.min(axis=1).T.copy(), local.max(axis=1).T.copy()


def _footprints(triangles: np.ndarray) -> np.ndarray:
    """Project triangles clipped above the tip plane to CCW polygons (repeated vertices OK)."""
    z = triangles[:, :, 2]
    above = z > 0
    # Rotate each straddling triangle to start at a high-to-low edge A -> B.
    first = np.argmax(above & ~np.roll(above, -1, axis=1), axis=1)
    order = (first[:, None] + np.arange(3)) % 3
    a, b, c = triangles[np.arange(len(z))[:, None], order].transpose(1, 0, 2)

    def cut(u, v):
        dz = u[:, 2:] - v[:, 2:]
        t = np.divide(u[:, 2:], dz, out=np.zeros_like(dz), where=dz != 0)
        return u[:, :2] + t.clip(0, 1) * (v[:, :2] - u[:, :2])

    # Entirely high: A B C C; only A high: A AB AC A; A,C high: A AB CB C.
    high_b = b[:, 2:] > 0
    high_c = c[:, 2:] > 0
    return np.stack((
        a[:, :2],
        np.where(high_b, b[:, :2], cut(a, b)),
        np.where(high_b, c[:, :2], np.where(high_c, cut(c, b), cut(a, c))),
        np.where(high_c, c[:, :2], a[:, :2]),
    ), axis=1)


def _collisions(polygons: np.ndarray, centers: np.ndarray, radius: float) -> np.ndarray:
    """Disk vs convex polygons: center inside, or distance to any edge less than radius."""
    edge = np.roll(polygons, -1, axis=1) - polygons
    dx, dy = edge.T[:, :, :, None]
    x, y = polygons.T[:, :, :, None] - centers.T[:, None, None, :]
    inside = (dx * y - dy * x <= 0).all(axis=0)
    t = (-(x * dx + y * dy) / np.maximum(dx * dx + dy * dy, 1e-30)).clip(0, 1)
    near = ((x + t * dx)**2 + (y + t * dy)**2 < radius**2).any(axis=0)
    return (inside | near).any(axis=0)


def _floor_centers(polygons: np.ndarray, radius: float) -> np.ndarray:
    """Estimate the inward offset at a faceted boundary near the contact point."""
    # On a straight wall, move away from its closest point by the shortfall.
    edge = np.roll(polygons, -1, axis=1) - polygons
    t = -(polygons * edge).sum(axis=2) / np.maximum((edge**2).sum(axis=2), 1e-30)
    boundary = (polygons + t.clip(0, 1)[:, :, None] * edge).reshape(-1, 2)
    a = boundary[np.argmin((boundary**2).sum(axis=1))]
    distance = np.linalg.norm(a)
    centers = [a * (1 - radius / distance)] if distance else []
    # On a rounded end the neighbors' chord estimates the tangent at the
    # nearest vertex. Try both sides; the polygon test decides feasibility.
    vertices = np.unique(polygons.reshape(-1, 2), axis=0)
    if len(vertices) >= 3:
        a, b, c = vertices[np.argsort((vertices**2).sum(axis=1))[:3]]
        dx, dy = b - c
        offset = np.array([dy, -dx]) * (radius / math.hypot(dx, dy))
        centers.extend([a + offset, a - offset])
    # Keep the contact point inside the end disk.
    candidates = np.array(centers).reshape(-1, 2)
    return candidates / np.maximum(1, np.linalg.norm(candidates, axis=1, keepdims=True) / radius)


def _approach(projection: tuple, point: np.ndarray, normal: np.ndarray,
              radius: float, tol: float, remaining: int) -> tuple[str, int]:
    basis, triangles, low, high = projection
    x, y, z = point @ basis
    nx, ny, nz = normal @ basis
    if nz < -0.001:
        return "back_facing", remaining
    # On a closed solid, the last intersection toward the spindle faces +Z.
    region = ((high[2] > z + tol) & (low[0] < x + 2 * radius) & (high[0] > x - 2 * radius)
              & (low[1] < y + 2 * radius) & (high[1] > y - 2 * radius))
    remaining -= int(region.sum())
    if remaining < 0:
        return "over_budget", remaining
    if not region.any():
        return "clear", remaining
    polygons = _footprints(triangles[region] - [x, y, z + tol])
    # Sample contact on the end disk for face cuts and on the rim for
    # oblique/side cuts. Allow a small arc for faceted curved surfaces.
    face_cut = nz > 1 - 1e-10
    if face_cut:
        angle = np.arange(16) * math.pi / 8
        ring = radius * np.column_stack((np.cos(angle), np.sin(angle)))
        centers = np.vstack(([0, 0], ring * 0.5, ring))
    else:
        angle = math.atan2(ny, nx) + np.deg2rad(np.linspace(-3, 3, 31))
        centers = radius * np.column_stack((np.cos(angle), np.sin(angle)))
    if not _collisions(polygons, centers, radius - tol).all():
        return "clear", remaining
    # Probe just outside the surface so grazing a wall is not occlusion.
    if _collisions(polygons, np.array([[nx, ny]]) * tol, 0)[0]:
        return "occluded", remaining
    if face_cut:
        remaining -= len(polygons)
        if remaining < 0:
            return "over_budget", remaining
        if not _collisions(polygons, _floor_centers(polygons, radius), radius - tol).all():
            return "clear", remaining
    return "cutter_interference", remaining


def _samples(mesh: trimesh.Trimesh, radius: float) -> tuple[np.ndarray, np.ndarray]:
    # Where three concave edges meet, probe inside each incident triangle,
    # not on the vertex itself where the surface normal is ambiguous.
    # Ignore shallow turns within the side-contact sampling arc.
    sharp = mesh.face_adjacency_angles > np.deg2rad(6)
    edges = mesh.face_adjacency_edges[sharp & ~mesh.face_adjacency_convex]
    degree = np.bincount(edges.ravel(), minlength=len(mesh.vertices))
    faces, corners = np.nonzero(degree[mesh.faces] >= 3)
    vertices = mesh.triangles[faces, corners]
    delta = mesh.triangles_center[faces] - vertices
    distance = np.linalg.norm(delta, axis=1, keepdims=True)
    probes = vertices + delta * np.minimum(0.5, 0.05 * radius / distance)
    return (np.vstack((mesh.triangles_center, probes)),
            np.vstack((mesh.face_normals, mesh.face_normals[faces])))


def screen_cnc_access(stl_bytes: bytes, config: dict, skip: Callable[[np.ndarray], np.ndarray] | None = None) -> dict:
    """Check triangle centroids and near-corner samples for straight cutter access.

    ``skip`` marks sample points that another tool makes, such as drilled holes.
    """
    evidence = {"method": "triangle centroids and concave corners; "
                          "flat-end cylinder vs clipped projected triangles"}
    result = {
        "status": "unknown",
        "limitations": [
            "Sampled STL screen only, not manufacturing proof. Faceting and finite contact "
            "samples can miss obstacles or reject feasible cuts.",
            "Assumes infinite straight reach, no holder, fixture, stock or toolpath checks.",
        ],
        "evidence": evidence,
    }
    try:
        validate_cnc_access(config)
    except ValueError as exc:
        return dict(result, reason=str(exc))
    if not isinstance(stl_bytes, bytes) or not 0 < len(stl_bytes) <= 2_000_000:
        return dict(result, reason="Invalid STL or over 2 MB")
    try:
        data = trimesh.exchange.stl.load_stl(io.BytesIO(stl_bytes))
        if not 4 <= len(data["faces"]) <= 40_000:
            return dict(result, reason="STL outside 4..40000 triangle budget")
        vertices = data["vertices"]
        if not np.isfinite(vertices).all() or abs(vertices).max() > 1e6:
            return dict(result, reason="Invalid or excessive coordinates")
        mesh = trimesh.Trimesh(vertices, data["faces"])
        if not mesh.is_volume or not mesh.nondegenerate_faces().all():
            return dict(result, reason="Expected a closed oriented nondegenerate solid")
    except Exception:
        return dict(result, reason="Invalid STL mesh")
    radius = config["tool_diameter_mm"] / 2
    if not 1e-5 <= radius <= 1e6:
        return dict(result, reason="Unsupported tool scale")
    directions = np.array(config["directions"], dtype=float)
    directions /= np.max(abs(directions), axis=1, keepdims=True)
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    tol = min(0.02, radius * 0.003)
    points, sample_normals = _samples(mesh, radius)
    if skip:
        kept = ~skip(points)
        points, sample_normals = points[kept], sample_normals[kept]
    evidence.update(tool_diameter_mm=2 * radius, directions=directions.tolist(),
                    tolerance_mm=tol, samples=len(points))
    normals = np.asarray(mesh.face_normals)
    projections = [_project(mesh.triangles[normals @ d > 0], d) for d in directions]
    remaining = 1_500_000  # clipped polygon tests, each against up to 33 contact placements
    for i, (point, normal) in enumerate(zip(points, sample_normals)):
        outcomes = []
        for projection in projections:
            outcome, remaining = _approach(projection, point, normal, radius, tol, remaining)
            if outcome == "over_budget":
                return dict(result, reason="Exceeded cutter collision budget")
            if outcome == "clear":
                break
            outcomes.append(outcome)
        else:
            evidence.update(samples_checked=i + 1, witness=dict(
                point_mm=point.tolist(), normal=normal.tolist(), direction_results=outcomes))
            return dict(result, status="blocked", reason="No sampled cutter approach to witness")
    evidence.update(samples_checked=len(points))
    return dict(result, status="clear", reason="Every sampled point has a sampled cutter approach")
