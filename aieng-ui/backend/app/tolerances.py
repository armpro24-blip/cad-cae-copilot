"""Limits of size: ISO 2768-1 general tolerances and ISO 286 fits up to 500 mm.

The ISO 286 numbers were read from tables 1 to 3 of ISO 286-1:1988 (as IS 919-1). A class outside
them gives None, never a guess.
"""
from __future__ import annotations

import math
import re
from bisect import bisect_left

_STEPS = (3, 6, 10, 18, 30, 50, 80, 120, 180, 250, 315, 400, 500)
_FINE = (3, 6, 10, 18, 30, 40, 50, 65, 80, 100, 120, 140, 160, 180, 200, 225, 250, 280, 315, 355, 400, 450, 500)
_FINEST = tuple(sorted((24, *_FINE)))
# Micrometres, one value per step.
_IT = {
    4: (3, 4, 4, 5, 6, 7, 8, 10, 12, 14, 16, 18, 20), 5: (4, 5, 6, 8, 9, 11, 13, 15, 18, 20, 23, 25, 27),
    6: (6, 8, 9, 11, 13, 16, 19, 22, 25, 29, 32, 36, 40), 7: (10, 12, 15, 18, 21, 25, 30, 35, 40, 46, 52, 57, 63),
    8: (14, 18, 22, 27, 33, 39, 46, 54, 63, 72, 81, 89, 97), 9: (25, 30, 36, 43, 52, 62, 74, 87, 100, 115, 130, 140, 155),
    10: (40, 48, 58, 70, 84, 100, 120, 140, 160, 185, 210, 230, 250),
    11: (60, 75, 90, 110, 130, 160, 190, 220, 250, 290, 320, 360, 400),
    12: (100, 120, 150, 180, 210, 250, 300, 350, 400, 460, 520, 570, 630),
    13: (140, 180, 220, 270, 330, 390, 460, 540, 630, 720, 810, 890, 970),
}
_BELOW = {  # upper deviation of a shaft; a hole has the same above zero
    "c": (60, 70, 80, 95, 110, 120, 130, 140, 150, 170, 180, 200, 210, 230, 240, 260, 280, 300, 330, 360, 400, 440, 480),
    "d": (20, 30, 40, 50, 65, 80, 100, 120, 145, 170, 190, 210, 230),
    "e": (14, 20, 25, 32, 40, 50, 60, 72, 85, 100, 110, 125, 135),
    "f": (6, 10, 13, 16, 20, 25, 30, 36, 43, 50, 56, 62, 68), "g": (2, 4, 5, 6, 7, 9, 10, 12, 14, 15, 17, 18, 20),
    "h": (0,) * 13,
}
_ABOVE = {  # lower deviation of a shaft
    "k": (0, 1, 1, 1, 2, 2, 2, 3, 3, 4, 4, 4, 5), "m": (2, 4, 6, 7, 8, 9, 11, 13, 15, 17, 20, 21, 23),
    "n": (4, 8, 10, 12, 15, 17, 20, 23, 27, 31, 34, 37, 40), "p": (6, 12, 15, 18, 22, 26, 32, 37, 43, 50, 56, 62, 68),
    "r": (10, 15, 19, 23, 28, 34, 34, 41, 43, 51, 54, 63, 65, 68, 77, 80, 84, 94, 98, 108, 114, 126, 132),
    "s": (14, 19, 23, 28, 35, 43, 43, 53, 59, 71, 79, 92, 100, 108, 122, 130, 140, 158, 170, 190, 208, 232, 252),
    # With a further step at 24; t starts there.
    "t": (None,) * 5 + (41, 48, 54, 66, 75, 91, 104, 122, 134, 146, 166, 180, 196, 218, 240, 268, 294, 330, 360),
    "u": (18, 23, 28, 33, 41, 48, 60, 70, 87, 102, 124, 144, 170, 190, 210, 236, 258, 284, 315, 350, 390, 435, 490, 540),
}
_J = {  # lower deviation of a shaft j5, j6, j7; upper deviation of a hole J6, J7, J8
    "j5": (-2, -2, -2, -3, -4, -5, -7, -9, -11, -13, -16, -18, -20), "j6": (-2, -2, -2, -3, -4, -5, -7, -9, -11, -13, -16, -18, -20),
    "j7": (-4, -4, -5, -6, -8, -10, -12, -15, -18, -21, -26, -28, -32), "J6": (2, 5, 5, 6, 8, 10, 13, 16, 18, 22, 25, 29, 33),
    "J7": (4, 6, 8, 10, 12, 14, 18, 22, 26, 30, 36, 39, 43), "J8": (6, 10, 12, 15, 20, 24, 28, 34, 41, 47, 55, 60, 66),
}


