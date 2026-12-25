"""Retain and inspect published fields through the tool registry without solving."""
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from app import recipe_deck, runtime, simulation_runner
from app.app_factory import create_app
from app.config import Settings
from app.project_io import default_project, project_dir, save_project

ROOT = Path(__file__).resolve().parents[3]
PLATES = ROOT / "scripts/bench/agent_ab/step_handover/window_plate"


@pytest.mark.parametrize("synthetic", [False, True])
def test_retained_fields(tmp_path, monkeypatch, synthetic):
    pytest.importorskip("OCP")
    settings = Settings(platform_root=tmp_path, workspace_root=tmp_path, data_root=tmp_path / "data",
                        aieng_root=ROOT / "aieng", sample_step=tmp_path / "unused.step")
    create_app(settings)
    pid = save_project(settings, dict(default_project("recipient"), aieng_file="part.aieng"))["id"]
    base = project_dir(settings, pid)
    package = base / "part.aieng"

    def archived(path, recipe_intent, **options):
        recipe_intent["reserve_multi"]([__file__])
        frd = path.with_name("aieng_run.frd")
        dat = frd.with_suffix(".dat")
        with ZipFile(PLATES / "results.zip") as archive:
            deck = archive.read(f"{plate}.inp").decode().replace("\r\n", "\n")
            frd.write_bytes(archive.read(f"{plate}.frd"))
            dat.write_bytes(archive.read(f"{plate}.dat"))
        if synthetic and plate == "A":
            # Nine equal magnitudes on face 1; just node 7 on face 2.
            lines = frd.read_bytes().splitlines(keepends=True)
            start = next(i for i, line in enumerate(lines) if b"DISP" in line)
            for i in range(start, len(lines)):
                line = lines[i]
                if line.startswith(b" -3"):
                    break
                if line.startswith(b" -1"):
                    node = int(line[3:13])
                    if node in (5, 6, 183, 184, 185, 186, 187, 188):
                        lines[i] = line[:37] + b" 1.57178E-01" + line[49:]
                    if node == 12:
                        lines[i] = line[:37] + b"-1.57177E-01" + line[49:]
            frd.write_bytes(b"".join(lines))
        force = recipe_deck.retained_resultant(deck, recipe_intent["draft"], recipe_intent["bindings"])
        assert force == pytest.approx([0, 0, -180])
        recipe_intent["evidence"].update(resultant_n=force, units="mm-N-MPa-tonne", frame="global")
        recipe_deck.read_results(recipe_intent, deck, frd, dat)
        warnings = ["Load 'private-id' has no CAE mapping; falling back to parsed loads.",
                    "private-path", "private-path"] if plate == "B" else []
        return dict(status="success", solver_executed=True, mesh_accuracy={"band": "reliable"}, warnings=warnings)

    monkeypatch.setattr(simulation_runner, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(simulation_runner, "solve_package_static", archived)
    log = base / "recipe_runs.jsonl"

    def inspect_run(action, expected):
        before = log.read_bytes()
        read = Mock(wraps=recipe_deck.read_results)
        with monkeypatch.context() as guard:
            guard.setattr(recipe_deck, "read_results", read)
            guard.setattr(simulation_runner, "check_simulation_tools", lambda: pytest.fail("unexpected probe"))
            guard.setattr(simulation_runner, "solve_package_static", lambda *a, **k: pytest.fail("unexpected solve"))
            view = runtime.invoke_tool("cae.preview_recipe", dict(project_id=pid, solver_budget=0))
        assert view["status"] == "inspection_only" and view["solver_calls"] == 0
        assert "token" not in json.dumps(view) and "passed" not in view
        assert log.read_bytes() == before
        previous = view[f"previous_{action}"]
        assert previous["status"] == "historical_unverified"
        assert "private-" not in json.dumps(view)
        if expected == "log_only":
            assert "field_check" not in previous and not read.called
            return previous
        check = previous["field_check"]
        assert check["status"] == expected
        if expected == "matched":
            read.assert_called_once()
            assert check["element_count"] == (5066 if action == "trial" else 4805)
            assert check["warnings"] == ("none recorded" if action == "trial" else
                                         "load mapping fallback (1), unclassified (2)")
            folder = base / ("recipe-results-" + evidence["run_id"])
            assert set(check["files"]) == {"aieng_run.inp", "aieng_run.frd", "aieng_run.dat"}
            for name, info in check["files"].items():
                data = (folder / name).read_bytes()
                assert info == dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
            assert previous["checks"] == result["checks"] and previous["passed"] == result["passed"]
            assert previous["run_id"] == evidence["run_id"]
            assert previous["equilibrium"]["nodal_balance"] == evidence["nodal_balance"]
            assert "consistency only" in check["message"] and "convergence" in check["message"]
        else:
            assert previous.keys() <= {"status", "field_check", "run_id"}
            assert check.keys() == {"status", "message"} and "withheld" in check["message"]
        return previous

    request = dict(project_id=pid, solver_budget=1)
    for plate in ("A", "B"):
        package.write_bytes((PLATES / f"{plate}.aieng").read_bytes())
        if plate == "A":
            draft = runtime.invoke_tool("cae.preview_recipe", dict(project_id=pid, solver_budget=0, imported=True))
            request["draft"] = draft["draft"]
        preview = runtime.invoke_tool("cae.preview_recipe", request)
        assert preview["status"] == "ready", preview
        action = "trial" if plate == "A" else "replay"
        result = runtime.invoke_tool("cae.run_recipe", dict(request, action=action, token=preview["token"],
                                                            retain_results=True))
        assert result["status"] == "completed" and result["solver_calls"] == 1, result
        evidence = result["evidence"]
        assert "peak_nodes" not in evidence
        assert evidence["loads"]["load_001"]["sampled_max"] == pytest.approx(0.157178 if plate == "A" else 0.199234)
        if plate == "A":
            pending = inspect_run("trial", "matched")
            save = dict(project_id=pid, action="save", solver_budget=0, token=result["tested_token"])
            assert runtime.invoke_tool("cae.run_recipe", save)["status"] == "saved"
            del request["draft"]
            assert inspect_run("trial", "matched") == pending
            ready = runtime.invoke_tool("cae.preview_recipe", request)
            assert "field_check" not in ready["previous_trial"] and ready["token"]

    monkeypatch.setattr(simulation_runner, "solve_package_static", lambda *a, **k: pytest.fail("unexpected solve"))
    original = log.read_bytes()
    rows = list(map(json.loads, original.splitlines()))
    current = rows[-1]["evidence"]
    folder = base / ("recipe-results-" + current["run_id"])
    frd = folder / "aieng_run.frd"
    assert current["retained_results"]["files"][frd.name]["sha256"] == hashlib.sha256(frd.read_bytes()).hexdigest()

    def compare(before, after, detail=None):
        log_before = log.read_bytes()
        pair = runtime.invoke_tool("cae.compare_runs", dict(project_id=pid))
        assert pair["status"] == "historical_unverified" and pair["solver_calls"] == 0, pair
        assert log.read_bytes() == log_before
        failed = "mismatch" in (before, after)
        assert pair["message"].startswith("Retained evidence check failed") == failed
        assert pair["decision_markdown"].startswith("**Retained evidence check failed") == failed
        if detail:
            assert detail in pair["current"]["field_check"]["message"]
        for side, expected in (("baseline", before), ("current", after)):
            check = pair[side]["field_check"]
            assert check["status"] == expected, check
            assert not {"files", "element_count", "warnings"}.intersection(check)
            assert check["message"] in pair["decision_markdown"]
            if expected != "matched":
                assert "peak_nodes" not in check
            else:
                for role, peak in pair[side]["sampled_peaks"].items():
                    recorded = rows[0 if side == "baseline" else -1]["evidence"]["loads"][role]
                    assert peak == {key: recorded[key] for key in ("node", "sampled_location_mm")}
        return pair

    pair = compare("matched", "matched")
    checked = inspect_run("replay", "matched")
    assert checked["field_check"]["peak_nodes"] == pair["current"]["field_check"]["peak_nodes"]
    for key in ("sampled_peaks", "equilibrium"):
        assert checked[key] == pair["current"][key]
    page = pair["decision_markdown"]
    if synthetic:
        peaks = pair["baseline"]["field_check"]["peak_nodes"]
        many = peaks["load_001"]
        assert many["peak_node_count"] == 9 and many["truncated"]
        assert [p["node"] for p in many["nodes"]] == [5, 6, 7, 183, 184, 185, 186, 187]
        assert peaks["load_002"]["peak_node_count"] == 1
        assert "9 tied nodes (first 8 shown)" in page and "1 sampled maximum: node 7" in page
        return

    for side in ("baseline", "current"):
        peaks = pair[side]["field_check"]["peak_nodes"]
        for role, count in (("load_001", 281), ("load_002", 461)):
            assert peaks[role] == dict(face_node_count=count, peak_node_count=2, truncated=False, nodes=[
                dict(node=7, sampled_location_mm=[100, 30, -12]),
                dict(node=12, sampled_location_mm=[100, 30, 0]),
            ])
    assert page.count("2 tied nodes: node 7 at (100.0, 30.0, -12.0); node 12 at (100.0, 30.0, 0.0)") == 4
    del rows[0]["evidence"]["retained_results"]
    current["loads"]["load_001"]["sampled_location_mm"][1] -= 1
    log.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert "tied nodes" not in compare("not_retained", "mismatch")["decision_markdown"]
    current["loads"]["load_001"]["sampled_location_mm"][1] += 1
    current["nodal_balance"]["moment_tolerance_n_mm"] += 1
    log.write_text("".join(json.dumps(row) + "\n" for row in rows))
    compare("not_retained", "mismatch")
    inspect_run("replay", "mismatch")
    rows = list(map(json.loads, original.splitlines()))
    retained = rows[-1]["evidence"].pop("retained_results")
    log.write_text("".join(json.dumps(row) + "\n" for row in rows))
    inspect_run("replay", "log_only")
    rows[-1]["evidence"]["retained_results"] = retained
    rows[-1]["evidence"]["run_id"] = "../unsafe"
    log.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert "run_id" not in inspect_run("replay", "mismatch")
    log.write_bytes(original)
    frd.write_bytes(b"9999")
    compare("matched", "mismatch", "aieng_run.frd differs")
    inspect_run("replay", "mismatch")
    frd.unlink()
    compare("matched", "mismatch", "complete aieng_run.frd")
    inspect_run("replay", "mismatch")
