import json
import os
import sys

import pytest

from app import shell_compare as sc
from app.analysis_convert import _Shells, _write_shell_inp


def _pair():
    m = _Shells()
    m.nodes = {1: (0, 0, 0), 2: (50, 0, 0), 3: (50, 50, 0)}
    m.elastic = {1: (1e7, 0.25, 0.1)}
    m.section = {1: (1, 0.1, 0.)}
    m.pressure = {1: 1.1}
    m.held = {(n, i) for n in (1, 2) for i in range(1, 7)}
    m.elements = {1: (1, 2, 3)}
    s3 = _write_shell_inp(m, "calculix")
    m.nodes.update({4: (25, 0, 0), 5: (50, 25, 0), 6: (25, 25, 0)})
    m.elements[1] = (1, 2, 3, 4, 5, 6)
    m.held.update((4, i) for i in range(1, 7))
    return dict(s3=s3, s6=_write_shell_inp(m, "calculix"), node_ids=[1, 2, 3],
                normal=(0., 0., 1.), clamped=[1, 2, 4], applied=1375.,
                held_s3=2750/3, held_s6=1375/3)


@pytest.mark.skipif(not os.getenv("AIENG_CCX_CMD"), reason="requires explicitly configured CalculiX")
def test_real_pair():
    result = sc.compare(**_pair())
    json.dumps(result, allow_nan=False)
    assert result["probe_node"] == 3
    for order in ("s3", "s6"):
        assert result[order]["reaction"] == pytest.approx(-1375, rel=0.001)
        assert result[order]["probe_displacement"] > 0


def _dat(u, force, extra=""):
    return f"""S T E P  1
INCREMENT 1
displacements (vx,vy,vz) for set CORNERS and time  0.1000000E+01
1 0 0 0
2 0 0 0
3 0 0 {u}
forces (fx,fy,fz) for set CLAMP and time 1
1 0 0 0
2 0 0 {force}
{extra}
total force (fx,fy,fz) for set CLAMP and time 1
0 0 {force}
"""


def test_common_probe_not_difference_of_peaks(monkeypatch):
    args = _pair()
    args["node_ids"].append(7)
    answers = iter([_dat(-10, -1375/3).replace("forces (", "7 0 0 -3\nforces ("),
                    _dat(-2, -2750/3, "4 0 0 0").replace("forces (", "7 0 0 -5\nforces (")])
    monkeypatch.setattr(sc, "resolve_ccx_command", lambda: (["ccx"], ""))
    monkeypatch.setattr(sc, "_run", lambda *_: next(answers))
    result = sc.compare(**args)
    assert result["probe_node"] == result["s6"]["peak_node"] == 7
    assert result["s3"]["peak_node"] == 3
    assert result["s3"]["peak_displacement"] == -10
    assert result["s3"]["probe_displacement"] == -3
    assert result["displacement_delta"] == -2


@pytest.mark.parametrize(("dat", "issue"), [
    ("", "incomplete CalculiX DAT"),
    (_dat("nan", -1375/3), "incomplete CalculiX DAT"),
    (_dat(0, -1375/3), "Zero transverse response"),
    (_dat(10, -1375), "imbalance"),
    (_dat(10, -1375/3).replace("3 0 0 10", "2 0 0 10"), "incomplete CalculiX DAT"),
    (_dat(10, -1375/3).replace("and time 1", "and time 0.5"), "incomplete CalculiX DAT"),
])
def test_no_unreliable_results(monkeypatch, dat, issue):
    monkeypatch.setattr(sc, "resolve_ccx_command", lambda: (["ccx"], ""))
    monkeypatch.setattr(sc, "_run", lambda *_: dat)
    with pytest.raises(ValueError, match="S3: .*" + issue):
        sc.compare(**_pair())


