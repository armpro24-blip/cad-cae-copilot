"""Real stdio MCP CAD-only diagnostic -> static CalculiX result regression.

Run with the optional CAD/mesh stack and a runnable CalculiX installation.
Unlike the existing runtime-level solve tests, this exercises guide enforcement
and actual MCP elicitation; no model, viewer, patched handlers, or audit hooks.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "aieng-ui" / "backend"
CODE = """from build123d import *
BEAM_LENGTH = 200.0
BEAM_WIDTH = 20.0
BEAM_HEIGHT = 20.0
require(BEAM_LENGTH > BEAM_WIDTH > 0 and BEAM_HEIGHT > 0, "positive slender beam")
beam = Box(BEAM_LENGTH, BEAM_WIDTH, BEAM_HEIGHT,
           align=(Align.MIN, Align.MIN, Align.MIN))
beam.label = "beam"
beam.color = Color(0.45, 0.58, 0.70)
result = Compound(children=[beam])
"""


def test_cad_only_diagnostic_allows_real_headless_static_solve(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    pytest.importorskip("gmsh")
    from app.runtime_tool_registry import resolve_ccx_command

    command, reason = resolve_ccx_command()
    if not command:
        pytest.skip(f"CalculiX not configured (AIENG_CCX_CMD): {reason}")
    print(json.dumps({"resolved_ccx_command": command}))
    asyncio.run(asyncio.wait_for(_exercise(tmp_path), timeout=600))


async def _exercise(root: Path) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.types import ElicitResult

    # OS/DLL lookup and explicit solver-launcher hints only; no ambient credentials.
    env = {key: os.environ[key] for key in (
        "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
        "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "CONDA_EXE", "CONDA_PREFIX", "CONDA_ROOT",
        "MAMBA_EXE", "AIENG_CCX_CMD",
    ) if key in os.environ}
    env.update(
        AIENG_ROOT=str(ROOT / "aieng"), AIENG_PLATFORM_DATA=str(root / "data"),
        AIENG_BACKEND_URL="", AIENG_MCP_REQUIRE_GUIDES="1",
        AIENG_MCP_MANAGED_APPROVAL="0", AIENG_AGENTIC_PERMISSION_TOOL="0",
        AIENG_MCP_BLOCK_APPROVAL_TOOLS="0", PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=os.pathsep.join([str(BACKEND), str(ROOT / "aieng" / "src")]),
    )
    server = StdioServerParameters(
        command=sys.executable,
        args=["-B", "-m", "app.mcp_server", "--approval-mode", "elicit", "--require-guides"],
        env=env, cwd=str(root),  # isolate CWD-relative caches as well as projects
    )
    approvals: list[dict[str, Any]] = []
    approve = False

    async def elicit(_context: Any, params: Any) -> ElicitResult:
        # A deterministic test operator, not a bypass of the server approval gate.
        assert "cad.confirm_modeling_plan" in params.message or "cae.run_solver" in params.message
        event = {"message": params.message, "approve": approve}
        approvals.append(event)
        transcript.write(json.dumps({"elicitation": event}) + "\n")
        transcript.flush()
        return ElicitResult(action="accept" if approve else "decline", content={"approve": approve})

    with (root / "mcp_transcript.jsonl").open("w", encoding="utf-8") as transcript, (
        root / "mcp_stderr.log"
    ).open("w", encoding="utf-8") as stderr:
        async with stdio_client(server, errlog=stderr) as (read, write):
            # The outer wait_for bounds the run; SDK timeout units differ by major.
            async with ClientSession(read, write, elicitation_callback=elicit) as client:
                await client.initialize()

                async def call(name: str, arguments: dict[str, Any], *, expect_error: bool = False) -> dict[str, Any]:
                    result = await client.call_tool(name, arguments)
                    text = "".join(getattr(block, "text", "") for block in result.content)
                    is_error = result.model_dump(by_alias=True)["isError"]
                    transcript.write(json.dumps({"tool": name, "input": arguments, "text": text,
                                                 "isError": is_error}) + "\n")
                    transcript.flush()
                    assert is_error is expect_error, text
                    body = json.loads(text)
                    print(json.dumps({"tool": name, "response": body}), flush=True)
                    return body

                # Deliberate negative probe: a valid project, but no guides yet.
                created = await call("aieng_create_project", {"name": "MCP diagnostic cantilever"})
                pid = created["id"]
                plan = {"project_id": pid,
                        "summary": "Single steel cantilever, 200 x 20 x 20 mm; clamp left, 100 N -Z right.",
                        "steps": ["Build labelled beam", "Bind static setup", "Mesh 4 mm", "Solve CalculiX"],
                        "assumptions": ["Linear elastic E=210000 MPa, nu=0.3; no target thresholds."]}
                blocked = await call("cad_confirm_modeling_plan", plan, expect_error=True)
                assert blocked["code"] == "guide_required", blocked
                assert approvals == []
                await call("aieng_agent_readme", {})
                await call("aieng_list_projects", {})
                await call("aieng_agent_context", {"project_id": pid})
                await call("aieng_guide", {"topic": "cad"})
                await call("aieng_guide", {"topic": "cae"})
                denied = await call("cad_confirm_modeling_plan", plan)
                assert denied["code"] == "approval_denied", denied
                package = root / "data" / "projects" / pid / f"{pid}.aieng"
                assert not package.exists()
                approve = True
                confirmed = await call("cad_confirm_modeling_plan", plan)
                assert confirmed["plan_confirmed"] is True, confirmed
                built = await call("cad_execute_build123d", {
                    "project_id": pid, "code": CODE, "timeout": 240, "thumbnail": False,
                })
                assert built["status"] == "ok", built
                assert package.is_file()
                original = hashlib.sha256(package.read_bytes()).hexdigest()
                context = await call("aieng_agent_context", {"project_id": pid})
                assert {d["code"] for d in context["diagnostics"]} == {"cad_only_no_targets"}, context
                assert context["cae"]["artifact_detection"]["mode"] == "cad_only"
                assert context["claim_advancement"] == "none"
                assert context["target_comparison"]["available"] is False
                assert hashlib.sha256(package.read_bytes()).hexdigest() == original

                setup = await call("cae_setup_static", {
                    "project_id": pid,
                    "material": {"name": "STEEL", "youngs_modulus_mpa": 210000.0, "poisson_ratio": 0.3},
                    "fix": "left", "load": {"at": "right", "force_n": 100.0, "direction": "-Z"},
                })
                assert setup["status"] == "ok", setup
                # Independently check the natural-language binding against real CAD faces.
                with zipfile.ZipFile(package) as archive:
                    topology = json.loads(archive.read("geometry/topology_map.json"))
                faces = {f"@face:{e['id']}": e for e in topology["entities"] if e["type"] == "face"}
                for kind, x, normal in [("fix", 0.0, -1.0), ("load", 200.0, 1.0)]:
                    pointers = setup["resolved"][kind]["face_pointers"]
                    assert len(pointers) == 1, setup
                    face = faces[pointers[0]]
                    assert face["center"][0] == pytest.approx(x)
                    assert face["normal"][0] == pytest.approx(normal)
                    assert face["area"] == pytest.approx(400.0)
                mesh = await call("cae_generate_mesh", {"project_id": pid, "mesh_size_mm": 4.0})
                assert mesh["status"] == "completed", mesh
                assert mesh["accuracy"]["band"] == "reliable", mesh
                prepared = await call("cae_prepare_solver_run", {"project_id": pid, "run_id": "run_001"})
                assert prepared["ready_to_run"] is False, prepared
                assert prepared["blocked_reason_codes"] == ["deck_not_prepared"], prepared
                assert prepared["solver_execution_performed"] is False
                deck = await call("cae_generate_solver_input", {"project_id": pid, "run_id": "run_001"})
                assert deck["status"] == "completed", deck
                prepared = await call("cae_prepare_solver_run", {"project_id": pid, "run_id": "run_001"})
                assert prepared["ready_to_run"] is True, prepared
                solve_input = {"project_id": pid, "input_deck_path": "simulation/runs/run_001/solver_input.inp",
                               "timeout_seconds": 300}
                before_denial = hashlib.sha256(package.read_bytes()).hexdigest()
                approve = False
                denied = await call("cae_run_solver", solve_input)
                assert denied["code"] == "approval_denied", denied
                assert hashlib.sha256(package.read_bytes()).hexdigest() == before_denial
                approve = True
                solved = await call("cae_run_solver", solve_input)
                assert solved["status"] == "completed", solved
                extracted = await call("cae_extract_solver_results", {"project_id": pid, "run_id": "run_001"})
                assert extracted["status"] == "ok", extracted
                final = await call("aieng_agent_context", {"project_id": pid})
                assert final["claim_advancement"] == "none"
                assert final["target_comparison"]["available"] is False
                assert [e["approve"] for e in approvals] == [False, True, False, True]

    with zipfile.ZipFile(package) as archive:
        names = archive.namelist()
        assert not any(n.startswith("task/design_targets.") for n in names)
        assert b"C3D10" in archive.read("simulation/runs/run_001/solver_input.inp").upper()
        frds = [n for n in names if n.startswith("simulation/runs/run_001/") and n.endswith(".frd")]
        assert len(frds) == 1 and len(archive.read(frds[0])) > 1000
        metrics = json.loads(archive.read("results/computed_metrics.json"))["load_cases"][0]["metrics"]
    # Timoshenko end displacement, independent of application/extractor logic.
    length, width, height, force, young, poisson = 200.0, 20.0, 20.0, 100.0, 210000.0, 0.3
    inertia, area = width * height**3 / 12, width * height
    shear_modulus = young / (2 * (1 + poisson))
    expected = force * length**3 / (3 * young * inertia) + force * length / ((5 / 6) * shear_modulus * area)
    displacement = metrics["max_displacement"]["value"]
    stress = metrics["max_von_mises_stress"]["value"]
    assert displacement == pytest.approx(expected, rel=0.03), metrics
    assert stress > 0
    print(json.dumps({"package": str(package), "transcript": str(root / "mcp_transcript.jsonl"),
                      "displacement_mm": displacement, "timoshenko_mm": expected,
                      "relative_error": abs(displacement / expected - 1), "peak_stress_mpa": stress,
                      "stress_note": "positive only; clamped-edge peak is not an accuracy reference"}))
