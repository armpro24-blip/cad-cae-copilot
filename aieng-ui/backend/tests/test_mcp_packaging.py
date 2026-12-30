from __future__ import annotations

import asyncio
import json
import os
import pytest
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
AIENG_ROOT = BACKEND_ROOT.parents[1] / "aieng"


def test_pyproject_exposes_branded_mcp_entrypoints() -> None:
    project = tomllib.loads((BACKEND_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    assert project["name"] == "aieng-workbench-mcp"
    assert project["scripts"]["aieng-workbench-mcp"] == "aieng_workbench_mcp.__main__:main"
    assert project["scripts"]["aieng-workbench-mcp-smoke"] == "aieng_workbench_mcp.smoke:main"

    dependencies = set(project["dependencies"])
    cad_extra = set(project["optional-dependencies"]["cad"])
    # Assert the invariant, not the literal: the backend must require the
    # aieng-format built alongside it. A hard-coded version here breaks on every
    # release bump and teaches nothing when it does.
    core_version = tomllib.loads(
        (AIENG_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]["version"]
    assert f"aieng-format>={core_version}" in dependencies, (
        f"backend must depend on the sibling aieng-format {core_version}; "
        f"declared: {sorted(d for d in dependencies if d.startswith('aieng-format'))}"
    )
    # Same here: the invariant is "the CAD kernel is optional", not the pin.
    assert not any(d.startswith("build123d") for d in dependencies)
    assert any(d.startswith("build123d>=0.10.0") for d in cad_extra)


def test_cad_extras_keep_the_kernel_stack_capped() -> None:
    """An uncapped CAD stack resolves to an unimportable OCP combination.

    Measured: uncapped, a fresh install took build123d 0.13 / ocp_gordon 0.3
    (OCP 8 API) next to the cadquery-ocp 7.8 that cadquery 2.7 pins, and
    `import build123d` failed.
    """
    extras = tomllib.loads((BACKEND_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    for extra in ("cad", "full"):
        for package in ("build123d", "bd_warehouse", "ocp_gordon"):
            specs = [d for d in extras[extra] if d.startswith(package)]
            assert specs and "<" in specs[0], f"[{extra}] {package} must carry an upper bound: {specs}"


def test_python_module_entrypoint_uses_existing_mcp_server_main() -> None:
    from app.mcp_server import main as server_main
    from aieng_workbench_mcp.__main__ import main as branded_main

    assert branded_main is server_main


def test_cli_tool_schemas(monkeypatch, tmp_path: Path, capsys) -> None:
    from app import mcp_server as ms

    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path / "reference"))
    monkeypatch.setenv("AIENG_RUNTIME_STATE_DIR", str(tmp_path / "runs"))
    monkeypatch.delenv("AIENG_MCP_COMPACT_SURFACE", raising=False)
    monkeypatch.delenv("AIENG_MCP_EXPERIMENTAL_TOOLS", raising=False)
    advertised = {
        t.name: t.model_dump(mode="json", by_alias=True, exclude_none=True)["inputSchema"]
        for t in asyncio.run(ms._build_mcp_server(experimental_tools=True).list_tools())
    }
    data = tmp_path / "untouched"
    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(data))
    monkeypatch.setenv("AIENG_RUNTIME_STATE_DIR", str(data))
    for flags, names in [
        (["--cad-tool-surface"], ["cad_get_source"]),
        (["--experimental-tools"], ["cad_get_source", "cad_define_part"]),
    ]:
        assert ms.main([*flags, "--tool-schema", *names]) == 0
        assert json.loads(capsys.readouterr().out) == {name: advertised[name] for name in names}
    for flags, name in [
        ([], "missing_tool"), ([], "cad_define_part"),
        (["--cad-tool-surface"], "cae_run_solver"),
        (["--compact-tool-surface"], "opt_sizing_sweep"),
    ]:
        with pytest.raises(SystemExit) as exc:
            ms.main([*flags, "--tool-schema", "cad_get_source", name])
        output = capsys.readouterr()
        assert exc.value.code != 0 and not output.out and name in output.err
    assert not data.exists()


def test_cli_runtime_options_configure_headless_modes(monkeypatch, tmp_path: Path) -> None:
    from app import mcp_server as ms

    # _apply_cli_runtime_options intentionally mutates process-wide environment
    # state. Register every affected key with monkeypatch so later tests do not
    # inherit this test's managed-approval or data-directory configuration.
    for key in (
        "AIENG_BACKEND_URL",
        "AIENG_MCP_APPROVAL_MODE",
        "AIENG_MCP_BLOCK_APPROVAL_TOOLS",
        "AIENG_MCP_MANAGED_APPROVAL",
        "AIENG_MCP_REQUIRE_GUIDES",
        "AIENG_PLATFORM_DATA",
    ):
        # delenv alone records no teardown for an initially absent key.
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)

    old_backend_url = ms._BACKEND_URL
    try:
        ms._apply_cli_runtime_options(
            backend_url="",
            approval_mode="block",
            data_dir=str(tmp_path),
            require_guides=False,
        )
        assert ms._BACKEND_URL == ""
        assert "AIENG_BACKEND_URL" not in ms.os.environ
        assert ms.os.environ["AIENG_MCP_BLOCK_APPROVAL_TOOLS"] == "1"
        assert "AIENG_MCP_MANAGED_APPROVAL" not in ms.os.environ
        assert ms.os.environ["AIENG_MCP_REQUIRE_GUIDES"] == "0"
        assert Path(ms.os.environ["AIENG_PLATFORM_DATA"]) == tmp_path.resolve()

        ms._apply_cli_runtime_options(
            backend_url="http://127.0.0.1:8000/",
            approval_mode="managed",
            data_dir=None,
            require_guides=True,
        )
        assert ms._BACKEND_URL == "http://127.0.0.1:8000"
        assert ms.os.environ["AIENG_BACKEND_URL"] == "http://127.0.0.1:8000"
        assert ms.os.environ["AIENG_MCP_MANAGED_APPROVAL"] == "1"
        assert "AIENG_MCP_BLOCK_APPROVAL_TOOLS" not in ms.os.environ
        assert ms.os.environ["AIENG_MCP_REQUIRE_GUIDES"] == "1"
    finally:
        ms._BACKEND_URL = old_backend_url


def test_packaged_mcp_smoke_stubbed_cad(tmp_path: Path) -> None:
    from aieng_workbench_mcp.smoke import run_smoke

    result = run_smoke(data_dir=tmp_path, real_cad=False)

    assert result["status"] == "ok"
    assert result["mode"] == "stubbed-cad"
    assert result["approval_block_code"] == "approval_blocked"
    assert "smoke_base_plate" in result["cad_named_parts"]


@pytest.mark.skipif(shutil.which("python") is None, reason="python executable not found")
def test_installed_mcp_wheel_smoke(tmp_path: Path) -> None:
    """Prove checkout and sdist wheels work outside a checkout, without shared installs."""
    # All builds, pip caches and runtime writes stay in this test's scratch tree.
    env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")}
    for key in ("PYTHONPATH", "PYTHONHOME"):
        env.pop(key, None)
    env.update(
        PIP_CONFIG_FILE=os.devnull,
        PIP_INDEX_URL="https://pypi.org/simple",
        PIP_CACHE_DIR=str(tmp_path / "pip-cache"),
        PIP_NO_INPUT="1",
        PIP_DISABLE_PIP_VERSION_CHECK="1",
        AIENG_PLATFORM_DATA=str(tmp_path / "data"),
        AIENG_BACKEND_URL="",
    )
    outside = tmp_path / "outside"
    outside.mkdir()

    def run(*args: str | Path) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [str(arg) for arg in args], cwd=outside, env=env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
        )
        assert result.returncode == 0, f"{args!r}\n{result.stdout}\n{result.stderr}"
        return result

    venv_dir = tmp_path / "venv"
    run(sys.executable, "-I", "-m", "venv", venv_dir)
    if sys.platform == "win32":
        python_bin = venv_dir / "Scripts" / "python.exe"
        smoke_cli = venv_dir / "Scripts" / "aieng-workbench-mcp-smoke.exe"
    else:
        python_bin = venv_dir / "bin" / "python"
        smoke_cli = venv_dir / "bin" / "aieng-workbench-mcp-smoke"

    # Check before the first pip invocation: never install through the caller's
    # interpreter, a reused venv or an environment exposing system site-packages.
    run(python_bin, "-I", "-c", """
import site, sys
from pathlib import Path
assert Path(sys.prefix).resolve() == Path(sys.argv[1]).resolve()
assert sys.prefix != sys.base_prefix
assert site.ENABLE_USER_SITE is False
assert 'include-system-site-packages = false' in (Path(sys.prefix) / 'pyvenv.cfg').read_text().lower()
""", venv_dir)
    run(python_bin, "-I", "-m", "pip", "install", "--quiet", "build")

    source = tmp_path / "source"
    backend = source / "aieng-ui" / "backend"
    core = source / "aieng"
    ignore = shutil.ignore_patterns("__pycache__", "*.egg-info", "dist", "build", ".pytest_cache", ".venv")
    shutil.copytree(BACKEND_ROOT, backend, ignore=ignore)
    shutil.copytree(AIENG_ROOT, core, ignore=ignore)
    frontend_ignore = shutil.ignore_patterns("node_modules", "dist")
    shutil.copytree(BACKEND_ROOT.parent / "frontend", source / "aieng-ui" / "frontend", ignore=frontend_ignore)
    canonical = BACKEND_ROOT.parents[1] / "AGENTS.md"
    shutil.copyfile(canonical, source / "AGENTS.md")
    expected = outside / "expected-guide.md"
    shutil.copyfile(canonical, expected)

    core_dist = tmp_path / "core-dist"
    direct_dist = tmp_path / "direct-dist"
    sdist_dist = tmp_path / "sdist-dist"
    run(python_bin, "-I", "-m", "build", "--wheel", "--outdir", core_dist, core)
    run(python_bin, "-I", "-m", "build", "--wheel", "--outdir", direct_dist, backend)
    # Default build builds an sdist, then its wheel, not a second checkout wheel.
    run(python_bin, "-I", "-m", "build", "--outdir", sdist_dist, backend)
    aieng_wheel, = core_dist.glob("*.whl")
    direct_wheel, = direct_dist.glob("*.whl")
    sdist_wheel, = sdist_dist.glob("*.whl")

    run(python_bin, "-I", "-m", "pip", "install", "--quiet", aieng_wheel, direct_wheel)

    # A free resolve proves only whichever major pip happened to pick, so the
    # OTHER supported major would be untested — the same coverage-boundary hole
    # that produced #463 in the first place. `AIENG_SMOKE_MCP_MAJOR` lets CI run
    # one lane per major (see the `mcp-sdk-majors` job); unset, it keeps the free
    # resolve, which is the honest default for a local run and still the canary
    # for an unbounded transitive dep shipping a new major.
    wanted_major = os.environ.get("AIENG_SMOKE_MCP_MAJOR", "").strip()
    if wanted_major:
        spec = {"1": "mcp>=1.25.0,<2", "2": "mcp>=2,<3"}.get(wanted_major)
        assert spec, f"AIENG_SMOKE_MCP_MAJOR must be 1 or 2, got {wanted_major!r}"
        run(python_bin, "-I", "-m", "pip", "install", "--quiet", spec)

    version_check = run(python_bin, "-I", "-c", "import aieng_workbench_mcp; print(aieng_workbench_mcp.__version__)")
    assert version_check.stdout.strip().startswith("0.1.0a")

    sdk_major = run(python_bin, "-I", "-c",
                    "from importlib.metadata import version; print(version('mcp').split('.')[0])").stdout.strip()
    if wanted_major:
        assert sdk_major == wanted_major, (
            f"asked for mcp {wanted_major}.x but the venv resolved {sdk_major}.x — "
            "this lane would silently duplicate the other one"
        )
    assert sdk_major in {"1", "2"}, f"unexpected mcp major resolved: {sdk_major!r}"
    print(f"[packaging smoke] external install resolved mcp major {sdk_major}")

    probe = """
import asyncio, hashlib, json, sys
from pathlib import Path
from app import agent_guides, runtime
from app.mcp_server import _build_mcp_server, _render_guide_tools
root = Path(sys.prefix).resolve()
assert Path(agent_guides.__file__).resolve().is_relative_to(root)
resource = Path(agent_guides.__file__).parent / 'data' / 'AGENTS.md'
expected = Path(sys.argv[1])
mcp = _build_mcp_server()
async def call(tool, **args):
    raw = await mcp.call_tool(tool, args)
    blocks = getattr(raw, 'content', raw)
    return json.loads(blocks[0].text)
async def check():
    for tool, args in [('aieng_agent_readme', {'detail': 'full'}),
                       ('aieng_guide', {'topic': 'full'})]:
        first = await call(tool, **args)
        assert '## CAD contract' in first['content'], first
        assert '## CAE contract' in first['content'], first
        parts = [first['content']]
        for n in range(2, first['parts_total'] + 1):
            parts.append((await call(tool, **args, part=n))['content'])
        assert ''.join(parts) == expected.read_text(encoding='utf-8')
        assert Path(first['path']).resolve() == resource.resolve()
    listed = {t['name']: t['name'].replace('.', '_') for t in runtime.list_tools_for_mcp()
              if t['name'].replace('.', '_') in mcp._tool_manager._tools}
    for topic in ('cad', 'cae'):
        result = await call('aieng_guide', topic=topic)
        source = agent_guides._extract_sections(
            expected.read_text(encoding='utf-8'), agent_guides.TOPIC_SECTIONS[topic])
        assert result['content'] == _render_guide_tools(source, listed)
        assert Path(result['path']).resolve() == resource.resolve()
    quickstart = await call('aieng_agent_readme')
    assert '## CAD contract' in quickstart['content']
    assert '## CAE contract' in quickstart['content']
asyncio.run(check())
assert resource.read_bytes() == expected.read_bytes()
print('installed-guide-ok sha256=' + hashlib.sha256(resource.read_bytes()).hexdigest())
"""
    for wheel in (direct_wheel, sdist_wheel):
        if wheel == sdist_wheel:
            run(python_bin, "-I", "-m", "pip", "install", "--quiet", "--force-reinstall", "--no-deps", wheel)
        print(run(python_bin, "-I", "-c", probe, expected).stdout.strip())
        with zipfile.ZipFile(wheel) as archive:
            assert archive.read("app/data/AGENTS.md") == canonical.read_bytes()
            page = archive.read("app/data/workbench/index.html").decode("utf-8")
            scripts = re.findall(r'src="/app/([^"]+)"', page)
            assert scripts and all(f"app/data/workbench/{s}" in archive.namelist() for s in scripts)
        assert run(python_bin, "-I", "-c", """
import json, urllib.request
from app import mcp_server
from app.app_factory import create_app
opened = mcp_server._open_workbench(create_app(), {"open_browser": False})
assert opened["status"] == "ok", opened
page = urllib.request.urlopen(opened["url"], timeout=20).read().decode()
assert 'src="/app/assets/' in page
print("installed-workbench-ok")
""").stdout.strip().endswith("installed-workbench-ok")
    sdist, = sdist_dist.glob("*.tar.gz")
    with tarfile.open(sdist) as archive:
        members = [m for m in archive.getmembers() if m.name.endswith("/app/data/AGENTS.md")]
        assert len(members) == 1
        assert archive.extractfile(members[0]).read() == canonical.read_bytes()

    assert smoke_cli.exists()
    smoke_result = run(smoke_cli)
    assert '"status": "ok"' in smoke_result.stdout
    assert '"approval_block_code": "approval_blocked"' in smoke_result.stdout
