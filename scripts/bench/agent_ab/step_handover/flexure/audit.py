"""Cross-check peak stress and regional coverage from CalculiX stress tensors."""
from io import StringIO
import json
from pathlib import Path

import numpy as np


def main():
    """Run beside result.json and 0.dat after run.py."""
    result = json.loads(Path("result.json").read_text())
    evidence = result["evidence"]
    for i, level in enumerate(evidence.get("levels", [evidence])):
        if "stress" in level:
            print("Level", i)
            _check(Path(f"{i}.dat").read_text(), result, level)


def _check(data, result, level):

    def field(name):
        block = data.split(name)[1].split("\n", 1)[1].strip().split("\n\n")[0]
        return np.loadtxt(StringIO(block))

    points = field("global coordinates (")
    tensors = field("stresses (")
    np.testing.assert_array_equal(points[:, :2], tensors[:, :2])
    xyz = points[:, 2:]
    a, b, c, d, e, f = tensors[:, 2:].T
    stress = np.sqrt(((a-b)**2 + (b-c)**2 + (a-c)**2)/2 + 3*(d*d + e*e + f*f))
    eligible = xyz[:, 2] >= 8
    peak = stress[eligible].max()
    np.testing.assert_allclose(peak, level["stress"]["sampled_max"])
    for lo, hi in [(79.3, 90.7), (30, 60), (16, 24)]:
        band = stress[(lo < xyz[:, 2]) & (xyz[:, 2] < hi)]
        print(lo, hi, "mm:", (band > 150).sum(), "/", band.size, "above limit",
              "range MPa:", band.min(), band.max())
    if "local_rules" not in result:
        return
    rules = result["local_rules"]
    active = eligible & (stress >= peak * rules["competitor_fraction"])
    missed = active.copy()
    for site in level["hotspots"]:
        centers = site.get("ball_centers_mm", [site["center_mm"]])
        distance = np.minimum.reduce([np.linalg.norm(xyz - c, axis=1) for c in centers])
        inside = eligible & (distance <= rules["core_radius_mm"])
        assert inside.sum() == site["ips"]
        np.testing.assert_allclose(stress[inside].max(), site["peak_mpa"])
        missed &= ~inside
    assert level["competitors_covered"] == (not missed.any())
    if missed.any():
        report = level["uncovered_competitors"]
        assert missed.sum() == report["ips"] and active.sum() == report["total_competitor_ips"]
        np.testing.assert_allclose(stress[missed].max(), report["peak_mpa"])
    print("Missed / competing:", missed.sum(), active.sum())


if __name__ == "__main__":
    main()
