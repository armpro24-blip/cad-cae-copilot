"""Check STEP material removal against explicit protected volumes, not wall thickness."""

import argparse
import math

from build123d import import_step


def load_material(path, *, single):
    shape = import_step(path)
    solids = shape.solids()
    if not shape.is_valid or not solids or (single and len(solids) != 1):
        requirement = "one valid solid" if single else "valid protected solids"
        raise ValueError(f"{path}: expected {requirement}")
    if not all(math.isfinite(s.volume) and s.volume > 0 for s in solids):
        raise ValueError(f"{path}: invalid solid volume")
    return solids


def outside_volume(solid, container):
    return sum(abs(piece.volume) for piece in solid.cut(container).solids())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original")
    parser.add_argument("candidate")
    parser.add_argument("protected")
    parser.add_argument("--tol", type=float, default=1e-6,
                        help="absolute volume tolerance in mm^3 (default: %(default)s)")
    args = parser.parse_args()
    tol = args.tol
    if not math.isfinite(tol) or tol < 0:
        parser.error("--tol must be finite and nonnegative")

    try:
        original, = load_material(args.original, single=True)
        candidate, = load_material(args.candidate, single=True)
        # Open pockets and bores share the outer shell; sealed cavities have their own.
        if len(candidate.shells()) != 1:
            raise ValueError("candidate must have one shell (no enclosed voids)")
        protected = load_material(args.protected, single=False)
        before, after = original.volume, candidate.volume
        reduction = before - after
        added = outside_volume(candidate, original)
        lost = sum(outside_volume(s, candidate) for s in protected)
    except Exception as exc:
        parser.exit(1, f"FAIL: {exc}\n")

    print(f"mm^3: original={before:.12g} candidate={after:.12g} "
          f"reduction={reduction:.12g} ({100 * reduction / before:.6g}%) "
          f"added={added:.12g} protected_loss={lost:.12g} tolerance={tol:g}")
    if not (reduction > tol and added <= tol and lost <= tol):
        parser.exit(1, "FAIL: require reduction > tolerance and both added "
                       "and protected loss <= tolerance\n")
    print("PASS")


if __name__ == "__main__":
    main()
