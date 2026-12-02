"""Offline context check: conda run -n aieng311 python scripts/bench/cad_only_preflight.py.

Print one JSON diagnostic and exit 0 only for healthy CAD-only semantics. Uses
the invoking backend Settings/core root, but never opens a real project or
starts app.main. Missing targets/metrics are expected, not missing capabilities.
This checks package semantics, not CAD geometry validity or solver availability.
"""
from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import sys
import tempfile
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any


def run_preflight() -> dict[str, Any]:
    """Probe real backend context using only an automatically removed project."""
    report: dict[str, Any] = {"status": "failed", "stage": "settings"}
    original_path = sys.path[:]
    original_data = os.environ.get("AIENG_PLATFORM_DATA")
    original_bytecode = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        backend = Path(__file__).resolve().parents[2] / "aieng-ui" / "backend"
        sys.path.insert(0, str(backend))
        from app.config import Settings

        invoking = Settings.from_env()
        report["stage"] = "core_source"
        core_source = invoking.aieng_root / "src"
        report["core_source_exists"] = core_source.is_dir()
        if not report["core_source_exists"]:
            return report | {"code": "core_source_missing"}

        report["stage"] = "isolation"
        if Path(tempfile.gettempdir()).resolve().is_relative_to(invoking.data_root.resolve()):
            return report | {"code": "unsafe_temp_root"}
        with tempfile.TemporaryDirectory(prefix="aieng-cad-only-preflight-") as temporary:
            root = Path(temporary)
            settings = replace(
                invoking,
                data_root=root / "data",
                platform_root=root / "platform",
                workspace_root=root / "workspace",
                sample_step=root / "unused.step",
            )
            # Protect even incidental default-Settings users during lazy imports.
            os.environ["AIENG_PLATFORM_DATA"] = str(settings.data_root)
            report["stage"] = "core_import"
            sys.path.insert(0, str(core_source))
            detector = importlib.import_module("aieng.cae_artifact_detector")
            importlib.import_module("aieng.cae_result_summary")

            report["stage"] = "backend_import"
            from app import agent_context, target_comparison
            from app.project_io import default_project, project_dir, save_project

            report["stage"] = "comparator"
            report["comparator_callable"] = callable(target_comparison._import_core_comparator(settings))
            if not report["comparator_callable"]:
                return report | {"code": "comparator_unavailable"}

            report["stage"] = "package"
            project = default_project("disposable-cad-only-preflight")
            project["aieng_file"] = "cad-only.aieng"
            save_project(settings, project)
            package = project_dir(settings, project["id"]) / project["aieng_file"]
            # PIRA: manifest-only ZIP tests CAD-only state, not valid CAD geometry.
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("manifest.json", json.dumps({"model_id": "cad-only-preflight"}))
            original_package = package.read_bytes()

            report["stage"] = "detector"
            detection = detector.detect_cae_artifacts(package)
            report["detector_mode"] = detection.get("mode")
            if detection.get("mode") != "cad_only" or detection.get("detected_count") != 0:
                return report | {"code": "unexpected_detector_state"}

            report["stage"] = "agent_context"
            context = agent_context.build_agent_context(settings, project["id"])
            comparison_warnings = context["target_comparison"]["warnings"]
            report.update(
                context_detector_mode=(context["cae"]["artifact_detection"] or {}).get("mode"),
                design_targets_count=context["design_targets"]["count"],
                computed_metrics_count=context["computed_metrics"]["metrics_count"],
                comparison_available=context["target_comparison"]["available"],
                missing_targets_expected=(
                    len(comparison_warnings) == 1
                    and comparison_warnings[0].startswith("task/design_targets.yaml not found in package:")
                ),
                context_warnings_count=len(context["warnings"]),
                package_unchanged=package.read_bytes() == original_package,
            )
            if (
                report["context_detector_mode"] != "cad_only"
                or report["design_targets_count"] != 0
                or report["computed_metrics_count"] != 0
                or report["comparison_available"] is not False
                or not report["missing_targets_expected"]
                or report["context_warnings_count"] != 0
                or not report["package_unchanged"]
            ):
                return report | {"code": "unexpected_context_state"}
        return report | {"status": "ok", "stage": "complete"}
    except Exception as exc:
        # Do not expose paths, environment values, or arbitrary exception text.
        code = "import_failure" if isinstance(exc, ImportError) else "probe_failure"
        if isinstance(exc, zipfile.BadZipFile):
            code = "package_failure"
        return report | {"code": code, "error_type": type(exc).__name__}
    finally:
        sys.path[:] = original_path
        sys.dont_write_bytecode = original_bytecode
        if original_data is None:
            os.environ.pop("AIENG_PLATFORM_DATA", None)
        else:
            os.environ["AIENG_PLATFORM_DATA"] = original_data


def main() -> int:
    """Emit a sanitized JSON result; diagnostic failures have exit status 1."""
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        report = run_preflight()
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
