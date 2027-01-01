"""Limits of size against published values of ISO 286-1 and ISO 2768-1."""
from __future__ import annotations

import pytest

from app.tolerances import general, iso286, written


@pytest.mark.parametrize(("size", "name", "low", "high"), [
    (30, "H7", 0, 21), (40, "g6", -25, -9), (40, "f7", -50, -25), (40, "p6", 26, 42), (25, "k6", 2, 15), (25, "j6", -4, 9),
    (50, "h11", -160, 0), (60, "s6", 53, 72), (47, "N7", -33, -8), (30, "K7", -15, 6), (30, "P7", -35, -14), (30, "M7", -21, 0),
    (8, "P9", -51, -15), (8, "N9", -36, 0), (10, "JS9", -18, 18), (52, "J7", -12, 18),
    (24, "S6", -44, -31),  # the worked example of ISO 286-1, table 3
    (50, "t6", 54, 70), (50, "u6", 70, 86), (24, "u6", 41, 54), (25, "u6", 48, 61), (30, "T7", -54, -33), (40, "U7", -76, -51),
    (3, "H7", 0, 10), (3.001, "H7", 0, 12), (500, "H7", 0, 63),  # a step includes its upper end
])
def test_iso_286_classes(size, name, low, high) -> None:
    assert iso286(size, name) == pytest.approx((low / 1000, high / 1000))


@pytest.mark.parametrize(("size", "name"), [(30, "zz7"), (30, "H19"), (501, "H7"), (30, "K9"), (0, "H7"), (20, "t6")])
def test_a_class_outside_the_tables_is_not_guessed(size, name) -> None:
    assert iso286(size, name) is None


@pytest.mark.parametrize(("kind", "size", "note", "value"), [
    ("length", 30, "ISO 2768-mK", 0.2), ("length", 30.01, "DIN ISO 2768 mK", 0.3), ("length", 0.5, "ISO 2768-f", 0.05),
    ("edge", 2, "ISO 2768-c", 0.4), ("angle", 5, "ISO 2768-1 m", 1), ("angle", 50, "ISO 2768-v", 2), ("length", 7, "±0.1", 0.1)])
def test_general_tolerances(kind, size, note, value) -> None:
    assert general(kind, size, note) == (-value, value)


@pytest.mark.parametrize(("kind", "size", "note"), [
    ("length", 0.4, "ISO 2768-m"), ("length", 5000, "ISO 2768-m"), ("length", 2, "ISO 2768-v"), ("length", 10, None),
    ("length", 10, "ISO 8015"), ("angle", 10, "±0.1")])
def test_a_size_without_a_general_tolerance_gets_none(kind, size, note) -> None:
    assert general(kind, size, note) is None


@pytest.mark.parametrize(("text", "deviations"), [
    ("±0.02", (-0.02, 0.02)), ("+/-0.02", (-0.02, 0.02)), ("+0.1/-0.05", (-0.05, 0.1)), ("+0.1 0", (0, 0.1)),
    ("-0.05", (-0.05, 0)), ("-0.02/-0.05", (-0.05, -0.02)), ("H7", (0, 0.021))])
def test_a_tolerance_as_written_on_the_drawing(text, deviations) -> None:
    assert written(text, 30) == pytest.approx(deviations)
