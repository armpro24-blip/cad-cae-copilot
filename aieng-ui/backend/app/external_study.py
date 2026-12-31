"""Bind imported study results to their geometry and analysis inputs."""

import hashlib
import json
from zipfile import ZipFile


SUMMARY = "simulation/external_study.json"
STAMP = "simulation/external_study.sha256"
VTU = "simulation/result.vtu"
METRICS = ("peak_mpa", "peak_mm", "volume_mm3", "force_n")


def study_stamp(archive: ZipFile) -> bytes:
    """Fingerprint inputs, results and edit state, independent of ZIP order."""
    digest = hashlib.sha256()
    for name in sorted(archive.namelist()):
        if name.startswith(("geometry/", "simulation/cae_imports/", "simulation/setup.")) or name in {
            "state/revalidation_status.json", "simulation/solver_settings.json",
            "simulation/cae_mapping.json", "simulation/study.json", "simulation/ccx.inp",
            SUMMARY, VTU,
        }:
            with archive.open(name) as stream:
                digest.update(name.encode())
                digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest().encode()


def current_study(archive: ZipFile) -> bool:
    """Only serve the imported summary and fields against unchanged inputs."""
    return STAMP in archive.namelist() and archive.read(STAMP) == study_stamp(archive)


def overlay_setup(archive: ZipFile) -> dict:
    """Adapt native parsed setup to the overlay without a shadow setup file."""
    data = {}
    for key in ("boundary_conditions", "loads"):
        data[key] = json.loads(archive.read(f"simulation/cae_imports/parsed_{key}.json"))[key]
        for item in data[key]:
            pointer = item["target"]
            item.update(target_pointers=[pointer], target_face_ids=[pointer.removeprefix("@face:")])
    return {"data": data, "setup_source": "simulation/cae_imports"}
