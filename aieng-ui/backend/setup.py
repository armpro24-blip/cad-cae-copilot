"""Stage the canonical workspace guide without maintaining a second source copy."""
from pathlib import Path
from shutil import copyfile

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist


ROOT = Path(__file__).resolve().parent
GUIDE_RESOURCE = Path("app/data/AGENTS.md")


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


class BuildPy(build_py):
    def run(self) -> None:
        super().run()
        stage_guide(self.build_lib)


class Sdist(sdist):
    def make_release_tree(self, base_dir: str, files: list[str]) -> None:
        super().make_release_tree(base_dir, files)
        # Repacking an sdist already includes the resource in its file list.
        if not (Path(base_dir) / GUIDE_RESOURCE).is_file():
            stage_guide(base_dir)


setup(cmdclass={"build_py": BuildPy, "sdist": Sdist})
