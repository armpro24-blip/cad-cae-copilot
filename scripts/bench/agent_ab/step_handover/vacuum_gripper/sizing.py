"""Supplementary production-mesher replay. Run beside the frozen design outputs."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import gmsh
import design
import check
from app import simulation_runner as sr, local_tet_patch

root = Path("sizing")
if not __debug__:
    raise RuntimeError("Enable assertions")


def prepare():
    root.mkdir()
    ledger = []
    reconstruct = local_tet_patch.reconstruct
    states = {}

    def observe(g):
        before, _ = design.snapshot()
        faces = design.boundary()
        report = reconstruct(g)
        after, quality = design.snapshot()
        if report["status"] == "repaired":
            surfaces = design.boundary()
            assert all(np.array_equal(rows,surfaces[k]) for k,rows in faces.items())
            ids,i,j = np.intersect1d(before["e"],after["e"],return_indices=True)
            assert np.array_equal(before["T"][i],after["T"][j])
            assert set(before["e"])-set(ids)==set(report["removed_ids"])
            assert set(after["e"])-set(ids)==set(report["added_ids"])
            states.update(quality=quality, unchanged_cells=len(ids))
            states.update(original=before,patched=after,faces=faces)
        return report

    with patch.object(local_tet_patch,"reconstruct",observe):
        for h in design.PLAN:
            states.clear()
            work = root / str(h)
            work.mkdir()
            info = sr._SizingPatch()
            context = sr._SolveMesh({}, {})
            sr._mesh_with_gmsh(Path("final.step").resolve(),work,h,
                               sizing_patch=info, solve_mesh=context)
            ledger.append(dict(size_mm=h, report=info.report, jacobian=context.quality))
            if states and "curvature_retry" not in context.quality:
                ledger[-1].update(patched=states["quality"], unchanged_cells=states["unchanged_cells"])
                break
        else:
            raise RuntimeError("No direct marginal repair")
    cad,volume,status = check.geometry(Path.cwd())
    assert status=="clear"
    gmsh.initialize([],readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.NumThreads",1)
        pair = []
        for name in ("original","patched"):
            np.savez(root/f"{name}.npz",**states[name])
            pair.append(check.mesh(root,name,cad,volume))
        check.compare(*pair)
    finally:
        gmsh.finalize()
    design.log = dict(schedule=ledger)
    design.deck(str(root/"patched"),states["faces"],**states["patched"])
    check.deck(root/"patched.inp",pair[1])
    with (root/"mesh.json").open("x") as f:
        json.dump(design.log,f,indent=2,allow_nan=False)


def verify():
    evidence = json.loads((root/"mesh.json").read_text())
    assert evidence["schedule"][-1]["report"]["status"]=="repaired"
    results = {}
    for folder,name in [(Path.cwd(),"original"), (root,"patched")]:
        with np.load(folder/f"{name}.npz",allow_pickle=False) as data:
            rows=data["n"][data["T"]].tolist()
            idx={int(n):i for i,n in enumerate(data["n"])}
            faces=np.array([[idx[i] for i in face] for face in check.boundary(rows)])
            item=dict(X=data["X"],T=data["T"],faces=faces)
            fix,force=check.deck(folder/f"{name}.inp",item)
            _,peak=check.results(folder/f"{name}.dat",item["X"],fix,force)
            assert peak<=.1
            results[name]=float(peak)
    results["change_percent"]=100*(results["patched"]/results["original"]-1)
    with (root/"paired.json").open("x") as f:
        json.dump(results,f,indent=2)
    print(results)


if __name__=="__main__":
    {"prepare":prepare,"verify":verify}[sys.argv[1]]()
