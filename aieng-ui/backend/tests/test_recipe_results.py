"""Retain and inspect published fields through the tool registry without solving."""
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from app import cae_recipe, recipe_deck, runtime, simulation_runner
from app.app_factory import create_app
from app.config import Settings
from app.project_io import default_project, project_dir, save_project

ROOT = Path(__file__).resolve().parents[3]
PLATES = ROOT / "scripts/bench/agent_ab/step_handover/window_plate"


def test_portable_fields_reject_generated_nset_before_parsing(tmp_path, monkeypatch):
    run = "a" * 32
    files = dict.fromkeys(cae_recipe._RESULT_LIMITS, b"x")
    files["aieng_run.inp"] = b" *n Set, nset=X, gEn erate=yes\n1,2\n"
    step = "b" * 64
    manifest = cae_recipe._manifest(files, step)
    folder = tmp_path / f"recipe-results-{run}"
    folder.mkdir()
    for name, data in files.items():
        (folder / name).write_bytes(data)
    sample = dict(deck_sha256=manifest["files"]["aieng_run.inp"]["sha256"])
    logged = dict(run_id=run, retained_results=manifest, loads={"load_001": sample})
    record = dict(draft={}, bindings={}, step_sha256=step, evidence=logged)
    parser = Mock(side_effect=ValueError("not a complete deck"))
    monkeypatch.setattr(recipe_deck, "retained_resultant", parser)
    assert cae_recipe._field_check(tmp_path, record, verified_files={})["status"] == "mismatch"
    parser.assert_not_called()

    intent = cae_recipe._Handoff.model_construct(step_sha256=step)
    data = {cae_recipe._FIELDS + name: content for name, content in files.items()}
    data[cae_recipe._EVIDENCE] = json.dumps(cae_recipe._evidence_manifest(run, intent, {}, files)).encode()
    with pytest.raises(ValueError, match="Invalid or inconsistent"):
        cae_recipe._import_fields(data, intent, record)
    parser.assert_not_called()
    cae_recipe._field_check(tmp_path, record)
    parser.assert_called_once()  # Local inspection still uses its existing parser.


