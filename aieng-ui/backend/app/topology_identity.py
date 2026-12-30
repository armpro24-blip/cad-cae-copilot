"""Stable face identity across CAD rebuilds.

Face ids are assigned by enumeration order (``face_001``, ``face_002``, …).
Measured behaviour of that scheme under the three kinds of edit:

- rebuild with identical geometry: ids stable (6/6 on the reference beam)
- dimensional edit:                ids stable (6/6)
- **topology-changing edit** (e.g. cutting a hole in the same body): OCCT
  re-enumerates and the ids are silently SHUFFLED — measured on the beam,
  ``face_002`` (the +X load face) came back denoting the −Y side face.

A CAE load bound to ``face_002`` would then be applied to the wrong face. The
character re-verification from PR #475 *refuses* that run (normal mismatch),
which is safe but still loses the binding. This module preserves the identity
instead: when new topology is about to be persisted, previously-known faces are
re-identified and keep their ids; only genuinely new faces get new ids.

Matching is deliberately conservative, in two tiers:

1. **exact** — same surface type, same rounded normal/axis, same rounded
   bounding box, same rounded area. Re-identifies untouched faces (the common
   case: an appended part leaves every existing face byte-identical).
2. **character** — same surface type and same orientation (normal/axis), when
   that combination is UNIQUE among the unmatched faces on both sides.
   Re-identifies faces that an edit legitimately moved or resized (a thickness
   change resizes the end faces; a through-hole pierces a face and shrinks its
   area) without ever guessing between lookalikes.

Anything ambiguous or unmatched gets a fresh id, and **retired ids are never
reused** while the previous topology or a stored analysis setup still names them
— a stale binding to a removed face must fail honestly, not silently hit whatever
new face inherited the number. The previous topology alone does not suffice: undo
restores older geometry but keeps the setup, which can name faces of the undone edit.

Solids are numbered by enumeration too: the first edit of an imported three-part
assembly listed the assembly as ``body_001`` and moved every part up by one, and
loads bound to a part were refused. A solid keeps its id when it and one earlier
solid share re-identified faces only with each other. An edit that moves every face,
such as a thicker centred plate, leaves no such face: then a name that one solid had
before and one has now decides. Merged and split solids get fresh ids.

Edges are NOT stabilized (nothing binds to edges today); their references are
remapped so they keep pointing at the right faces and solids.
"""
from __future__ import annotations

import re
import zipfile
from collections import Counter
from collections.abc import Collection
from typing import Any

__all__ = ["referenced_face_ids", "stabilize_topology_face_ids"]

_FACE_ID_RE = re.compile(r"^face_(\d+)$")
_BODY_ID_RE = re.compile(r"^body_(\d+)$")


def _faces(topology: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        e for e in (topology.get("entities") or [])
        if isinstance(e, dict) and e.get("type") == "face" and e.get("id")
    ]


def _rounded(value: Any, digits: int) -> Any:
    if isinstance(value, (int, float)):
        return round(float(value), digits)
    if isinstance(value, list):
        return tuple(_rounded(v, digits) for v in value)
    return None


def _orientation(face: dict[str, Any], digits: int) -> Any:
    """The direction a face points: plane normal, or cylinder/cone axis."""
    normal = face.get("normal")
    if isinstance(normal, list):
        return _rounded(normal, digits)
    axis = face.get("axis")
    if isinstance(axis, dict):
        axis = axis.get("direction")
    if not isinstance(axis, list):
        return None
    direction = _rounded(axis, digits)
    if face.get("surface_type") == "cylinder" and None not in direction:
        # A cylinder's axis has no sense: recutting a bore can reverse it.
        return max(direction, tuple(-v for v in direction))
    return direction


def _exact_key(face: dict[str, Any]) -> tuple | None:
    bbox = face.get("bounding_box")
    if not isinstance(bbox, list) or len(bbox) != 6:
        return None
    return (
        str(face.get("surface_type") or ""),
        _orientation(face, 6),
        _rounded(bbox, 4),
        # An import records the full area and a rebuild four digits. Rounding both to
        # four first keeps 628.31853 and 628.3185 equal.
        _rounded(_rounded(face.get("area"), 4), 3),
    )


