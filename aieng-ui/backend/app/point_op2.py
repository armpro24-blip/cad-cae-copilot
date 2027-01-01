"""Read static GRID translations from a saved OP2 and its supplied SOL 101 deck."""

import re
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock


# pyNastran also prints some parse errors directly. Serialize stdout redirection.
_parse_lock = Lock()


def read(result: bytes, deck: bytes | None, case: int) -> dict[int, tuple]:
    """Return basic-frame XYZ and translation in native units, joined by GRID ID."""
    if not deck:
        raise ValueError("OP2 needs its companion BDF deck")

    import numpy as np
    from cpylog import SimpleLogger
    from pyNastran.bdf.bdf import BDF
    from pyNastran.op2.op2 import OP2

    log = SimpleLogger(level="error", log_func=lambda *args: None)
    # Strip comments including pyNastran header directives before parsing.
    text = re.sub(r"\$[^\r\n]*", "", deck.decode("utf-8-sig"))
    if re.search(r"^\s*(INCLUDE|ASSIGN|GRDSET)\b", text, re.I | re.M):
        raise ValueError("BDF INCLUDE, ASSIGN and GRDSET are unsupported")
    model = BDF(debug=False, log=log)
    try:
        with _parse_lock, redirect_stdout(StringIO()):
            model.read_bdf(StringIO(text), xref=False, read_includes=False)
    except Exception as exc:
        raise ValueError("Invalid or unsupported BDF deck") from exc
    if model.sol != 101 or set(model.subcases) - {0} not in (set(), {case}):
        raise ValueError("Expected a single SOL 101 BDF case matching the request")
    if not model.nodes or model.card_count.get("GRID") != len(model.nodes):
        raise ValueError("Expected unique BDF GRID IDs")
    if any(n.cp or n.cd for n in model.nodes.values()):
        raise ValueError("BDF GRID coordinates must be basic (CP=CD=0)")

    op2 = OP2(debug=False, log=log)
    op2.set_results(["displacements"])
    # pyNastran requires a filename; isolate it from any neighboring files.
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "result.op2"
        path.write_bytes(result)
        try:
            with _parse_lock, redirect_stdout(StringIO()):
                op2.read_op2(str(path), build_dataframe=False)
        except Exception as exc:
            raise ValueError("Invalid or unsupported OP2 result") from exc

    if set(op2.displacements) != {case}:
        raise ValueError(f"Expected only OP2 displacement subcase {case}")
    table = op2.displacements[case]
    ids, types = table.node_gridtype.T
    if not table.is_real or table.analysis_code != 1 or table.data.shape != (1, len(ids), 6):
        raise ValueError("Expected one real static OP2 displacement step")
    if not np.all(types == 1) or len(ids) != len(model.nodes) or set(ids) != model.nodes.keys():
        raise ValueError("OP2 and BDF GRID IDs must match one-to-one")
    translations = table.data[0, :, :3]
    if not np.isfinite(translations).all() or not np.isfinite([n.xyz for n in model.nodes.values()]).all():
        raise ValueError("Expected finite GRID coordinates and translations")
    return {int(i): (model.nodes[i].xyz, u) for i, u in zip(ids, translations)}