@pytest.mark.parametrize("synthetic", [False, True])
def test_retained_fields(tmp_path, monkeypatch, synthetic, solver_archive):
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
        with ZipFile(solver_archive("results.zip")) as archive:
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

    def export(token, **options):
        return runtime.invoke_tool("cae.export_recipe", dict(project_id=pid, token=token, **options))

    def members(response):
        assert response["status"] == "exported" and response["solver_calls"] == 0, response
        with ZipFile(response["path"]) as archive:
            return {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}

    def check_handoff(token, previous, trial_id):
        run_id = previous["run_id"]
        # The saved trial belongs to A, not the current STEP B.
        for wrong in (trial_id, "0" * 32):
            assert export(token, evidence_run_id=wrong)["status"] == "blocked"
        assert export("stale", evidence_run_id=run_id)["status"] == "blocked"
        plain = export(token)
        intent = members(plain)
        assert "evidence_run_id" not in plain and "message" not in plain
        response = export(token, evidence_run_id=run_id)
        files = members(response)
        assert response["evidence_run_id"] == run_id
        assert "Older readers may reject" in response["message"]
        extra = files.keys() - intent.keys()
        assert len(extra) == 4 and cae_recipe._EVIDENCE in extra
        manifest = json.loads(files[cae_recipe._EVIDENCE])
        counts = manifest["warning_counts"]
        assert counts == {"mesh revision missing": 0, "load mapping fallback": 1,
                          "BC mapping fallback": 0, "material rename": 0, "unclassified": 2}
        fields = {}
        for suffix in (".inp", ".frd", ".dat"):
            name, = (n for n in extra if n.endswith(suffix))
            fields[suffix] = name
            assert files[name] == (folder / ("aieng_run" + suffix)).read_bytes()
        contents = "".join(files).encode() + b"".join(files.values())
        for private in (pid, token, trial_id, "private-", str(base)):
            assert private.encode() not in contents

        fresh = save_project(settings, dict(default_project("fresh"), aieng_file="part.aieng"))["id"]
        target = project_dir(settings, fresh) / "part.aieng"

        def inspect():
            view = runtime.invoke_tool("cae.preview_recipe", dict(project_id=fresh, imported=True, solver_budget=0))
            assert "token" not in json.dumps(view) and "passed" not in view
            assert "private-" not in json.dumps(view)
            assert not {"previous_trial", "previous_replay"}.intersection(view)
            assert not (target.parent / "recipe_runs.jsonl").exists()
            return view

        target.write_bytes(Path(trial["path"]).read_bytes())
        baseline = inspect()["imported_evidence"]
        assert baseline["run_id"] == trial_id and baseline["field_check"]["warnings"] == "none recorded"
        target.write_bytes(Path(plain["path"]).read_bytes())
        simple = inspect()
        assert simple["status"] == "inspection_only" and "imported_evidence" not in simple
        target.write_bytes(Path(response["path"]).read_bytes())
        view = inspect()
        assert view["status"] == "inspection_only" and view["solver_calls"] == 0, view
        assert view["checks"] == simple["checks"]
        imported = view["imported_evidence"]
        assert imported["run_id"] == run_id and imported["status"] == "historical_unverified"
        assert imported["field_check"]["status"] == "matched"
        assert imported["field_check"]["warnings"] == "load mapping fallback (1), unclassified (2)"
        assert imported["checks"] == previous["checks"]
        assert imported["equilibrium"] == previous["equilibrium"]
        peak = next(c for c in imported["checks"] if c.get("target") == "load_001")
        assert peak["actual"] == pytest.approx(0.199234) and peak["limit"] == 0.2

        handoff = cae_recipe._Handoff.model_validate_json(files[cae_recipe._HANDOFF])

        def inspect_manifest(changed):
            with ZipFile(target, "w") as archive:
                for name, data in files.items():
                    archive.writestr(name, json.dumps(changed) if name == cae_recipe._EVIDENCE else data)
            return inspect()

        def with_identity(body):
            identity = cae_recipe._digest(dict(manifest=body, intent=handoff.model_dump(), bindings=view["bindings"]))
            return dict(body, identity_sha256=identity)

        legacy = manifest.copy()
        del legacy["identity_sha256"], legacy["warning_counts"]
        old = inspect_manifest(with_identity(legacy))["imported_evidence"]
        assert old["field_check"]["warnings"].startswith("unknown")
        assert old["checks"] == imported["checks"]
        changed = dict(counts, unclassified=3)
        assert inspect_manifest(dict(manifest, warning_counts=changed))["status"] == "blocked"
        for invalid in (None, {}, {"private-id": 1, **counts},
                        *(dict(counts, unclassified=n) for n in (True, -1, 1.0, "private-path", 10**9))):
            rejected = inspect_manifest(with_identity(dict(legacy, warning_counts=invalid)))
            assert rejected["status"] == "blocked" and "imported_evidence" not in rejected

        frd_name = fields[".frd"]
        with ZipFile(solver_archive("results.zip")) as archive:
            swapped = archive.read("A.frd")
        for replacement in (None, swapped, files[frd_name] + b" "):
            with ZipFile(target, "w") as archive:
                for name, data in files.items():
                    if name != frd_name:
                        archive.writestr(name, data)
                    elif replacement is not None:
                        archive.writestr(name, replacement)
            rejected = inspect()
            assert rejected["status"] in ("blocked", "inspection_only")
            withheld = rejected.get("imported_evidence", {})
            assert withheld.get("field_check", {}).get("status") != "matched"
            assert not {"checks", "equilibrium", "sampled_peaks"}.intersection(withheld)
            assert "0.199234" not in json.dumps(rejected)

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
            if not synthetic:
                trial = export(ready["token"], evidence_run_id=pending["run_id"])
                assert trial["status"] == "exported" and trial["evidence_run_id"] == pending["run_id"], trial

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

    check_handoff(preview["token"], checked, rows[0]["evidence"]["run_id"])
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
    assert export(preview["token"], evidence_run_id=current["run_id"])["status"] == "blocked"
    rows[-1]["evidence"]["retained_results"] = retained
    rows[-1]["evidence"]["run_id"] = "../unsafe"
    log.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert "run_id" not in inspect_run("replay", "mismatch")
    log.write_bytes(original)
    frd.write_bytes(b"9999")
    assert export(preview["token"], evidence_run_id=current["run_id"])["status"] == "blocked"
    compare("matched", "mismatch", "aieng_run.frd differs")
    inspect_run("replay", "mismatch")
    frd.unlink()
    compare("matched", "mismatch", "complete aieng_run.frd")
    inspect_run("replay", "mismatch")
