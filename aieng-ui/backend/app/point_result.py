"""Read a single signed displacement without opening or changing a project."""
from dataclasses import dataclass
from hashlib import sha256
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from math import dist, isfinite
from pathlib import Path
import stat


@dataclass(frozen=True)
class Reader:
    provider: str
    module: str
    package: str
    inputs: tuple[str, str]

    def describe(self):
        try:
            installed = version(self.package)
        except PackageNotFoundError:
            installed = None
            if self.package == "aieng-format":
                from aieng import __version__ as installed
        return dict(provider=self.provider, instance=self.module, reader=self.package, version=installed,
                    inputs=self.inputs, scope="explicit local files", effects="read only",
                    capability="static global nodal displacement", output="signed component",
                    units="caller-declared length", availability="untested" if installed else "absent",
                    reason="Load on request" if installed else f"Missing {self.package}")


READERS = (
    Reader("CalculiX", "point_dat", "aieng-format", (".dat", ".inp")),
    Reader("MYSTRAN", "point_op2", "pyNastran", (".op2", ".bdf")),
)


def _file(name, suffix):
    if not isinstance(name, str):
        raise ValueError("Supply both absolute file paths.")
    path = Path(name)
    if (not path.is_absolute() or path.drive.startswith("\\\\") or ".." in path.parts
            or ":" in str(path)[len(path.anchor):] or path.suffix.lower() != suffix):
        raise ValueError(f"Expected a local absolute {suffix} path.")
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Linked paths are not supported.")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 64 << 20:
        raise ValueError("Use a regular unlinked file up to 64 MiB.")
    return path.read_bytes()


def _triple(values):
    return (isinstance(values, list) and len(values) == 3
            and all(type(v) in (float, int) and isfinite(v) for v in values))


def query(q, readers=READERS):
    """The host supplies readers. A request can narrow but never extend that set."""
    try:
        if not isinstance(q, dict):
            raise ValueError("Expected a point query object.")
        if not q:
            return {"status": "completed", "readers": [r.describe() for r in readers]}
        fields = {"model", "revision", "case", "xyz", "axis", "unit", "result_path", "deck_path"}
        if not fields <= q.keys() or q.keys() - fields - {"provider"}:
            raise ValueError("Required: " + ", ".join(sorted(fields)) + ". Optional: provider.")
        if not all(isinstance(q[k], str) and q[k].strip() for k in ("model", "revision", "result_path", "deck_path")):
            raise ValueError("Name the model, revision and both files.")
        if not _triple(q["xyz"]) or q["axis"] not in ("X", "Y", "Z") or q["unit"] not in ("mm", "m", "in"):
            raise ValueError("Specify global XYZ, axis X/Y/Z and the file unit mm/m/in.")
        if type(q["case"]) is not int or q["case"] < 1:
            raise ValueError("Specify a positive integer case.")
        pair = tuple(Path(q[k]).suffix.lower() for k in ("result_path", "deck_path"))
        matches = [r for r in readers if r.inputs == pair and q.get("provider", r.provider) == r.provider]
        if len(matches) != 1:
            raise ValueError("No unique allowed reader for these files and provider. Query {} for choices.")
        reader, = matches
        source = reader.describe()
        result, deck = (_file(q[k], ext) for k, ext in zip(("result_path", "deck_path"), pair))
        try:
            from .analysis_import import SUFFIXES, unit_comment

            units = unit_comment(deck.decode("utf-8", errors="replace"), SUFFIXES.get(pair[1], ""))
            if units:
                if units.split()[0] != q["unit"]:
                    raise ValueError(f"Deck unit comment ({units}) conflicts with the requested length unit.")
                source["unit_comment"] = units
            rows = import_module("." + reader.module, __package__).read(result, deck, q["case"])
        except (ImportError, AttributeError) as exc:
            source.update(availability="unavailable", reason=str(exc))
            return dict(status="error", code="reader_unavailable", source=source, message=str(exc))
        # Never choose the nearest node, or break a tie at coincident interfaces.
        hits = [(node, xyz, u) for node, (xyz, u) in rows.items() if dist(xyz, q["xyz"]) <= 1e-9]
        if len(hits) != 1:
            raise ValueError(f"Found {len(hits)} matching nodes; need exactly one. No interpolation.")
        node, xyz, u = hits[0]
        value = float(u["XYZ".index(q["axis"])])
        if not isfinite(value):
            raise ValueError("Non-finite displacement.")
        source.update(availability="available", reason="Read requested case",
                      result_sha256=sha256(result).hexdigest(), deck_sha256=sha256(deck).hexdigest())
        return dict(status="completed", model=q["model"], revision=q["revision"], case=q["case"],
                    node=int(node), xyz=list(map(float, xyz)), axis=q["axis"], value=value, unit=q["unit"],
                    source=source, limits="Caller declares model, revision, file pairing and units. "
                    "Confirm the same global frame and load case before comparison. No solve or convergence check.")
    except (OSError, ValueError, OverflowError) as exc:
        return dict(status="error", code="bad_input", message=str(exc))
