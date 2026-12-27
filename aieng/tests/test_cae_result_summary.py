"""Tests for cae_result_summary."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from aieng.cae_result_summary import (
    FIELD_SUMMARY_DISPLACEMENT_PATH,
    FIELD_SUMMARY_STRESS_PATH,
    generate_cae_result_summary,
    generate_evidence_index,
    generate_postprocessing_markdown,
    read_result_evidence,
    write_cae_result_summary_package,
)
from aieng.results.cae_catalog import CAE_CATALOG_PATH, EVIDENCE_INDEX_PATH, evidence_entries, read_evidence_view
from aieng.results.evidence_writer import _build_evidence_scaffold
from aieng.schema_versions import CAE_RESULT_SUMMARY_SCHEMA, EVIDENCE_INDEX_SCHEMA


def _build_package(tmp_path: Path, members: dict[str, bytes]) -> Path:
    pkg = tmp_path / "test.aieng"
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "test", "resources": {}}))
        for name, data in members.items():
            zf.writestr(name, data)
    return pkg


class TestGenerateCaeResultSummary:
    def test_cad_only_package(self, tmp_path: Path) -> None:
        pkg = _build_package(tmp_path, {})
        result = generate_cae_result_summary(pkg)
        assert result["schema_version"] == CAE_RESULT_SUMMARY_SCHEMA
        assert result["summary_type"] == "cae_postprocessing"
        assert result["status"]["mode"] == "cad_only"
        assert result["computed_values"]["extrema_computed"] is False
        assert result["computed_values"]["max_displacement"] is None
        assert result["llm_summary"]["one_line"] == "CAD-only package; no CAE artifacts detected."
        assert any("CAD-only" in w for w in result["status"]["warnings"])
        assert result["load_cases"] == []
        assert result["solver_settings"] is None
        assert result["field_metadata"] is None
        assert result["source"]["solver"] == "external_or_unknown"

    @pytest.mark.parametrize("with_evidence", [False, True])
    def test_portable_plan_preview_only(self, tmp_path: Path, with_evidence: bool) -> None:
        members = {"engineering_context/multi_load.json": b"unverified"}
        if with_evidence:
            members["engineering_context/evidence/manifest.json"] = b'{"solved":true}'
        result = generate_cae_result_summary(_build_package(tmp_path, members))
        status = result["status"]
        assert status["mode"] == "cad_only"
        assert not status["has_cae_setup"] and not status["has_results"] and not status["has_validation"]
        assert status["solved"] is None
        assert "unverified" in " ".join(status["warnings"]).lower()
        summary = result["llm_summary"]
        assert "portable plan" in summary["one_line"]
        assert "No CAE setup or result artifacts present." not in summary["key_findings"]
        assert ("evidence manifest" in summary["one_line"]) == with_evidence
        assert summary["recommended_next_actions"] == ["Open the zero-solve imported preview in Workbench."]

    def test_cae_setup_package(self, tmp_path: Path) -> None:
        pkg = _build_package(
            tmp_path,
            {
                "graph/constraints.json": b"{}",
                "simulation/cae_imports/parsed_materials.json": b"[]",
            },
        )
        result = generate_cae_result_summary(pkg)
        assert result["status"]["mode"] == "cae_setup"
        assert result["status"]["has_cae_setup"] is True
        assert result["status"]["has_mesh"] is False
        assert result["computed_values"]["extrema_computed"] is False
        assert "setup" in result["llm_summary"]["one_line"].lower()

    def test_cae_result_package(self, tmp_path: Path) -> None:
        pkg = _build_package(
            tmp_path,
            {
                "results/fields/von_mises_stress.vtu": b"<xml/>",
                "results/fields/displacement.vtu": b"<xml/>",
            },
        )
        result = generate_cae_result_summary(pkg)
        assert result["status"]["mode"] == "cae_result"
        assert result["status"]["has_fields"] is True
        assert result["artifacts"]["field_files"] == [
            "results/fields/displacement.vtu",
            "results/fields/von_mises_stress.vtu",
        ]
        assert result["computed_values"]["extrema_computed"] is False
        findings = result["llm_summary"]["key_findings"]
        assert any("field" in f.lower() for f in findings)

    def test_cae_validation_package(self, tmp_path: Path) -> None:
        pkg = _build_package(
            tmp_path,
            {
                "validation/status.yaml": b"status: ok",
            },
        )
        result = generate_cae_result_summary(pkg)
        assert result["status"]["mode"] == "cae_validation"
        assert result["status"]["has_validation"] is True

    def test_limitations_include_honesty(self, tmp_path: Path) -> None:
        pkg = _build_package(tmp_path, {"results/fields/safety_factor.vtu": b"<xml/>"})
        result = generate_cae_result_summary(pkg)
        limitations = result["llm_summary"]["limitations"]
        assert any("artifact presence only" in lim for lim in limitations)
        assert any("numerical extrema were not computed" in lim for lim in limitations)

    def test_file_not_found(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            generate_cae_result_summary(tmp_path / "missing.aieng")

    def test_reads_solver_metadata(self, tmp_path: Path) -> None:
        solver_meta = json.dumps({"solver": "calculix", "software": "CalculiX 2.20", "source_files": ["job.inp"]})
        pkg = _build_package(
            tmp_path,
            {
                "results/fields/displacement.vtu": b"<xml/>",
                "results/solver_metadata.json": solver_meta.encode(),
            },
        )
        result = generate_cae_result_summary(pkg)
        assert result["source"]["solver"] == "calculix"
        assert result["source"]["software"] == "CalculiX 2.20"
        assert result["source"]["source_files"] == ["job.inp"]
        assert "calculix" in result["llm_summary"]["one_line"].lower()
        findings = result["llm_summary"]["key_findings"]
        assert any("calculix" in f.lower() for f in findings)

    def test_reads_field_metadata(self, tmp_path: Path) -> None:
        field_meta = json.dumps({"fields": [{"name": "S", "type": "stress"}], "format": "vtu"})
        pkg = _build_package(
            tmp_path,
            {
                "results/fields/von_mises_stress.vtu": b"<xml/>",
                "results/field_metadata.json": field_meta.encode(),
            },
        )
        result = generate_cae_result_summary(pkg)
        assert result["field_metadata"] is not None
        assert result["field_metadata"]["count"] == 1
        assert result["field_metadata"]["format"] == "vtu"

    def test_reads_solver_settings(self, tmp_path: Path) -> None:
        settings = json.dumps({"solver_type": "calculix", "analysis_type": "static", "parameters": {"steps": 10}})
        pkg = _build_package(
            tmp_path,
            {
                "simulation/solver_settings.json": settings.encode(),
            },
        )
        result = generate_cae_result_summary(pkg)
        assert result["solver_settings"] is not None
        assert result["solver_settings"]["solver_type"] == "calculix"
        assert result["solver_settings"]["analysis_type"] == "static"
        assert result["solver_settings"]["parameters"]["steps"] == 10

    def test_reads_load_cases(self, tmp_path: Path) -> None:
        lc1 = json.dumps({"id": "lc1", "name": "Force X", "type": "force", "magnitude": 1000, "unit": "N"})
        lc2 = json.dumps({"name": "Pressure Y", "type": "pressure", "magnitude": 5, "unit": "MPa"})
        pkg = _build_package(
            tmp_path,
            {
                "simulation/load_cases/lc1.json": lc1.encode(),
                "simulation/load_cases/lc2.json": lc2.encode(),
            },
        )
        result = generate_cae_result_summary(pkg)
        assert len(result["load_cases"]) == 2
        ids = {lc["id"] for lc in result["load_cases"]}
        assert ids == {"lc1", "Pressure Y"}
        names = {lc["name"] for lc in result["load_cases"]}
        assert "Force X" in names
        assert "Pressure Y" in names
        types = {lc["type"] for lc in result["load_cases"]}
        assert types == {"force", "pressure"}
        # Verify key findings mention load cases
        findings = result["llm_summary"]["key_findings"]
        assert any("load case" in f.lower() for f in findings)

    def test_ignores_malformed_json(self, tmp_path: Path) -> None:
        pkg = _build_package(
            tmp_path,
            {
                "results/solver_metadata.json": b"not json",
                "results/field_metadata.json": b"{bad",
                "simulation/solver_settings.json": b"[]",
                "simulation/load_cases/bad.json": b"not json",
            },
        )
        result = generate_cae_result_summary(pkg)
        assert result["source"]["solver"] == "external_or_unknown"
        assert result["field_metadata"] is None
        assert result["solver_settings"] is None
        assert result["load_cases"] == []

    # Phase 6 computed metrics tests

    def test_no_computed_metrics_preserves_extrema_false(self, tmp_path: Path) -> None:
        pkg = _build_package(tmp_path, {"results/fields/von_mises_stress.vtu": b"<xml/>"})
        result = generate_cae_result_summary(pkg)
        assert result["computed_values"]["extrema_computed"] is False
        assert result["computed_values"]["max_displacement"] is None
        assert result["computed_values"]["max_von_mises_stress"] is None

    def test_valid_computed_metrics_sets_extrema_true(self, tmp_path: Path) -> None:
        computed = json.dumps({
            "schema_version": "0.1",
            "metrics_source": {"tool": "freecad_postprocessor", "software": "FreeCAD FEM"},
            "load_cases": [
                {
                    "id": "lc1",
                    "metrics": {
                        "max_von_mises_stress": {"value": 187.4, "unit": "MPa", "field": "von_mises_stress"},
                        "max_displacement": {"value": 0.82, "unit": "mm", "field": "displacement_magnitude"},
                        "minimum_safety_factor": {"value": 1.33, "unit": None, "basis": "yield_strength / max_von_mises_stress"},
                    },
                }
            ],
        })
        pkg = _build_package(tmp_path, {"results/computed_metrics.json": computed.encode()})
        result = generate_cae_result_summary(pkg)
        assert result["computed_values"]["extrema_computed"] is True
        assert result["computed_values"]["source"] == "results/computed_metrics.json"
        assert result["computed_values"]["computed_by"] == "freecad_postprocessor"
        assert result["computed_values"]["max_von_mises_stress"]["value"] == 187.4
        assert result["computed_values"]["max_displacement"]["value"] == 0.82
        assert result["computed_values"]["minimum_safety_factor"]["value"] == 1.33
        assert result["result_contract"]["claim_tier"] == "imported_computed_metrics"
        assert result["result_contract"]["solver_execution_evidence"] is False

    def test_legacy_rest_result_summary_normalizes_as_compatibility_metrics(self, tmp_path: Path) -> None:
        legacy = json.dumps({
            "status": "success",
            "solver": "CalculiX",
            "von_mises_max_mpa": 212.5,
            "displacement_max_mm": 0.44,
        })
        pkg = _build_package(tmp_path, {"simulation/results_summary.json": legacy.encode()})

        result = generate_cae_result_summary(pkg)

        assert result["status"]["mode"] == "cae_result"
        assert result["computed_values"]["extrema_computed"] is True
        assert result["computed_values"]["source"] == "simulation/results_summary.json"
        assert result["computed_values"]["computed_by"] == "legacy_rest_simulation_runner"
        assert result["computed_values"]["max_von_mises_stress"]["value"] == 212.5
        assert result["computed_values"]["max_von_mises_stress"]["unit"] == "MPa"
        assert result["computed_values"]["max_displacement"]["value"] == 0.44
        contract = result["result_contract"]
        assert contract["claim_tier"] == "legacy_rest_result"
        assert contract["solver_execution_evidence"] is False
        assert contract["legacy_rest_summary_path"] == "simulation/results_summary.json"
        assert "simulation/results_summary.json" in contract["source_artifacts"]

    def test_completed_solver_run_is_executed_solver_result_contract(self, tmp_path: Path) -> None:
        run = json.dumps({
            "run_id": "run_001",
            "state": "completed",
            "solved": True,
            "solver": "CalculiX",
            "input_files": ["simulation/runs/run_001/solver_input.inp"],
            "output_files": ["simulation/runs/run_001/outputs/result.frd"],
        })
        metrics = json.dumps({
            "load_cases": [
                {
                    "id": "lc1",
                    "metrics": {
                        "max_displacement": {"value": 0.12, "unit": "mm"},
                    },
                }
            ],
        })
        pkg = _build_package(
            tmp_path,
            {
                "simulation/runs/run_001/solver_run.json": run.encode(),
                "results/computed_metrics.json": metrics.encode(),
                "results/evidence_index.json": json.dumps({"evidence": []}).encode(),
            },
        )

        summary = generate_cae_result_summary(pkg)
        assert summary["status"]["mode"] == "cae_result"
        contract = summary["result_contract"]

        assert contract["claim_tier"] == "executed_solver_result"
        assert contract["solver_execution_evidence"] is True
        assert contract["completed_solver_run_ids"] == ["run_001"]
        assert "simulation/runs/run_001/solver_run.json" in contract["source_artifacts"]

        # The summary must credit the executed run in source/status/llm, not
        # report it as imported/external with "no solver executed".
        assert summary["source"]["solver"] == "CalculiX"
        assert summary["source"]["software"] == "CalculiX"
        assert summary["status"]["solved"] is True
        assert "executed" in summary["llm_summary"]["one_line"].lower()
        limitations = " ".join(summary["llm_summary"]["limitations"]).lower()
        assert "no solver was executed" not in limitations
        assert "linear static" in limitations

    def test_unreliable_mesh_blocks_the_executed_solver_result_claim(self, tmp_path: Path) -> None:
        """A completed run on a mesh that cannot resolve the answer is not a result.

        Measured on the reference cantilever: linear tets with ~1.7 elements
        through the thickness returned 48% of the analytical root stress —
        non-conservative — and this contract still read `executed_solver_result`.
        """
        run = json.dumps({
            "run_id": "run_001", "state": "completed", "solved": True,
            "solver": "CalculiX",
            "output_files": ["simulation/runs/run_001/outputs/result.frd"],
        })
        metrics = json.dumps({
            "load_cases": [{"id": "lc1", "metrics": {
                "max_von_mises_stress": {"value": 7.2, "unit": "MPa"}}}],
        })
        mesh_meta = json.dumps({
            "element_type": "C3D4", "element_order": 1,
            "accuracy": {"band": "unreliable", "elements_through_thinnest": 1.67},
        })
        pkg = _build_package(
            tmp_path,
            {
                "simulation/runs/run_001/solver_run.json": run.encode(),
                "results/computed_metrics.json": metrics.encode(),
                "simulation/mesh/mesh_metadata.json": mesh_meta.encode(),
            },
        )

        contract = generate_cae_result_summary(pkg)["result_contract"]
        assert contract["claim_tier"] == "unreliable_mesh"
        assert "non-conservative" in contract["reason"]
        assert "Re-mesh" in contract["reason"]

    def test_reliable_mesh_keeps_the_executed_solver_result_claim(self, tmp_path: Path) -> None:
        """Only 'unreliable' blocks it — a false alarm on an accurate mesh costs
        credibility exactly like missing a bad one."""
        run = json.dumps({
            "run_id": "run_001", "state": "completed", "solved": True,
            "solver": "CalculiX",
        })
        metrics = json.dumps({
            "load_cases": [{"id": "lc1", "metrics": {
                "max_von_mises_stress": {"value": 14.49, "unit": "MPa"}}}],
        })
        mesh_meta = json.dumps({
            "element_type": "C3D10", "element_order": 2,
            "accuracy": {"band": "reliable", "elements_through_thinnest": 1.67},
        })
        pkg = _build_package(
            tmp_path,
            {
                "simulation/runs/run_001/solver_run.json": run.encode(),
                "results/computed_metrics.json": metrics.encode(),
                "simulation/mesh/mesh_metadata.json": mesh_meta.encode(),
            },
        )

        contract = generate_cae_result_summary(pkg)["result_contract"]
        assert contract["claim_tier"] == "executed_solver_result"

    def test_missing_mesh_metadata_leaves_the_claim_untouched(self, tmp_path: Path) -> None:
        """Packages meshed before the accuracy block existed must not regress."""
        run = json.dumps({
            "run_id": "run_001", "state": "completed", "solved": True,
            "solver": "CalculiX",
        })
        pkg = _build_package(
            tmp_path,
            {"simulation/runs/run_001/solver_run.json": run.encode()},
        )

        contract = generate_cae_result_summary(pkg)["result_contract"]
        assert contract["claim_tier"] == "executed_solver_result"

    def test_computed_metrics_take_priority_over_legacy_rest_summary(self, tmp_path: Path) -> None:
        metrics = json.dumps({
            "metrics_source": {"tool": "frd_parser"},
            "load_cases": [
                {
                    "id": "lc1",
                    "metrics": {
                        "max_von_mises_stress": {"value": 155.0, "unit": "MPa"},
                    },
                }
            ],
        })
        legacy = json.dumps({
            "status": "success",
            "von_mises_max_mpa": 999.0,
        })
        pkg = _build_package(
            tmp_path,
            {
                "results/computed_metrics.json": metrics.encode(),
                "simulation/results_summary.json": legacy.encode(),
            },
        )

        result = generate_cae_result_summary(pkg)

        assert result["computed_values"]["source"] == "results/computed_metrics.json"
        assert result["computed_values"]["max_von_mises_stress"]["value"] == 155.0
        assert result["result_contract"]["claim_tier"] == "imported_computed_metrics"

    def test_missing_result_contract_is_unknown(self, tmp_path: Path) -> None:
        result = generate_cae_result_summary(_build_package(tmp_path, {}))

        assert result["result_contract"]["claim_tier"] == "missing_or_unknown"
        assert result["result_contract"]["solver_execution_evidence"] is False
        assert result["result_contract"]["metrics_source"] is None

    def test_computed_metrics_attach_to_matching_load_case(self, tmp_path: Path) -> None:
        lc = json.dumps({"id": "lc1", "name": "Force", "type": "force"})
        computed = json.dumps({
            "load_cases": [
                {
                    "id": "lc1",
                    "metrics": {
                        "max_von_mises_stress": {"value": 200.0, "unit": "MPa"},
                    },
                }
            ],
        })
        pkg = _build_package(
            tmp_path,
            {
                "simulation/load_cases/lc1.json": lc.encode(),
                "results/computed_metrics.json": computed.encode(),
            },
        )
        result = generate_cae_result_summary(pkg)
        lc_result = next(lc for lc in result["load_cases"] if lc["id"] == "lc1")
        assert lc_result["metrics"]["max_von_mises_stress"]["value"] == 200.0
        assert result["computed_values"]["extrema_computed"] is True

    def test_computed_metrics_unknown_load_case_preserved(self, tmp_path: Path) -> None:
        computed = json.dumps({
            "load_cases": [
                {
                    "id": "lc_unknown",
                    "metrics": {
                        "max_displacement": {"value": 1.2, "unit": "mm"},
                    },
                }
            ],
        })
        pkg = _build_package(tmp_path, {"results/computed_metrics.json": computed.encode()})
        result = generate_cae_result_summary(pkg)
        assert len(result["load_cases"]) == 1
        assert result["load_cases"][0]["id"] == "lc_unknown"
        assert result["load_cases"][0]["metrics"]["max_displacement"]["value"] == 1.2
        assert result["computed_values"]["extrema_computed"] is True

    def test_malformed_computed_metrics_adds_warning(self, tmp_path: Path) -> None:
        pkg = _build_package(tmp_path, {"results/computed_metrics.json": b"not json"})
        result = generate_cae_result_summary(pkg)
        assert result["computed_values"]["extrema_computed"] is False
        assert any("malformed" in w.lower() for w in result["status"]["warnings"])
        assert any("metrics ignored" in w.lower() for w in result["status"]["warnings"])

    def test_low_safety_factor_risk(self, tmp_path: Path) -> None:
        computed = json.dumps({
            "load_cases": [
                {
                    "id": "lc1",
                    "metrics": {
                        "minimum_safety_factor": {"value": 1.2, "unit": None},
                    },
                }
            ],
        })
        pkg = _build_package(tmp_path, {"results/computed_metrics.json": computed.encode()})
        result = generate_cae_result_summary(pkg)
        risks = result["llm_summary"]["risks"]
        assert any("low safety factor" in r.lower() for r in risks)

    def test_design_targets_compliance_true_false_unknown(self, tmp_path: Path) -> None:
        computed = json.dumps({
            "load_cases": [
                {
                    "id": "lc1",
                    "metrics": {
                        "max_von_mises_stress": {"value": 100.0, "unit": "MPa"},
                        "minimum_safety_factor": {"value": 2.0, "unit": None},
                    },
                }
            ],
        })
        targets = b"""
