"""Planar contact mode for cae.analyze_step."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from uuid import uuid4
import zipfile


def validate_contact(inp: dict) -> None:
    """Refuse mixed setups before creating the project, including direct registry calls."""
    from jsonschema import Draft7Validator

    from .runtime_tool_schemas import TOOL_SCHEMAS

    if "mesh_size_mm" not in inp or inp.keys() - {"step_path", "name", "project_id", "mesh_size_mm", "contact"}:
        raise ValueError("Contact takes mesh_size_mm and contact instead of a static setup.")
    error = next(Draft7Validator(TOOL_SCHEMAS["cae.analyze_step"]).iter_errors(inp), None)
    if error:
        raise ValueError(f"{error.json_path}: {error.message}")


def analyze_contact(inp: dict, package: Path) -> dict:
    """Solve the imported source bytes in a fresh Gmsh process and archive the evidence."""
    import aieng

    from .project_io import write_json_artifact_to_package
    from .runtime_tool_registry import resolve_ccx_command

    try:
        cmd, reason = resolve_ccx_command()
        if not cmd:
            raise RuntimeError(reason)
        with zipfile.ZipFile(package) as zf:
            source = zf.read("geometry/source.step")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "source.step").write_bytes(source)
            env = dict(os.environ)
            env["PYTHONPATH"] = str(Path(aieng.__file__).resolve().parents[1])
            env["AIENG_CCX_CMD"] = subprocess.list2cmdline(cmd) if os.name == "nt" else shlex.join(cmd)
            # Gmsh owns process-global state and installs signal handlers on the main thread.
            job = subprocess.run(
                [sys.executable, str(Path(__file__).resolve())], cwd=folder, env=env,
                input=json.dumps(dict(inp["contact"], mesh_mm=inp["mesh_size_mm"]), allow_nan=False),
                text=True, capture_output=True, timeout=180,
            )
            if job.returncode:
                raise RuntimeError("Contact process failed. Check CadQuery, Gmsh and CalculiX.")
            result = json.loads((folder / "result.json").read_text())
        if "error" in result:
            raise ValueError(result["error"])
        result["source_sha256"] = hashlib.sha256(source).hexdigest()
        path = f"results/step_contact/{uuid4().hex}.json"
        write_json_artifact_to_package(package, path, result, overwrite=False)
        return {"status": "ok", "contact": result, "evidence_path": path}
    except (ValueError, RuntimeError, OSError, KeyError, zipfile.BadZipFile, subprocess.TimeoutExpired) as exc:
        return {"status": "error", "code": "contact_failed", "stopped_at": "contact", "message": str(exc)}


def _solve(spec: dict) -> dict:
    from aieng.assembly.step_contact_solve import FaceMotion, solve_step_contact

    return solve_step_contact(
        Path("source.step"), mesh_mm=spec["mesh_mm"], max_gap_mm=spec["max_gap_mm"],
        penalty_n_mm3=spec["penalty_n_mm3"],
        materials={i: (m["young_mpa"], m["nu"]) for i, m in enumerate(spec["materials"], 1)},
        bonded_pairs=spec.get("bonded_pairs", []), bolt_preload=spec.get("bolt_preload"),
        motions=[FaceMotion(**motion) for motion in spec["motions"]],
    )


if __name__ == "__main__":
    try:
        payload = _solve(json.load(sys.stdin))
    except (ValueError, RuntimeError, ImportError) as exc:
        payload = {"error": str(exc)}
    Path("result.json").write_text(json.dumps(payload, allow_nan=False))
