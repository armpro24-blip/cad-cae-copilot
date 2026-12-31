#!/usr/bin/env python3
"""Run the real-CalculiX verification gate.

This is intentionally separate from the normal focused CI suite. It is for
machines that have a real ``ccx`` executable and the optional CAD/mesh stack
available, and it treats skipped tests as a gate failure by default so a missing
solver cannot produce a false green run.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PytestTarget:
    label: str
    args: tuple[str, ...]


@dataclass(frozen=True)
class JUnitSummary:
    tests: int
    failures: int
    errors: int
    skipped: int


TARGETS: dict[str, PytestTarget] = {
    "nafems": PytestTarget(
        label="NAFEMS real-ccx numerical verification",
        args=(
            "aieng/tests/test_nafems_verification.py",
            "aieng/tests/test_benchmarks_analytical_fea.py",
            "-q",
            "-k",
            "real_ccx",
        ),
    ),
    "backend": PytestTarget(
        label="Backend CAD->CAE real-ccx solve loop",
        args=("aieng-ui/backend/tests/test_cae_solve_integration.py", "-q"),
    ),
    "handoff": PytestTarget(
        label="Portable multi-load plans and archived solver fields",
        args=(
            "aieng-ui/backend/tests/test_step_pair.py",
            "aieng-ui/backend/tests/test_step_pair_import.py",
            "aieng-ui/backend/tests/test_window_plate_handoff.py",
            "aieng-ui/backend/tests/test_recipe_results.py",
            "aieng-ui/backend/tests/test_revision_mapping.py",
            "aieng-ui/backend/tests/test_cae_recipe.py",
            "aieng-ui/backend/tests/test_scoped_recipe.py",
            "aieng-ui/backend/tests/test_recipe_distance.py",
            "-v",
        ),
    ),
    "mcp-diagnostic": PytestTarget(
        label="MCP CAD-only diagnostic -> real-ccx static solve",
        args=("aieng-ui/backend/tests/test_mcp_diagnostic_solve_integration.py", "-q"),
    ),
    # The whole promised task, through the tool surface: build, set up, solve,
    # edit, re-solve, compare, export. It belongs in the gate rather than the
    # ordinary lanes because a skip here must not read as a pass — an
    # acceptance run that quietly does not run is the failure it exists to
    # catch.
    # Closed-form and NAFEMS references solved through the PRODUCT path
    # (build123d -> setup tools -> gmsh C3D10 -> deck generator -> ccx). The
    # "nafems" target above solves hand-written decks and cannot see a defect
    # in meshing, face binding or load distribution.
    "benchmarks": PytestTarget(
        label="Product-path benchmarks: patch test, cantilever, NAFEMS LE1, modal, conduction",
        args=(
            "aieng-ui/backend/tests/test_product_path_benchmarks.py",
            "aieng-ui/backend/tests/test_everyday_loads_and_supports.py",
            "aieng-ui/backend/tests/test_requirement_verdict.py",
            "aieng-ui/backend/tests/test_separate_bodies.py",
            "aieng-ui/backend/tests/test_setup_static_multi_load.py",
            "aieng-ui/backend/tests/test_face_binding_exact.py",
            "aieng-ui/backend/tests/test_preview_triangulation.py",
            "-q",
        ),
    ),
    "acceptance": PytestTarget(
        label="Acceptance: edit -> re-solve -> compare -> export",
        args=("aieng-ui/backend/tests/test_acceptance_edit_resolve_compare.py", "-q"),
    ),
    # The README's accuracy claim: a STEP cantilever analysed in one call
    # (cae.analyze_step) lands within 5 % of beam theory, and its peak at the
    # clamp is reported as singular.
    "one-call": PytestTarget(
        label="One-call STEP analysis vs beam theory",
        args=("aieng-ui/backend/tests/test_analyze_step.py", "-q"),
    ),
    # Files written for Abaqus and Nastran solve to the original displacement.
    # The comparison with MYSTRAN needs that solver and has its own workflow step.
    "other-software": PytestTarget(
        label="Files for other software vs the original run",
        args=("aieng-ui/backend/tests/test_software_handoff.py", "-q", "-k", "not agrees_with_calculix"),
    ),
    "cross-validation": PytestTarget(
        label="Independent scikit-fem C3D10/FRD and topology/traction cross-validation",
        # xunit1 retains record_property measurements without xunit2 warnings.
        args=("aieng-ui/backend/tests/test_skfem_cross_validation.py", "-q", "-s",
              "-o", "junit_family=xunit1"),
    ),
}


# Only diagnostic triggers added by this PR may take the cheap route. Everything
# else (including future full-gate triggers) fails safe without a second registry.
DIAGNOSTIC_PATHS = frozenset({
    "aieng-ui/backend/app/agent_context.py",
    "aieng-ui/backend/app/core_diagnostics.py",
    "aieng-ui/backend/app/package_inspection.py",
    "aieng-ui/backend/app/target_comparison.py",
    "aieng-ui/backend/tests/test_agent_context_diagnostics.py",
    "aieng-ui/backend/tests/test_agent_context_diagnostic_gaps.py",
    "aieng-ui/backend/tests/test_mcp_diagnostic_solve_integration.py",
    "aieng/src/aieng/cae_artifact_detector.py",
    "aieng/src/aieng/cae_result_summary.py",
})
BENIGN_DOC_PATHS = frozenset({
    "README.md", "README.zh.md", "docs/README.md", "aieng/CONTRIBUTING.md",
})


def suite_for_paths(paths: list[str]) -> str:
    """Use smoke only for known diagnostics, optionally with known benign docs."""
    changed = set(paths)
    if changed & DIAGNOSTIC_PATHS and changed <= DIAGNOSTIC_PATHS | BENIGN_DOC_PATHS:
        return "mcp-diagnostic"
    return "all"


def ci_suite(root: Path) -> str:
    """Read GitHub's local event/diff metadata; uncertainty always selects all."""
    event_name = os.environ.get("GITHUB_EVENT_NAME")
    if event_name not in {"pull_request", "push"}:
        return "all"
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        if event_name == "pull_request":
            base = event["pull_request"]["base"]["sha"]
            head = event["pull_request"]["head"]["sha"]
        else:
            base, head = event["before"], event["after"]
        if not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", sha)
                   and set(sha) != {"0"} for sha in (base, head)):
            return "all"

        def git(*args: str) -> bytes:
            return subprocess.check_output(
                ["git", *args], cwd=root, stdin=subprocess.DEVNULL,
                stderr=subprocess.PIPE, timeout=30,
            )

        if event_name == "pull_request":
            base = git("merge-base", base, head).decode("ascii").strip()
            if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", base):
                return "all"
        # No rename detection: both the old and new names must be safe. -z
        # preserves spaces/newlines and avoids Git's filename quoting rules.
        diff = git("diff", "--no-ext-diff", "--name-only", "--no-renames", "-z", base, head, "--")
        if not diff.endswith(b"\0"):
            return "all"
        return suite_for_paths([os.fsdecode(path) for path in diff[:-1].split(b"\0")])
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print("CI diff unavailable; selecting the full real-ccx gate.", file=sys.stderr)
        return "all"


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def split_ccx_command(value: str | None) -> list[str]:
    if value and value.strip():
        return shlex.split(value)
    return ["ccx"]


