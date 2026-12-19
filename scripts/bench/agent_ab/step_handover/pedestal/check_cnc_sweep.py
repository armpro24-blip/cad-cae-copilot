"""Compare the four nominal side-milling envelopes to the pedestal STEP (mm).

This fixture checks a specific construction, not general tool accessibility.
"""
import math
from pathlib import Path

import build123d as b

HERE = Path(__file__).resolve().parent


def main():
    stock = b.import_step(str(HERE / "stock.step"))
    target = b.import_step(str(HERE / "cnc.step"))
    # Offset the center region by the cutter radius in the plane normal to its axis.
    slope = 9 / 82
    radius = 5
    x = 12 + radius * (slope + math.hypot(1, slope))
    centers = b.Plane.XZ * b.Polygon(
        (x, 87), (27, 87), (27, 16), (x + slope * 71, 16), align=None
    )
    sweep = b.extrude(b.offset(centers, radius), amount=22, both=True)
    remaining = stock
    for angle in range(45, 360, 90):
        remaining = remaining - b.Rot(Z=angle) * sweep
    for left, right in ((remaining, target), (target, remaining)):
        residual = sum(abs(s.volume) for s in (left - right).solids())
        if not residual < 1e-6:
            raise ValueError(f"Unmatched volume: {residual} mm^3")
    if not abs(remaining.volume - target.volume) < 1e-5:
        raise ValueError("Volumes disagree after STEP round trip")
    print("Nominal sweep matches the pedestal STEP")


if __name__ == "__main__":
    main()
