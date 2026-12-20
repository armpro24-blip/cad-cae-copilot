"""Build blinded review copies from the sanitized post and recorded trial inputs."""
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def build(base, trial, folders):
    ref = json.loads((trial / "reference.json").read_text(encoding="utf-8"))
    limits = json.loads((trial / "comparison.json").read_text(encoding="utf-8"))["limits"]
    with ZipFile(base) as archive:
        original = {key: archive.read(key) for key in archive.namelist()}
    for variant, folder in folders.items():
        data = original.copy()
        if variant != "native":
            brief = dict(limits, expected_cases=["X", "Y"], boxes_mm=ref["boxes_mm"],
                         loading="Independent", region_metric="peak nodal von Mises stress",
                         box_definition="closed, undeformed coordinates",
                         limit_scope="whole part and each box", geometry_revision=0)
            if variant == "partial":
                del brief["allowable_mpa"]
            data["analysis/requirements.json"] = encode(brief)
        if variant == "revision":
            key = "state/revalidation_status.json"
            state = json.loads(data[key])
            state.update(current_geometry_revision=1, geometry_modified=True,
                         requires_revalidation=True, stale_since_geometry_revision=1,
                         reason="geometry_modified")
            data[key] = encode(state)
        folder.mkdir(parents=True, exist_ok=False)
        with ZipFile(folder / "post.aieng", "x", ZIP_DEFLATED) as out:
            for name, value in data.items():
                out.writestr(name, value)


def encode(value):
    return (json.dumps(value, indent=2) + "\n").encode()


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    build(here / "post.aieng", here.parent / "case_trial",
          {v: Path.cwd() / v for v in ("native", "brief", "revision", "partial")})
