"""Check the displacement screen through its CLI."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

HERE = Path(__file__).resolve().parent


def screen(*args):
    return subprocess.run(
        [sys.executable, "-B", HERE / "load_screen.py", *args],
        capture_output=True, text=True, timeout=10,
    )


def test_demo():
    result = screen()
    assert result.returncode == 0, result.stderr
    for name, mesh, reference, scaled in [
        ("lighter", "1.3", "0.644056", "0.6762588"),
        ("copilot", "3", "0.6192", "0.65016"),
    ]:
        prefix = f"{name}.json (mesh {mesh} mm, reference 100 N): "
        assert prefix + f"100 N -> {reference} mm, within 0.65 mm" in result.stdout
        assert prefix + f"105 N -> {scaled} mm, over 0.65 mm" in result.stdout


def test_inclusive_limit():
    result = screen(HERE / "copilot.json", "--loads-n", "50", "--limit-mm", "0.3096")
    assert result.returncode == 0, result.stderr
    assert "50 N -> 0.3096 mm, within 0.3096 mm" in result.stdout


@pytest.mark.parametrize("flag,value", [
    ("--loads-n", "nan"), ("--loads-n", "-1"), ("--limit-mm", "inf"), ("--limit-mm", "0"),
])
def test_bad_request(flag, value):
    result = screen(flag, value)
    assert result.returncode == 2
    assert "positive finite" in result.stderr


@pytest.mark.parametrize("key,value", [
    ("args.fix", "+X"),
    ("args.material.youngs_modulus_mpa", 70000),
    ("args.load.direction", "+Z"),
    ("args.load.force_n", 0),
    ("result.ok", False),
    ("result.solver_execution_performed", False),
    ("result.large_deformation.large", True),
    ("result.setup.resolved.load.total_force_n", 99),
    ("result.setup.resolved.load.direction", [0, 1, 0]),
    ("result.load_case_id", "missing"),
    ("result.metrics.extra", {}),
    ("result.metrics.load_case_001.max_displacement.unit", "m"),
    ("result.metrics.load_case_001.max_displacement.value", True),
    ("result.metrics.load_case_001.max_displacement.value", float("nan")),
])
def test_incompatible_result(tmp_path, key, value):
    data = json.loads((HERE / "lighter.json").read_text(encoding="utf-8"))
    target = data
    *parents, field = key.split(".")
    for parent in parents:
        target = target[parent]
    target[field] = value
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(data), encoding="utf-8")
    result = screen(HERE / "copilot.json", bad)
    assert result.returncode == 2
    assert "bad.json: invalid input" in result.stderr
    assert not result.stdout