def command_executable_exists(command: list[str]) -> bool:
    if not command:
        return False
    first = command[0]
    if os.path.isabs(first):
        return Path(first).exists()
    return shutil.which(first) is not None


def build_pythonpath(root: Path, existing: str | None) -> str:
    entries = [
        root / "aieng" / "src",
        root / "aieng",
        root / "aieng-ui" / "backend",
    ]
    parts = [str(p) for p in entries]
    if existing:
        parts.append(existing)
    return os.pathsep.join(parts)


def parse_junit_summary(path: Path) -> JUnitSummary:
    root = ET.parse(path).getroot()
    if root.tag == "testsuite":
        suites = [root]
    else:
        suites = root.findall("testsuite")
        if not suites:
            suites = [root]

    def _sum_attr(name: str) -> int:
        return sum(int(suite.attrib.get(name, "0")) for suite in suites)

    return JUnitSummary(
        tests=_sum_attr("tests"),
        failures=_sum_attr("failures"),
        errors=_sum_attr("errors"),
        skipped=_sum_attr("skipped"),
    )


def selected_targets(suite: str) -> list[PytestTarget]:
    """The targets a suite name selects. "all" means every one of them.

    It used to name two of them literally, so a target added to `TARGETS` was
    registered and never run — and CI runs exactly this default. The acceptance
    suite was added, the lane went green, and the acceptance run had not
    executed. A registry two lines above a consumer that hardcodes its own copy
    is the same drift this gate exists to catch in the product.
    """
    if suite == "all":
        return list(TARGETS.values())
    return [TARGETS[suite]]