format_version: 0.1.0
targets:
  - id: stress_limit
    metric: max_von_mises_stress
    operator: "<="
    value: 120
    unit: MPa
  - id: sf_floor
    metric: minimum_safety_factor
    operator: ">="
    value: 2.5
  - id: displacement_bound
    metric: max_displacement
    operator: "<="
    value: 1.0
    unit: mm
claim_policy:
  targets_are_acceptance_criteria: true
  compliance_requires_evidence: true
  physical_correctness_not_claimed: true
"""
        pkg = _build_package(
            tmp_path,
            {
                "results/computed_metrics.json": computed.encode(),
                "task/design_targets.yaml": targets,
            },
        )
        result = generate_cae_result_summary(pkg)
        by_id = {item["id"]: item for item in result["targets"]["items"]}
        assert by_id["stress_limit"]["met"] is True
        assert by_id["sf_floor"]["met"] is False
        assert by_id["displacement_bound"]["met"] == "unknown"

    def test_computed_metrics_mentions_imported_in_limitations(self, tmp_path: Path) -> None:
        computed = json.dumps({
            "load_cases": [
                {
                    "id": "lc1",
                    "metrics": {
                        "max_von_mises_stress": {"value": 100.0, "unit": "MPa"},
                    },
                }
            ],
        })
        pkg = _build_package(tmp_path, {"results/computed_metrics.json": computed.encode()})
        result = generate_cae_result_summary(pkg)
        limitations = result["llm_summary"]["limitations"]
        assert any("imported" in lim.lower() for lim in limitations)
        assert any("not computed by aieng" in lim.lower() for lim in limitations)


class TestGenerateEvidenceIndex:
    def test_entries_match_artifacts(self, tmp_path: Path) -> None:
        pkg = _build_package(
            tmp_path,
            {
                "graph/constraints.json": b"{}",
                "simulation/mesh/model.vtu": b"<xml/>",
            },
        )
        evidence = generate_evidence_index(pkg)
        assert evidence["schema_version"] == EVIDENCE_INDEX_SCHEMA
        assert evidence["evidence_type"] == "cae_artifacts"
        entries_by_path = {e["path"]: e for e in evidence["entries"]}
        assert entries_by_path["graph/constraints.json"]["exists"] is True
        assert entries_by_path["simulation/mesh/model.vtu"]["exists"] is True
        assert entries_by_path["validation/status.yaml"]["exists"] is False
        # Metadata entries present even when missing
        assert "results/solver_metadata.json" in entries_by_path
        assert entries_by_path["results/solver_metadata.json"]["exists"] is False

    def test_supports_empty_when_missing(self, tmp_path: Path) -> None:
        pkg = _build_package(tmp_path, {})
        evidence = generate_evidence_index(pkg)
        for entry in evidence["entries"]:
            if not entry["exists"]:
                assert entry["supports"] == []

    def test_load_case_entries(self, tmp_path: Path) -> None:
        lc = json.dumps({"id": "lc1", "name": "Force", "type": "force"})
        pkg = _build_package(
            tmp_path,
            {
                "simulation/load_cases/lc1.json": lc.encode(),
            },
        )
        evidence = generate_evidence_index(pkg)
        entries_by_id = {e["id"]: e for e in evidence["entries"]}
        assert "load_case_lc1" in entries_by_id
        assert entries_by_id["load_case_lc1"]["kind"] == "setup"
        assert entries_by_id["load_case_lc1"]["role"] == "load_case"

    def test_computed_metrics_evidence_entry(self, tmp_path: Path) -> None:
        pkg = _build_package(tmp_path, {"results/computed_metrics.json": b"{}"})
        evidence = generate_evidence_index(pkg)
        entries_by_path = {e["path"]: e for e in evidence["entries"]}
        assert "results/computed_metrics.json" in entries_by_path
        assert entries_by_path["results/computed_metrics.json"]["exists"] is True
        assert entries_by_path["results/computed_metrics.json"]["kind"] == "computed_metrics"

    def test_solver_run_artifacts_in_evidence_index(self, tmp_path: Path) -> None:
        pkg = _build_package(tmp_path, {
            "simulation/runs/run_001/solver_run.json": b'{"solver": "CalculiX","state":"completed","solved":true}',
            "simulation/runs/run_001/outputs/result.frd": b"** CalculiX FRD\n",
        })
        evidence = generate_evidence_index(pkg)
        entries_by_path = {e["path"]: e for e in evidence["entries"]}

        sr = entries_by_path.get("simulation/runs/run_001/solver_run.json")
        assert sr is not None, "solver_run.json must appear in evidence_index"
        assert sr["kind"] == "result"
        assert sr["role"] == "solver_run_metadata"
        assert sr["exists"] is True
        assert "solver_execution_evidence" in sr["supports"]
        assert "audit" in sr["supports"]

        frd = entries_by_path.get("simulation/runs/run_001/outputs/result.frd")
        assert frd is not None, "result.frd must appear in evidence_index"
        assert frd["kind"] == "result"
        assert frd["role"] == "solver_raw_output"
        assert frd["exists"] is True
        assert "numerical_result_source" in frd["supports"]

    def test_field_summary_artifacts_in_evidence_index_when_present(self, tmp_path: Path) -> None:
        """Field summary artifacts appear in evidence_index with exists=True when present."""
        pkg = _build_package(tmp_path, {
            FIELD_SUMMARY_DISPLACEMENT_PATH: b'{"field_name": "displacement", "claim_advancement": "none"}',
            FIELD_SUMMARY_STRESS_PATH: b'{"field_name": "stress", "claim_advancement": "none"}',
        })
        evidence = generate_evidence_index(pkg)
        entries_by_path = {e["path"]: e for e in evidence["entries"]}

        disp = entries_by_path.get(FIELD_SUMMARY_DISPLACEMENT_PATH)
        assert disp is not None
        assert disp["kind"] == "field"
        assert disp["role"] == "cae_field_summary"
        assert disp["exists"] is True
        assert "displacement_extrema" in disp["supports"]
        assert "audit" in disp["supports"]

        stress = entries_by_path.get(FIELD_SUMMARY_STRESS_PATH)
        assert stress is not None
        assert stress["kind"] == "field"
        assert stress["role"] == "cae_field_summary"
        assert stress["exists"] is True
        assert "stress_extrema" in stress["supports"]

    def test_field_summary_artifacts_in_evidence_index_when_absent(self, tmp_path: Path) -> None:
        """Field summary artifacts appear in evidence_index with exists=False when absent."""
        pkg = _build_package(tmp_path, {"graph/constraints.json": b"{}"})
        evidence = generate_evidence_index(pkg)
        entries_by_path = {e["path"]: e for e in evidence["entries"]}

        disp = entries_by_path.get(FIELD_SUMMARY_DISPLACEMENT_PATH)
        assert disp is not None
        assert disp["exists"] is False
        assert disp["supports"] == []  # empty when absent

        stress = entries_by_path.get(FIELD_SUMMARY_STRESS_PATH)
        assert stress is not None
        assert stress["exists"] is False


class TestGeneratePostprocessingMarkdown:
    def test_includes_mode_and_limitations(self, tmp_path: Path) -> None:
        pkg = _build_package(tmp_path, {"results/fields/von_mises_stress.vtu": b"<xml/>"})
        summary = generate_cae_result_summary(pkg)
        evidence = generate_evidence_index(pkg)
        md = generate_postprocessing_markdown(summary, evidence)
        assert "CAE / Post-processing Summary" in md
        assert "cae_result" in md
        assert "Not computed" in md
        assert "Limitations" in md
        assert "artifact presence only" in md

    def test_cad_only_markdown(self, tmp_path: Path) -> None:
        pkg = _build_package(tmp_path, {})
        summary = generate_cae_result_summary(pkg)
        evidence = generate_evidence_index(pkg)
        md = generate_postprocessing_markdown(summary, evidence)
        assert "CAD-only" in md

    def test_includes_load_cases_and_solver(self, tmp_path: Path) -> None:
        solver_meta = json.dumps({"solver": "calculix", "software": "CalculiX 2.20"})
        lc = json.dumps({"id": "lc1", "name": "Force", "type": "force", "magnitude": 1000, "unit": "N"})
        pkg = _build_package(
            tmp_path,
            {
                "results/fields/von_mises_stress.vtu": b"<xml/>",
                "results/solver_metadata.json": solver_meta.encode(),
                "simulation/load_cases/lc1.json": lc.encode(),
            },
        )
        summary = generate_cae_result_summary(pkg)
        evidence = generate_evidence_index(pkg)
        md = generate_postprocessing_markdown(summary, evidence)
        assert "Solver:** calculix" in md
        assert "Software:** CalculiX 2.20" in md
        assert "Load cases" in md
        assert "Force" in md

    def test_includes_field_metadata(self, tmp_path: Path) -> None:
        field_meta = json.dumps({"fields": [{"name": "S"}, {"name": "U"}], "format": "vtu"})
        pkg = _build_package(
            tmp_path,
            {
                "results/field_metadata.json": field_meta.encode(),
            },
        )
        summary = generate_cae_result_summary(pkg)
        evidence = generate_evidence_index(pkg)
        md = generate_postprocessing_markdown(summary, evidence)
        assert "Field metadata" in md
        assert "Registered fields: 2" in md

    def test_computed_metrics_in_markdown(self, tmp_path: Path) -> None:
        computed = json.dumps({
            "load_cases": [
                {
                    "id": "lc1",
                    "metrics": {
                        "max_von_mises_stress": {"value": 187.4, "unit": "MPa"},
                        "max_displacement": {"value": 0.82, "unit": "mm"},
                    },
                }
            ],
        })
        pkg = _build_package(tmp_path, {"results/computed_metrics.json": computed.encode()})
        summary = generate_cae_result_summary(pkg)
        evidence = generate_evidence_index(pkg)
        md = generate_postprocessing_markdown(summary, evidence)
        assert "Imported computed metrics" in md
        assert "187.4 MPa" in md
        assert "0.82 mm" in md
        assert "Per load case" in md
        assert "lc1" in md

    @pytest.mark.parametrize("kind", ["missing", "empty", "failed", "conflict", "duplicate", "summary"])
    def test_unavailable_fields(self, tmp_path: Path, kind: str) -> None:
        frd = "simulation/runs/r/outputs/result.frd"
        members = {"validation/status.yaml": b"status: ok"}
        if kind == "summary":
            members[FIELD_SUMMARY_STRESS_PATH] = b"{}"
        elif kind != "missing":
            members[frd] = b"" if kind == "empty" else b"FRD"
        if kind in ("failed", "conflict"):
            members["simulation/runs/r/solver_run.json"] = (
                b'{"state":"failed"}' if kind == "failed"
                else b'{"run_id":"other","state":"completed","solved":true}'
            )
        pkg = _build_package(tmp_path, members)
        if kind == "duplicate":
            with zipfile.ZipFile(pkg, "a") as zf, pytest.warns(UserWarning, match="Duplicate name"):
                zf.writestr(frd, b"other")
        summary = generate_cae_result_summary(pkg)
        assert not summary["artifacts"]["archived_run_frds"]
        assert summary["status"]["warnings"]
        assert summary["llm_summary"]["risks"]
        actions = " ".join(summary["llm_summary"]["recommended_next_actions"])
        assert "Obtain field data" in actions
        assert "Review" not in actions and "Parse" not in actions

    @pytest.mark.parametrize("case", ["missing", "empty", "complete", "dat_only", "undeclared"])
    def test_declared_frd_warning_is_per_run(self, tmp_path: Path, case: str) -> None:
        members = {}
        for run_id in ("run_001", "run_002"):
            folder = f"simulation/runs/{run_id}"
            frd = f"{folder}/outputs/result.frd"
            run = {"state": "completed", "solved": True}
            if run_id == "run_002" or case == "complete":
                members[frd] = b"FRD"
            elif case == "empty":
                members[frd] = b""
            if run_id == "run_001" and case == "dat_only":
                run["output_files"] = [f"{folder}/outputs/result.dat"]
            elif run_id == "run_002" or case != "undeclared":
                run["output_files"] = [frd]
            members[f"{folder}/solver_run.json"] = json.dumps(run).encode()
        pkg = _build_package(tmp_path, members)
        summary = generate_cae_result_summary(pkg)
        md = generate_postprocessing_markdown(summary, generate_evidence_index(pkg))
        warning = "Run run_001: declared FRD output is unavailable for field review."
        unavailable = case in ("missing", "empty")
        assert summary["status"]["warnings"] == ([warning] if unavailable else [])
        assert (warning in md) == unavailable
        if unavailable:
            assert "simulation/runs/run_001/outputs/result.frd" in summary["source"]["source_files"]

    @pytest.mark.parametrize("linked", [None, "first", "missing"])
    def test_field_summary_frd_link(self, tmp_path: Path, linked: str | None) -> None:
        computed = {
            "metrics_source": {"run_id": linked},
            "load_cases": [{"id": "lc", "metrics": {"max_displacement": {"value": 2, "unit": "mm"}}}],
        }
        pkg = _build_package(tmp_path, {
            "results/computed_metrics.json": json.dumps(computed).encode(),
            "simulation/runs/first/outputs/result.frd": b"FRD",
            "simulation/runs/last/outputs/result.frd": b"FRD",
            "simulation/runs/missing/solver_run.json": b'{"state":"completed","solved":true}',
        })
        write_cae_result_summary_package(pkg, overwrite=True)
        with zipfile.ZipFile(pkg) as zf:
            md = zf.read("results/postprocessing_summary.md").decode()
            summary = json.loads(zf.read("results/result_summary.json"))
            disp = json.loads(zf.read(FIELD_SUMMARY_DISPLACEMENT_PATH))
        expected = "simulation/runs/first/outputs/result.frd" if linked == "first" else None
        assert disp["source"]["frd_path"] == expected
        assert "Archived run FRDs" in md and "Review archived FRD" in md
        assert "Standalone VTU" not in md and not summary["llm_summary"]["risks"]
        if linked == "missing":
            assert "`missing` (unconfirmed: source FRD unavailable" in md

    @pytest.mark.parametrize(("source", "expected"), [
        ({"run_id": "run_001"}, "`run_001`"),
        ({}, "unknown (no run ID recorded)"),
        ({"run_id": "run_003"}, "`run_003` (unconfirmed: no matching completed run)"),
        ({"run_id": "run_001", "source_files": ["simulation/runs/run_002/outputs/result.frd"]},
         "`run_001` (unconfirmed: conflicting source files)"),
        ({"run_id": "/private/run"}, "unconfirmed (invalid run ID)"),
    ])
    def test_metrics_run_not_inferred_from_order(self, tmp_path: Path, source: dict, expected: str) -> None:
        computed = {
            "metrics_source": source,
            "load_cases": [{"id": "lc", "metrics": {"max_displacement": {"value": 2, "unit": "mm"}}}],
        }
        run = b'{"state":"completed","solved":true}'
        pkg = _build_package(tmp_path, {
            "simulation/runs/run_001/solver_run.json": run,
            "simulation/runs/run_002/solver_run.json": run,
            "simulation/runs/run_001/outputs/result.frd": b"FRD",
            "simulation/runs/run_002/outputs/result.frd": b"FRD",
            "results/computed_metrics.json": json.dumps(computed).encode(),
        })
        md = generate_postprocessing_markdown(generate_cae_result_summary(pkg), generate_evidence_index(pkg))
        assert f"**Metrics source run:** {expected}" in [line.rstrip() for line in md.splitlines()]
        assert "2 completed runs. Run order does not establish a governing case." in md
        assert "2 mm" in md
        assert "/private" not in md

    def test_computed_metrics_source_warning_in_markdown(self, tmp_path: Path) -> None:
        computed = json.dumps({
            "metrics_source": {"source_files": ["/private/result.frd"]},
            "load_cases": [
                {
                    "id": "lc1",
                    "metrics": {
                        "max_von_mises_stress": {"value": 100.0, "unit": "MPa"},
                    },
                }
            ],
        })
        pkg = _build_package(tmp_path, {"results/computed_metrics.json": computed.encode()})
        summary = generate_cae_result_summary(pkg)
        evidence = generate_evidence_index(pkg)
        md = generate_postprocessing_markdown(summary, evidence)
        assert "Source:" in md
        assert "/private" not in md
        assert "Computed by:" in md


class TestWriteCaeResultSummaryPackage:
    def test_repeated_refresh_preserves_ledger_and_claims(self, tmp_path: Path) -> None:
        ledger = _build_evidence_scaffold(set(), "task-A", "handoff-A")
        ledger["evidence_index_id"] = "custom"
        ledger["evidence_items"].append({
            "evidence_id": "external-id", "evidence_type": "solver_result",
            "artifact": {"path": "results/external.dat", "kind": "result_file"},
            "producer": {"kind": "external_solver"}, "claim_support": ["C1"],
            "verification": {"status": "unverified", "notes": "pending"},
            "structured_payload": {"detail": [1, 2]},
        })
        original = {
            EVIDENCE_INDEX_PATH: json.dumps(ledger).encode(),
            "results/external.dat": b"data",
            "ai/claim_map.json": b'{"claims":[{"claim_id":"C1","status":"unsupported"}]}',
            FIELD_SUMMARY_STRESS_PATH: b'{"claim_advancement":"none"}',
        }
        pkg = _build_package(tmp_path, original)
        for _ in range(2):
            write_cae_result_summary_package(pkg, overwrite=True)
            with zipfile.ZipFile(pkg) as zf:
                assert {name: zf.read(name) for name in original} == original
                assert len(zf.namelist()) == len(set(zf.namelist()))
                view = read_evidence_view(zf)
                entries = {e["path"]: e for e in evidence_entries(view)}
                assert entries["results/external.dat"]["id"] == "external-id"
                assert entries[FIELD_SUMMARY_STRESS_PATH]["exists"] is True
                assert entries[FIELD_SUMMARY_DISPLACEMENT_PATH]["exists"] is False

    @pytest.mark.parametrize("kind", ["cae_artifacts", "cae"])
    def test_migrate_legacy_catalog(self, tmp_path: Path, kind: str) -> None:
        custom = {"path": "custom.dat", "id": "keep", "role": "vendor", "kind": "setup",
                  "exists": True, "supports": ["audit"], "notes": "keep"}
        legacy = {"evidence_type": kind, "entries": [custom]}
        pkg = _build_package(tmp_path, {EVIDENCE_INDEX_PATH: json.dumps(legacy).encode(), "custom.dat": b"x"})
        for _ in range(2):
            write_cae_result_summary_package(pkg, overwrite=True)
            with zipfile.ZipFile(pkg) as zf:
                assert json.loads(zf.read(EVIDENCE_INDEX_PATH)) == _build_evidence_scaffold(set(), None, None)
                entries = json.loads(zf.read(CAE_CATALOG_PATH))["entries"]
                assert entries.count(custom) == 1
                assert not read_result_evidence(read_evidence_view(zf))["registered"]

    @pytest.mark.parametrize("raw", [
        b"{", b"[]", b'{"entries":[]}', b'{"evidence_items":[]}',
        b'{"evidence_type":"cae_artifacts","entries":[],"evidence_items":[]}',
        b'{"evidence_type":"cae_artifacts","entries":[],"entries":[]}',
        b'{"evidence_type":"cae_artifacts","entries":[{"path":"incomplete"}]}',
    ])
    def test_invalid_evidence_is_not_replaced(self, tmp_path: Path, raw: bytes) -> None:
        pkg = _build_package(tmp_path, {EVIDENCE_INDEX_PATH: raw})
        before = pkg.read_bytes()
        with pytest.raises(ValueError):
            write_cae_result_summary_package(pkg, overwrite=True)
        assert pkg.read_bytes() == before

    def test_writes_summary_and_evidence(self, tmp_path: Path) -> None:
        pkg = _build_package(tmp_path, {"graph/constraints.json": b"{}"})
        out = write_cae_result_summary_package(pkg)
        assert out == pkg
        destination = tmp_path / "elsewhere"
        destination.mkdir()
        moved = pkg.rename(destination / "renamed.aieng")
        assert generate_cae_result_summary(moved)["source"]["package_path"] == str(moved)
        with zipfile.ZipFile(moved, "r") as zf:
            source = json.loads(zf.read("results/result_summary.json"))["source"]
            assert source["package_path"] == "."
            names = set(zf.namelist())
            assert "results/result_summary.json" in names
            assert "results/evidence_index.json" in names
            assert "results/postprocessing_summary.md" in names
            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["resources"]["results"]["result_summary"] == "results/result_summary.json"

    def test_refuses_overwrite_by_default(self, tmp_path: Path) -> None:
        pkg = _build_package(tmp_path, {"results/result_summary.json": b"{}"})
        with pytest.raises(FileExistsError):
            write_cae_result_summary_package(pkg, overwrite=False)

    def test_allows_overwrite(self, tmp_path: Path) -> None:
        pkg = _build_package(tmp_path, {"results/result_summary.json": b"{}"})
        out = write_cae_result_summary_package(pkg, overwrite=True)
        assert out == pkg
        with zipfile.ZipFile(pkg, "r") as zf:
            summary = json.loads(zf.read("results/result_summary.json"))
            assert summary["status"]["mode"] == "cad_only"
            assert not summary["status"]["has_results"]

    def test_writes_field_summary_artifacts_when_computed_metrics_present(self, tmp_path: Path) -> None:
        """Field summary artifacts are written when computed_metrics.json has displacement and stress."""
        cm = {
            "schema_version": "0.1",
            "metrics_source": {"tool": "frd_parser_v1", "software": "CalculiX", "source_files": []},
            "load_cases": [
                {
                    "id": "lc1",
                    "metrics": {
                        "max_displacement": {"value": 0.42, "unit": "mm"},
                        "max_von_mises_stress": {"value": 18.5, "unit": "MPa"},
                    },
                }
            ],
            "warnings": [],
        }
        pkg = _build_package(tmp_path, {"results/computed_metrics.json": json.dumps(cm).encode()})
        write_cae_result_summary_package(pkg, overwrite=True)

        with zipfile.ZipFile(pkg, "r") as zf:
            names = set(zf.namelist())
            assert FIELD_SUMMARY_DISPLACEMENT_PATH in names
            assert FIELD_SUMMARY_STRESS_PATH in names

            disp = json.loads(zf.read(FIELD_SUMMARY_DISPLACEMENT_PATH))
            assert disp["schema_version"] == "0.1"
            assert disp["field_name"] == "displacement"
            assert disp["unit"] == "mm"
            assert disp["stats"]["max_value"] == 0.42
            assert disp["stats"]["min_value"] is None
            assert disp["stats"]["node_count"] is None
            assert disp["claim_advancement"] == "none"
            assert disp["evidence_role"] == "displacement_extrema"
            assert disp["source"]["computed_metrics_path"] == "results/computed_metrics.json"

            stress = json.loads(zf.read(FIELD_SUMMARY_STRESS_PATH))
            assert stress["field_name"] == "stress"
            assert stress["unit"] == "MPa"
            assert stress["stats"]["max_value"] == 18.5
            assert stress["claim_advancement"] == "none"
            assert stress["evidence_role"] == "stress_extrema"

    def test_no_field_summaries_without_computed_metrics(self, tmp_path: Path) -> None:
        """Field summary artifacts are NOT written when computed_metrics.json is absent."""
        pkg = _build_package(tmp_path, {"graph/constraints.json": b"{}"})
        write_cae_result_summary_package(pkg, overwrite=True)

        with zipfile.ZipFile(pkg, "r") as zf:
            names = set(zf.namelist())
        assert FIELD_SUMMARY_DISPLACEMENT_PATH not in names
        assert FIELD_SUMMARY_STRESS_PATH not in names

    def test_field_summaries_include_frd_path_when_present(self, tmp_path: Path) -> None:
        """Field summary source.frd_path references the result.frd if one is in the package."""
        cm = {
            "schema_version": "0.1",
            "metrics_source": {"tool": "frd_parser_v1", "software": "CalculiX", "source_files": []},
            "load_cases": [{"id": "lc1", "metrics": {
                "max_displacement": {"value": 0.1, "unit": "mm"},
                "max_von_mises_stress": {"value": 5.0, "unit": "MPa"},
            }}],
            "warnings": [],
        }
        pkg = _build_package(tmp_path, {
            "results/computed_metrics.json": json.dumps(cm).encode(),
            "simulation/runs/run_001/outputs/result.frd": b"** CalculiX FRD\n 9999\n",
        })
        write_cae_result_summary_package(pkg, overwrite=True)

        with zipfile.ZipFile(pkg, "r") as zf:
            disp = json.loads(zf.read(FIELD_SUMMARY_DISPLACEMENT_PATH))
        assert disp["source"]["frd_path"] == "simulation/runs/run_001/outputs/result.frd"

    def test_field_summaries_overwritten_on_refresh(self, tmp_path: Path) -> None:
        """A second refresh overwrites existing field summary artifacts."""
        cm_v1 = {
            "schema_version": "0.1",
            "metrics_source": {"tool": "frd_parser_v1", "software": "CalculiX", "source_files": []},
            "load_cases": [{"id": "lc1", "metrics": {
                "max_displacement": {"value": 0.1, "unit": "mm"},
                "max_von_mises_stress": {"value": 5.0, "unit": "MPa"},
            }}],
            "warnings": [],
        }
        pkg = _build_package(tmp_path, {"results/computed_metrics.json": json.dumps(cm_v1).encode()})
        write_cae_result_summary_package(pkg, overwrite=True)

        # Verify first refresh wrote v1 value
        with zipfile.ZipFile(pkg, "r") as zf:
            disp_v1 = json.loads(zf.read(FIELD_SUMMARY_DISPLACEMENT_PATH))
        assert disp_v1["stats"]["max_value"] == 0.1

        # Build a second package with different values; verify field summaries reflect new data
        cm_v2 = {
            "schema_version": "0.1",
            "metrics_source": {"tool": "frd_parser_v1", "software": "CalculiX", "source_files": []},
            "load_cases": [{"id": "lc1", "metrics": {
                "max_displacement": {"value": 0.99, "unit": "mm"},
                "max_von_mises_stress": {"value": 5.0, "unit": "MPa"},
            }}],
            "warnings": [],
        }
        pkg2_dir = tmp_path / "pkg2"
        pkg2_dir.mkdir()
        pkg2 = _build_package(pkg2_dir, {"results/computed_metrics.json": json.dumps(cm_v2).encode()})
        write_cae_result_summary_package(pkg2, overwrite=True)

        with zipfile.ZipFile(pkg2, "r") as zf:
            disp = json.loads(zf.read(FIELD_SUMMARY_DISPLACEMENT_PATH))
        assert disp["stats"]["max_value"] == 0.99

    def test_field_summary_no_claim_advancement(self, tmp_path: Path) -> None:
        """Field summary artifacts always carry claim_advancement='none'."""
        cm = {
            "schema_version": "0.1",
            "metrics_source": {"tool": "frd_parser_v1", "software": "CalculiX", "source_files": []},
            "load_cases": [{"id": "lc1", "metrics": {
                "max_displacement": {"value": 0.5, "unit": "mm"},
                "max_von_mises_stress": {"value": 25.0, "unit": "MPa"},
            }}],
            "warnings": [],
        }
        pkg = _build_package(tmp_path, {"results/computed_metrics.json": json.dumps(cm).encode()})
        write_cae_result_summary_package(pkg, overwrite=True)

        with zipfile.ZipFile(pkg, "r") as zf:
            names = set(zf.namelist())
            disp = json.loads(zf.read(FIELD_SUMMARY_DISPLACEMENT_PATH))
            stress = json.loads(zf.read(FIELD_SUMMARY_STRESS_PATH))

        assert disp["claim_advancement"] == "none"
        assert stress["claim_advancement"] == "none"
        assert "ai/claim_map.json" not in names
        assert "results/claim_map.json" not in names
