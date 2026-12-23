"""Verify an exported bracket against the expected mounting bore edit."""

import argparse
import json
from math import pi
from pathlib import Path

from build123d import Plane, Solid, Vector

from scripts.bench.agent_ab.step_bore_edit.check import (
    _check_volume,
    _check_wall,
    _difference,
    _load,
)

FIXTURE = Path(__file__).resolve().parents[1] / "step_bore_edit"
CLICK = (-42, -23, 0)
STATES = ("original", "one", "four")


def verify(candidate: Path, state: str) -> None:
    """Check all four through walls and the entire solid in both directions."""
    ref = json.loads((FIXTURE / "reference.json").read_text(encoding="utf-8"))["second"]
    expected = _load(FIXTURE / "second/source.step")
    actual = _load(candidate)
    _check_volume("source", expected.volume, ref["volume"])
    direction = Vector(ref["direction_global"])
    depth = ref["thickness"]
    targets = {"original": [], "one": [list(CLICK)], "four": ref["centers_global"]}[state]
    tools = []
    for point in ref["centers_global"]:
        center = Vector(point)
        diameter = ref["diameter"]
        if point in targets:
            diameter = 8
            plane = Plane(origin=center - direction, z_dir=direction)
            tools.append(Solid.make_cylinder(diameter / 2, depth + 2, plane))
        _check_wall(actual, center, direction, depth, diameter)

    if tools:
        expected = expected.cut(*tools)
        if not expected.is_valid or len(expected.solids()) != 1:
            raise ValueError("invalid reference cut")
    removed = len(targets) * pi * (8**2 - ref["diameter"]**2) * depth / 4
    _check_volume("removed", ref["volume"] - actual.volume, removed)
    _check_volume("missing", _difference(expected, actual))
    _check_volume("extra", _difference(actual, expected))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", choices=STATES)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    try:
        verify(args.candidate, args.state)
    except Exception as error:
        parser.exit(1, f"FAIL: {error}\n")
    print(f"PASS: {args.state}")
