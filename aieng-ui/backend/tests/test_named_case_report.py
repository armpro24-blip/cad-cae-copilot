"""Replay the saved post trial through report.generate, without running a solver (#621)."""
import hashlib
import json
import re
import shutil
from html import unescape
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from _api_support import _make_patch_settings
from app import runtime
from app.main import create_app, default_project, project_dir, save_project

TRIAL = Path(__file__).resolve().parents[3] / "scripts/bench/agent_ab/step_handover"
AUDIT = TRIAL / "package_audit"
REFERENCE = json.loads((TRIAL / "case_trial/reference.json").read_text(encoding="utf-8"))


def test_named_package_imports_unchanged(tmp_path):
    create_app(_make_patch_settings(tmp_path))
    pid = runtime.invoke_tool("aieng.create_project", {"name": "post"})["id"]
    source = AUDIT / "named_cases.aieng"
    out = runtime.invoke_tool("aieng.convert", {"project_id": pid, "sourcePath": str(source)})
    assert out["ok"], out
    assert Path(out["out_path"]).read_bytes() == source.read_bytes()


@pytest.fixture
def project(tmp_path):
    settings = _make_patch_settings(tmp_path)
    create_app(settings)
    project = save_project(settings, default_project("post"))
    project["aieng_file"] = "post.aieng"
    save_project(settings, project)
    package = project_dir(settings, project["id"]) / "post.aieng"
    shutil.copyfile(AUDIT / "named_cases.aieng", package)
    return project["id"], package


def _report(project):
    pid, package = project
    before = package.read_bytes()
    out = runtime.invoke_tool("report.generate", {"project_id": pid})
    assert out["ok"], out
    assert package.read_bytes() == before
    assert out["claim_advancement"] == "none"
    html = Path(out["report_path"]).read_text(encoding="utf-8")
    result = out["summary"].get("step_load_cases")
    if result is not None:
        assert result["decision"].lower() in _text(html)
        assert "no strength verification" in result["scope"].lower()
        assert "no strength verification" in _text(html)
    return result, html


def _text(html):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", html)).lower().split())


def _edit(package, change):
    """Alter only the named evidence under test, leaving cached verdicts intact."""
    with ZipFile(package) as z:
        data = {key: z.read(key) for key in z.namelist()}
    path = json.loads(data["manifest.json"])["resources"]["results"]["step_load_cases"]
    screen = json.loads(data[path])
    change(screen, data)
    data[path] = json.dumps(screen)
    with ZipFile(package, "w", ZIP_DEFLATED) as z:
        for key, value in data.items():
            z.writestr(key, value)


