"""Generate the optical station's incoming assembly in the working directory."""

from pathlib import Path

import build123d as b


def assembly() -> b.Compound:
    """Return the as-supplied parts in station coordinates (mm)."""
    blank = b.Pos(80, 0, -3) * b.Box(160, 30, 6)
    port = b.Pos(148, 0.35, -3) * b.Cylinder(3.15, 8)
    boom = (blank - port).solid()
    boom.label = "Boom"

    housing = b.Pos(148, 0, 9) * b.Box(24, 30, 18)
    boss = b.Pos(148, 0, -2) * b.Cylinder(3, 4)
    head = (housing + boss).solid()
    head.label = "OpticalHead"
    return b.Compound(label="OpticalStation", children=[boom, head])


if __name__ == "__main__":
    path = Path("incoming.step")
    if path.exists():
        raise FileExistsError(path)
    if not b.export_step(assembly(), path, timestamp="2026-01-01T00:00:00"):
        raise RuntimeError("STEP export failed")
