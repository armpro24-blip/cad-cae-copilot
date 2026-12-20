"""Roller bank: dimensions in 0.01 mm, exported in mm."""
import math
from itertools import combinations

import cadquery as cq

# Design declarations, not inference from arbitrary semantic labels.
# Rank 1 selects the second distinct outward planar level from that end.
HEAD_UNDERSIDE = "min_z:1"
UPPER_SHOULDER = "max_z:1"


def generate(step, *, liner_k_radius=803, k_offset=14, l_head=4990, l_tail=35,
             k_top=4192, m_top=4212, s_shoulder=4394):
    """Write STEP and return requests, analytical verdicts and pair volumes."""
    # A station is a radial cell. All moving envelopes are strictly disjoint
    # across cells, strictly inside the decks and never reach another hole.
    sites = [(-5400, 0), (-1800, 0), (1800, 0), (5400, 0)] + [
        (x, y) for x in (-6900, 6900) for y in (-2100, 2100)
    ]
    holes = [425] * 4 + [315] * 4
    decks = {"Frame_A": (0, 600), "Frame_B": (4400, 5000)}
    parts = {}
    checks = []
    answers = {}

    def check(kind, a, b, limit, value, **features):
        code = f"C{len(checks)+1:02d}"
        target = dict(id=code, part_a=a, part_b=b, kind=kind, **features)
        if kind == "clearance_within":
            target["min_clearance_mm"] = limit / 100
            passed = value >= limit
        else:
            target["tolerance_mm"] = limit / 100
            passed = value <= limit
        checks.append(target)
        answers[code] = passed, value / 100

    for i, tag in enumerate("JKLM"):
        pin, sleeve, sheave, low, high = [
            s + "_" + tag for s in ("Axle", "Liner", "Drum", "RingA", "RingB")
        ]
        dx = [0, k_offset, 0, -6][i]
        tail = [0, 0, l_tail, -4][i]
        head = [5000, 5000, l_head, 5000][i]
        bore = [420, 425, 415, 420][i]
        outer = [800, liner_k_radius, 798, 800][i]
        top = [4200, k_top, 4200, m_top][i]
        parts[pin] = i, dx, [(tail, head, 0, 400), (head, 5350, 0, 700)]
        parts[sleeve] = i, 0, [(800, top, bore, outer)]
        parts[sheave] = i, 0, [(800, 1150, 800, 1600), (1150, 3850, 800, 1350), (3850, top, 800, 1600)]
        parts[low] = i, 0, [(600, 800, 500, 1100)]
        parts[high] = i, 0, [(4200, 4400, 500, 1100)]
        check("coaxial_within", pin, sleeve, 8, abs(dx))
        check("clearance_within", pin, sleeve, 12, bore - 400 - abs(dx))
        check("faces_flush_within", pin, "Frame_A", 5, abs(tail), face_a="min_z", face_b="min_z")
        check(
            "faces_flush_within",
            pin,
            "Frame_B",
            2,
            abs(head - 5000),
            face_a=HEAD_UNDERSIDE,
            face_b="max_z",
        )
        check("faces_flush_within", sheave, high, 2, abs(top - 4200), face_a="max_z", face_b="min_z")

    for i, tag in enumerate("PQRS", 4):
        name = "Pillar_" + tag
        z = [4400, 4400, 4400, s_shoulder][i - 4]
        parts[name] = i, 0, [(150, 600, 0, 300), (600, z, 0, 600), (z, 4850, 0, 300)]
        check("faces_flush_within", name, "Frame_B", 2, 4400 - z, face_a=UPPER_SHOULDER, face_b="min_z")

    # Analytic truth: radial intersections of coaxial annuli, including
    # offset solid shafts strictly nested in holes or covering them fully.
    def profile(name, i):
        if name in decks:
            return 0, [(*decks[name], holes[i], 10000)]
        return parts[name][1:]

    def compare(a, b):
        ids = {parts[n][0] for n in (a, b) if n in parts}
        if len(ids) != 1:
            return 0
        (i,) = ids
        x, A = profile(a, i)
        y, B = profile(b, i)
        d = abs(x - y)
        vol = 0
        for l, h, r, R in A:
            for m, k, s, S in B:
                length = min(h, k) - max(l, m)
                if length < 0:
                    continue
                if d:
                    if x:
                        assert r == 0 and R + d < S and (R + d < s or R - d > s)
                    else:
                        assert s == 0 and S + d < R and (S + d < r or S - d > r)
                inner, outer = max(r, s), min(R, S)
                if inner <= outer:
                    vol += length * (outer**2 - inner**2)
        return vol

    for i, dx, p in parts.values():
        x, y = sites[i]
        R = abs(dx) + max(q[-1] for q in p)
        assert abs(x) + R < 8000 and abs(y) + R < 3000
        for j, (u, v) in enumerate(sites):
            if i != j:
                other = max(
                    abs(delta) + max(q[-1] for q in prof)
                    for idx, delta, prof in parts.values()
                    if idx == j
                )
                assert (x - u) ** 2 + (y - v) ** 2 > (R + other) ** 2
    pairs = {}
    for a, b in combinations([*decks, *parts], 2):
        v = compare(a, b)
        pairs[tuple(sorted((a, b)))] = v * math.pi / 1_000_000

    def cylinder(x, y, l, h, r):
        return cq.Solid.makeCylinder(r / 100, (h - l) / 100, (x / 100, y / 100, l / 100))

    assembly = cq.Assembly(name="GuideBank")
    for name, (l, h) in decks.items():
        shape = cq.Solid.makeBox(160, 60, (h - l) / 100, (-80, -30, l / 100))
        for (x, y), r in zip(sites, holes):
            shape = shape.cut(cylinder(x, y, l - 100, h + 100, r))
        assembly.add(shape.Solids()[0], name=name)
    for name, (i, dx, p) in parts.items():
        x, y = sites[i]
        rings = []
        for l, h, r, R in p:
            ring = cylinder(x + dx, y, l, h, R)
            if r:
                ring = ring.cut(cylinder(x + dx, y, l - 100, h + 100, r))
            rings.append(ring)
        shape = rings[0]
        for ring in rings[1:]:
            shape = shape.fuse(ring)
        shape = shape.clean()
        assert len(shape.Solids()) == 1 and shape.isValid()
        assembly.add(shape.Solids()[0], name=name)
    assembly.export(str(step))
    solids = cq.importers.importStep(str(step)).solids().vals()
    assert len(solids) == 26 and all(s.isValid() for s in solids)
    assert len(pairs) == 325 and len(answers) == len(checks) == 24
    return checks, answers, pairs
