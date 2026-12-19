"""Exercise the removal checker CLI on real STEP solids."""

from pathlib import Path
import subprocess
import sys

import pytest
from build123d import Box, Pos, export_step, import_step

HERE = Path(__file__).resolve().parent
STOCK = HERE.parent / "t8.step"


def check(candidate):
    return subprocess.run(
        [sys.executable, HERE / "check_removal.py", STOCK, candidate, HERE / "protected.step"],
        capture_output=True, text=True, timeout=60,
    )


@pytest.mark.parametrize("z", [pytest.param(4, id="sealed"), pytest.param(8, id="open")])
def test_pocket_in_bored_stock(tmp_path, z):
    # Stock spans z=0..8; only the second cut breaks through the top face.
    candidate = tmp_path / "pocket.step"
    export_step(import_step(STOCK) - Pos(30, 20, z) * Box(10, 10, 4), candidate)
    result = check(candidate)
    if z == 4:
        assert result.returncode == 1, result.stdout
        assert "enclosed void" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert "PASS" in result.stdout


@pytest.mark.parametrize("name", ["copilot.step", "native.step"])
def test_open_sections(name):
    result = check(HERE / name)
    assert result.returncode == 0, result.stderr
    assert "PASS" in result.stdout


def test_thinner_plate_loses_protected_material():
    result = check(HERE.parent / "t7.step")
    assert result.returncode == 1
    assert "protected_loss=541.37" in result.stdout
    assert "protected loss" in result.stderr