@pytest.mark.parametrize("reverse", [False, True])
def test_named_screen_not_last_run_or_combined_force(project, reverse):
    _, package = project

    def reorder(screen, data):
        screen["expected_cases"].reverse()
        screen["cases"] = dict(reversed(screen["cases"].items()))

    if reverse:
        _edit(package, reorder)
    with ZipFile(package) as z:
        path = json.loads(z.read("manifest.json"))["resources"]["results"]["step_load_cases"]
        saved = json.loads(z.read(path))

    result, html = _report(project)
    assert result["status"] == "ok" and result["verdict"] == "unverified"
    assert result["convergence"] == "unverified_single_mesh"
    assert result["thinning_allowed"] is False
    assert result["evidence_path"] == path
    assert result["allowable_mpa"] == 20 and result["displacement_limit_mm"] == 0.04
    assert set(result["expected_cases"]) == set(result["evaluated_cases"]) == {"X", "Y"}
    assert set(result["cases"]) == {"X", "Y"}
    for name, row in result["cases"].items():
        assert row["run_id"] == saved["cases"][name]["run_id"]
        assert row["simultaneous_loads"] == [REFERENCE["loads"][name]]
        assert row["run_id"] in html

    text = _text(html)
    assert "independent" in text and ("together" in text or "simultaneous" in text)
    assert "within limits on this mesh" in result["decision"].lower()
    assert "unverified" in text
    rows = [_text(row) for row in re.findall(r"<tr\b.*?</tr>", html, re.S)]
    scopes = {r["name"]: r for r in result["regions"]}
    assert set(scopes) == {"east", "north"}
    scopes["whole part"] = result["whole_part"]
    for scope, name in (("whole part", "X"), ("east", "X"), ("north", "Y")):
        row = scopes[scope]
        ref = REFERENCE["reference"][name]
        if scope != "whole part":
            ref = ref["regions"][scope]
        assert row["verdict"] == "unverified" and not row["missing_evidence"]
        assert row["stress_case"] == row["displacement_case"] == row["governing_case"] == name
        assert row["governing_metric"] == "stress"
        assert row["stress_mpa"] == pytest.approx(ref["peak_mpa"], abs=5e-5)
        assert row["displacement_mm"] == pytest.approx(ref["displacement_mm"], abs=5e-7)
        assert row["stress_margin_mpa"] == pytest.approx(20 - row["stress_mpa"])
        assert row["displacement_margin_mm"] == pytest.approx(0.04 - row["displacement_mm"])
        run = saved["cases"][name]["run_id"]
        assert any(scope in r and name.lower() in r.split() and run in r and "stress" in r
                   and "within limits" in r for r in rows)
        for metric, unit, value, limit in (
            ("stress", "mpa", row["stress_mpa"], 20),
            ("displacement", "mm", row["displacement_mm"], 0.04),
        ):
            assert row[f"{metric}_ratio"] == pytest.approx(value / limit)
            actuals = [float(v) for r in rows if metric in r and run in r
                       for v in re.findall(rf"(\d+\.\d+)\s*{unit}\b", r)]
            assert pytest.approx(value, rel=1e-4) in actuals


@pytest.mark.parametrize("change", [{"force_n": 150}, {"direction": "-X"}, {"direction": "+Y"}, {"at": "+Y"}])
def test_wrong_force_cannot_relabel_run(project, change):
    pid, package = project
    _edit(package, lambda screen, data: screen["cases"]["X"]["simultaneous_loads"][0].update(change))
    result, html = _report(project)
    inspection = runtime.invoke_tool("aieng.inspect_package", {"project_id": pid})["step_load_cases"]
    for screen in (result, inspection):
        assert screen["status"] == screen["verdict"] == "incomplete"
        assert screen["evaluated_cases"] == ["Y"]
        assert set(screen["cases"]["X"]) == {"simultaneous_loads"}
        assert any("X:" in issue and "force" in issue and "run_001" in issue for issue in screen["issues"])
    assert result["issues"] == inspection["issues"]
    assert result["issues"][0] in html


@pytest.mark.parametrize("destination", [1, 82])
def test_shifted_force_with_unchanged_resultant(project, destination):
    def shift(screen, data):
        path = "simulation/runs/run_001/solver_input.inp"
        deck = data[path].decode()
        # Move to the opposite end (also change the set), or another loaded node.
        if destination == 1:
            before, members = deck.split("NSET=LOAD_001\n")
            deck = before + "NSET=LOAD_001\n" + members.replace("80, 81, 82,", "80, 1, 82,", 1)
        deck = deck.replace("*CLOAD\n81,", f"*CLOAD\n{destination},")
        data[path] = deck.encode()
        screen["cases"]["X"]["evidence_sha256"][path] = hashlib.sha256(data[path]).hexdigest()

    _edit(project[1], shift)
    result, _ = _report(project)
    assert result["status"] == "incomplete"
    assert result["evaluated_cases"] == ["Y"]
    assert any("force" in issue and "run_001" in issue for issue in result["issues"])


