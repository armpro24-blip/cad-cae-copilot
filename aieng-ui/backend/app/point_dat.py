"""CalculiX static output: NODE PRINT writes displacements to DAT, not the mesh-only FRD."""

import math
import re

Vec = tuple[float, float, float]


def _static_nodes(deck: str) -> tuple[str, int]:
    # DAT reports time but not the procedure. Admit only the supported global-coordinate deck.
    lines = [s.strip().upper() for s in deck.splitlines() if s.strip() and not s.lstrip().startswith("**")]
    nodes = re.fullmatch(r"\*NODE,NSET=(\w+)", lines[0]) if lines else None
    if not nodes:
        raise ValueError("Expected one global INP node set")
    if lines.count("*STEP") != 1 or lines[-1] != "*END STEP":
        raise ValueError("Expected exactly one INP step")
    start = lines.index("*STEP")
    model = {"*ELEMENT", "*NSET", "*MATERIAL", "*ELASTIC", "*SOLID SECTION", "*BOUNDARY"}
    cards = [i for i in range(1, start) if lines[i].startswith("*")]
    if any(lines[i].split(",")[0] not in model for i in cards):
        raise ValueError("Unsupported INP model card or coordinate transformation")
    step = lines[start + 2:-1]
    if lines[start + 1] != "*STATIC" or any(
        s.split(",")[0] not in {"*CLOAD", "*NODE PRINT"} for s in step if s.startswith("*")
    ):
        raise ValueError("Expected one static INP step")
    output = f"*NODE PRINT,NSET={nodes[1]}"
    if step.count(output) != 1 or step[step.index(output) + 1:][:1] != ["U"]:
        raise ValueError("Expected static NODE PRINT U for all nodes")
    return nodes[1], (cards[0] if cards else start) - 1


def read(result: bytes, deck: bytes | None, case: int) -> dict[int, tuple[Vec, Vec]]:
    """Return global coordinates and native displacements for one CalculiX DAT/INP pair."""
    from aieng.simulation.field_region_extractor import _parse_deck_node_coords

    if case != 1 or not deck:
        raise ValueError("CalculiX requires case 1 and a matching INP deck")
    text = deck.decode("ascii")
    name, count = _static_nodes(text)
    lines = [s.strip() for s in result.decode("ascii").splitlines() if s.strip()]
    if len(lines) < 3 or lines[0].split() != ["S", "T", "E", "P", "1"] or lines[1].split() != ["INCREMENT", "1"]:
        raise ValueError("Expected DAT step 1 increment 1")
    header = re.fullmatch(r"displacements \(vx,vy,vz\) for set (\w+) and time\s+(\S+)", lines[2])
    if not header or header[1].upper() != name or float(header[2]) != 1:
        raise ValueError("Expected matching DAT displacement set at time 1")

    values = {}
    for line in lines[3:3 + count]:
        fields = line.split()
        if len(fields) != 4 or not fields[0].isdigit():
            raise ValueError("Malformed DAT displacement row")
        node = int(fields[0])
        values[node] = tuple(map(float, fields[1:]))
    # Allow reaction output at the same time but no further steps or fields.
    tail = lines[3 + count:]
    for i, line in enumerate(tail):
        force = re.fullmatch(r"(forces|total force) \(fx,fy,fz\) for set \w+ and time\s+(\S+)", line)
        if force and float(force[2]) == 1:
            continue
        if i == 0 or not re.fullmatch(r"[-+0-9.E ]+", line):
            raise ValueError("Ambiguous or unsupported additional DAT output")

    coords = _parse_deck_node_coords(text, set(values))
    if not count or len(coords) != count or min(coords) <= 0:
        raise ValueError("Incomplete, duplicate or unmatched DAT/INP nodes")
    if not all(math.isfinite(x) for node in coords for x in coords[node] + values[node]):
        raise ValueError("Non-finite coordinates or displacements")
    return {node: (xyz, values[node]) for node, xyz in coords.items()}
