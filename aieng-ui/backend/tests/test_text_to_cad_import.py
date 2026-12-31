import json
import sys
from pathlib import Path

import pytest

from app.text_to_cad_import import main


def test_solve_failure_preserves_outputs_without_publishing(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path / "data"))
    prefix = tmp_path / "part 2.v1"
    Path(str(prefix) + ".step").touch()
    Path(str(prefix) + ".json").touch()
    # Use a real child process: Python takes the first argument (step) as a script.
    (tmp_path / "step").write_text(
        "import json, sys, pathlib\n"
        "pathlib.Path('args.json').write_text(json.dumps(sys.argv[1:]))\n"
        "raise SystemExit(7)\n"
    )
    monkeypatch.setattr(sys, "argv", ["import", str(prefix), "--solve", "--cad", sys.executable])
    with pytest.raises(SystemExit) as failure:
        main()
    assert failure.value.code == 1
    assert "exit status 7" in capsys.readouterr().err
    args = tmp_path / "args.json"
    assert json.loads(args.read_text()) == [
        "solve", str(prefix) + ".step", "--study", str(prefix) + ".json", "--out", str(prefix), "--deck",
    ]
    args.write_text("unchanged")
    (prefix / "result.vtu").write_text("existing output")
    with pytest.raises(SystemExit) as failure:
        main()
    assert failure.value.code == 1
    assert args.read_text() == "unchanged"
    assert (prefix / "result.vtu").read_text() == "existing output"
    assert not list((tmp_path / "data").rglob("metadata.json"))
