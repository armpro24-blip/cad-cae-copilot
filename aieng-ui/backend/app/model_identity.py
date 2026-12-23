"""Identity of the topology snapshot shared by the viewer and agent."""

import json
from pathlib import Path

from .package_inspection import PackageReadCache
from .project_io import REVALIDATION_STATUS_PATH, compute_topology_hash


def model_snapshot(reader: PackageReadCache) -> tuple[dict, dict]:
    """Read identity and topology from one open archive; reject malformed revisions."""
    def member(name: str) -> dict:
        value = json.loads(reader.read(name)) if reader.has_member(name) else {}
        if not isinstance(value, dict):
            raise ValueError(f"Expected an object in {name}")
        return value

    topology = member("geometry/topology_map.json")
    revision = member(REVALIDATION_STATUS_PATH).get("current_geometry_revision", 0)
    if type(revision) is not int or revision < 0:
        raise ValueError("current_geometry_revision must be a non-negative integer")
    return {"geometry_id": compute_topology_hash(topology), "revision_id": str(revision)}, topology


def model_identity(package_path: Path) -> dict:
    """Return geometry_id (None without topology) and revision_id (0 if absent)."""
    with PackageReadCache(package_path) as reader:
        return model_snapshot(reader)[0]
