"""Public workbench and legacy references must survive sibling-repo retirement."""

from pathlib import Path
import os
import re
import subprocess
import tomllib

import pytest


ROOT = Path(__file__).resolve().parents[3]
CANONICAL = "https://github.com/armpro24-blip/cad-cae-copilot"
RETIRED_URL = re.compile(
    r"(?:github\.com[/:]|repository:\s*)armpro24-blip/"
    r"(?:aieng-ui|aieng-freecad-mcp|aieng-agent-skills|aieng)(?=[/.#?\s\"'`)]|$)",
    re.IGNORECASE,
)


def test_owned_docs_and_metadata_have_no_retired_live_urls() -> None:
    offenders = []
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.md", "*.toml", "*.yml", "*.yaml"],
        cwd=ROOT, env=dict(os.environ), stdin=subprocess.DEVNULL,
        check=True, stdout=subprocess.PIPE,
    )
    for entry in tracked.stdout.split(b"\0"):
        if entry:
            path = ROOT / os.fsdecode(entry)
            if RETIRED_URL.search(path.read_text(encoding="utf-8-sig")):
                offenders.append(path.relative_to(ROOT).as_posix())
    assert not offenders, f"Retired live repository URLs: {offenders}"


@pytest.mark.parametrize("manifest", [
    "aieng/pyproject.toml",
    "aieng-ui/backend/pyproject.toml",
    "legacy/aieng-freecad-mcp/pyproject.toml",
])
def test_package_metadata_points_to_canonical_monorepo(manifest: str) -> None:
    project = tomllib.loads((ROOT / manifest).read_text(encoding="utf-8"))["project"]
    urls = project["urls"]
    assert urls["Repository"] == CANONICAL
    assert urls["Issues"] == f"{CANONICAL}/issues"
    assert all(url == CANONICAL or url.startswith(f"{CANONICAL}/") for url in urls.values())


@pytest.mark.parametrize("document", [
    "aieng-ui/README.md",
    "aieng-ui/docs/quickstart-real-ccx.md",
    "aieng-ui/docs/quickstart-vertical-cae-demo.md",
    "aieng-ui/docs/v0.28-copilot-mvp-release-checklist.md",
    "aieng-ui/docs/walkthrough-real-cae-pipeline.md",
    "legacy/aieng-freecad-mcp/README.md",
    "legacy/aieng-freecad-mcp/LEGACY_NOTICE.md",
])
def test_onboarding_relative_links_resolve_locally(document: str) -> None:
    path = ROOT / document
    for target in re.findall(r"\]\(([^)]+)\)", path.read_text(encoding="utf-8")):
        if "://" in target or target.startswith("#"):
            continue
        local_path = target.split("#", 1)[0]
        assert (path.parent / local_path).exists(), f"{document}: missing {target}"


def test_workbench_examples_use_included_core_and_active_ci() -> None:
    readme = (ROOT / "aieng-ui/README.md").read_text(encoding="utf-8")
    clones = re.findall(r"^\s*git clone (\S+)", readme, re.MULTILINE)
    assert clones == [f"{CANONICAL}.git"]
    assert "../../aieng/tests/test_assembly_topopt.py" in readme
    assert (ROOT / "aieng/tests/test_assembly_topopt.py").is_file()
    assert f"{CANONICAL}/actions/workflows/ci.yml/badge.svg" in readme
    assert (ROOT / ".github/workflows/ci.yml").is_file()
    assert "demo-health.yml" not in readme