def same_shape_and_names(previous: dict[str, Any], new: dict[str, Any]) -> bool:
    """Whether every face kept its type, place and area, and every named solid its name."""
    def content(topology: dict[str, Any]) -> tuple:
        # An import may record no direction for a curved face; a rebuild does.
        faces = Counter(key and (key[0], *key[2:]) for key in map(_exact_key, _faces(topology)))
        solids = Counter(str(e.get("name") or "") for e in topology.get("entities") or [] if e.get("type") == "solid")
        return faces, solids

    faces, solids = content(previous)
    new_faces, new_solids = content(new)
    # An import leaves its solids unnamed; the first rebuild names them.
    return bool(faces) and None not in faces and faces == new_faces and (not any(solids) or solids == new_solids)


def _place_key(face: dict[str, Any]) -> tuple | None:
    """The exact key without the direction, for a curved face."""
    key = _exact_key(face)
    return None if key is None or key[0] in ("plane", "cylinder") else (key[0], *key[2:])


def _outline_key(face: dict[str, Any]) -> tuple | None:
    """The exact key without the area: a hole or a boss in a face leaves the rest."""
    key = _exact_key(face)
    return None if key is None or key[1] is None else key[:3]


def _character_key(face: dict[str, Any]) -> tuple | None:
    orientation = _orientation(face, 3)
    if orientation is None:
        return None
    return (str(face.get("surface_type") or ""), orientation)


def _unique_matches(
    old_faces: list[dict[str, Any]],
    new_faces: list[dict[str, Any]],
    key_fn,
) -> dict[str, str]:
    """new_id -> old_id for keys that appear EXACTLY once on each side."""
    old_by_key: dict[tuple, list[str]] = {}
    for f in old_faces:
        k = key_fn(f)
        if k is not None:
            old_by_key.setdefault(k, []).append(str(f["id"]))
    new_by_key: dict[tuple, list[str]] = {}
    for f in new_faces:
        k = key_fn(f)
        if k is not None:
            new_by_key.setdefault(k, []).append(str(f["id"]))
    out: dict[str, str] = {}
    for k, old_ids in old_by_key.items():
        new_ids = new_by_key.get(k)
        if new_ids and len(old_ids) == 1 and len(new_ids) == 1:
            out[new_ids[0]] = old_ids[0]
    return out


def _max_index(ids: Collection[str], pattern: re.Pattern[str] = _FACE_ID_RE) -> int:
    return max((int(m.group(1)) for one in ids if (m := pattern.match(one))), default=0)


def _replace_ids(value: Any, remap: dict[str, str]) -> Any:
    """``value`` with every string that is one of the ids replaced."""
    if isinstance(value, dict):
        return {key: _replace_ids(item, remap) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_ids(item, remap) for item in value]
    return remap.get(value, value) if isinstance(value, str) else value


def _solids_by_unique_name(topology: dict[str, Any]) -> dict[str, str]:
    solids = [e for e in topology.get("entities") or []
              if isinstance(e, dict) and e.get("type") == "solid" and e.get("id") and e.get("name")]
    count = Counter(str(e["name"]) for e in solids)
    return {str(e["name"]): str(e["id"]) for e in solids if count[str(e["name"])] == 1}


