"""Resolve engineering language ("the bottom face", "肋的顶面") to `@face:` ids.

Setting up a static analysis used to require reading a 22-face digest of normals
and areas, picking ids by eye, and hand-writing four JSON patches with NSET
names, DOF ranges, and direction vectors. That is the step engineers say they
cannot express in a requirement, and it is where a mis-pick silently becomes a
wrong answer.

This module is the vocabulary layer: it turns the words an engineer already uses
into topology face ids, **with the reason it chose them**, and refuses when the
words are ambiguous rather than guessing. It reads only the geometry the package
already carries (surface type, outward normal, area, owning body, and the
`support_candidate` / `mounting_candidate` roles the feature graph assigns).

It selects faces. It does not decide physics — magnitudes, directions and DOFs
stay with the caller.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable
from typing import Any

__all__ = [
    "resolve_face_intent",
    "is_outer_group_selector",
    "describe_face",
    "unit_face_normal",
    "normalize_direction",
]

# Axis words → (axis index, sign). Chinese aliases included because that is what
# the engineers using this actually type.
_AXIS_WORDS: dict[str, tuple[int, float]] = {
    "bottom": (2, -1.0), "underside": (2, -1.0), "底": (2, -1.0), "底面": (2, -1.0), "下": (2, -1.0), "下表面": (2, -1.0),
    "top": (2, 1.0), "顶": (2, 1.0), "顶面": (2, 1.0), "上": (2, 1.0), "上表面": (2, 1.0),
    "left": (0, -1.0), "左": (0, -1.0), "左侧": (0, -1.0), "-x": (0, -1.0),
    "right": (0, 1.0), "右": (0, 1.0), "右侧": (0, 1.0), "+x": (0, 1.0),
    "front": (1, -1.0), "前": (1, -1.0), "前面": (1, -1.0), "-y": (1, -1.0),
    "back": (1, 1.0), "后": (1, 1.0), "后面": (1, 1.0), "+y": (1, 1.0),
    "-z": (2, -1.0), "+z": (2, 1.0),
}

_HOLE_WORDS = ("bolt hole", "bolt holes", "mounting hole", "mounting holes", "hole", "holes",
               "螺栓孔", "安装孔", "孔")
# Words that say where, so on their own they are no part name.
_PLACE_WORDS = {*_AXIS_WORDS, *(word for phrase in _HOLE_WORDS for word in phrase.split()),
                "face", "part", "body", "solid", "assembly", "flat", "side", "end"}
_HOLE_SIZE = re.compile(
    r"(?<![\w.,+-])(?P<first>\d+(?:\.\d+)?)\s*mm\s+(?P<after>radius|diameter)\b"
    r"|(?P<before>\bradius|\bdiameter|半径|直径|[ø⌀])\s*(?P<second>\d+(?:\.\d+)?)(?![\w.,]*\d)\s*(?:mm|毫米)?")
# A singular target or unresolved place cannot select a whole pattern.
# In "hole walls" the noun is plural even though "hole" is not.
_HOLE_QUALIFIER = re.compile(
    r"\b(?:cent(?:er|re|ral)|middle|corner|inner|outer|upper|lower|first|second|third|one|single|other)\b"
    r"|\bwall\b|\bhole\b(?![\s-]+(?:walls|group|pattern)\b)"
    r"|中心|中间|中央|角|内侧|外侧|上方|下方"
    r"|(?<!每)[一单某]\s*[个处孔]|[单唯任某之其]一")
# The floor, end or edge of a hole is not its wall.
_HOLE_END = re.compile(
    r"\bholes?\s+(?:floor|bottom|end|edge|rim|shoulder)s?\b"
    r"|\b(?:floor|bottom|top|end|edge|rim|shoulder)s?\s+of\s+(?:the\s+|each\s+)?(?:\w+\s+)?holes?\b|孔底|孔口|孔边")
# A place inside the part. "Pocket bottom" is not the bottom of the part.
_RECESS = re.compile(
    r"\b(?:slot|pocket|groove|keyway|keyseat|notch|recess|cavity|cavities|counterbore)(?:e?s)?\b"
    r"|\b(?:inside|inner|interior|internal)\b|槽|口袋|凹|腔|内")
# These phrases name one face or hole to describe another place, or only a part of a face.
_INDIRECT = re.compile(
    r"\b(?:not|except|without|excluding|opposite|near|beside|adjacent|but|other than|away from|next to)\b"
    r"|\b(?:edges?|half|quarter|portion|middle|cent(?:er|re)) of\b"
    r"|\b(?:face|surface|plane)s? (?:with|containing|around|that|the)\b.*\bholes?\b"
    r"|除了|除.*外|以外|之外|不是|对面|相对|靠近|附近|旁边|一半|部分|(?:中心|中间|中央)(?!的?孔)")
# Only these words may stand beside "cylinder": any other could mean another face.
_OUTER_CYLINDER = re.compile(
    r"(?:(?:the|of|on|outer|outside|cylinder|cylindrical|face|surface|wall)\s*)+|(?:的|外)*圆柱(?:的|外|侧|表)*面?|的?外圆面?")
_LARGEST_FLAT_WORDS = ("largest flat", "largest face", "largest planar", "最大平面", "最大面")
# Qualifiers on a direction word for the two readings of "the top" (see below).
_OUTERMOST_WORDS = ("outermost", "topmost", "bottommost", "leftmost", "rightmost",
                    "frontmost", "backmost", "最外", "最上", "最下", "最左", "最右")
_LARGEST_WORDS = ("largest", "biggest", "最大")
_SMALLEST_WORDS = ("smallest", "最小")
_FARTHEST = re.compile(r"\b\w+most\b|最(?![大小])")
_GROUP_WORD = re.compile(r"\b(?:all|both)\b|所有|全部|两[个块处片张]?")
_GROUP_OUTER = (*_OUTERMOST_WORDS, "最前", "最后", "最顶", "最底")

# A normal must be at least this aligned with the requested axis to qualify
# outright (≈32° cone).
_ALIGNMENT_MIN = 0.85
# Fallback tier: a face that merely LEANS this way (≈78° cone) can still be "the
# top" of a sloped feature. Reported as inclined, with the angle, at medium
# confidence — never silently treated as if it were flat-on.
_INCLINED_MIN = 0.2
# Two candidates whose areas are within this ratio are "equally good" → ambiguous.
_AMBIGUOUS_AREA_RATIO = 0.9
# Faces closer than this along the requested axis sit at the same level.
_LEVEL_TOLERANCE_MM = 1e-3


def _named(words: Iterable[str], phrase: str) -> list[str]:
    """The place words in a phrase: "whole" names no hole, "stop" no top and "upright" no right."""
    return [word for word in words
            if re.search((r"(?<!\bw)" if word.startswith("hole") else r"(?<![a-z])" if re.match("[a-z]", word) else "")
                         + re.escape(word), phrase)]


def _faces(topology: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        e for e in (topology.get("entities") or [])
        if isinstance(e, dict) and e.get("type") == "face" and e.get("id")
    ]


def _body_names(topology: dict[str, Any]) -> dict[str, str]:
    return {
        str(e.get("id")): str(e.get("name"))
        for e in (topology.get("entities") or [])
        if isinstance(e, dict) and e.get("type") == "solid" and e.get("name") and not e.get("assembly")
    }


def unit_face_normal(normal: Any) -> list[float] | None:
    """Return a unit vector for a usable recorded face normal."""
    if not isinstance(normal, list) or len(normal) != 3:
        return None
    try:
        if not all(type(c) in (int, float) and math.isfinite(c) for c in normal):
            return None
    except OverflowError:  # JSON integer outside the float range
        return None
    # Scale first so extreme finite magnitudes do not distort the direction.
    scale = max(map(abs, normal))
    if not scale:
        return None
    scaled = [c / scale for c in normal]
    length = math.hypot(*scaled)
    return [c / length for c in scaled]


def describe_face(face: dict[str, Any], body_names: dict[str, str] | None = None) -> str:
    """One human-readable line for a face — what an engineer needs to sanity-check."""
    parts = [f"@face:{face.get('id')}"]
    surface = str(face.get("surface_type") or "?")
    parts.append(surface)
    area = face.get("area")
    if isinstance(area, (int, float)):
        parts.append(f"{float(area):.1f} mm²")
    normal = unit_face_normal(face.get("normal"))
    if normal is not None:
        parts.append("normal=[{:.2f}, {:.2f}, {:.2f}]".format(*normal))
    radius = face.get("radius")
    if isinstance(radius, (int, float)):
        parts.append(f"r={float(radius):.2f} mm")
    owner = (body_names or {}).get(str(face.get("body_id") or ""))
    if owner:
        parts.append(f"on {owner}")
    return "  ".join(parts)


def normalize_direction(value: Any) -> list[float] | None:
    """Accept ``[0,0,-1]``, ``"-Z"``, ``"down"``/``"向下"`` → a unit-ish vector."""
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        try:
            return [float(value[0]), float(value[1]), float(value[2])]
        except (TypeError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    key = value.strip().lower()
    aliases = {
        "down": "-z", "downward": "-z", "向下": "-z", "下": "-z",
        "up": "+z", "upward": "+z", "向上": "+z", "上": "+z",
    }
    key = re.sub(r"^(?:to|towards?) (?:the )?|(?<=ward)s$|^向(?=[左右前后]$)", "", key)
    key = aliases.get(key, key)
    if key in _AXIS_WORDS:
        axis, sign = _AXIS_WORDS[key]
        vec = [0.0, 0.0, 0.0]
        vec[axis] = sign
        return vec
    return None


def _explicit_pointer(intent: str) -> list[str] | None:
    """`@face:face_005` / bare `face_005` → verbatim, no interpretation."""
    tokens = re.findall(r"(?:@face:)?(face_\w+)", intent)
    return tokens or None


def _name_pattern(name: str) -> re.Pattern[str]:
    """The whole name, so that "Base" is not found in "base_plate".

    "base plate" also names ``base_plate``, unless the words name a place: "top face", "bolt holes".
    """
    words = [word for word in re.split(r"[ _-]+", name) if word]
    is_place = all(word.lower() in _PLACE_WORDS for word in words)
    spelled = re.escape(name) if is_place else "[ _-]+".join(map(re.escape, words))
    return re.compile(rf"(?<![a-z0-9_]){spelled}s?(?![a-z0-9_])", re.IGNORECASE)


def _unclear_part(phrase: str, body_names: dict[str, str]) -> str | None:
    """Why a phrase without a known part name still seems to mean one part."""
    parts = "Parts: " + ", ".join(sorted(set(body_names.values()))[:12])
    if unknown := re.search(r"(?<![a-z0-9:_])[a-z0-9]+(?:_[a-z0-9]+)+", phrase):
        return f"no part is named {unknown[0]!r}. {parts}" if body_names else (
            f"no part is named {unknown[0]!r}: the parts of this model have no names; use @face: pointers")
    for word in re.findall(r"[a-z]{3,}", phrase):
        fits = sorted({n for n in body_names.values() if word not in _PLACE_WORDS and word in re.findall(r"[a-z]+", n.lower())})
        if fits:
            return f"{word!r} is not a full part name. Say {' or '.join(fits[:6])}, or pass an @face: pointer"
    return None


def _matching_body(intent: str, body_names: dict[str, str]) -> str | None:
    """A part name mentioned in the intent scopes the search to that body."""
    best: tuple[int, str] | None = None
    for body_id, name in body_names.items():
        if _name_pattern(name).search(intent):
            if best is None or len(name) > best[0]:
                best = (len(name), body_id)
    return best[1] if best else None


def _alignment(face: dict[str, Any], axis: int, sign: float) -> float | None:
    normal = face.get("normal")
    if not isinstance(normal, list) or len(normal) < 3:
        return None
    try:
        component = float(normal[axis]) * sign
    except (TypeError, ValueError):
        return None
    return component


def _area(face: dict[str, Any]) -> float:
    value = face.get("area")
    return float(value) if isinstance(value, (int, float)) else 0.0


def _position(face: dict[str, Any], axis: int, sign: float) -> float | None:
    """How far out the face sits in the requested direction, or None if unknown.

    A STEP import's topology records each face's ``bounding_box`` but no
    ``center``, so the box midpoint stands in for it, as in ``brep_graph``.
    """
    center = face.get("center")
    try:
        return float(center[axis]) * sign
    except (TypeError, ValueError, IndexError):
        pass
    box = face.get("bounding_box")
    try:
        return (float(box[axis]) + float(box[axis + 3])) / 2 * sign
    except (TypeError, ValueError, IndexError, KeyError):
        return None


def face_owner(topology: dict[str, Any], face: dict[str, Any]) -> dict[str, str]:
    """Return all available solid identity fields; neither overrides the other."""
    if not face.get("body_id"):
        return {}
    body_id = str(face["body_id"])
    owner = {"body_id": body_id}
    if name := _body_names(topology).get(body_id):
        owner["body_name"] = name
    return owner


def joined_into(topology: dict[str, Any], owner: dict[str, str]) -> dict[str, Any] | None:
    """The solid an edit joined the part ``owner`` into, by the ids and names recorded then.

    A part the setup knows without a name is found by its id: an edit can label it.
    """
    return next((
        solid for solid in topology.get("entities") or []
        if isinstance(solid, dict) and any(
            part["id"] == owner.get("body_id") and owner.get("body_name") in (None, part.get("name"))
            for part in solid.get("joined_from") or [])
    ), None)


def face_signature(topology: dict[str, Any], face_id: str) -> dict[str, Any] | None:
    """The character of a face, recorded so a binding can find it after an edit.

    Surface type, normal, area and radius: what an edit that MOVES a face (a
    rib lifted by a thicker plate) leaves unchanged. Position is deliberately
    absent — it is exactly what such an edit changes.
    """
    face = next((f for f in _faces(topology) if str(f.get("id")) == str(face_id)), None)
    if face is None:
        return None
    signature: dict[str, Any] = face_owner(topology, face)
    if not _area(face):
        # Ownership alone can veto a transfer, never identify a replacement.
        return signature or None
    signature.update(surface_type=face.get("surface_type"), area=round(_area(face), 3))
    normal = face.get("normal")
    if isinstance(normal, list) and len(normal) == 3:
        signature["normal"] = [round(float(c), 4) for c in normal]
    if isinstance(face.get("radius"), (int, float)):
        signature["radius"] = round(float(face["radius"]), 4)
    # A surviving twin can become unique when the selected face is deleted.
    # Keep the owner veto but never offer an ambiguous signature for recovery.
    if match_face_signature(topology, signature) != str(face_id):
        owner = face_owner(topology, face)
        if owner and "radius" in signature:
            owner["radius"] = signature["radius"]  # For match_hole_group. Without an area it matches no face alone.
        return owner or None
    return signature


def match_face_signature(
    topology: dict[str, Any], signature: Any, *, tolerance: float = 0.01,
) -> str | None:
    """The ONE geometric candidate, before the binding's ownership check.

    Area and radius match within `tolerance` (relative); the normal within
    ~0.8 degrees. Two look-alike faces (four identical bolt holes) refuse rather
    than guess, the same discipline as `resolve_face_intent`.
    """
    if not isinstance(signature, dict) or not signature.get("area"):
        return None

    def close(a: Any, b: Any) -> bool:
        return isinstance(a, (int, float)) and abs(float(a) - float(b)) <= tolerance * abs(float(b))

    matches = []
    for face in _faces(topology):
        if face.get("surface_type") != signature.get("surface_type"):
            continue
        if not close(_area(face), signature["area"]):
            continue
        if "radius" in signature and not close(face.get("radius"), signature["radius"]):
            continue
        normal = face.get("normal")
        if "normal" in signature:
            if not (isinstance(normal, list) and len(normal) == 3):
                continue
            if sum(float(a) * float(b) for a, b in zip(normal, signature["normal"])) < 0.9999:
                continue
        matches.append(str(face.get("id")))
    return matches[0] if len(matches) == 1 else None


def _hole_wall(face: dict[str, Any]) -> bool:
    if face.get("surface_type") != "cylinder":
        return False
    radius = face.get("radius")
    if not isinstance(radius, (int, float)) or not 0 < radius < math.inf:
        return False
    facing = face.get("cylinder_facing")
    sweep = face.get("sweep_radians")
    if facing is not None or sweep is not None:
        # Like feature recognition, keep split half-bores but not concave
        # quarter-rounds. A complete outward cylinder is still a boss.
        return (facing == "inward" and isinstance(sweep, (int, float))
                and math.pi - 1e-6 <= sweep <= math.tau + 1e-6)
    # Legacy maps lack oriented normals. Don't promote a radius alone, or
    # override a partial cross-section with a mounting-candidate label.
    if face.get("bounding_box"):
        from .cad_generation import _is_quarter_round_fillet

        if _is_quarter_round_fillet(face):
            return False
    return ("mounting_candidate" in (face.get("roles") or [])
            or bool(face.get("axis") and face.get("centroid")))


def match_hole_group(topology: dict[str, Any], phrase: Any, signatures: list[Any]) -> list[str]:
    """The hole walls with the radius and the part that every signature records.

    For a phrase such as "bolt holes" that a new hole of another size made
    ambiguous. The caller compares the number of walls with the recorded one.
    """
    if not (isinstance(phrase, str) and _named(_HOLE_WORDS, phrase.lower())):
        return []
    recorded = {(s.get("body_id"), s.get("radius")) if isinstance(s, dict) else (None, None) for s in signatures}
    bodies, radii = {b for b, _ in recorded}, {r for _, r in recorded}
    if len(bodies) != 1 or None in bodies or None in radii or max(radii) - min(radii) > 1e-4:
        return []
    return [str(f["id"]) for f in _faces(topology)
            if _hole_wall(f) and f.get("body_id") in bodies
            and math.isclose(f["radius"], min(radii), abs_tol=1e-4)]


def _axis_line(face: dict[str, Any]) -> tuple[Any, ...]:
    """The same key for every face on one axis; the face id when the axis is not recorded."""
    axis, point = face.get("axis"), face.get("axis_point")
    if not (isinstance(axis, list) and isinstance(point, list)):
        return (face.get("id"),)
    along = sum(a * p for a, p in zip(axis, point))
    foot = [round(p - along * a, 3) + 0.0 for a, p in zip(axis, point)]
    return (*foot, *(round(abs(a), 4) for a in axis))


def _holes_on_side(holes: list[dict[str, Any]], pool: list[dict[str, Any]],
                   phrase: str) -> list[dict[str, Any]] | None:
    """Holes on each named side, or None when those of one side are not in line.

    "leftmost" takes the farthest line of holes, so a row of holes has one too.
    A direction along a hole's own axis names the face it opens on, not a side.
    """
    farthest = _FARTHEST.search(phrase)
    boxes = [f["bounding_box"] for f in pool if f.get("bounding_box")]
    chosen = holes
    for axis, sign in {_AXIS_WORDS[word] for word in _named(_AXIS_WORDS, phrase)}:
        middle = (min(b[axis] for b in boxes) + max(b[axis + 3] for b in boxes)) / 2 if boxes else 0.0
        beyond = {}
        for face in holes:
            box, direction = face.get("bounding_box"), face.get("axis")
            direction = direction.get("direction") if isinstance(direction, dict) else direction
            if not box or not isinstance(direction, list):
                return None
            if abs(direction[axis]) < _ALIGNMENT_MIN:
                beyond[face["id"]] = sign * ((box[axis] + box[axis + 3]) / 2 - middle)
        if not beyond:
            continue
        near = max(beyond.values()) - _LEVEL_TOLERANCE_MM if farthest else 0.0
        side = {fid: d for fid, d in beyond.items() if d > max(near, _LEVEL_TOLERANCE_MM)}
        if len(beyond) < len(holes) or not side or max(side.values()) - min(side.values()) > _LEVEL_TOLERANCE_MM:
            return None
        chosen = [f for f in chosen if f["id"] in side]
    return chosen or None


def _axial_span(face: dict[str, Any]) -> tuple[float, float] | None:
    """Where a cylinder along X, Y or Z starts and ends; None for any other axis."""
    axis, box = face.get("axis"), face.get("bounding_box")
    if not (isinstance(axis, list) and box):
        return None
    along = next((i for i, a in enumerate(axis) if abs(a) > 1 - 1e-6), None)
    return None if along is None else (round(box[along], 3), round(box[along + 3], 3))


def _hole_sizes(holes: list[dict[str, Any]], body_names: dict[str, str]) -> str:
    """The hole groups to choose from, and only phrases that pick one of them."""
    groups = Counter((round(f["radius"], 4), str(f.get("body_id"))) for f in holes)
    many_bodies = len({body for _, body in groups}) > 1
    listed = [f"{count} wall(s) of r={radius:g} mm" + (f" on {body_names.get(body, body)}" if many_bodies else "")
              for (radius, body), count in sorted(groups.items())]
    per_radius = Counter(radius for radius, _ in groups)
    phrases = []
    for word, (radius, body) in (("largest", max(groups)), ("smallest", min(groups))):
        part = "" if per_radius[radius] == 1 else body_names.get(body)
        if part is not None:
            phrases += [f'"{part} {size} holes"'.replace('" ', '"') for size in (f"{radius:g} mm radius", word)]
    return (f"{'; '.join(listed[:8])}{'; ...' if len(listed) > 8 else ''}. "
            + (f"Say for example {' or '.join(dict.fromkeys(phrases))}, or pass @face: pointers" if phrases
               else "Pass @face: pointers"))


def _fail(reason: str, candidates: list[dict[str, Any]], body_names: dict[str, str]) -> dict[str, Any]:
    return {
        "status": "ambiguous" if candidates else "not_found",
        "face_ids": [],
        "reason": reason,
        "candidates": [describe_face(f, body_names) for f in candidates[:8]],
    }


def is_outer_group_selector(selector: Any) -> bool:
    """Identify explicit outermost groups whose membership must survive an edit."""
    if not isinstance(selector, str):
        return False
    phrase = selector.lower()
    return bool(_GROUP_WORD.search(phrase)) and any(word in phrase for word in _GROUP_OUTER)


def _outer_group(phrase: str, pool: list[dict[str, Any]], body_names: dict[str, str],
                 scope_note: str) -> dict[str, Any]:
    # Parse only the supported group vocabulary. Never let a second selector
    # (e.g. "largest", another direction or a part we didn't match) disappear.
    counts = _GROUP_WORD.findall(phrase)
    directions = {_AXIS_WORDS[word] for word in _named(_AXIS_WORDS, phrase)}
    outer = is_outer_group_selector(phrase)
    rest = _GROUP_WORD.sub(" ", phrase)
    for word in sorted(_AXIS_WORDS, key=len, reverse=True):
        rest = rest.replace(word, " ")
    rest = re.sub(r"\b(?:outermost|most|the|of|on|planar|flat|faces?|planes?|surfaces?)\b"
                  r"|最外?|侧|的|平面|表面|面|\s", "", rest)
    if len(counts) != 1 or len(directions) != 1 or not outer or rest:
        return _fail("specify all or both outermost planar faces in one direction, for example "
                     "\"all outermost bottom faces\", or use @face: pointers", pool, body_names)

    axis, sign = directions.pop()
    # The singular alignment cone admits slopes. Only axis-parallel normals
    # make a shared coordinate evidence of coplanarity.
    positions: dict[str, float] = {}
    for face in pool:
        if face.get("surface_type") != "plane":
            continue
        normal = unit_face_normal(face.get("normal"))
        if normal is None:
            return _fail("missing planar normal; cannot establish the group", [face], body_names)
        if not math.isclose(normal[axis], sign):
            continue
        try:
            position = _position(face, axis, sign)
        except (KeyError, OverflowError):
            position = None
        if position is None or not math.isfinite(position):
            return _fail("missing planar position; cannot establish the group", [face], body_names)
        positions[str(face["id"])] = position
    if not positions:
        return _fail(f"no axis-aligned planar faces in that direction{scope_note}", [], body_names)
    level = max(positions.values())
    ids = [fid for fid, pos in positions.items() if level - pos <= _LEVEL_TOLERANCE_MM]
    if (counts[0] == "both" or counts[0].startswith("两")) and len(ids) != 2:
        return _fail(f"both requires exactly two outermost faces{scope_note}; found {len(ids)}",
                     [f for f in pool if str(f["id"]) in ids], body_names)
    return {"status": "ok", "face_ids": ids, "confidence": "high", "candidates": [],
            "reason": f"{len(ids)} outermost planar face(s){scope_note} at "
                      f"{'XYZ'[axis]} = {level * sign:.4g} mm"}


def _together_hint(word: str, tied: list[dict[str, Any]], pool: list[dict[str, Any]],
                   body_names: dict[str, str], scope_note: str) -> str:
    """The words that select every tied face, or nothing when no words do."""
    phrase = f"all outermost {word} faces"
    group = _outer_group(phrase, pool, body_names, scope_note)["face_ids"]
    if len(tied) < 2 or not {str(f["id"]) for f in tied} <= set(group):
        return ""
    return f"\"{phrase}{scope_note}\" for all {len(group)} together, "


def resolve_face_intent(topology: dict[str, Any], intent: Any) -> dict[str, Any]:
    """Resolve one engineering-language face intent against a package topology.

    Returns ``{status, face_ids, reason, confidence, candidates}``:

    - ``status: "ok"`` — ``face_ids`` is what the words denote and ``reason``
      says why, in the same terms (surface type, normal, area, owning part).
    - ``status: "ambiguous"`` — two or more faces fit equally well; the caller
      must choose. ``candidates`` lists them. Nothing is guessed.
    - ``status: "not_found"`` — the vocabulary matched nothing here.

    Understood today: an explicit ``@face:`` pointer (verbatim), the six face
    directions (bottom/top/left/right/front/back and ±X/±Y/±Z, with Chinese
    aliases), all/both outermost faces in one direction, "largest flat face",
    bolt/mounting holes (returns the group), a bore, and an outer cylinder.
    Any of these may be scoped to a named part — "rib_main top", "肋的顶面".
    """
    faces = _faces(topology)
    body_names = _body_names(topology)
    if not faces:
        return {"status": "not_found", "face_ids": [], "reason": "topology has no faces",
                "candidates": [], "confidence": "none"}

    if isinstance(intent, (list, tuple)):
        merged: list[str] = []
        reasons: list[str] = []
        for item in intent:
            sub = resolve_face_intent(topology, item)
            if sub["status"] != "ok":
                return sub
            merged.extend(sub["face_ids"])
            reasons.append(sub["reason"])
        return {"status": "ok", "face_ids": merged, "reason": "; ".join(reasons),
                "candidates": [], "confidence": "high"}

    if not isinstance(intent, str) or not intent.strip():
        return {"status": "not_found", "face_ids": [], "reason": "empty face intent",
                "candidates": [], "confidence": "none"}

    text = intent.strip()
    lowered = text.lower()
    by_id = {str(f["id"]): f for f in faces}

    # A group mixed with a pointer, hole or area selector must not silently
    # resolve via that selector. Leave ordinary hole patterns alone.
    scoped_body = _matching_body(text, body_names)
    phrase = _name_pattern(body_names[scoped_body]).sub(" ", lowered) if scoped_body else lowered
    phrase = re.sub(r"\bbore(s?)\b", r"hole\1", phrase)
    phrase = re.sub(r"\b(?:inner|inside)\s+cylind(?:er|rical\s+(?:face|surface|wall))\b", "hole", phrase)
    phrase = re.sub(r"\b(upper|lower)(?=(?:\s+(?:flat|planar|horizontal|end))?\s+(?:face|surface|side|end)s?\b)",
                    lambda m: "top" if m[0] == "upper" else "bottom", phrase)
    group = _GROUP_WORD.search(phrase) and (
        not _named(_HOLE_WORDS, phrase)
        or _named(_AXIS_WORDS, phrase)
        or any(word in phrase for word in _GROUP_OUTER)
    )

    # 1. Explicit pointer.
    explicit = _explicit_pointer(text)
    if explicit and not group:
        missing = [fid for fid in explicit if fid not in by_id]
        if missing:
            return {"status": "not_found", "face_ids": [], "confidence": "none",
                    "reason": f"face id(s) not in this topology: {', '.join(missing)}",
                    "candidates": []}
        return {"status": "ok", "face_ids": explicit, "confidence": "high",
                "reason": "explicit pointer: "
                          + "; ".join(describe_face(by_id[f], body_names) for f in explicit),
                "candidates": []}

    # A named part scopes every rule below to that body.
    pool = [f for f in faces if not scoped_body or str(f.get("body_id")) == scoped_body]
    scope_note = f" on {body_names[scoped_body]}" if scoped_body else ""
    if not pool:
        return {"status": "not_found", "face_ids": [], "confidence": "none",
                "reason": f"no faces{scope_note}", "candidates": []}

    if (indirect := _INDIRECT.search(phrase)) and _named((*_HOLE_WORDS, *_AXIS_WORDS, *_LARGEST_FLAT_WORDS), phrase):
        return _fail(f"{indirect[0]!r} describes a place by another one, or only a part of a face; loads and "
                     "supports act on whole faces: name the face itself, or pass an @face: pointer",
                     sorted(pool, key=_area, reverse=True), body_names)
    if not scoped_body and len({f.get("body_id") for f in faces}) > 1 and (why := _unclear_part(phrase, body_names)):
        return _fail(why, sorted(pool, key=_area, reverse=True), body_names)
    if scoped_body and list(body_names.values()).count(body_names[scoped_body]) > 1:
        return _fail(f"several parts are named {body_names[scoped_body]!r}; pass an @face: pointer",
                     sorted((f for f in faces if body_names.get(str(f.get("body_id"))) == body_names[scoped_body]),
                            key=_area, reverse=True), body_names)

    if group:
        return _outer_group(phrase, pool, body_names, scope_note)

    # 2. Hole walls. Never break ties by topology order or pattern size.
    if _named(_HOLE_WORDS, phrase if phrase.strip() else lowered):
        holes = [f for f in pool if _hole_wall(f)]
        if _HOLE_END.search(phrase):
            return _fail(f"{text!r} is not a hole wall; pass the @face: pointer of the face you mean",
                         sorted(pool, key=_area, reverse=True)[:6], body_names)
        size = _HOLE_SIZE.search(phrase)
        rest = phrase[:size.start()] + phrase[size.end():] if size else phrase
        largest, smallest = (any(word in rest for word in words) for words in (_LARGEST_WORDS, _SMALLEST_WORDS))
        if re.search(r"\d|radius|diameter|半径|直径|[ø⌀]", rest) or largest + smallest + bool(size) > 1:
            return _fail("specify one size as 'N mm radius holes' or 'N mm diameter holes', or use @face: pointers",
                         holes, body_names)
        if size:
            requested = float(size["first"] or size["second"])
            if (size["after"] or size["before"]) in ("diameter", "直径", "ø", "⌀"):
                requested /= 2
            holes = [f for f in holes if math.isclose(f["radius"], requested, abs_tol=1e-4)]
        elif any(word in phrase for word in ("bolt", "mounting", "螺栓孔", "安装孔")):
            from .brep_graph import _MOUNTING_HOLE_MAX_RADIUS_MM

            holes = [f for f in holes if f["radius"] <= _MOUNTING_HOLE_MAX_RADIUS_MM
                     and "bore" not in (f.get("roles") or [])]
        if not holes:
            return _fail(f"no matching hole walls{scope_note}; use @face: pointers", [], body_names)
        if largest or smallest:
            extreme = (max if largest else min)(f["radius"] for f in holes)
            holes = [f for f in holes if math.isclose(f["radius"], extreme, abs_tol=1e-4)]
        sided = _holes_on_side(holes, pool, rest)
        if sided is None:
            return _fail("the holes on that side are not in one line, or there are none; say for example "
                         "\"leftmost holes\" for the farthest ones, or use @face: pointers",
                         holes, body_names)
        holes = sided
        if len(holes) > 1 and (qualifier := _HOLE_QUALIFIER.search(rest)):
            if len({round(f["radius"], 4) for f in holes}) > 1:
                return _fail(f"cannot tell which of {len(holes)} hole walls {text!r} means: "
                             + _hole_sizes(holes, body_names), holes, body_names)
            return _fail(f"cannot tell which of {len(holes)} hole walls {qualifier[0]!r} means; name the part, a side "
                         "(left/right/front/back) or a size, or use @face: pointers", holes, body_names)
        radius = holes[0]["radius"]
        if any(not math.isclose(f["radius"], radius, abs_tol=1e-4)
               or f.get("body_id") != holes[0].get("body_id") for f in holes):
            return _fail("multiple hole sizes or parts: " + _hole_sizes(holes, body_names),
                         holes, body_names)
        return {
            "status": "ok",
            "face_ids": [str(f["id"]) for f in holes],
            "confidence": "high" if all(f.get("cylinder_facing") for f in holes) else "medium",
            "reason": f"{len(holes)} hole wall(s) of r={radius:.2f} mm{scope_note}",
            "candidates": [],
        }

    # 3. The outside of a round part. Rounded edges are outward cylinders too, but sweep less than half a turn.
    size = _HOLE_SIZE.search(phrase)
    rest = phrase[:size.start()] + phrase[size.end():] if size else phrase
    extreme = next((pick for pick, words in ((max, _LARGEST_WORDS), (min, _SMALLEST_WORDS))
                    if any(word in rest for word in words)), None)
    for word in (*_LARGEST_WORDS, *_SMALLEST_WORDS):
        rest = rest.replace(word, " ")
    if _OUTER_CYLINDER.fullmatch(rest.strip()) and re.search("cylind|圆", rest) and not (size and extreme):
        outer = [f for f in pool if f.get("surface_type") == "cylinder" and f.get("cylinder_facing") == "outward"
                 and (f.get("sweep_radians") or 0) >= math.pi - 1e-6]
        round_faces = outer if re.search("out|外", rest) else outer + [f for f in pool if _hole_wall(f)]
        every = round_faces
        if size:
            requested = float(size["first"] or size["second"])
            if (size["after"] or size["before"]) in ("diameter", "直径", "ø", "⌀"):
                requested /= 2
            round_faces = [f for f in every if math.isclose(f["radius"], requested, abs_tol=1e-4)]
        elif extreme and every:
            # "smallest cylinder" may mean a shaft seat or a hole: when the two differ, both are listed.
            wanted = {extreme(f["radius"] for f in group) for group in (outer or every, every)}
            round_faces = [f for f in every if any(math.isclose(f["radius"], r, abs_tol=1e-4) for r in wanted)]
        # An imported cylinder is often split into two halves of one surface.
        if round_faces and len({(str(f.get("body_id")), round(f["radius"], 4), str(f.get("cylinder_facing")),
                                 *_axis_line(f), _axial_span(f)) for f in round_faces}) == 1:
            return {"status": "ok", "face_ids": [str(f["id"]) for f in round_faces], "confidence": "high",
                    "reason": f"cylindrical surface{scope_note}: "
                              + "; ".join(describe_face(f, body_names) for f in round_faces),
                    "candidates": []}
        shown = round_faces or every
        sizes = sorted({round(2 * f["radius"], 4) for f in shown}, reverse=True)
        by_size = f"say a size such as \"{sizes[0]:g} mm diameter cylinder\", " if len(sizes) > 1 else ""
        return _fail(f"{len(round_faces)} cylindrical surfaces{scope_note} fit; {by_size}\"outer cylinder\" or "
                     "\"bore\", name the part, or pass an @face: pointer", shown, body_names)

    # 4. Largest flat face.
    if any(word in lowered for word in _LARGEST_FLAT_WORDS):
        planes = [f for f in pool if f.get("surface_type") == "plane"]
        if not planes:
            return _fail(f"no planar faces found{scope_note}", [], body_names)
        planes.sort(key=_area, reverse=True)
        if len(planes) > 1 and _area(planes[1]) >= _area(planes[0]) * _AMBIGUOUS_AREA_RATIO:
            return _fail(
                "several planar faces have essentially the same area; name a direction "
                "(e.g. \"bottom\") or pass an @face: pointer",
                planes[:4], body_names,
            )
        return {"status": "ok", "face_ids": [str(planes[0]["id"])], "confidence": "high",
                "reason": "largest planar face" + scope_note + ": "
                          + describe_face(planes[0], body_names),
                "candidates": []}

    # 5. Direction words → the planar face most aligned with that axis.
    axis_hit: tuple[int, float] | None = None
    matched_word = ""
    for word in _named(_AXIS_WORDS, phrase):
        if len(word) > len(matched_word):
            axis_hit, matched_word = _AXIS_WORDS[word], word
    if len({_AXIS_WORDS[word] for word in _named(_AXIS_WORDS, phrase)}) > 1:
        return _fail(f"{text!r} names more than one direction; name one, or pass an @face: pointer",
                     sorted(pool, key=_area, reverse=True), body_names)
    # A recess has several walls. "left slot" or "pocket bottom" must not become a face of the outside.
    if recess := _RECESS.search(phrase):
        ends = [f for f in pool if _hole_wall(f)]
        # The floor of a pocket faces up, below the top of the part.
        facing_back = []
        if axis_hit is not None:
            axis, sign = axis_hit[0], -axis_hit[1]
            levels = [(f, _position(f, axis, sign)) for f in pool if f.get("surface_type") == "plane"
                      and (_alignment(f, axis, sign) or 0) >= _ALIGNMENT_MIN]
            outermost = max((at for _f, at in levels if at is not None), default=math.inf)
            facing_back = [f for f, at in levels if at is not None and at < outermost - _LEVEL_TOLERANCE_MM]
        why = "a slot cannot be picked by name" if recess[0] in ("slot", "slots", "槽") else (
            f"{recess[0]!r} means a place inside the part, which cannot be picked by name")
        if facing_back:
            why += f"; its {matched_word} wall may be among the planes listed first"
        if ends:
            why += "; round walls count as hole walls: " + _hole_sizes(ends, body_names)
        return _fail(why + "; pass the @face: pointers of its walls",
                     sorted(facing_back, key=_area, reverse=True)[:6] + ends[:6]
                     or sorted(pool, key=_area)[:6], body_names)
    if axis_hit is None:
        return {
            "status": "not_found", "face_ids": [], "confidence": "none",
            "reason": (
                f"could not interpret {text!r}. Understood: a direction "
                "(bottom/top/left/right/front/back, ±X/±Y/±Z), \"largest flat face\", "
                "\"bolt holes\", \"bore\", \"outer cylinder\", \"24 mm diameter cylinder\", any of those scoped to a part name, or an explicit "
                "@face: pointer"
            ),
            "candidates": [describe_face(f, body_names) for f in sorted(pool, key=_area, reverse=True)[:6]],
        }

    axis, sign = axis_hit
    planes = [f for f in pool if f.get("surface_type") == "plane"]
    scored = [
        (component, f) for f, component in
        ((f, _alignment(f, axis, sign)) for f in planes)
        if component is not None
    ]

    aligned = [pair for pair in scored if pair[0] >= _ALIGNMENT_MIN]
    inclined = False
    if not aligned:
        # A shape's "top" is not always axis-aligned: the top of a triangular
        # gusset is its sloped hypotenuse (measured normal [0.53, 0, 0.848] —
        # just under the strict bar). Fall back to the surface that faces that
        # way MOST, and say plainly that it is inclined, instead of refusing a
        # face every engineer would call the top.
        aligned = [pair for pair in scored if pair[0] >= _INCLINED_MIN]
        inclined = True
    if not aligned:
        return _fail(
            f"no planar face faces {matched_word}{scope_note} "
            f"(a curved face cannot be selected this way — pass an @face: pointer)",
            sorted(pool, key=_area, reverse=True)[:6], body_names,
        )

    if inclined:
        # Among merely inclined faces, "most facing that way" beats "biggest".
        aligned.sort(key=lambda pair: (pair[0], _area(pair[1])), reverse=True)
        rival_is_close = (
            len(aligned) > 1 and aligned[1][0] >= aligned[0][0] * _AMBIGUOUS_AREA_RATIO
        )
    else:
        aligned.sort(key=lambda pair: _area(pair[1]), reverse=True)
        rival_is_close = (
            len(aligned) > 1 and _area(aligned[1][1]) >= _area(aligned[0][1]) * _AMBIGUOUS_AREA_RATIO
        )
    component, best = aligned[0]
    wants_largest = any(word in lowered for word in _LARGEST_WORDS)
    # "The right end" is the far one; "the right" alone keeps both readings.
    wants_outer = any(word in lowered for word in _OUTERMOST_WORDS) or (
        not wants_largest and bool(re.search(rf"{re.escape(matched_word)}(?:\s+(?:end|tip)\b|端)", phrase)))

    def outermost_hint() -> str:
        """Offer the outermost face only when those words pick exactly one."""
        words = f"outermost {matched_word}{scope_note}"
        return f"\"{words}\", " if resolve_face_intent(topology, words)["status"] == "ok" else ""

    part_hint = "scope it to a part, " if len(body_names) > 1 else ""

    if wants_outer and not inclined:
        positions = [_position(f, axis, sign) for _c, f in aligned]
        if any(pos is None for pos in positions):
            return _fail(
                f"the topology does not record where the {matched_word}-facing faces{scope_note} "
                "sit, so the outermost one cannot be told apart; pass an @face: pointer",
                [f for _c, f in aligned[:6]], body_names,
            )
        top_level = max(positions)
        level = [pair for pair, pos in zip(aligned, positions)
                 if top_level - pos <= _LEVEL_TOLERANCE_MM]
        if len(level) > 1 and _area(level[1][1]) >= _area(level[0][1]) * _AMBIGUOUS_AREA_RATIO:
            together = _together_hint(matched_word, [f for _c, f in level], pool, body_names, scope_note)
            return _fail(
                f"{len(level)} faces sit at the outermost {matched_word} level{scope_note} with "
                f"about the same area; {together and 'say ' + together}{part_hint}"
                f"{'or ' if together else ''}pass an @face: pointer",
                [f for _c, f in level[:6]], body_names,
            )
        component, best = level[0]
        return {
            "status": "ok",
            "face_ids": [str(best["id"])],
            "confidence": "high",
            "reason": (f"outermost {matched_word}{scope_note}: " + describe_face(best, body_names)
                       + f" at {'XYZ'[axis]} = {top_level * sign:.4g} mm"),
            "candidates": [],
        }

    if rival_is_close:
        tied = [f for _c, f in aligned if _area(f) >= _area(best) * _AMBIGUOUS_AREA_RATIO]
        hints = (_together_hint(matched_word, tied, pool, body_names, scope_note)
                 or ("" if wants_outer else outermost_hint()))
        hints = (hints and "say " + hints) + part_hint
        return _fail(
            f"{len(aligned)} faces face {matched_word}{scope_note} about equally; "
            + hints + ("or " if hints else "") + "pass an @face: pointer",
            [f for _c, f in aligned[:6]], body_names,
        )

    # "The top" has two readings — the biggest upward face and the highest one —
    # and on a stepped part they are different faces. Measured on a plate with
    # a rib fused onto it: "top" took the 8986 mm² plate face at z = 8 and the
    # 500 N meant for the 300 mm² rib top at z = 33 landed on the plate. When
    # the readings agree (a plate's outer bottom is also its lowest face, pocket
    # or not) there is nothing to ask. A STEP import used to record no face
    # positions, so this check compared -inf with -inf and never fired: on a
    # prosthetic pylon "top" took the 491 mm² bore floor at z = 30 instead of the
    # top at z = 366, and the solve reported a near-rigid part with no warning.
    # A position that is still unknown cannot rule out a higher face: refuse.
    if not inclined and len(aligned) > 1 and not wants_largest:
        positions = [_position(f, axis, sign) for _c, f in aligned]
        if any(p is None for p in positions):
            return _fail(
                f"{len(aligned)} faces face {matched_word}{scope_note}, and the topology does not "
                "record where they sit, so the outermost one cannot be told apart; scope it to a "
                "part or pass an @face: pointer",
                [f for _c, f in aligned[:6]], body_names,
            )
        outermost = max(aligned, key=lambda pair: _position(pair[1], axis, sign))[1]
        if (outermost is not best
                and _position(outermost, axis, sign) - _position(best, axis, sign) > _LEVEL_TOLERANCE_MM):
            coordinate = "XYZ"[axis]
            level = [f for (_c, f), pos in zip(aligned, positions)
                     if _position(outermost, axis, sign) - pos <= _LEVEL_TOLERANCE_MM]
            tied = [f for f in level if _area(f) >= max(map(_area, level)) * _AMBIGUOUS_AREA_RATIO]
            outer_hint = (_together_hint(matched_word, tied, pool, body_names, scope_note)
                          or outermost_hint())
            return {
                "status": "ambiguous",
                "face_ids": [],
                "reason": (
                    f"{matched_word}{scope_note} could mean the largest {matched_word}-facing face "
                    f"or the outermost one, and they differ. Say \"largest {matched_word}\", "
                    f"{outer_hint}{part_hint}or pass an @face: pointer"
                ),
                "candidates": [
                    f"largest: {describe_face(best, body_names)}  at {coordinate} = "
                    f"{_position(best, axis, sign) * sign:.4g} mm",
                    f"outermost: {describe_face(outermost, body_names)}  at {coordinate} = "
                    f"{_position(outermost, axis, sign) * sign:.4g} mm",
                ],
            }

    note = ""
    if inclined:
        tilt = math.degrees(math.acos(max(-1.0, min(1.0, component))))
        note = f" (inclined {tilt:.0f}° from {matched_word}; the most {matched_word}-facing surface)"
    elif len(aligned) > 1:
        note = f" (largest of {len(aligned)} candidates)"

    return {
        "status": "ok",
        "face_ids": [str(best["id"])],
        "confidence": "medium" if (inclined or len(aligned) > 1) else "high",
        "reason": f"{matched_word}{scope_note}: " + describe_face(best, body_names) + note,
        "candidates": [],
    }


# ── Loads and supports in engineering words ───────────────────────────────────

#: Standard gravity in the deck's mm-tonne-s units (exact by definition, CGPM 1901).
STANDARD_GRAVITY_MM_S2 = 9806.65

_LOAD_KIND_WORDS = {
    "force": "force", "力": "force",
    "pressure": "pressure", "压力": "pressure", "压强": "pressure",
    "gravity": "gravity", "self_weight": "gravity", "acceleration": "gravity",
    "重力": "gravity", "自重": "gravity", "加速度": "gravity",
    "torque": "torque", "moment": "torque", "扭矩": "torque", "力矩": "torque",
    "remote_force": "remote_force", "远程力": "remote_force",
    "point_force": "point_force", "point_load": "point_force", "concentrated_force": "point_force",
    "集中力": "point_force", "点力": "point_force",
    "bearing": "bearing", "bearing_load": "bearing", "轴承载荷": "bearing", "轴承力": "bearing",
    "mass": "mass", "added_mass": "mass", "point_mass": "mass", "质量": "mass", "附加质量": "mass",
    "heat": "heat", "heat_source": "heat", "热源": "heat", "发热": "heat",
    "convection": "convection", "film": "convection", "cooling": "convection", "对流": "convection", "散热": "convection",
}
#: The key that states each load's size; `point_mm` is the other telling key.
_LOAD_SIZE_KEYS = {
    "force": "force_n", "remote_force": "force_n", "point_force": "force_n", "bearing": "force_n",
    "torque": "torque_n_m", "pressure": "pressure_mpa", "gravity": "acceleration_g",
    "heat": "power_w", "convection": "film_w_m2k", "mass": "mass_kg",
}
_LOAD_UNITS = {"power_w": "W", "film_w_m2k": "W/(m²·K)", "force_n": "N", "torque_n_m": "N·m", "pressure_mpa": "MPa", "acceleration_g": "g"}
_SUPPORT_WORDS = {
    "fixed": "fixed", "clamped": "fixed", "固定": "fixed",
    "sliding": "sliding", "slide": "sliding", "roller": "sliding", "滑动": "sliding",
    "symmetry": "symmetry", "symmetric": "symmetry", "对称": "symmetry",
    "hinge": "hinge", "hinged": "hinge", "pinned": "hinge", "铰链": "hinge", "铰接": "hinge",
}


class SetupSpecError(ValueError):
    """A load or support stated incompletely; `code` is the tool's refusal code."""

    def __init__(self, code: str, message: str, candidates: list[str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.candidates = candidates or []

    def refusal(self) -> dict[str, Any]:
        """The tool response: a question when there is something to choose from."""
        return {"status": "needs_user_input" if self.candidates or self.code.endswith("_surface") else "error",
                "code": self.code, "message": str(self), "candidates": self.candidates}


def _word(value: Any, words: dict[str, str], what: str) -> str:
    kind = words.get(str(value).strip().lower().replace(" ", "_").replace("-", "_"))
    if kind is None:
        raise SetupSpecError(
            "unsupported_type",
            f"{what} {value!r} is not supported. Use one of: {', '.join(dict.fromkeys(words.values()))}.",
        )
    return kind


def load_kind(spec: dict[str, Any], label: str = "load") -> str:
    """Which load an entry is, from its type or else from its keys."""
    if spec.get("type"):
        return _word(spec["type"], _LOAD_KIND_WORDS, f"{label}.type")
    return next(
        (k for key, k in (("torque_n_m", "torque"), ("pressure_mpa", "pressure"), ("acceleration_g", "gravity"),
                          ("mass_kg", "mass"), ("power_w", "heat"), ("film_w_m2k", "convection"), ("point_mm", "remote_force"))
         if key in spec), "force")


def _parse_heat(spec: dict[str, Any], kind: str, label: str) -> dict[str, Any]:
    keys = ("power_w",) if kind == "heat" else ("film_w_m2k", "ambient_c")
    values = [spec.get(key) for key in keys]
    if (spec.keys() - {"type", "at", *keys} or not all(type(v) in (int, float) and math.isfinite(v) for v in values)
            or not values[0] or kind == "convection" and (values[0] < 0 or values[1] < -273.15)):
        raise SetupSpecError("bad_load", {
            "heat": f"{label} is heat: give {{at, power_w}}, the total watts that go into the face(s).",
            "convection": f"{label} is convection: give {{film_w_m2k, ambient_c}} and, for part of the surface only, at. "
                          "Still air takes about 5 to 10 W/(m²·K), a fan 20 to 100."}[kind])
    return {"kind": kind, "at": spec.get("at"), "size": float(values[0]), "direction": None, "point": None,
            **({"ambient_c": float(values[1])} if kind == "convection" else {})}


def _parse_mass(spec: dict[str, Any], label: str) -> dict[str, Any]:
    size, point = spec.get("mass_kg"), spec.get("point_mm")
    numbers = [size, *point] if isinstance(point, (list, tuple)) and len(point) == 3 else []
    if (spec.keys() - {"type", "at", "mass_kg", "point_mm"} or not numbers or size is None or not all(
            type(v) in (int, float) and math.isfinite(v) for v in numbers) or size <= 0):
        raise SetupSpecError(
            "bad_load", f"{label} is a mass: give {{at, mass_kg, point_mm}}, the face(s) that carry the equipment, its mass and "
            "its centre of gravity as [x, y, z] in the model's coordinates (mm).")
    return {"kind": "mass", "at": spec.get("at"), "size": float(size), "direction": None, "point": [float(c) for c in point]}


def check_masses(analysis: str, loads: list[str]) -> None:
    """A mass vibrates in a modal analysis and weighs under gravity. Elsewhere it would do nothing. ``loads`` are kinds."""
    if "mass" in loads and analysis != "modal" and "gravity" not in loads:
        raise SetupSpecError(
            "mass_without_gravity", "A mass acts through its weight. Add {\"type\": \"gravity\"} to load, or use "
            "analysis_type modal for natural frequencies.")


def parse_load(spec: dict[str, Any], label: str = "load") -> dict[str, Any]:
    """One authored load as ``{kind, at, size, direction, point}``.

    ``type`` may be left out: the keys used say which load it is. ``size`` is in
    the authored unit (N, N·m, MPa or g) and ``direction`` a unit vector.
    """
    if (kind := load_kind(spec, label)) in ("heat", "convection"):
        return _parse_heat(spec, kind, label)
    if kind == "mass":
        return _parse_mass(spec, label)
    known = {"type", "at", "direction", "point_mm", *_LOAD_SIZE_KEYS.values()} - {"power_w", "film_w_m2k", "mass_kg"}
    if unknown := sorted(str(key) for key in spec.keys() - known):
        raise SetupSpecError(
            "bad_load", f"{label} has no key {', '.join(unknown)}. Its keys are at, direction, type, force_n (N), "
            "torque_n_m (N·m), pressure_mpa (MPa), acceleration_g and point_mm ([x, y, z] in mm).")
    size_key = _LOAD_SIZE_KEYS[kind]
    foreign = {*_LOAD_SIZE_KEYS.values(), "point_mm"} - {size_key}
    if kind in ("remote_force", "point_force"):
        foreign.discard("point_mm")
    if kind == "gravity":
        foreign.add("at")
    if kind == "pressure":
        foreign.add("direction")
    if extra := sorted(foreign & spec.keys()):
        raise SetupSpecError(
            "bad_load", f"{label} is a {kind} load, which takes no {', '.join(extra)}."
            + (" Gravity acts on the whole part." if "at" in extra else "")
            + (" Pressure acts normal to the face; positive pushes into it." if "direction" in extra else "")
            + " State each load as its own entry.")
    raw = spec.get(size_key, 1.0 if kind == "gravity" else None)
    try:
        size = float("nan") if isinstance(raw, bool) else float(raw)
    except (TypeError, ValueError):
        size = float("nan")
    if not math.isfinite(size):
        raise SetupSpecError("missing_force", {
            "force_n": f"{label}.force_n must be the TOTAL force in newtons (e.g. 500). Other loads: "
                       "torque_n_m, pressure_mpa, or type \"gravity\".",
            "torque_n_m": f"{label}.torque_n_m must be the total torque in N·m (e.g. 25).",
            "pressure_mpa": f"{label}.pressure_mpa must be a pressure in MPa (e.g. 0.5).",
            "acceleration_g": f"{label}.acceleration_g must be a multiple of 9.80665 m/s² (e.g. 1).",
        }[size_key])
    if size == 0.0:
        raise SetupSpecError(
            "zero_force",
            f"{label}.{size_key} is 0 {_LOAD_UNITS[size_key]} — that would solve an unloaded model and report zero stress. "
            "Give the real total.")
    if kind == "torque" and "direction" not in spec:
        raise SetupSpecError(
            "bad_direction", f"{label}.direction must give the axis the torque turns about "
            "(right-hand rule), e.g. \"+X\".")
    direction = None
    if kind != "pressure":
        direction = normalize_direction(spec.get("direction", [0, 0, -1]))
        length = math.hypot(*direction) if direction else 0.0
        if not math.isfinite(length) or length == 0.0:
            if (axis := str(spec.get("direction")).strip().upper()) in ("X", "Y", "Z"):
                raise SetupSpecError(
                    "bad_direction", f"{label}.direction {axis!r} has no sign: give \"+{axis}\" or \"-{axis}\".")
            raise SetupSpecError(
                "bad_direction", f"{label}.direction must be a nonzero vector like [0, 0, -1] or a "
                "word like \"-Z\" / \"down\" / \"向下\".")
        direction = [c / length for c in direction]
    point = None
    if kind in ("remote_force", "point_force"):
        try:
            point = [float(c) for c in spec["point_mm"]]
        except (KeyError, TypeError, ValueError):
            point = []
        if len(point) != 3 or not all(map(math.isfinite, point)):
            raise SetupSpecError(
                "bad_point", f"{label}.point_mm must be where the force acts, as [x, y, z] in the "
                "model's coordinates (mm).")
    return {"kind": kind, "at": spec.get("at"), "size": size, "direction": direction, "point": point}


def parse_supports(fix: Any) -> list[dict[str, Any]]:
    """`fix` as ``[{at, type}]``; plain words (or a list of them) are one fixed support.

    ``{at, axes: "xz"}`` stops the movement along those model axes only.
    ``{at, temperature_c}`` holds the temperature of a face, not its position.
    """
    items = fix if isinstance(fix, list) else [fix]
    if not any(isinstance(item, dict) for item in items):
        return [{"at": fix, "type": "fixed"}]
    supports = []
    for item in items:
        item = item if isinstance(item, dict) else {"at": item}
        if item.get("at") in (None, "", []) or item.keys() - {"at", "type"} not in (
                set(), {"temperature_c"}, {"axes"}):
            raise SetupSpecError(
                "bad_support", "Each support is {at, type}: where it is, in words or @face: pointers, "
                "and fixed, sliding, symmetry or hinge. A face held along some axes is {at, axes: \"xz\"}, one held at a "
                "temperature {at, temperature_c}.")
        if "temperature_c" in item:
            value = item["temperature_c"]
            if item.get("type") not in (None, "temperature"):
                raise SetupSpecError(
                    "bad_support", "One entry holds a face's position or its temperature: give {at, type} and "
                    "{at, temperature_c} separately.")
            if type(value) not in (int, float) or not -273.15 <= value < math.inf:
                raise SetupSpecError("bad_temperature", "temperature_c must be a number of degrees Celsius.")
            supports.append({"at": item["at"], "type": "temperature", "temperature_c": float(value)})
            continue
        if "axes" in item:
            axes = "".join(sorted(set(str(item["axes"]).lower()) - set(" ,")))
            if item.get("type") not in (None, "partial") or not axes or set(axes) - set("xyz"):
                raise SetupSpecError(
                    "bad_support", "axes names the model axes the face cannot move along, such as \"x\" or \"xz\", "
                    "and takes no type.")
            supports.append({"at": item["at"], "type": "fixed"} if axes == "xyz" else
                            {"at": item["at"], "type": "partial", "axes": axes})
            continue
        supports.append({"at": item["at"],
                         "type": _word(item.get("type") or "fixed", _SUPPORT_WORDS, "Support type")})
    return supports


def check_thermal(analysis: str, supports: list[dict[str, Any]], loads: list[str], reference: Any) -> None:
    """Refuse temperatures an analysis would ignore, and a thermal analysis that lacks one. ``loads`` are kinds."""
    heat = [kind for kind in loads if kind in ("heat", "convection")]
    temperatures = [s for s in supports if s["type"] == "temperature"]
    if analysis not in ("thermal", "thermal_structural"):
        if temperatures or heat:
            raise SetupSpecError(
                "temperature_not_used", f"A {analysis} analysis ignores temperatures, heat and convection. Set analysis_type to thermal "
                "(temperature field) or thermal_structural (thermal stress).")
        return
    if not temperatures and "convection" not in heat:
        raise SetupSpecError(
            "missing_temperature", "A thermal analysis needs a place where the heat can leave. Add {at, temperature_c} to "
            "fix, e.g. {\"at\": \"left\", \"temperature_c\": 100}, or {film_w_m2k, ambient_c} to load.")
    if analysis == "thermal":
        if len(temperatures) < len(supports) or len(heat) < len(loads):
            raise SetupSpecError(
                "not_thermal", "A thermal analysis finds temperatures only: give fix as {at, temperature_c} entries and "
                "load as {at, power_w} or {film_w_m2k, ambient_c}. For stress from heat use analysis_type thermal_structural.")
        return
    if len(temperatures) == len(supports):
        raise SetupSpecError(
            "missing_support", "Thermal stress also needs where the part is held: add words or {at, type} to fix.")
    if type(reference) not in (int, float) or not -273.15 <= reference < math.inf:
        raise SetupSpecError(
            "missing_reference_temperature", "Thermal stress depends on the temperature at which the part is free of "
            "stress: give reference_temperature_c, e.g. 20 for a part assembled at room temperature.")


#: Which surfaces can carry each support or load; anything else is not that thing.
_NEEDS_SURFACE = {
    "sliding": ("plane", "cylinder"), "symmetry": ("plane",),
    "hinge": ("cylinder",), "bearing": ("cylinder",),
}


def check_surfaces(topology: dict[str, Any], kind: str, face_ids: list[str]) -> None:
    """Refuse a support or load on a surface that cannot carry it, naming those that can."""
    needed = _NEEDS_SURFACE.get(kind)
    if not needed:
        return
    faces = {str(f["id"]): f for f in _faces(topology)}
    wrong = [f for f in face_ids if not _surface_fields(faces[f]) or faces[f].get("surface_type") not in needed]
    if wrong:
        names = _body_names(topology)
        raise SetupSpecError(
            f"{kind}_surface",
            f"A {kind} {'load' if kind == 'bearing' else 'support'} needs a {' or '.join(needed)} face, "
            "but the words picked: " + "; ".join(describe_face(faces[f], names) for f in wrong) + ".",
            [describe_face(f, names) for f in faces.values()
             if f.get("surface_type") in needed and _surface_fields(f)][:12])


def check_point_on_faces(topology: dict[str, Any], point: list[float], face_ids: list[str], label: str) -> None:
    """Refuse a point force that is clearly beside its faces; the deck measures it exactly."""
    boxes = [f.get("bounding_box") for f in _faces(topology) if str(f["id"]) in face_ids]
    slack = 1e-3 * max((b[i + 3] - b[i] for b in boxes if b for i in range(3)), default=0.0)
    if all(boxes) and not any(all(b[i] - slack <= point[i] <= b[i + 3] + slack for i in range(3)) for b in boxes):
        raise SetupSpecError(
            "bad_point", f"{label}.point_mm {point} is not on the chosen face. A point_force acts on the part's surface; "
            "for a force that acts elsewhere and is carried by the whole face use type remote_force.")


def _surface_fields(face: dict[str, Any]) -> dict[str, Any] | None:
    keys = {"plane": ("normal",), "cylinder": ("axis", "axis_point")}.get(str(face.get("surface_type")), ())
    return {k: face[k] for k in keys} if keys and all(face.get(k) for k in keys) else None


def follow_surface(bc: dict[str, Any], face: dict[str, Any]) -> None:
    """Point a sliding, symmetry or hinge support along `face` as it is now."""
    from aieng.simulation.support_constraints import fixed_axis

    if bc.get("type") == "partial":
        return  # held along the model's axes, wherever the face goes
    surface = _surface_fields(face)
    if surface is None:
        return
    axis = fixed_axis(surface)
    bc.update(surface=surface, dof_start=axis, dof_end=axis, value=0)


def describe_load(load: dict[str, Any]) -> str | None:
    """Size and direction of a stored load that is not a plain force, else None."""
    kind = str(load.get("type"))
    if kind not in _LOAD_SIZE_KEYS or kind == "force":
        return None
    try:
        along = "[" + ", ".join(f"{float(c):.2f}" for c in load.get("direction") or []) + "]"
        if kind == "gravity":
            return (f"gravity {load['acceleration_mm_s2'] / STANDARD_GRAVITY_MM_S2:g} g along {along} "
                    "on the whole part")
        if kind == "torque":
            return f"torque {load['torque_n_m']:g} N·m about {along} (right-hand rule)"
        if kind == "heat":
            return f"heat {load['power_w']:g} W into the part"
        if kind == "mass":
            return f"mass {load['mass_kg']:g} kg with its centre at ({', '.join(f'{float(c):g}' for c in load['point_mm'])}) mm"
        if kind == "convection":
            return (f"convection {load['film_w_m2k']:g} W/(m²·K) to {load['ambient_c']:g} °C"
                    + (" on the whole part, except faces with their own heat entry" if load.get("target") == "EALL" else ""))
        if kind == "pressure":
            return f"pressure {load['pressure_mpa']:g} MPa normal to the face (+ = into it)"
        if kind == "bearing":
            return f"bearing load {load['total_force_n']:g} N along {along}"
        point = ", ".join(f"{float(c):g}" for c in load["point_mm"])
        return f"{kind.replace('_', ' ')} {load['total_force_n']:g} N along {along} at point ({point}) mm"
    except (KeyError, TypeError, ValueError):
        return f"{kind} (magnitude not recorded)"


def load_specs(load: Any) -> list[dict[str, Any]]:
    """`load` as a list of objects: one, or several acting together in one load case."""
    if load in (None, {}):
        return []
    specs = load if isinstance(load, list) else [load]
    if not specs or not all(isinstance(spec, dict) and spec for spec in specs):
        raise SetupSpecError("bad_load", "load must be an object {at, force_n, direction} or a list of them.")
    return specs


def read_case_setup(case: dict[str, Any], topology: dict[str, Any]) -> tuple[dict, list, list]:
    """A recorded load case as (material, fixed faces, [(faces, force vector in N)]).

    Its words are read against the current shape, so a phrase that now means
    another face no longer matches the run.
    """
    from aieng.cae_case_evidence import Unverified

    from .materials_bridge import get_material_details

    def faces_at(words: Any) -> list[str]:
        hit = resolve_face_intent(topology, words)
        if hit["status"] != "ok":
            raise Unverified(f"{words!r} does not pick a clear face on this shape")
        return hit["face_ids"]

    material = case["material"]
    if isinstance(material, str):
        material = get_material_details(material.strip())["properties"]
    fixed: list[str] = []
    for support in parse_supports(case["fix"]):
        if support["type"] != "fixed":
            raise Unverified("only fully fixed supports can be checked")
        fixed += faces_at(support["at"])
    loads = []
    for spec in load_specs(case.get("load")):
        load = parse_load(spec)
        if load["kind"] != "force":
            raise Unverified("only plain forces can be checked")
        loads.append((faces_at(load["at"]), [c * load["size"] for c in load["direction"]]))
    return material, fixed, loads
