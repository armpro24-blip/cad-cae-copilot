"""The entry points must give the same answer about results (P0-1).

Measured on the 44 packages in `aieng-ui/data/projects` before this change:

  8 packages carry results. On every one of them,
      agent_context.cae.results_available          = False
      agent_context.cae.artifact_detection.has_results = True
  and the `/engineering-action-plan` endpoint's own `has_results` = False
  (that endpoint was removed in the 2026-12 trim, #579),
  because it checked ONLY `simulation/results_summary.json` — a path that
  exists in 0 of the 44.

Three fields, three definitions, two of them structurally unable to be true.
An agent cannot be asked to guess which boolean means what.

These tests build the package shapes by hand rather than reading the real
projects: the data directory is not a fixture, and a test that depends on it
stops being reproducible the moment someone deletes a project.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


def _evidence_entry(path: str, kind: str, exists: bool = True) -> dict:
    """The entry shape `aieng_bridge._upsert_evidence` writes."""
    return {
        "id": path.replace("/", "_").replace(".", "_"),
        "path": path,
        "kind": kind,
        "role": "solver_run_metadata",
        "exists": exists,
        "supports": ["numerical_result_source"] if exists else [],
    }


def _package_with_results(tmp_path: Path) -> Path:
    """A package shaped like the eight real ones that carry results."""
    package = tmp_path / "solved.aieng"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("results/result_summary.json", json.dumps({"metrics": {}}))
        zf.writestr("results/computed_metrics.json", json.dumps({"metrics": {}}))
        zf.writestr("results/evidence_index.json", json.dumps({
            "schema_version": "0.1",
            "evidence_type": "cae",
            "entries": [
                _evidence_entry("results/computed_metrics.json", "computed_metrics"),
                _evidence_entry("simulation/runs/run_001/solver_run.json", "result"),
                _evidence_entry("graph/constraints.json", "setup", exists=False),
            ],
        }))
        zf.writestr("simulation/runs/run_001/solver_run.json", json.dumps(
            {"state": "completed", "solved": True}))
    return package


@pytest.mark.parametrize("case", ["summary", "failed", "partial", "unsolved", "completed", "mixed"])
def test_refresh_distinguishes_run_records_from_results(tmp_path: Path, case: str) -> None:
    from aieng.cae_result_summary import read_result_evidence, read_solver_evidence
    from aieng.results.cae_catalog import read_evidence_view
    from aieng.results.evidence_writer import _build_evidence_scaffold
    from app.aieng_bridge import refresh_cae_result_summary
    from app.package_inspection import package_summary_fallback

    package = tmp_path / "audit.aieng"
    failed = "simulation/runs/run_002/"
    valid = "simulation/runs/run_001/"
    partial = failed + "outputs/result.frd"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", "{}")
        if case == "summary":
            zf.writestr("results/result_summary.json", "{}")
        if case in ("mixed", "completed"):
            zf.writestr(valid + "solver_run.json", json.dumps({"state": "completed", "solved": True}))
            if case == "mixed":
                zf.writestr(valid + "outputs/result.frd", "valid")
        if case not in ("summary", "completed"):
            zf.writestr(failed + "solver_run.json", json.dumps({
                "state": "completed" if case == "unsolved" else "failed",
                "solved": False, "return_code": 0 if case == "unsolved" else -1,
                "errors": ["historical timeout"],
            }))
        if case in ("partial", "unsolved", "mixed"):
            zf.writestr(partial, "partial")
            zf.writestr("results/field_regions.json", json.dumps({"source_frd": partial}))
            zf.writestr("results/field_summary.json", json.dumps({"source": {"source_frd": partial}}))
            zf.writestr("results/computed_metrics.json", json.dumps({
                "metrics_source": {"source_files": [partial]} if case == "partial" else {"run_id": "run_002"},
                "load_cases": [{"metrics": {"max_displacement": {"value": 99}}}],
            }))

        if case == "partial":
            ledger = _build_evidence_scaffold(set(), None, None)
            ledger["evidence_items"].append({
                "evidence_id": "raw", "evidence_type": "solver_result",
                "artifact": {"path": partial, "kind": "result_file"},
                "producer": {"kind": "external_solver"}, "claim_support": [],
                "verification": {"status": "available"},
            })
            zf.writestr("results/evidence_index.json", json.dumps(ledger))

    usable = case == "mixed"
    for _ in range(2):
        refresh_cae_result_summary(package, aieng_root=_WORKSPACE_ROOT / "aieng")
        with zipfile.ZipFile(package) as zf:
            view = read_evidence_view(zf)
            reading = read_result_evidence(view)
            assert reading["registered"] is usable
            assert reading["result_entry_count"] == int(usable)
            summary = json.loads(zf.read("results/result_summary.json"))
            assert summary["status"]["has_results"] is usable
            assert (summary["status"]["mode"] == "cae_result") is usable
            assert not summary["computed_values"]["extrema_computed"]
            assert read_solver_evidence(zf)["completed_run_count"] == int(case in ("mixed", "completed"))
            if case not in ("summary", "completed"):
                rows = {e["path"]: e for e in view["entries"]}
                assert rows[failed + "solver_run.json"]["exists"]
                assert "historical timeout" in zf.read(failed + "solver_run.json").decode()
                if case == "partial":
                    assert json.loads(zf.read("results/evidence_index.json")) == ledger
                if case in ("partial", "unsolved", "mixed"):
                    assert rows[partial]["exists"] and rows[partial]["supports"] == ["audit"]
        cae = package_summary_fallback(package)["cae"]
        assert cae["results_available"] is usable
        assert cae["result_evidence_count"] == int(usable)


@pytest.mark.parametrize("copies, planned, expected", [
    (0, False, False),
    (1, False, True),
    (2, False, False),
    (1, True, False),
])
def test_inspection_checks_saved_catalog(tmp_path: Path, copies: int, planned: bool, expected: bool) -> None:
    from aieng.results.cae_catalog import CAE_CATALOG_PATH, EVIDENCE_INDEX_PATH
    from app.package_inspection import package_summary_fallback

    package = tmp_path / "saved.aieng"
    path = "simulation/runs/run_001/outputs/result.frd"
    catalog = {"entries": [_evidence_entry(path, "result", exists=not planned)]}
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", "{}")
        zf.writestr(EVIDENCE_INDEX_PATH, json.dumps({"evidence_items": []}))
        zf.writestr(CAE_CATALOG_PATH, json.dumps(catalog))
        if copies:
            zf.writestr(path, "first")
        if copies == 2:
            with pytest.warns(UserWarning, match="Duplicate name"):
                zf.writestr(path, "second")

    before = package.read_bytes()
    cae = package_summary_fallback(package)["cae"]
    assert cae["evidence"][0]["artifact_exists"] is expected
    assert cae["results_available"] is expected
    assert package.read_bytes() == before


class TestTheEntryPointsAgree:
    @staticmethod
    def _cae_payload(package: Path) -> dict:
        from app.package_inspection import summarize_cae_payload

        def member(name: str):
            with zipfile.ZipFile(package) as zf:
                if name not in zf.namelist():
                    return None
                return json.loads(zf.read(name))

        return summarize_cae_payload(
            constraints=None,
            parsed_materials=None,
            parsed_boundary_conditions=None,
            parsed_loads=None,
            cae_mapping=None,
            evidence_index=member("results/evidence_index.json"),
            validation_status=None,
        )

    def test_a_package_with_results_reports_results_available(self, tmp_path: Path) -> None:
        """Was False on all 8 real packages that have results."""
        from aieng.cae_artifact_detector import detect_cae_artifacts

        package = _package_with_results(tmp_path)
        payload = self._cae_payload(package)

        assert payload["results_available"] is True, payload
        assert detect_cae_artifacts(package)["has_results"] is True
        assert payload["evidence_index_shape"] == "entries"

    def test_the_evidence_list_is_populated_too(self, tmp_path: Path) -> None:
        """`evidence_count` was 0 for every real package, for the same reason."""
        payload = self._cae_payload(_package_with_results(tmp_path))

        assert payload["evidence_count"] == 3, payload
        assert payload["result_evidence_count"] == 1, payload  # metrics, not the run record
        paths = [item["artifact_path"] for item in payload["evidence"]]
        assert "results/computed_metrics.json" in paths, paths

    def test_a_planned_artifact_is_carried_but_not_counted(self, tmp_path: Path) -> None:
        payload = self._cae_payload(_package_with_results(tmp_path))
        planned = [i for i in payload["evidence"] if i["artifact_exists"] is False]
        assert len(planned) == 1, "the placeholder must still be visible"
        assert "graph/constraints.json" == planned[0]["artifact_path"]

    def test_a_package_with_no_index_answers_unknown_not_no(self) -> None:
        """36 of the 44 packages are in this state; None is the honest answer."""
        from app.package_inspection import summarize_cae_payload

        payload = summarize_cae_payload(
            constraints=None, parsed_materials=None, parsed_boundary_conditions=None,
            parsed_loads=None, cae_mapping=None, validation_status=None,
            evidence_index=None,
        )
        assert payload["results_available"] is None, payload
        assert payload["evidence_index_shape"] is None

    def test_an_index_with_no_result_evidence_answers_no(self, tmp_path: Path) -> None:
        from app.package_inspection import summarize_cae_payload

        payload = summarize_cae_payload(
            constraints=None, parsed_materials=None, parsed_boundary_conditions=None,
            parsed_loads=None, cae_mapping=None, validation_status=None,
            evidence_index={"entries": [_evidence_entry("task/spec.yaml", "task")]},
        )
        assert payload["results_available"] is False, payload


class TestTheFieldAndMetricStates:
    """The other two states P0-1 asks to separate."""

    @staticmethod
    def _payload(**overrides):
        from app.package_inspection import summarize_cae_payload

        base = dict(
            package_members=None, computed_metrics=None, constraints=None,
            parsed_materials=None, parsed_boundary_conditions=None,
            parsed_loads=None, cae_mapping=None, evidence_index=None,
            validation_status=None,
        )
        return summarize_cae_payload(**{**base, **overrides})

    def test_available_fields_reports_what_the_package_carries(self) -> None:
        payload = self._payload(package_members=[
            "results/fields/displacement.summary.json",
            "results/fields/stress.summary.json",
            "geometry/source.py",
        ])
        assert payload["available_fields"] == ["displacement", "stress"]

    def test_a_target_that_merely_mentions_stress_is_not_a_field(self) -> None:
        """The defect: it was derived from constraints, not from field data.

        A project with design targets and no solver run reported
        `available_fields: ["stress"]`, which an agent would reasonably read as
        "there is a stress field to look at".
        """
        payload = self._payload(
            package_members=["geometry/source.py"],
            constraints={"constraints": [
                {"metric": "max_von_mises_stress", "type": "max"},
                {"metric": "max_displacement", "type": "max"},
            ]},
        )
        assert payload["available_fields"] == [], payload["available_fields"]
        assert payload["constraints_count"] == 2, "the targets are still reported"

    def test_metrics_parsed_is_tri_state(self) -> None:
        assert self._payload()["metrics_parsed"] is None
        assert self._payload(computed_metrics={"load_cases": []})["metrics_parsed"] is False
        parsed = self._payload(computed_metrics={"load_cases": [
            {"metrics": {"max_displacement": {"value": 0.14, "unit": "mm"}}}
        ]})
        assert parsed["metrics_parsed"] is True
        assert parsed["parsed_metric_names"] == ["max_displacement"]

    def test_a_metric_slot_with_no_value_is_not_parsed(self) -> None:
        payload = self._payload(computed_metrics={"load_cases": [
            {"metrics": {"max_displacement": {"value": None, "unit": "mm"}}}
        ]})
        assert payload["metrics_parsed"] is False, payload


def test_every_separated_state_reaches_the_agent(tmp_path) -> None:
    """`_cae_block` is an explicit allow-list, and it silently drops what it omits.

    `evidence_index_shape` was defined by the producer in #530 and never listed
    here, so it never reached an agent — a state defined and then lost one call
    later is not a defined state.
    """
    from app.agent_context import _cae_block

    producer_states = {
        "results_available": True,
        "metrics_parsed": True,
        "parsed_metric_names": ["max_displacement"],
        "evidence_index_shape": "entries",
        "available_fields": ["displacement"],
    }
    block = _cae_block({"cae": producer_states}, {})

    for key, value in producer_states.items():
        assert block[key] == value, f"{key} was dropped between producer and agent"


def test_parsed_metric_names_is_bounded_by_compaction() -> None:
    """The CAE block has a token budget; a new unbounded list breaks it.

    `compact_cae_block` truncates the long lists it knows about. A list added
    to the payload and not to that loop can hold the block above budget no
    matter how much else is trimmed.
    """
    from app.cae_payload_profile import _MAX_LIST_LENGTH, compact_cae_block

    # Compaction only engages above the token budget, so the block has to be
    # genuinely oversized — a small one would pass this test without the fix.
    block = {
        "present": True,
        "parsed_metric_names": [
            f"max_von_mises_stress_on_a_long_feature_name_{i}" for i in range(400)
        ],
    }
    compacted = compact_cae_block(block, max_tokens=64, label="test")
    assert compacted is not block, "the premise: this block must exceed the budget"

    names = compacted["parsed_metric_names"]
    assert len(names) == _MAX_LIST_LENGTH + 1, len(names)
    assert names[-1] == {"_truncated": True, "original_count": 400}
