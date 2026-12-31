from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest


_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "scripts" / "run_real_ccx_verification_gate.py"
_WORKFLOW = _ROOT / ".github" / "workflows" / "real-ccx-verification.yml"
_SPEC = importlib.util.spec_from_file_location("real_ccx_gate", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
gate = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = gate
_SPEC.loader.exec_module(gate)


def test_split_ccx_command_defaults_to_ccx() -> None:
    assert gate.split_ccx_command(None) == ["ccx"]
    assert gate.split_ccx_command("") == ["ccx"]


def test_split_ccx_command_preserves_conda_launcher() -> None:
    assert gate.split_ccx_command("conda run -n calculix-env ccx") == [
        "conda",
        "run",
        "-n",
        "calculix-env",
        "ccx",
    ]


def test_build_pythonpath_contains_core_and_backend_paths() -> None:
    path = gate.build_pythonpath(_ROOT, "existing")
    parts = path.split(os.pathsep)
    assert str(_ROOT / "aieng" / "src") in parts
    assert str(_ROOT / "aieng") in parts
    assert str(_ROOT / "aieng-ui" / "backend") in parts
    assert "existing" in parts


def test_parse_junit_summary_counts_root_testsuite(tmp_path: Path) -> None:
    junit = tmp_path / "pytest.xml"
    junit.write_text(
        '<testsuite tests="3" failures="1" errors="0" skipped="1"></testsuite>',
        encoding="utf-8",
    )
    summary = gate.parse_junit_summary(junit)
    assert summary.tests == 3
    assert summary.failures == 1
    assert summary.errors == 0
    assert summary.skipped == 1


def test_parse_junit_summary_counts_testsuites_children(tmp_path: Path) -> None:
    junit = tmp_path / "pytest.xml"
    junit.write_text(
        """
        <testsuites>
          <testsuite tests="2" failures="0" errors="0" skipped="1"></testsuite>
          <testsuite tests="4" failures="1" errors="1" skipped="0"></testsuite>
        </testsuites>
        """,
        encoding="utf-8",
    )
    summary = gate.parse_junit_summary(junit)
    assert summary.tests == 6
    assert summary.failures == 1
    assert summary.errors == 1
    assert summary.skipped == 1


def test_no_target_silently_replaces_another() -> None:
    """A repeated key drops the first group: eight handoff test files left the gate that way."""
    import ast

    tables = [node for node in ast.walk(ast.parse(_SCRIPT.read_text(encoding="utf-8"))) if isinstance(node, ast.Dict)]
    for table in tables:
        keys = [key.value for key in table.keys if isinstance(key, ast.Constant)]
        assert len(keys) == len(set(keys)), keys


def test_selected_targets() -> None:
    """"all" means every registered target, not a list that happens to match.

    This asserted the two labels literally, which pinned the defect as the
    expectation: `selected_targets("all")` named two while `TARGETS` held three,
    CI runs that default, and the acceptance suite was registered without ever
    running — with the lane green. A literal list here would have had to be
    edited to allow the fix, which is the tell.
    """
    assert list(gate.selected_targets("all")) == list(gate.TARGETS.values())
    assert gate.selected_targets("nafems") == [gate.TARGETS["nafems"]]
    for name in gate.TARGETS:
        assert gate.selected_targets(name) == [gate.TARGETS[name]]


def test_main_requires_resolvable_ccx_unless_skips_are_allowed(monkeypatch) -> None:
    calls = []
    monkeypatch.setenv("AIENG_CCX_CMD", "/definitely/missing/ccx")
    monkeypatch.setattr(gate, "run_target", lambda *args, **kwargs: calls.append(args) or 0)
    assert gate.main(["--suite", "nafems"]) == 2
    assert calls == []
    assert gate.main(["--suite", "nafems", "--allow-skips"]) == 0
    assert len(calls) == 1


def test_real_ccx_workflow_is_not_manual_only() -> None:
    text = _WORKFLOW.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in text
    assert "pull_request:" in text
    assert "push:" in text
    assert "aieng/src/aieng/nafems_verification.py" in text
    assert "aieng-ui/backend/app/simulation_runner.py" in text
    assert "reference calibration is being finished" not in text


@pytest.mark.parametrize('tests,skipped,returncode,expected', [
    (9, 0, 0, 0), (9, 1, 0, 1), (0, 0, 0, 1), (9, 0, 1, 1),
])
@pytest.mark.parametrize('target_name', ['cross-validation', 'mcp-diagnostic'])
def test_target_checks_execution_not_only_pytest_exit(monkeypatch, tests, skipped, returncode, expected, target_name):
    from types import SimpleNamespace

    env = {'PYTHONPATH': 'test-only'}

    def run(cmd, **kwargs):
        assert kwargs['env'] is env
        assert kwargs['stdin'] is gate.subprocess.DEVNULL
        junit = Path(cmd[cmd.index('--junitxml') + 1])
        junit.write_text(f'<testsuite tests="{tests}" skipped="{skipped}" failures="0" errors="0"/>', encoding='utf-8')
        return SimpleNamespace(returncode=returncode)

    monkeypatch.setattr(gate.subprocess, 'run', run)
    assert gate.run_target(gate.TARGETS[target_name], env=env, allow_skips=False) == expected


def test_cross_validation_is_installed_triggered_and_required():
    target = gate.TARGETS['cross-validation']
    assert 'aieng-ui/backend/tests/test_skfem_cross_validation.py' in target.args
    assert target in gate.selected_targets('all')
    workflow = _WORKFLOW.read_text(encoding='utf-8')
    assert '[dev,cad,verification]' in workflow
    for path in ('test_skfem_cross_validation.py', 'skfem_reference.py'):
        assert workflow.count(f'"aieng-ui/backend/tests/{path}"') == 2


def test_mcp_diagnostic_is_registered_and_triggered() -> None:
    import yaml

    test_path = 'aieng-ui/backend/tests/test_mcp_diagnostic_solve_integration.py'
    target = gate.TARGETS['mcp-diagnostic']
    assert target.args == (test_path, '-q')
    assert target in gate.selected_targets('all')
    # BaseLoader preserves GitHub's "on" key instead of parsing it as a bool.
    workflow = yaml.load(_WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    required_paths = {
        test_path,
        'aieng-ui/backend/app/agent_context.py',
        'aieng-ui/backend/app/package_inspection.py',
        'aieng-ui/backend/app/target_comparison.py',
        'aieng-ui/backend/app/mcp_server.py',
        'aieng-ui/backend/app/mcp_sdk_compat.py',
        'aieng-ui/backend/app/runtime_tool_registry.py',
        'aieng/src/aieng/cae_artifact_detector.py',
        'aieng/src/aieng/cae_result_summary.py',
    }
    for event in ('pull_request', 'push'):
        assert required_paths <= set(workflow['on'][event]['paths'])


def test_ci_route_only_accepts_known_diagnostics_and_benign_docs() -> None:
    import yaml

    diagnostic = 'aieng-ui/backend/app/agent_context.py'
    for path in gate.DIAGNOSTIC_PATHS:
        assert gate.suite_for_paths([path]) == 'mcp-diagnostic'
    assert gate.suite_for_paths([diagnostic, 'README.md']) == 'mcp-diagnostic'
    for paths in ([], ['README.md'], [diagnostic, 'AGENTS.md'],
                  [diagnostic, 'docs/unknown.md'], [diagnostic, 'unknown\n$(command).py']):
        assert gate.suite_for_paths(paths) == 'all'
    workflow = yaml.load(_WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    for event in ('pull_request', 'push'):
        paths = set(workflow['on'][event]['paths'])
        assert gate.DIAGNOSTIC_PATHS <= paths
        for path in paths - gate.DIAGNOSTIC_PATHS:
            assert gate.suite_for_paths([diagnostic, path]) == 'all'


@pytest.fixture
def ci_history(tmp_path: Path, monkeypatch):
    import json
    import subprocess

    root = tmp_path / 'repo'
    root.mkdir()
    diagnostic = root / 'aieng-ui/backend/app/agent_context.py'
    solver = root / 'aieng/src/aieng/simulation/deck_generator.py'
    for path in (diagnostic, solver):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('original\n', encoding='utf-8')

    def git(*args):
        return subprocess.check_output(
            ['git', '-c', 'user.name=CI test', '-c', 'user.email=ci@example.invalid',
             '-c', 'commit.gpgsign=false', '-c', f'core.hooksPath={root / "no-hooks"}', *args],
            cwd=root, text=True, stderr=subprocess.PIPE,
        ).strip()

    git('init', '-q')
    git('add', '.')
    git('commit', '-qm', 'initial')

    def route(event_name, event):
        event_path = tmp_path / 'event.json'
        event_path.write_text(json.dumps(event), encoding='utf-8')
        monkeypatch.setenv('GITHUB_EVENT_NAME', event_name)
        monkeypatch.setenv('GITHUB_EVENT_PATH', str(event_path))
        return gate.ci_suite(root)

    return root, diagnostic, solver, git, route


def test_ci_route_uses_pr_merge_base_but_push_before_head(ci_history) -> None:
    root, diagnostic, solver, git, route = ci_history
    common = git('rev-parse', 'HEAD')
    diagnostic.write_text('diagnostic change\n', encoding='utf-8')
    git('commit', '-qam', 'diagnostic')
    head = git('rev-parse', 'HEAD')
    git('checkout', '--detach', common)
    solver.write_text('base branch advanced\n', encoding='utf-8')
    git('commit', '-qam', 'base branch solver change')
    base = git('rev-parse', 'HEAD')
    assert route('pull_request', {'pull_request': {'base': {'sha': base}, 'head': {'sha': head}}}) == 'mcp-diagnostic'
    assert route('push', {'before': common, 'after': head}) == 'mcp-diagnostic'
    assert route('push', {'before': base, 'after': head}) == 'all'
    assert route('push', {'before': head, 'after': head}) == 'all'


@pytest.mark.parametrize('operation', ['delete-solver', 'rename-solver-to-diagnostic', 'rename-diagnostic-to-unknown'])
def test_ci_route_includes_deleted_and_both_renamed_paths(ci_history, operation) -> None:
    root, diagnostic, solver, git, route = ci_history
    before = git('rev-parse', 'HEAD')
    if operation == 'delete-solver':
        solver.unlink()
        diagnostic.write_text('diagnostic change\n', encoding='utf-8')
    elif operation == 'rename-solver-to-diagnostic':
        git('mv', str(solver), str(diagnostic.with_name('package_inspection.py')))
    else:
        git('mv', str(diagnostic), str(root / 'unknown name;$(not-a-command).py'))
    git('add', '-A')
    git('commit', '-qm', operation)
    assert route('push', {'before': before, 'after': git('rev-parse', 'HEAD')}) == 'all'


def test_ci_route_falls_back_on_missing_or_untrusted_metadata(ci_history, monkeypatch) -> None:
    root, _, _, git, route = ci_history
    head = git('rev-parse', 'HEAD')
    for event_name, event in (
        ('workflow_dispatch', {}), ('pull_request', {}),
        ('push', {'before': '0' * 40, 'after': head}),
        ('push', {'before': '--not-a-sha', 'after': head}),
        ('push', {'before': '1' * 40, 'after': head}),
    ):
        assert route(event_name, event) == 'all'
    monkeypatch.delenv('GITHUB_EVENT_PATH')
    assert gate.ci_suite(root) == 'all'
    monkeypatch.setenv('GITHUB_EVENT_PATH', str(root / 'missing-event.json'))
    assert gate.ci_suite(root) == 'all'
    malformed = root / 'malformed.json'
    malformed.write_text('{', encoding='utf-8')
    monkeypatch.setenv('GITHUB_EVENT_PATH', str(malformed))
    assert gate.ci_suite(root) == 'all'
    assert route('push', {'before': head, 'after': head}) == 'all'
    for output in (b'aieng-ui/backend/app/agent_context.py',
                   b'aieng-ui/backend/app/agent_context.py\0unknown\n$(command).py\0'):
        monkeypatch.setattr(gate.subprocess, 'check_output', lambda *args, **kwargs: output)
        assert route('push', {'before': head, 'after': head}) == 'all'


def test_ci_selection_is_metadata_only_and_workflow_limits_extras(monkeypatch, capsys) -> None:
    import yaml

    monkeypatch.setattr(gate, 'ci_suite', lambda root: 'mcp-diagnostic')
    monkeypatch.setattr(gate, 'command_executable_exists', lambda command: pytest.fail('must not launch solver'))
    assert gate.main(['--print-ci-suite']) == 0
    assert capsys.readouterr().out == 'mcp-diagnostic\n'
    workflow = yaml.load(_WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    steps = workflow['jobs']['real-ccx']['steps']
    assert {step['uses'] for step in steps if 'uses' in step} == {'actions/checkout@v4', 'actions/setup-python@v5'}
    assert steps[0]['with']['fetch-depth'] == '0'
    scope = next(step for step in steps if step.get('id') == 'scope')
    assert '--print-ci-suite' in scope['run']
    solve = next(step for step in steps if step.get('name') == 'Run real-ccx verification gate')
    assert '--suite "${VERIFICATION_SUITE:-all}"' in solve['run']
    assert solve['env']['VERIFICATION_SUITE'] == '${{ steps.scope.outputs.suite }}'
    assert '--allow-skips' not in solve['run']
    extras = steps[-1]
    assert extras['if'] == "${{ !cancelled() && steps.scope.outputs.suite != 'mcp-diagnostic' }}"