def test_two_forces_on_one_face_still_refer_to_one_case(project):
    # Split the recorded 100 N without changing the resultant or the saved run.
    forces = [dict(REFERENCE["loads"]["X"], force_n=n) for n in (40, 60)]
    _edit(project[1], lambda screen, data: screen["cases"]["X"].update(simultaneous_loads=forces))
    result, html = _report(project)
    assert result["status"] == "ok" and set(result["evaluated_cases"]) == {"X", "Y"}
    assert result["cases"]["X"]["simultaneous_loads"] == forces
    items = [_text(item) for item in re.findall(r"<li\b.*?</li>", html, re.S)]
    assert any([float(n) for n in re.findall(r"(\d+(?:\.\d+)?)\s*n\b", item)] == [40, 60]
               for item in items if "run_001" in item)


@pytest.mark.parametrize("control", [
    "allowable_mpa", "displacement_limit_mm", "revision", "failed", "missing_frd",
    "empty_regions", "missing_metric",
])
def test_incomplete_even_with_cached_positive_margins(project, control):
    def damage(screen, data):
        if control in ("allowable_mpa", "displacement_limit_mm"):
            del screen[control]
        elif control == "revision":
            key = "state/revalidation_status.json"
            state = json.loads(data[key])
            state["current_geometry_revision"] += 1
            data[key] = json.dumps(state)
        elif control == "failed":
            screen["cases"]["X"]["status"] = "error"
        elif control == "missing_frd":
            del data["simulation/runs/run_001/outputs/result.frd"]
        elif control == "empty_regions":
            screen["regions"] = []
        elif control == "missing_metric":
            del screen["cases"]["Y"]["regions"]["north"]["stress_mpa"]

    _edit(project[1], damage)
    result, html = _report(project)
    assert result["status"] == result["verdict"] == "incomplete"
    assert result["issues"] and result["thinning_allowed"] is False
    before = project[1].read_bytes()
    inspection = runtime.invoke_tool("aieng.inspect_package", {"project_id": project[0]})
    assert project[1].read_bytes() == before
    screen = inspection["step_load_cases"]
    assert screen["status"] == screen["verdict"] == "incomplete"
    assert screen["issues"] == result["issues"]
    assert not screen["whole_part"] and not screen["regions"]
    reason = {"allowable_mpa": "stress allowable", "displacement_limit_mm": "displacement limit",
              "empty_regions": "named boxes"}.get(control)
    if reason:
        assert reason in " ".join(result["issues"]) and reason in html
    if control in ("failed", "missing_frd"):
        assert result["evaluated_cases"] == ["Y"]
    assert "incomplete" in result["decision"].lower()


@pytest.mark.parametrize(("limit", "value", "metric", "margin"), [
    ("allowable_mpa", 15, "stress", "stress_margin_mpa"),
    ("displacement_limit_mm", 0.03, "displacement", "displacement_margin_mm"),
])
def test_tighter_limit_overrides_saved_verdict(project, limit, value, metric, margin):
    _edit(project[1], lambda screen, data: screen.update({limit: value}))
    result, html = _report(project)
    assert result[limit] == value and result["verdict"] == "exceeds_limit"
    assert result["thinning_allowed"] is False
    whole = result["whole_part"]
    assert whole["governing_metric"] == metric and whole[margin] < 0
    assert all(r["verdict"] == "unverified" for r in result["regions"])
    assert "exceeds" in result["decision"].lower()


def test_slight_overrun_stays_visible_at_display_precision(project):
    _edit(project[1], lambda screen, data: screen.update(allowable_mpa=16.5204))
    result, html = _report(project)
    assert result["verdict"] == "exceeds_limit"
    assert result["whole_part"]["stress_ratio"] > 1
    assert "&gt;100%" in html


def test_unindexed_legacy_runs_do_not_imply_named_cases(project):
    shutil.copyfile(AUDIT / "post.aieng", project[1])
    result, html = _report(project)
    assert result is None
    assert "within limits on this mesh" not in _text(html)
