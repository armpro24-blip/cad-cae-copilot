"""Stage the workspace guide and the built workbench without a second source copy."""
import subprocess
import sys
import tempfile
from pathlib import Path
from shutil import copyfile, copytree, ignore_patterns, which

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist


ROOT = Path(__file__).resolve().parent
GUIDE_RESOURCE = Path("app/data/AGENTS.md")
WORKBENCH_RESOURCE = Path("app/data/workbench")


def canonical_guide() -> Path:
    # An sdist carries the staged resource; a checkout uses only the root guide,
    # never backend/AGENTS.md (which is just a pointer).
    for path in (ROOT / GUIDE_RESOURCE, ROOT.parents[1] / "AGENTS.md"):
        if path.is_file():
            return path
    raise FileNotFoundError("Canonical AGENTS.md missing: build from the workspace root or a complete sdist")


def stage_guide(directory: str) -> None:
    destination = Path(directory) / GUIDE_RESOURCE
    destination.parent.mkdir(parents=True, exist_ok=True)
    copyfile(canonical_guide(), destination)


def _node_tools():
    """``npm`` and ``node`` runners: the build requirement, or the ones on PATH."""
    try:
        from nodejs_wheel import node, npm
        return npm, node
    except ImportError:
        def runner(name):
            return lambda args: subprocess.call([which(name) or name, *args])
        return runner("npm"), runner("node")


def stage_workbench(directory: str) -> None:
    """Build the browser workbench into the package.

    A failure costs the workbench, not the install: the MCP tools do not need it,
    and ``aieng.open_workbench`` and ``--doctor`` both say when it is missing.
    """
    destination = Path(directory) / WORKBENCH_RESOURCE
    source = ROOT.parent / "frontend"
    if (destination / "index.html").is_file():  # already in an sdist
        return
    try:
        if not (source / "package-lock.json").is_file():
            raise FileNotFoundError(f"no workbench source at {source}")
        npm, node = _node_tools()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
            work = Path(scratch).resolve() / "frontend"
            copytree(source, work, ignore=ignore_patterns("node_modules", "dist"))
            if npm(["ci", "--prefix", str(work), "--ignore-scripts", "--no-audit", "--no-fund", "--prefer-offline"]):
                raise RuntimeError("npm ci failed")
            vite = work / "node_modules" / "vite" / "bin" / "vite.js"
            if node([str(vite), "build", str(work), "--outDir", str(destination.resolve()), "--emptyOutDir"]):
                raise RuntimeError("vite build failed")
        if not (destination / "index.html").is_file():
            raise RuntimeError("the build wrote no index.html")
    except Exception as exc:
        print(f"WARNING: installing without the browser workbench: {exc}", file=sys.stderr)


class BuildPy(build_py):
    def run(self) -> None:
        super().run()
        stage_guide(self.build_lib)
        if not self.editable_mode:  # a checkout runs the workbench from source
            stage_workbench(self.build_lib)


class Sdist(sdist):
    def make_release_tree(self, base_dir: str, files: list[str]) -> None:
        super().make_release_tree(base_dir, files)
        # Repacking an sdist already includes the resource in its file list.
        if not (Path(base_dir) / GUIDE_RESOURCE).is_file():
            stage_guide(base_dir)
        stage_workbench(base_dir)


setup(cmdclass={"build_py": BuildPy, "sdist": Sdist})
