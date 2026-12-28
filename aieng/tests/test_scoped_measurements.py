import io
import json
import zipfile

import numpy as np
import pytest

from aieng.simulation.scoped_measurements import SolvedProject, _load_set_bounds, measure_verified_static


def test_load_magnitude_bounds_use_coincident_vectors():
    elements = [(1, "C3D10", list(range(1, 11)))]
    values = {1: (3, -4, 0), 2: (0, 0, 0), 3: (0, 0, 5),
              5: (3, -4, 0), 6: (0, 0, 0), 7: (0, 0, 0)}
    result = _load_set_bounds(elements, {"LOAD": list(values)}, ["LOAD"], values)
    face = result["sets"]["LOAD"]
    assert face["bernstein_upper_bound"] == {"Ux": 4.5, "Uy": 6, "Uz": 5}
    # Edge 1-2 interpolates (3,-4,0)*(1+t-2t²), peaking at t=1/4.
    interval = face["euclidean_magnitude_mm"]
    assert interval == {"nodal_lower_bound": 5, "bernstein_upper_bound": 7.5}
    assert interval["nodal_lower_bound"] < 5 * 1.125 < interval["bernstein_upper_bound"]


def package(
    *,
    revision=2,
    length="mm",
    disp="DISP",
    coord="global coordinates",
    stress="stresses",
    offset=0,
    step=1,
    solved=True,
    binding="vertical",
    transformed=False,
):
    # Positive tetra with the loaded face on X=0 and the clamp on Y=0.
    x = [
        (0, 0, 0),
        (0, 1, 0),
        (0, 0, 1),
        (1, 0, 0),
        (0, 0.5, 0),
        (0, 0.5, 0.5),
        (0, 0, 0.5),
        (0.5, 0, 0),
        (0.5, 0.5, 0),
        (0.5, 0, 0.5),
    ]
    deck = "*NODE\n" + "".join(f"{i},{a},{b},{c}\n" for i, (a, b, c) in enumerate(x, 1))
    deck += """*ELEMENT,TYPE=C3D10,ELSET=EALL
42,1,2,3,4,5,6,7,8,9,10
*NSET,NSET=LOAD
1,2,3,5,6,7
*NSET,NSET=BASE
1,3,4,7,8,10
*BOUNDARY
BASE,1,3,0
*STEP
*STATIC
1.,1.
*CLOAD
5,1,-1
*NODE FILE
U
*EL PRINT,ELSET=EALL
S,COORD
*END STEP
"""
    if transformed:
        deck = "*TRANSFORM,NSET=LOAD\n" + deck
    frd = "    2C 10 1\n" + "".join(
        f" -1{i:10}{a:12.5E}{b:12.5E}{c:12.5E}\n" for i, (a, b, c) in enumerate(x, 1)
    )
    frd += f" -3\n  100CL  101 1.00000E+00          10                     0{step:5}           1\n"
    frd += f" -4  {disp} 3\n -5  D1\n -5  D2\n -5  D3\n"
    frd += (
        "".join(
            f" -1{i:10}{v:12.5E}{0:12.5E}{8:12.5E}\n"
            for i, v in enumerate([0, 0, 0, 90, -1, 0, 0, 0, 0, 0], 1)
        )
        + " -3\n"
    )
    dat = f"{stress} (elem, integ.pnt.,sxx,syy,szz,sxy,sxz,syz) for set EALL and time 1\n"
    dat += "".join(f"42 {i} {v} 0 0 0 0 0\n" for i, v in enumerate([500, 7, 15, 20], 1))
    dat += f"\n{coord} (elem, integ.pnt.,x,y,z) for set EALL and time 1\n"
    a, b = 0.1381966, 0.5854102
    dat += "".join(
        f"42 {i} {u+offset} {v} {w}\n"
        for i, (u, v, w) in enumerate([(a, a, a), (a, b, a), (a, a, b), (b, a, a)], 1)
    )

    p = "simulation/runs/run_002/"
    assets = {
        "manifest.json": dict(units=dict(length=length, force="N", stress="MPa")),
        "state/revalidation_status.json": dict(
            current_geometry_revision=revision,
            last_validated_geometry_revision=2,
            requires_revalidation=False,
            geometry_modified=False,
            validated_by_run_id="run_002",
        ),
        "simulation/mesh/mesh_metadata.json": dict(geometry_revision=2, node_count=10, element_count=1),
        "simulation/cae_mapping.json": dict(
            mappings=[
                dict(maps_to=dict(cae_target_id=k), face_ids=[face], cae_entity=k.upper())
                for k, face in [("load", binding), ("base", "support")]
            ]
        ),
        p
        + "deck_provenance.json": dict(
            geometry_revision=2,
            run_id="run_002",
            solver_input=p + "solver_input.inp",
            setup_bindings=dict(load=["vertical"], base=["support"]),
            setup_nsets=dict(LOAD=["load"], BASE=["base"]),
            restraint_dofs=dict(base=[1, 3]),
        ),
        p
        + "solver_run.json": dict(
            solver="CalculiX",
            state="completed",
            solved=solved,
            return_code=0,
            analysis_type="static",
            run_id="run_002",
            input_files=[p + "solver_input.inp"],
            output_files=[p + "outputs/result.frd", p + "outputs/result.dat"],
        ),
        p + "solver_input.inp": deck,
        p + "outputs/result.frd": frd,
        p + "outputs/result.dat": dat,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, value in assets.items():
            archive.writestr(name, json.dumps(value) if isinstance(value, dict) else value)
    return zipfile.ZipFile(buf)


def measure(z, frame="global", unit="mm", exclusion=0.5854102):
    run = SolvedProject(z, "run_002", frame=frame)
    return (
        run.face_displacement("load", "Ux", unit=unit),
        run.peak_stress({"support"}, lambda p: np.abs(p[:, 1]), exclusion_mm=exclusion, unit="MPa"),
    )


def test_vertical_face_and_inclusive_cutoff():
    with package() as z:
        u, s = measure(z)
    assert (u["sampled_max"], u["node"], u["bernstein_upper_bound"]) == (1, 5, 2)
    assert u["sampled_location_mm"] == (0, 0.5, 0)
    assert (s["sampled_max"], s["eligible"], s["element"], s["ip"]) == (7, 1, 42, 2)
    for result in (u, s):
        assert result["run_id"] == "run_002" and result["geometry_revision"] == 2
        assert result["load_case"] == "static:step=1,time=1"


@pytest.mark.parametrize(
    "options,why",
    [
        (dict(revision=3), "stale"),
        (dict(solved=False), "unsolved"),
        (dict(binding="other"), "topology"),
        (dict(length=None), "units"),
        (dict(transformed=True), "frame"),
        (dict(step=2), "load case"),
        (dict(disp="STRESS"), "displacement field"),
        (dict(coord="absent"), "EL PRINT"),
        (dict(stress="absent"), "EL PRINT"),
        (dict(offset=1), "frame mismatch"),
    ],
)
def test_bad_evidence(options, why):
    with package(**options) as z, pytest.raises(ValueError, match=why):
        measure(z)


@pytest.mark.parametrize(
    "options,why",
    [
        (dict(frame="local"), "frame"),
        (dict(unit="m"), "unit"),
        (dict(exclusion=0.586), "eligible"),
    ],
)
def test_bad_request(options, why):
    with package() as z, pytest.raises(ValueError, match=why):
        measure(z, **options)


@pytest.mark.parametrize("second_bc", [False, True])
def test_verified_static(tmp_path, second_bc):
    prefix = "simulation/runs/run_002/"
    frd, dat = tmp_path / "live.frd", tmp_path / "live.dat"
    with package() as z:
        deck = z.read(prefix + "solver_input.inp").decode()
        deck = deck.replace("NSET=LOAD", "NSET=LOAD_001").replace("BASE", "BC_001")
        frd.write_bytes(z.read(prefix + "outputs/result.frd"))
        data = z.read(prefix + "outputs/result.dat").decode()
        reference = SolvedProject(z, "run_002", frame="global")
        u = reference.face_displacement("load", "Uz", unit="mm")
        _, stress = measure(z)
    fixed = {"support"}
    if second_bc:
        deck = deck.replace("*BOUNDARY", "*NSET,NSET=BC_002\n2,3,4,6,9,10\n*BOUNDARY\nBC_002,1,3")
        fixed.add("other")
    for bc in range(1, len(fixed) + 1):
        card = f"*NODE PRINT,NSET=BC_{bc:03},TOTALS=ONLY\nRF\n"
        deck = deck.replace("*END STEP", card + "*END STEP")
        data += f"\n total force (fx,fy,fz) for set BC_{bc:03} and time 1\n\n 0 0 1\n"
    dat.write_text(data, encoding="ascii")

    observed = []
    result = measure_verified_static(
        deck, frd, dat, "vertical", fixed, lambda p: np.abs(p[:, 1]), 0.5854102,
        observe_ips=lambda *args: observed.append(args),
    )
    (points, vm, volumes), = observed
    assert points.shape == (1, 3) and vm.tolist() == [7]
    assert volumes == pytest.approx([1 / 24])
    for key, expected in (("displacement", u), ("stress", stress)):
        for field in ("run_id", "geometry_revision", "deck", "deck_sha256", "source"):
            expected.pop(field)
        if key == "displacement":
            expected["target"] = "load_001"
        else:
            expected["fixed_faces"] = sorted(fixed)
        assert result[key].items() >= expected.items()