def _at(values: tuple, size: float) -> int:
    steps = next(s for s in (_STEPS, _FINE, _FINEST) if len(s) == len(values))
    return values[bisect_left(steps, size)]


def iso286(size: float, name: str) -> tuple[float, float] | None:
    """Lower and upper deviation in mm of a class such as H7 or k6."""
    match = re.fullmatch(r"([A-Za-z]{1,2})(\d{1,2})", name)
    if not match or not 0 < size <= 500 or int(match[2]) not in _IT:
        return None
    letter, grade = match[1], int(match[2])
    width, hole = _at(_IT[grade], size), letter.isupper()
    small = letter.lower()
    if small == "js":
        low = -width / 2
    elif name in _J:
        low = _at(_J[name], size) - (width if hole else 0)
    elif small in _BELOW:
        away = _at(_BELOW[small], size)
        low = away if hole else -away - width
    elif small in _ABOVE and _at(_ABOVE[small], size) is None:
        return None
    elif small in _ABOVE and not hole:
        low = 0 if small == "k" and not 4 <= grade <= 7 else _at(_ABOVE[small], size)
    elif small in _ABOVE:
        if small == "k" and grade > 8:
            return None
        shifted = 5 <= grade <= (8 if small in "kmn" else 7) and size > 3
        if grade < 5 and size > 3:
            return None  # its shift needs a grade that is not in the table above
        high = (_at(_IT[grade - 1], size) - width) * -1 if shifted else 0
        high -= 0 if small == "n" and grade > 8 and size > 3 else _at(_ABOVE[small], size)
        if name == "M6" and 250 < size <= 315:
            high = -9
        low = high - width
    else:
        return None
    return low / 1000, (low + width) / 1000


_LINEAR = (  # over, up to and including, f, m, c, v
    (0.5, 3, 0.05, 0.1, 0.2, None), (3, 6, 0.05, 0.1, 0.3, 0.5), (6, 30, 0.1, 0.2, 0.5, 1), (30, 120, 0.15, 0.3, 0.8, 1.5),
    (120, 400, 0.2, 0.5, 1.2, 2.5), (400, 1000, 0.3, 0.8, 2, 4), (1000, 2000, 0.5, 1.2, 3, 6), (2000, 4000, None, 2, 4, 8))
_BROKEN = ((0.5, 3, 0.2, 0.2, 0.4, 0.4), (3, 6, 0.5, 0.5, 1, 1), (6, math.inf, 1, 1, 2, 2))
_ANGLES = ((0, 10, 1, 1, 1.5, 3), (10, 50, 0.5, 0.5, 1, 2), (50, 120, 1 / 3, 1 / 3, 0.5, 1),
           (120, 400, 1 / 6, 1 / 6, 0.25, 0.5), (400, math.inf, 1 / 12, 1 / 12, 1 / 6, 1 / 3))


def general(kind: str, size: float, note: str | None) -> tuple[float, float] | None:
    """Deviations from a title-block note such as ISO 2768-mK or ±0.1.

    ``kind`` is length, edge (a radius or chamfer) or angle; for an angle ``size`` is its shorter side in mm.
    """
    note = str(note or "")
    if standard := re.search(r"2768(?:-1)?[\s:-]*([fmcv])", note, re.IGNORECASE):
        rows = {"length": _LINEAR, "edge": _BROKEN, "angle": _ANGLES}[kind]
        found = next((row for row in rows if (row[0] <= size if row is rows[0] else row[0] < size) and size <= row[1]), None)
        value = found and found[2 + "fmcv".index(standard[1].lower())]
        return (-value, value) if value else None
    if kind != "angle" and (plain := re.fullmatch(r"\s*(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*(?:mm)?\s*", note)):
        return -float(plain[1]), float(plain[1])
    return None


def written(tolerance: str, size: float) -> tuple[float, float] | None:
    """Deviations of a tolerance as it stands behind a size: H7, ±0.02 or +0.1/-0.05."""
    if tolerance[:1].isalpha():
        return iso286(size, tolerance)
    tolerance = tolerance.replace("+/-", "±")
    numbers = [float(n.replace(" ", "")) for n in re.findall(r"[+-]?\s*\d+(?:\.\d+)?", tolerance)]
    if "±" in tolerance and len(numbers) == 1:
        return -numbers[0], numbers[0]
    if "±" in tolerance or len(numbers) not in (1, 2):
        return None
    return min(0.0, *numbers) if len(numbers) == 1 else min(numbers), max(0.0, *numbers) if len(numbers) == 1 else max(numbers)
