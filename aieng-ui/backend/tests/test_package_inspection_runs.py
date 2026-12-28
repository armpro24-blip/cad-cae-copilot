import zipfile
from pathlib import Path

import pytest

from aieng.cae_preprocessing_summary import generate_preprocessing_summary
from aieng.cae_result_summary import generate_cae_result_summary
from aieng.cae_simulation_run_summary import generate_simulation_run_summary
from app.package_inspection import build_cae_review_report


@pytest.mark.parametrize("archived", [True, False])
@pytest.mark.parametrize("missing_load", [False, True])
def test_review_prioritizes_archived_results(tmp_path: Path, archived: bool, missing_load: bool) -> None:
    package = tmp_path / "mixed.aieng"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", "{}")
        for item in ("materials", "loads", "boundary_conditions"):
            if missing_load and item == "loads":
                continue
            archive.writestr(f"simulation/cae_imports/parsed_{item}.json", "{}")
        archive.writestr("simulation/mesh/mesh_metadata.json", "{}")
        archive.writestr("simulation/solver_settings.json", "{}")
        if archived:
            archive.writestr("simulation/runs/a/outputs/result.frd", b"data")
            archive.writestr("simulation/runs/b/solver_run.json", '{"run_id":"b","state":"completed"}')
    report = build_cae_review_report(
        package_path=package,
        project_id="mixed",
        preprocessing_summary=generate_preprocessing_summary(package),
        simulation_run_summary=generate_simulation_run_summary(package),
        result_summary=generate_cae_result_summary(package),
        revalidation_status=None,
    )
    markdown = report["markdown"]
    if missing_load:
        assert "Add missing setup artifacts: loads." in markdown
    else:
        assert "Add missing setup artifacts" not in markdown
    if not archived:
        if not missing_load:
            assert "execute simulation" in markdown and "run external solver" in markdown
        assert "Review archived" not in markdown
        return
    for key in ("preprocessing", "simulation_run", "result"):
        actions = report["source_summaries"][key]["llm_summary"]["recommended_next_actions"]
        assert actions[0].startswith("Review archived")
        assert "execute simulation" not in str(actions) and "run external solver" not in str(actions)
    assert "Archived FRD results" in report["summary"]
    assert "Archived FRD results" in markdown and "Run IDs: a" in markdown
    assert "Convergence unknown for 1 recorded run" in markdown
    assert markdown.count("Review archived") == 1
    assert "execute simulation" not in markdown and "run external solver" not in markdown