def _stabilize_solid_ids(
    previous: dict[str, Any], new: dict[str, Any], feature_graph: dict[str, Any] | None,
    match: dict[str, str], certain: Collection[str], report: dict[str, Any],
) -> None:
    """Give each solid of ``new`` its earlier id where the matched faces prove it is the same one.

    ``match`` maps the ids that faces had in ``new`` before this write to their earlier ids.
    Matches that are not ``certain`` (same direction, another place) count only for solids
    without a certain one: a removed part's face can resemble a changed face of another part.
    ``report`` gets ``renamed_solids`` and ``merged_solids`` ({id: earlier ids}).
    A part that was and still is one solid keeps its id. Topologies whose faces do not record
    their solid are left as they are.
    """
    if not all(f.get("body_id") for f in _faces(previous) + _faces(new)):
        return

    def solids(topology: dict[str, Any]) -> list[str]:
        return [str(e["id"]) for e in topology.get("entities") or []
                if isinstance(e, dict) and e.get("type") == "solid" and e.get("id")]

    owner = {str(f["id"]): str(f.get("body_id")) for f in _faces(previous)}
    ties = [(str(f["id"]) in certain, str(f["body_id"]), owner[match[str(f["id"])]])
            for f in _faces(new) if str(f["id"]) in match]
    pairs = {(a, b) for sure, a, b in ties if sure}
    settled = {a for a, _ in pairs}, {b for _, b in pairs}
    merged = {a: sorted(b for x, b in pairs if x == a) for a in settled[0]}
    earlier_names, names = _solids_by_unique_name(previous), _solids_by_unique_name(new)
    named = {(names[n], earlier_names[n]) for n in names.keys() & earlier_names.keys()
             if names[n] not in settled[0] and earlier_names[n] not in settled[1]}
    pairs |= named
    settled = {a for a, _ in pairs}, {b for _, b in pairs}
    pairs |= {(a, b) for _, a, b in ties if a not in settled[0] and b not in settled[1]}
    now, before = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    same = {a: b for a, b in pairs if now[a] == before[b] == 1}
    old_solids, new_solids = solids(previous), solids(new)
    if len(old_solids) == len(new_solids) == 1:
        same = {new_solids[0]: old_solids[0]}
    known = set(old_solids)
    next_index = _max_index(known.union(new_solids), _BODY_ID_RE) + 1
    remap: dict[str, str] = {}
    for solid in new_solids:
        if solid in same:
            remap[solid] = same[solid]
        elif solid in known:
            remap[solid] = f"body_{next_index:03d}"
            next_index += 1
    remap = {a: b for a, b in remap.items() if a != b}
    if remap:
        for entity in new["entities"]:
            if isinstance(entity, dict):
                key = "id" if entity.get("type") == "solid" else "body_id"
                if entity.get(key) in remap:
                    entity[key] = remap[entity[key]]
        if isinstance(feature_graph, dict):
            # A named part's feature id carries its solid's id.
            feature_graph.update(_replace_ids(
                feature_graph, {**remap, **{f"feat_{a}": f"feat_{b}" for a, b in remap.items()}}))
        report["renamed_solids"] = remap
    if merged := {remap.get(a, a): earlier for a, earlier in merged.items() if len(earlier) > 1}:
        report["merged_solids"] = merged


def trace_joined_solids(previous: dict[str, Any] | None, new: dict[str, Any]) -> None:
    """Give each part in ``joined_from`` the id it had, and carry earlier joins along.

    A solid that keeps its id keeps its record too, until a cut could have taken the
    joined part out again.
    """
    def solids(topology: dict[str, Any]) -> list[dict[str, Any]]:
        return [e for e in topology.get("entities") or [] if e.get("type") == "solid" and not e.get("assembly")]

    earlier = solids(previous or {})
    for solid in solids(new):
        joined: list[dict[str, Any]] = []
        for part in solid.pop("joined_from", []):
            for old in earlier:
                if _same_extent(old, part):  # An unnamed part reads back under its assembly's name.
                    joined += [{"id": old["id"], "name": old.get("name"), "volume": part["volume"]},
                               *(old.get("joined_from") or [])]
        if not joined:
            same = next((old for old in earlier if old["id"] == solid["id"]), {})
            lost = (same.get("volume") or 0) - (solid.get("volume") or 0)
            joined = [part for part in same.get("joined_from") or [] if lost < 0.5 * part["volume"]]
        if joined:
            solid["joined_from"] = joined


def _same_extent(solid: dict[str, Any], part: dict[str, Any]) -> bool:
    return (abs((solid.get("volume") or 0) - part["volume"]) <= 1e-4 * part["volume"]
            and all(abs(a - b) <= 1e-3 for a, b in zip(solid["bounding_box"], part["bounding_box"])))


def referenced_face_ids(package: zipfile.ZipFile) -> set[str]:
    """Face ids the stored analysis and assembly setup names, live or not."""
    return {
        match.decode()
        for name in package.namelist()
        if name.startswith(("simulation/", "assembly/")) and name.endswith((".json", ".yaml"))
        for match in re.findall(rb"\bface_\d+\b", package.read(name))
    }


