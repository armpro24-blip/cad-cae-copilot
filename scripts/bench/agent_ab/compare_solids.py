"""Compare two STEP solids in their original coordinates."""

import argparse
from pathlib import Path

from .step_bore_edit.check import VOLUME_TOL, _difference, _load


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    try:
        reference = _load(args.reference)
        candidate = _load(args.candidate)
        missing = _difference(reference, candidate)
        extra = _difference(candidate, reference)
    except Exception as error:
        parser.exit(1, f"FAIL: {error}\n")

    print(f"missing: {missing:.9g} mm^3, extra: {extra:.9g} mm^3")
    if not (missing <= VOLUME_TOL and extra <= VOLUME_TOL):
        parser.exit(1, f"FAIL: tolerance is {VOLUME_TOL:g} mm^3 per direction\n")
