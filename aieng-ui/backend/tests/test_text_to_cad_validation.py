"""An analytic one-element export independent of the pilot datasets."""

import json
import tempfile
import unittest
from pathlib import Path

import pytest

gmsh = pytest.importorskip("gmsh")

from app.text_to_cad_validation import validate_study


class StudyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.paths = [root / name for name in ("part.step", "study.json", "ccx.inp", "result.vtu")]
        step, study, deck, vtu = self.paths
        gmsh.initialize([], readConfigFiles=False, interruptible=False)
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            occ = gmsh.model.occ
            for point in [(0, 0, 0), (2, 0, 0), (0, 2, 0), (0, 0, 2)]:
                occ.addPoint(*point)
            for edge in [(1, 2), (2, 3), (3, 1), (1, 4), (2, 4), (3, 4)]:
                occ.addLine(*edge)
            surfaces = [occ.addPlaneSurface([occ.addCurveLoop(loop)]) for loop in
                        [[-3,-2,-1], [1,5,-4], [2,6,-5], [3,4,-6]]]
            occ.addVolume([occ.addSurfaceLoop(surfaces)])
            occ.synchronize()
            gmsh.write(str(step))
            gmsh.clear()
            occ.importShapes(str(step))
            occ.synchronize()
            centers = {i: occ.getCenterOfMass(d, i) for d, i in gmsh.model.getEntities(2)}
            fixed, = [i for i, c in centers.items() if abs(c[2]) < 1e-8]
            loaded, = [i for i, c in centers.items() if abs(c[1]) < 1e-8]
        finally:
            gmsh.finalize()
        study.write_text(json.dumps({
            "fixtures": [{"type":"fixed","faces":[f"face {fixed}"]}],
            "loads": [{"type":"force","faces":[f"face {loaded}"],"vector_N":[3,0,0]}],
            "mesh": {"size_mm":2},
            "material": {"E_MPa":1000,"nu":0.2,"yield_MPa":10},
        }))
        constraints = "\n".join(f"{n},{i},{i},0" for n in (1,2,3,5,6,7) for i in (1,2,3))
        deck.write_text(f"""*NODE,NSET=A
1,0,0,0
2,2,0,0
3,0,2,0
4,0,0,2
5,1,0,0
6,1,1,0
7,0,1,0
8,0,0,1
9,1,0,1
10,0,1,1
*ELEMENT,TYPE=C3D10,ELSET=S
1,1,2,3,4,5,6,7,8,9,10
*MATERIAL,NAME=M
*ELASTIC
1000,0.2
*SOLID SECTION,ELSET=S,MATERIAL=M
*NSET,NSET=F
1,2,3,5,6,7
*STEP
*STATIC
*BOUNDARY
{constraints}
*CLOAD
1,1,0
2,1,0
4,1,0
5,1,1
8,1,1
9,1,1
*NODE PRINT,NSET=A,GLOBAL=YES
U
*NODE PRINT,NSET=F,TOTALS=NO,GLOBAL=YES
RF
*EL PRINT,ELSET=S
S
*END STEP
""")
        vtu.write_text("""<VTKFile type="UnstructuredGrid"><UnstructuredGrid>
<Piece NumberOfPoints="4" NumberOfCells="1">
<Points><DataArray NumberOfComponents="3">0 0 0 2 0 0 0 2 0 0 0 2</DataArray></Points>
<Cells><DataArray Name="types">10</DataArray><DataArray Name="offsets">4</DataArray>
<DataArray Name="connectivity">0 1 2 3</DataArray></Cells>
<PointData><DataArray Name="von_mises">1 7 3 2</DataArray>
<DataArray Name="displacement" NumberOfComponents="3">0 0 0 0 0 0 0 0 0 3 4 0</DataArray>
</PointData></Piece></UnstructuredGrid></VTKFile>""")

    def test_summary(self):
        result = validate_study(*self.paths)
        self.assertAlmostEqual(result["volume_mm3"], 4/3)
        self.assertEqual(result["peak_mpa"], 7)
        self.assertEqual(result["peak_mm"], 5)
        self.assertEqual(result["force_n"], [3,0,0])
        self.assertEqual(result["fixed"]["box_mm"], [0,0,0,2,2,0])
        self.assertAlmostEqual(result["loaded"]["area_mm2"], 2)
        self.assertAlmostEqual(result["loaded"]["centroid_mm"][2], 2/3)

    def test_reject_inconsistent_exports(self):
        _, study, deck, vtu = self.paths
        for path, old, new, error in [
            (study, "3, 0, 0", "6, 0, 0", "resultant"),
            (study, "face ", "face 0", "STEP face"),
            (deck, "8,1,1\n9,1,1", "8,1,2\n9,1,0", "traction"),
            (deck, "1,2,2,0\n", "", "fixed translations"),
            (deck, "1000,0.2", "2000,0.2", "material"),
            (vtu, "0 1 2 3", "0 1 2 0", "cell mismatch"),
            (vtu, "1 7 3 2", "1 NaN 3 2", "Invalid ASCII"),
        ]:
            with self.subTest(error=error):
                original = path.read_text()
                try:
                    path.write_text(original.replace(old, new))
                    with self.assertRaisesRegex(ValueError, error):
                        validate_study(*self.paths)
                finally:
                    path.write_text(original)
