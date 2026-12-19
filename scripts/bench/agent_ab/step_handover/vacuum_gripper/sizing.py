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
    validate = sr._validate_element_jacobians
    reconstruct = local_tet_patch.reconstruct
    states = {}

    def inspect(g):
        _, raw = design.snapshot()
        quality = validate(g)
        _, after = design.snapshot()
        faces = design.boundary()
        errors = []
        for x,y,r in design.BORES:
            tags = np.unique(faces[x,y,r])
            pts = np.array([g.model.mesh.getNode(int(i))[0] for i in tags])
            errors.append(float(abs(np.linalg.norm(pts[:,:2]-[x,y],axis=1)-r).max()))
        ledger.append(dict(size_mm=h,raw=raw,after_inversion=after,
                           straightened=quality["straightened_element_count"],
                           bore_node_max_radial_errors_mm=errors))
        return quality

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
            ledger[-1].update(patched=quality,unchanged_cells=len(ids))
            states.update(original=before,patched=after,faces=faces)
        return report

    with patch.object(sr,"_validate_element_jacobians",inspect), patch.object(
            local_tet_patch,"reconstruct",observe):
        for h in design.PLAN:
            states.clear()
            work = root / str(h)
            work.mkdir()
            info = sr._SizingPatch()
            sr._mesh_with_gmsh(Path("final.step").resolve(),work,h,sizing_patch=info)
            row = ledger[-1]
            row["report"] = info.report
            if (states and not row["straightened"] and row["raw"]["minDetJac"]>0
                    and max(row["bore_node_max_radial_errors_mm"])<1e-5):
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