def run_target(
    target: PytestTarget,
    *,
    env: dict[str, str],
    allow_skips: bool,
) -> int:
    with tempfile.TemporaryDirectory(prefix="aieng-real-ccx-") as tmp:
        junit = Path(tmp) / "pytest.xml"
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            *target.args,
            "--junitxml",
            str(junit),
        ]
        print(f"\n==> {target.label}")
        print("+ " + " ".join(shlex.quote(part) for part in cmd))
        completed = subprocess.run(
            cmd, cwd=repo_root(), env=env, stdin=subprocess.DEVNULL, text=True,
        )
        if not junit.exists():
            print(f"ERROR: pytest did not write JUnit XML for {target.label}", file=sys.stderr)
            return completed.returncode or 1
        summary = parse_junit_summary(junit)
        print(
            "summary: "
            f"tests={summary.tests} failures={summary.failures} "
            f"errors={summary.errors} skipped={summary.skipped}"
        )
        if completed.returncode != 0:
            return completed.returncode
        if summary.tests == 0:
            print(f"ERROR: {target.label} selected zero tests.", file=sys.stderr)
            return 1
        if summary.skipped and not allow_skips:
            print(
                f"ERROR: {target.label} skipped {summary.skipped} test(s). "
                "This gate requires a fully configured real solver environment.",
                file=sys.stderr,
            )
            return 1
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--print-ci-suite", action="store_true",
        help="Print a fail-safe suite selection from local GitHub event/Git metadata, without running tests.",
    )
    parser.add_argument(
        "--suite",
        choices=("all", *TARGETS),
        default="all",
        help="Verification suite to run.",
    )
    parser.add_argument(
        "--ccx-cmd",
        default=None,
        help="CalculiX command to expose as AIENG_CCX_CMD, e.g. 'conda run -n calculix-env ccx'.",
    )
    parser.add_argument(
        "--allow-skips",
        action="store_true",
        help="Allow pytest skips. Useful for exploratory local checks, not for CI gates.",
    )
    args = parser.parse_args(argv)

    root = repo_root()
    if args.print_ci_suite:
        print(ci_suite(root))
        return 0
    ccx_value = args.ccx_cmd or os.environ.get("AIENG_CCX_CMD") or "ccx"
    ccx_command = split_ccx_command(ccx_value)
    if not command_executable_exists(ccx_command) and not args.allow_skips:
        print(
            "ERROR: CalculiX command is not resolvable. "
            f"Set AIENG_CCX_CMD or pass --ccx-cmd. Got: {ccx_value!r}",
            file=sys.stderr,
        )
        return 2
    if not command_executable_exists(ccx_command):
        print(
            "WARNING: CalculiX command is not resolvable; pytest may skip real solver tests.",
            file=sys.stderr,
        )

    env = os.environ.copy()
    env["AIENG_CCX_CMD"] = ccx_value
    env["AIENG_RUN_SCOPED_RECIPE"] = "1"
    env["PYTHONPATH"] = build_pythonpath(root, env.get("PYTHONPATH"))

    rc = 0
    for target in selected_targets(args.suite):
        target_rc = run_target(target, env=env, allow_skips=args.allow_skips)
        if target_rc != 0 and rc == 0:
            rc = target_rc
    if rc == 0:
        print("\nReal-ccx verification gate passed.")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