def stabilize_topology_face_ids(
    previous_topology: dict[str, Any] | None,
    new_topology: dict[str, Any],
    feature_graph: dict[str, Any] | None = None,
    referenced_ids: Collection[str] = (),
) -> dict[str, Any]:
    """Re-identify previously-known faces in ``new_topology`` and keep their ids.

    MUTATES ``new_topology`` (and ``feature_graph`` if given) IN PLACE, so the
    caller's in-memory objects stay identical to what gets persisted — the
    response an agent reads and the package on disk must never disagree about
    what ``face_002`` means. No unmatched face takes one of ``referenced_ids``.

    Returns a report::

        {applied, preserved, renamed: {before: after}, renamed_solids, merged_solids, fresh_ids, retired_ids,
         ambiguous_unmatched_new}
    """
    report: dict[str, Any] = {
        "applied": False,
        "preserved": 0,
        "renamed": {},
        "fresh_ids": [],
        "retired_ids": [],
    }
    if not isinstance(previous_topology, dict) or not isinstance(new_topology, dict):
        return report
    old_faces = _faces(previous_topology)
    new_faces = _faces(new_topology)
    if not old_faces or not new_faces:
        return report

    # Tier 1: exact geometric identity.
    match = _unique_matches(old_faces, new_faces, _exact_key)

    # An import records no direction for a cone, torus, sphere or free-form face; a
    # rebuild does. A face that differs only by the missing direction is the same one.
    directed = {str(f["id"]) for f in old_faces if _orientation(f, 6) is not None}
    matched_old = set(match.values())
    match.update({
        new: old for new, old in _unique_matches(
            [f for f in old_faces if str(f["id"]) not in matched_old],
            [f for f in new_faces if str(f["id"]) not in match], _place_key).items()
        if old not in directed
    })
    matched_old = set(match.values())
    match.update(_unique_matches(
        [f for f in old_faces if str(f["id"]) not in matched_old],
        [f for f in new_faces if str(f["id"]) not in match], _outline_key))

    certain = set(match)

    # Tier 2: unique character among what is still unmatched on BOTH sides.
    matched_old = set(match.values())
    rest_old = [f for f in old_faces if str(f["id"]) not in matched_old]
    rest_new = [f for f in new_faces if str(f["id"]) not in match]
    match.update(_unique_matches(rest_old, rest_new, _character_key))

    # Assign fresh ids to unmatched new faces — beyond every id still named, so a
    # retired id can never be silently inherited by a different face.
    known_ids = {str(o["id"]) for o in old_faces}.union(referenced_ids)
    next_index = _max_index(known_ids.union(str(f["id"]) for f in new_faces)) + 1
    remap: dict[str, str] = {}
    for f in new_faces:
        nid = str(f["id"])
        if nid in match:
            remap[nid] = match[nid]
        else:
            if nid in known_ids:
                # This number belongs to some earlier face we could NOT
                # re-identify with this one — do not let it keep the number.
                remap[nid] = f"face_{next_index:03d}"
                next_index += 1
            else:
                remap[nid] = nid  # brand-new number, no history to collide with

    _stabilize_solid_ids(previous_topology, new_topology, feature_graph, match, certain, report)

    if all(k == v for k, v in remap.items()):
        # Enumeration already agrees with history (identical rebuild, pure
        # dimensional edit, or an append that only added faces). Nothing to do.
        report["preserved"] = len(match)
        return report

    # Apply in place: face ids, edge adjacency, feature_graph face refs.
    for e in new_topology.get("entities") or []:
        if not isinstance(e, dict):
            continue
        if e.get("type") == "face" and str(e.get("id")) in remap:
            e["id"] = remap[str(e["id"])]
        if e.get("type") == "edge":
            faces_list = e.get("faces")
            if isinstance(faces_list, list):
                e["faces"] = [remap.get(str(fid), fid) for fid in faces_list]
    if isinstance(feature_graph, dict):
        for feat in feature_graph.get("features") or []:
            if not isinstance(feat, dict):
                continue
            geo = feat.get("geometry_refs")
            if isinstance(geo, dict) and isinstance(geo.get("faces"), list):
                geo["faces"] = [remap.get(str(fid), fid) for fid in geo["faces"]]

    old_all = {str(f["id"]) for f in old_faces}
    surviving = set(match.values())
    report.update(
        applied=True,
        preserved=len(match),
        renamed={n: o for n, o in remap.items() if n != o},
        # New relative to the PREVIOUS topology — whether or not the id happened
        # to need renaming (a brand-new face keeping its fresh number is still new).
        fresh_ids=sorted(v for v in remap.values() if v not in old_all),
        retired_ids=sorted(old_all - surviving),
    )
    return report