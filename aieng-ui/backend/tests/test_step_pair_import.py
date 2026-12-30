from io import BytesIO

import pytest

pytest.importorskip("OCP.STEPControl")
from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_IN, TopAbs_OUT, TopAbs_SOLID
from OCP.TopoDS import TopoDS_Compound

from app.step_pair_import import combine_step_pair


def write(path, *shapes):
    writer = STEPControl_Writer()
    for shape in shapes:
        assert writer.Transfer(shape, STEPControl_AsIs) == IFSelect_RetDone
    assert writer.Write(str(path)) == IFSelect_RetDone
    return path


def test_order_placement_hole_and_overlap(tmp_path):
    block = BRepPrimAPI_MakeBox(gp_Pnt(-5, -5, 2), 10, 10, 5).Shape()
    bore = BRepPrimAPI_MakeCylinder(2, 10).Shape()
    plate = write(tmp_path / "plate.step", BRepAlgoAPI_Cut(block, bore).Shape())
    axis = gp_Ax2(gp_Pnt(20, 0, -2), gp_Dir(0, 0, 1))
    pin = write(tmp_path / "pin.step", BRepPrimAPI_MakeCylinder(axis, 2, 82).Shape())
    # Reinterpret the plate's numbers as centimetres.
    plate.write_bytes(plate.read_bytes().replace(b".MILLI.", b".CENTI."))

    reader = STEPControl_Reader()
    assert reader.ReadStream("pair.step", BytesIO(combine_step_pair(plate, pin))) == IFSelect_RetDone
    assert reader.NbRootsForTransfer() == reader.TransferRoots() == 2
    for i, bounds in enumerate([(-50, -50, 20, 50, 50, 70), (18, -2, -2, 22, 2, 80)], 1):
        shape = reader.Shape(i)
        assert shape.ShapeType() == TopAbs_SOLID
        box = Bnd_Box()
        BRepBndLib.AddOptimal_s(shape, box)
        assert box.Get() == pytest.approx(bounds, abs=1e-6)
        assert BRepClass3d_SolidClassifier(shape, gp_Pnt(21, 0, 40), 1e-6).State() == TopAbs_IN
    assert BRepClass3d_SolidClassifier(reader.Shape(1), gp_Pnt(0, 0, 40), 1e-6).State() == TopAbs_OUT


@pytest.mark.parametrize("kind", ["garbage", "truncated", "concatenated", "open", "mixed"])
def test_reject_incomplete_or_extra_geometry(tmp_path, kind):
    box = BRepPrimAPI_MakeBox(1, 2, 3)
    good = write(tmp_path / "good.step", box.Shape())
    bad = tmp_path / "bad.step"
    data = good.read_bytes()
    if kind == "mixed":
        builder = BRep_Builder()
        compound = TopoDS_Compound()
        builder.MakeCompound(compound)
        builder.Add(compound, box.Shape())
        builder.Add(compound, box.TopFace())
        write(bad, compound)
    elif kind == "open":
        write(bad, box.TopFace())
    else:
        bad.write_bytes({
            "garbage": b"not STEP\nEND-ISO-10303-21;",
            "truncated": data[:-30],
            "concatenated": data * 2,
        }[kind])
    with pytest.raises(ValueError):
        combine_step_pair(good, bad)


def test_pair_with_assembly_suggests_read_only_preview(tmp_path):
    builder = BRep_Builder()
    assembly = TopoDS_Compound()
    builder.MakeCompound(assembly)
    for x in (0, 5):
        builder.Add(assembly, BRepPrimAPI_MakeBox(gp_Pnt(x, 0, 0), 1, 2, 3).Shape())
    case = write(tmp_path / "case.step", assembly)
    lid = write(tmp_path / "lid.step", BRepPrimAPI_MakeBox(6, 2, 1).Shape())
    with pytest.raises(ValueError, match=r"case[.]step.*2 children.*cad_validate_subpart"):
        combine_step_pair(lid, case)


def test_root_count_and_transfer_diagnostics(tmp_path):
    box = BRepPrimAPI_MakeBox(1, 2, 3).Shape()
    good = write(tmp_path / "good.step", box)
    bad = write(tmp_path / "bad.step", box, BRepPrimAPI_MakeCylinder(1, 3).Shape())
    with pytest.raises(ValueError, match=r"one transferable STEP root, found 2: bad\.step"):
        combine_step_pair(good, bad)

    data = good.read_bytes()
    # Collapse a corner onto another without updating the edge curves.
    bad.write_bytes(data.replace(b"(1.,2.,3.)", b"(1.,2.,0.)"))
    with pytest.raises(ValueError, match=r"STEP transfer reported warnings for bad\.step.*re-export"):
        combine_step_pair(good, bad)

    # Zero the Z directions to trigger transfer failures even with one transferred root.
    bad.write_bytes(data.replace(b"(0.,0.,1.)", b"(0.,0.,0.)"))
    with pytest.raises(ValueError, match=r"STEP transfer reported failures for bad\.step.*re-export"):
        combine_step_pair(good, bad)


def test_only_rendering_errors_can_be_ignored(tmp_path):
    first = write(tmp_path / "first.step", BRepPrimAPI_MakeBox(1, 2, 3).Shape())
    second = tmp_path / "second.step"
    data = first.read_bytes().replace(
        b"DATA;", b"DATA;\n#991=SURFACE_STYLE_RENDERING($,#992);\n#992=COLOUR_RGB('',1.,0.,0.);"
    )
    second.write_bytes(data)
    reader = STEPControl_Reader()
    assert reader.ReadStream("pair.step", BytesIO(combine_step_pair(first, second))) == IFSelect_RetDone
    assert reader.TransferRoots() == 2

    second.write_bytes(data.replace(b"DATA;", b"DATA;\n#993=CARTESIAN_POINT('',($,0.,0.));"))
    with pytest.raises(ValueError, match=r"STEP model check failed for second\.step: invalid model data"):
        combine_step_pair(first, second)


@pytest.mark.parametrize("unit, reason", [
    (b"PLANE_ANGLE_UNIT", "angular unit definition"),
    (b"LENGTH_UNIT", "unit definition"),
])
def test_invalid_unit_diagnostics(tmp_path, unit, reason):
    good = write(tmp_path / "good.step", BRepPrimAPI_MakeBox(1, 2, 3).Shape())
    bad = tmp_path / "bad.step"
    invalid = b"#993=(CONVERSION_BASED_UNIT('untrusted',$) " + unit + b"() NAMED_UNIT(*));"
    bad.write_bytes(good.read_bytes().replace(b"DATA;", b"DATA;\n" + invalid))
    with pytest.raises(ValueError) as error:
        combine_step_pair(good, bad)
    assert str(error.value) == (
        f"STEP model check failed for bad.step: invalid {reason}. "
        "Inspect separately for diagnostics only. Re-export with explicit units before pairing."
    )