@pytest.mark.parametrize(("u", "fixed_u", "rf", "issue"), [
    (0, "0 0 1", "0 0 0", "clamped"),
    (10, "1 0 0", "0 0 -458.3333", "clamped"),
    (10, "0 0 0", "0 0 0", "RF sum"),
    (10, "0 0 0", "1 0 -458.3333", "RF sum"),
])
def test_inconsistent_dat(monkeypatch, u, fixed_u, rf, issue):
    dat = (_dat(u, "-458.3333").replace("1 0 0 0", "1 " + fixed_u, 1)
           .replace("2 0 0 -458.3333", "2 " + rf))
    answers = iter([dat, _dat(10, -2750/3, "4 0 0 0")])
    monkeypatch.setattr(sc, "resolve_ccx_command", lambda: (["ccx"], ""))
    monkeypatch.setattr(sc, "_run", lambda *_: next(answers))
    with pytest.raises(ValueError, match="S3: .*" + issue):
        sc.compare(**_pair())


def test_s6_clamp_diagnostic(monkeypatch):
    s6 = (_dat(-10, -2750/3, "4 0 0 0")
          .replace("1 0 0 0", "1 0 0 1e-16", 1)
          .replace("2 0 0 0", "2 -3e-15 4e-15 0", 1))
    answers = iter([_dat(10, -1375/3), s6])
    monkeypatch.setattr(sc, "resolve_ccx_command", lambda: (["ccx"], ""))
    monkeypatch.setattr(sc, "_run", lambda *_: next(answers))
    with pytest.raises(ValueError, match=r"S6: .*clamped corner: node 2, .*\|U\|=5e-15, max free corner \|U\|=10\.0"):
        sc.compare(**_pair())


@pytest.mark.parametrize("response", [100, 0.001])
def test_clamp_noise_scales_with_free_response(monkeypatch, response):
    s6 = _dat(response, -2750/3, "4 0 0 0").replace("1 0 0 0", "1 0 0 -1e-16", 1)
    answers = iter([_dat(response, -1375/3), s6])
    monkeypatch.setattr(sc, "resolve_ccx_command", lambda: (["ccx"], ""))
    monkeypatch.setattr(sc, "_run", lambda *_: next(answers))
    if response == 100:
        assert sc.compare(**_pair())["s6"]["probe_displacement"] == response
    else:
        with pytest.raises(ValueError, match="clamped corner"):
            sc.compare(**_pair())


def test_rounded_rf_cancellation(monkeypatch):
    # Opposite forces printed to the nearest thousand can hide a net -458.3333.
    dat = _dat(10, "-458.3333").replace("2 0 0 -458.3333", "2 0 0 -1.123456E+09")
    dat = dat.replace("time 1\n1 0 0 0", "time 1\n1 0 0 1.123456E+09")
    answers = iter([dat, _dat(10, -2750/3, "4 0 0 0")])
    monkeypatch.setattr(sc, "resolve_ccx_command", lambda: (["ccx"], ""))
    monkeypatch.setattr(sc, "_run", lambda *_: next(answers))
    assert sc.compare(**_pair())["s3"]["clamp_force"] == -458.3333


@pytest.mark.parametrize(("code", "issue"), [
    ("print('*WARNING'); print('Job finished')", "warning"),
    ("import time; time.sleep(5)", "timed out"),
    ("print('Job finished')", "Missing CalculiX DAT"),
    ("pass", "did not finish"),
])
def test_launcher_failure(monkeypatch, code, issue):
    monkeypatch.setattr(sc, "resolve_ccx_command", lambda: ([sys.executable, "-I", "-S", "-c", code], ""))
    monkeypatch.setattr(sc, "_reserve", lambda _: None)  # No solver launched.
    if issue == "timed out":
        monkeypatch.setattr(sc, "_TIMEOUT", 0.2)
    with pytest.raises(ValueError, match="S3: .*" + issue):
        sc.compare(**_pair())


def test_validate_both_budgets_before_launch():
    args = _pair()
    args["s6"] = args["s6"].replace("6, 25", "100001, 25")
    with pytest.raises(ValueError, match="IDs"):
        sc.compare(**args)
