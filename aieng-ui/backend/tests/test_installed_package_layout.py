"""The workbench must run from an installed package, not only from a checkout.

`INSTALL.md` runs the server with `uvx` from the Git URL: `aieng` is an
installed package and there is no `aieng/src` directory next to the backend.
Eleven bridge functions demanded `<aieng_root>/src` and raised instead of using
the installed package. Measured on that install (#579): the cantilever built,
bound and meshed, then `cae.generate_solver_input` failed with
`aieng src not found at ...\\uv\\cache\\archive-v0\\...\\aieng\\src`, so no
packaged install could ever solve.

Here `aieng_root` points at a directory without `src/` while `aieng` stays
importable, which is exactly the installed layout.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("build123d", reason="the setup resolves faces on real geometry")
pytest.importorskip("gmsh", reason="the deck is generated from a real mesh")

_CODE = (
    "from build123d import *\n"
    "BEAM_LENGTH = 100.0\n"
    "beam = Box(BEAM_LENGTH, 20, 10)\n"
    "beam.label = 'beam'\n"
    "result = Compound(children=[beam])\n"
)


def test_a_deck_is_generated_without_a_checkout(tmp_path: Path) -> None:
    from app import runtime
    from app.app_factory import create_app
    from app.config import Settings
    from app.main import default_project, save_project

    no_checkout = tmp_path / "site-packages-only"
    no_checkout.mkdir()
    assert not (no_checkout / "src").exists()

    previous_cwd = Path.cwd()
    os.chdir(tmp_path)  # keep the geometry cache local to this run
    try:
        settings = Settings(
            platform_root=tmp_path / "platform", workspace_root=tmp_path / "workspace",
            data_root=tmp_path / "data", aieng_root=no_checkout,
            sample_step=tmp_path / "workspace" / "sample.step",
        )
        create_app(settings)
        project_id = save_project(settings, default_project("installed-layout"))["id"]
        built = runtime.invoke_tool("cad.execute_build123d", {"project_id": project_id, "code": _CODE})
        assert built["status"] == "ok", built
        setup = runtime.invoke_tool("cae.setup_static", {
            "project_id": project_id, "material": "Al6061-T6", "fix": "left",
            "load": {"at": "right", "force_n": 100, "direction": "-Z"},
        })
        assert setup["status"] == "ok", setup
        mesh = runtime.invoke_tool("cae.generate_mesh", {"project_id": project_id, "mesh_size_mm": 6})
        assert mesh["status"] == "completed", mesh
        deck = runtime.invoke_tool("cae.generate_solver_input", {"project_id": project_id, "run_id": "run_001"})
    finally:
        os.chdir(previous_cwd)
    assert deck["status"] == "completed", deck
