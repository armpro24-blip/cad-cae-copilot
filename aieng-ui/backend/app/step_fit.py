"""Nominal static interference for one unchanged STEP comparison input."""

import math
import subprocess
import sys
from pathlib import Path

from .brep_geometry_checks import run_brep_checks
from .process_limits import run_limited


def _validate(path: str, expected: int) -> None:
    # The interference sweep checks transfer and count, not solid validity.
    from .step_check import IFSelect_RetDone, STEPControl_Reader, TopAbs_SOLID, _parts, _properties
    from OCP.TopAbs import TopAbs_VERTEX, TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer

    reader = STEPControl_Reader()
    if reader.ReadFile(path) != IFSelect_RetDone or reader.TransferRoots() != reader.NbRootsForTransfer():
        raise ValueError("Incomplete STEP transfer")
    shape = reader.OneShape()
    solids = _parts(shape, TopAbs_SOLID)
    if len(solids) != expected:
        raise ValueError("STEP solid count mismatch")
    for kind in (TopAbs_FACE, TopAbs_EDGE, TopAbs_VERTEX):
        if TopExp_Explorer(shape, kind, TopAbs_SOLID).More():
            raise ValueError("Geometry outside solids")
    for solid in solids:
        _properties(solid)


def check_step_fit(path: Path, solids: int) -> dict:
    """Check all nominal pairs, numbered from one in this file's STEP explorer order."""
    if type(solids) is not int or solids < 0:
        raise ValueError("Expected a nonnegative STEP solid count")
    pairs = solids * (solids - 1) // 2
    unknown = dict(pairs=pairs, clear=0, overlaps=[], unknown=pairs, notes=[])
    if not solids:
        return {**unknown, "notes": ["No STEP solids to check."]}
    try:
        from .cad_generation import _resource_limits_from_env

        validation = run_limited(
            [sys.executable, "-I", "-c",
             "import sys; sys.path.insert(0, sys.argv[1]); from app.step_fit import _validate; "
             "_validate(sys.argv[2], int(sys.argv[3]))",
             str(Path(__file__).resolve().parents[1]), str(path), str(solids)],
            timeout=120, memory_mb=_resource_limits_from_env(120).max_memory_mb,
            label="STEP validation", stdin=subprocess.DEVNULL, capture_output=True,
        )
        if validation.returncode:
            return {**unknown, "notes": ["Could not verify STEP geometry and solid count."]}
        if not pairs:
            return unknown
        report = run_brep_checks(path, [], {"entities": [{"type": "solid"}] * solids},
                                 assembly_pair_limit="auto")
        if "error" in report:
            return {**unknown, "notes": ["B-Rep interference check failed."]}
        candidates, targets = report["candidates"], report["targets"]
        if type(candidates) is not int or not len(targets) <= candidates <= pairs:
            raise ValueError("Invalid pair coverage")
        clear = pairs - candidates
        overlaps, notes = [], []
        if candidates > len(targets):
            notes.append(f"{candidates - len(targets)} candidate pairs exceeded the check budget.")
        seen, ids = set(), set()
        for target in targets:
            i, j = sorted((target["part_a"], target["part_b"]))
            pair = f"{i + 1} / {j + 1}"
            key = target["id"]
            if not 0 <= i < j < solids or pair in seen or key in ids:
                raise ValueError("Invalid pair reference")
            seen.add(pair)
            ids.add(key)
            result = report["results"].get(key, {})
            volume = result.get("measured")
            if type(volume) in (float, int) and math.isfinite(volume):
                # Status uses unrounded volume; measured is rounded to six places.
                if result.get("status") == "pass" and 0 <= volume <= 1e-6:
                    clear += 1
                    continue
                if result.get("status") == "fail" and volume >= 1e-6:
                    overlaps.append({"pair": pair, "volume_mm3": float(volume)})
                    continue
            notes.append(f"{pair}: interference unresolved.")
        return dict(pairs=pairs, clear=clear, overlaps=overlaps,
                    unknown=pairs - clear - len(overlaps), notes=notes)
    except Exception:
        # Never pass runner diagnostics (including local paths) to the review.
        return {**unknown, "notes": ["STEP validation or interference check unavailable."]}
