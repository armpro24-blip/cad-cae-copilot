"""Generate the reference and the three protected volumes in the working directory."""
from math import isclose
from pathlib import Path

import build123d as b


def block(x, z, width, height):
    return b.Pos(x, 0, z) * b.Box(width, 24, height, align=(b.Align.MIN,) * 3)


if __name__ == "__main__":
    pad = block(48, 48, 24, 5)
    stock = block(0, 28, 120, 20) + pad
    protected = [pad]
    for x in (0, 104):
        stock += block(x, 0, 16, 28)
        protected.append(block(x, 0, 16, 6))
    for file, part, count, volume in [
        ("stock.step", stock, 1, 81984),
        ("protected.step", b.Compound(children=protected), 3, 7488),
    ]:
        if Path(file).exists():
            raise FileExistsError(file)
        b.export_step(part, file)
        check = b.import_step(file)
        if not (check.is_valid and len(check.solids()) == count and isclose(check.volume, volume)):
            raise ValueError(f"STEP verification failed: {file}")
        print(file, count, "solids,", volume, "mm^3")
