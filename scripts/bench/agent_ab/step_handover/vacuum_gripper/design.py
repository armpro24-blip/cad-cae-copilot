"""Run in an empty output directory with backend and aieng/src on PYTHONPATH:
conda run -n aieng311 python design.py prepare
If evidence.json lists jobs, run each once, e.g.
conda run -n calculix-env ccx original
conda run -n calculix-env ccx patched
conda run -n aieng311 python design.py compare
Use OMP_NUM_THREADS=1 throughout. Requires assertions enabled.
"""
import json
import sys
from pathlib import Path
import cadquery as cq
import gmsh
import numpy as np
from app.cnc_access import screen_cnc_access
from app.local_tet_patch import reconstruct

if not __debug__:
    raise RuntimeError("Enable assertions")

PLAN = [5.0, 5.5, 6.0, 6.5, 7.0, 4.5, 4.75, 5.25, 5.75, 6.25, 6.75, 4.0]
BORES = [(0, 0, 12)] + [(x, y, 5) for x in (-70, 70) for y in (-42, 42)]
WINDOWS = [(x, 0, 16.5) for x in (-59, 59)]
report = Path("evidence.json")
M = gmsh.model
mesh = M.mesh


def save():
    report.write_text(json.dumps(log, indent=2, allow_nan=False), encoding="utf8")


def cylinder(x, y, r):
    return cq.Solid.makeCylinder(r, 12, (x, y, 0))


def plate(w, h, holes):
    return cq.Solid.makeBox(w, h, 12, (-w/2, -h/2, 0)).cut(
        *(cylinder(*p) for p in holes))


def geometry():
    holes = BORES + WINDOWS
    plate(164, 108, holes).exportStep("final.step")
    body = cq.importers.importStep("final.step").val()
    blank = plate(180, 124, BORES)
    v = body.Volume()
    expected = 12*(164*108 - np.pi*sum(r*r for x,y,r in holes))
    outside = body.cut(blank).Volume()
    missing = [cylinder(x,y,r + (10 if r == 12 else 6)).cut(
        cylinder(x,y,r)).cut(body).Volume() for x,y,r in BORES]
    assert body.isValid() and len(body.Solids()) == len(body.Shells()) == 1
    assert len(body.Faces()) == 6 + len(holes)
    assert max(abs(v-expected), outside, *missing) < 1e-6
    reduction = 1-v/blank.Volume()
    assert reduction >= .25
    body.exportStl("final.stl", tolerance=.02, angularTolerance=.15, relative=False)
    directions = [[0,0,1],[0,0,-1],[1,0,0],[-1,0,0],[0,1,0],[0,-1,0]]
    screen = screen_cnc_access(Path("final.stl").read_bytes(),
                               dict(tool_diameter_mm=6, directions=directions))
    log.update(step=dict(valid_solids=1, shells=1, volume_mm3=v, outside_mm3=outside,
                         missing_annuli_mm3=missing, mass_kg=v*2.7e-6,
                         blank_kg=blank.Volume()*2.7e-6, fractional_reduction=reduction),
               access="All cuts through Z: profile straight sides (8 mm stock allowance), "
                      "spiral outward inside round windows to centerline R13.5. "
                      "Pre-existing holes also admit R3. No undercuts or closed cavities.",
               screen=screen)
    save()
    assert screen["status"] == "clear"


def snapshot():
    assert list(mesh.getElementTypes(3)) == [11]
    n, xyz, _ = mesh.getNodes()
    order = n.argsort()
    n, X = n[order], xyz.reshape(-1,3)[order]
    e, raw = mesh.getElementsByType(11)
    T = n.searchsorted(raw.reshape(-1,10))
    assert np.array_equal(np.unique(raw), n)
    q = {k:float(mesh.getElementQualities(e,k).min())
         for k in ("minSJ","minDetJac","minSICN")}
    q.update(nodes=len(n), cells=len(e))
    return dict(n=n, X=X, e=e, T=T), q


def boundary():
    faces = {}
    for _, tag in M.getEntities(2):
        x,y,z,a,b,c = M.getBoundingBox(2,tag)
        key = next((p for p in BORES+WINDOWS if np.allclose(
            [x,y,z,a,b,c],[p[0]-p[2],p[1]-p[2],0,p[0]+p[2],p[1]+p[2],12],
            atol=1e-5)), tag)
        faces[key] = mesh.getElementsByType(9,tag)[1].reshape(-1,6)
    assert len(faces)==13 and all(p in faces for p in BORES)
    return faces


def prepare():
    global log
    assert not report.exists()
    log = dict(decisions=[
        "Freeze 164 x 108 full-depth rectangle, bores and two lateral through windows "
        "before quality inspection. Preserve bending depth and direct diagonal load paths; "
        "trim peripheral stock and unload material between suction mounts.",
        "Coarse sizing sweep for economical curved screening, then intermediate sizes. "
        "Fresh STEP import per trial; first positive marginal SJ with positive minDetJac "
        "is binding, otherwise use first clean candidate."],
        bores_xyz_radius_in_plane=BORES, windows_xy_radius=WINDOWS,
        gmsh=gmsh.__version__, threads=1, schedule_mm=PLAN,
        meshing="Delaunay 3D, equal size limits, default optimization, setOrder(2) curved",
        attempts=[], jobs=[], status="frozen")
    save()
    geometry()
    assert gmsh.__version__ == "4.15.2"
    gmsh.initialize(readConfigFiles=False)
    opt = gmsh.option.setNumber
    opt("General.Terminal",0)
    opt("General.NumThreads",1)
    opt("Mesh.Algorithm3D",1)
    opt("Mesh.SecondOrderLinear",0)
    clean = None
    for h in PLAN:
        gmsh.clear()
        M.add("carrier")
        M.occ.importShapes("final.step")
        M.occ.synchronize()
        assert len(M.getEntities(3))==1
        opt("Mesh.MeshSizeMin",h)
        opt("Mesh.MeshSizeMax",h)
        mesh.generate(3)
        mesh.setOrder(2)
        data, q = snapshot()
        q["h_mm"] = h
        log["attempts"].append(q)
        print(q, flush=True)
        save()
        if q["minSJ"] <= 0 or q["minDetJac"] <= 0:
            continue
        if q["minSJ"] >= .1:
            if clean is None and q["minSICN"] > 0:
                clean = data, q, boundary()
            continue
        faces = boundary()
        np.savez("original.npz", **data)
        log.update(original=q, repair=reconstruct(gmsh), status="repair pending verification")
        save()
        if log["repair"]["status"] != "repaired":
            log.update(status="unresolved; no solves")
            save()
            return
        new, quality = snapshot()
        log.update(patched=quality)
        save()
        assert quality["minSJ"]>=.1 and quality["minDetJac"]>0
        assert quality["minSICN"]>=q["minSICN"]>0
        after = boundary()
        assert all(np.array_equal(rows, after[k]) for k,rows in faces.items())
        assert np.array_equal(new["n"][:len(data["n"])], data["n"])
        assert np.array_equal(new["X"][:len(data["X"])], data["X"])
        _,i,j = np.intersect1d(data["e"],new["e"],return_indices=True)
        assert np.array_equal(data["T"][i], new["T"][j])
        for a,b,key in [(data,new,"removed_ids"),(new,data,"added_ids")]:
            assert set(a["e"])-set(b["e"]) == set(log["repair"][key])
        log.update(locality=dict(identical_surface_tri6=True, identical_old_nodes=True,
                                 unchanged_cells=len(i)))
        np.savez("patched.npz", **new)
        jobs = {"original":data, "patched":new}
        break
    else:
        if not clean:
            log.update(status="no eligible mesh")
            save()
            return
        data,q,faces = clean
        log.update(original=q, repair="untested")
        np.savez("original.npz", **data)
        jobs = {"original":data}
    for name,d in jobs.items():
        deck(name, faces, **d)
    log.update(jobs=list(jobs),status="ready for solves")
    save()


def weights(P):
    # Tri6 isoparametric area weights by Gauss quadrature on a Duffy square
    g, w = np.polynomial.legendre.leggauss(8)
    result = np.zeros(P.shape[:2])
    for u,wu in zip((g+1)/2,w/2):
        for t,wt in zip((g+1)/2,w/2):
            v = (1-u)*t
            a = 1-u-v
            N = np.array([a*(2*a-1),u*(2*u-1),v*(2*v-1),4*a*u,4*u*v,4*v*a])
            du = [1-4*a,4*u-1,0,4*(a-u),4*v,-4*v]
            dv = [1-4*a,0,4*v-1,-4*u,4*u,4*(a-v)]
            J = np.linalg.norm(np.cross(du @ P, dv @ P),axis=1)
            result += (wu*wt*(1-u)*J[:,None])*N
    return result


def deck(name, faces, n, X, e, T):
    fix = n.searchsorted(np.unique(faces[BORES[0]]))
    force = np.zeros(len(n))
    walls = []
    for p in BORES[1:]:
        idx = n.searchsorted(faces[p])
        area = weights(X[idx])
        load = -200 if p[0]>0 else -100
        np.add.at(force, idx, area*(load/area.sum()))
        walls.append(dict(xy=p[:2], area_mm2=float(area.sum()), Fz_N=load))
    assert np.isclose(force.sum(),-600) and not force[fix].any()
    log.update(loads=walls, fixed_nodes=len(fix),
               load_rule="Uniform axial traction per curved Tri6 bore wall normalized "
                         "to prescribed force; 8x8 Gauss Duffy integration")
    with open(name+".inp","x",encoding="ascii") as f:
        def line(*args):
            print(*args,sep=",",file=f)
        line("*NODE,NSET=NALL")
        for i,p in enumerate(X,1):
            line(i,*(f"{x:.14g}" for x in p))
        line("*ELEMENT,TYPE=C3D10,ELSET=BODY")
        for i,row in enumerate(T[:,[0,1,2,3,4,5,6,7,9,8]]+1,1):
            line(i,*row)
        line("*NSET,NSET=FIX")
        for i in fix:
            line(i+1)
        line("*MATERIAL,NAME=AL\n*ELASTIC\n69000,0.33\n*DENSITY\n2.7E-9")
        line("*SOLID SECTION,ELSET=BODY,MATERIAL=AL")
        line("*BOUNDARY\nFIX,1,3\n*STEP\n*STATIC\n*CLOAD")
        for i in np.flatnonzero(force):
            line(i+1,3,f"{force[i]:.12e}")
        line("*NODE PRINT,NSET=NALL\nU\n*NODE PRINT,NSET=FIX\nRF\n*END STEP")


if __name__ == "__main__" and sys.argv[1:] == ["prepare"]:
    prepare()


def check_job(name):
    with np.load(name+".npz") as d:
        X,T = d["X"],d["T"]
        assert len(np.unique(d["n"]))==len(X) and len(np.unique(d["e"]))==len(T)
    inp = Path(name+".inp").read_text()
    def block(key):
        return np.loadtxt(inp.split(key+"\n")[1].split("*")[0].splitlines(), delimiter=",")
    nodes = block("*NODE,NSET=NALL")
    elems = block("*ELEMENT,TYPE=C3D10,ELSET=BODY")
    ids = np.arange(1,len(X)+1)
    assert np.array_equal(nodes[:,0],ids) and np.allclose(nodes[:,1:],X,atol=1e-10,rtol=0)
    assert np.array_equal(elems[:,0],np.arange(1,len(T)+1))
    assert np.array_equal(elems[:,1:], T[:,[0,1,2,3,4,5,6,7,9,8]]+1)
    fix = block("*NSET,NSET=FIX").astype(int)
    assert np.array_equal(fix,ids[np.isclose(np.linalg.norm(X[:,:2],axis=1),12,atol=1e-7,rtol=0)])
    loads = block("*CLOAD")
    F = np.zeros_like(X)
    assert (loads[:,1]==3).all()
    F[loads[:,0].astype(int)-1,2] = loads[:,2]
    assert np.isclose(F.sum(),-600)
    for x,y,r in BORES[1:]:
        mask = np.isclose(np.linalg.norm(X[:,:2]-[x,y],axis=1),r,atol=1e-7,rtol=0)
        assert np.isclose(F[mask].sum(), -200 if x>0 else -100)
    dat = Path(name+".dat").read_text()
    def table(key, expected):
        rows = np.loadtxt(dat.split("for set "+key+" and time")[1].split("\n",1)[1]
                          .strip().splitlines()[:len(expected)])
        rows = rows[rows[:,0].argsort()]
        assert np.array_equal(rows[:,0],expected) and np.isfinite(rows).all()
        return rows[:,1:]
    U = table("NALL",ids)
    R = table("FIX",fix)
    assert not U[fix-1].any()
    F[fix-1] += R
    df = F.sum(axis=0)
    dm = np.cross(X,F).sum(axis=0)
    mag = np.linalg.norm(U,axis=1)
    log[name]["solution"] = dict(peak_mm=float(mag.max()), peak_node=int(mag.argmax()+1),
        reaction_N=R.sum(axis=0).tolist(), force_residual_N=df.tolist(),
        moment_residual_Nmm=dm.tolist(),
        equilibrium_pass=bool(np.linalg.norm(df)<.01 and np.linalg.norm(dm)<1),
        displacement_pass=bool(mag.max()<=.10))
    return U


def compare():
    global log
    log = json.loads(report.read_text())
    assert log["jobs"]
    fields = [check_job(job) for job in log["jobs"]]
    if len(fields)==2:
        u,v = fields
        diff = v[:len(u)]-u
        log.update(matched_nodes=len(u), relative_L2=float(np.linalg.norm(diff)/np.linalg.norm(u)),
                   max_delta_mm=float(np.linalg.norm(diff,axis=1).max()))
    else:
        log["decisions"].append("No marginal trigger. Solve first clean mesh only; "
                                "no locality or matched-field test.")
    log.update(solver="CalculiX 2.23", equilibrium_limits=dict(force_N=.01,moment_Nmm=1),
               status="pass" if all(log[j]["solution"][k] for j in log["jobs"]
                              for k in ("equilibrium_pass","displacement_pass")) else "fail")
    save()
    print(log["status"], [log[j]["solution"] for j in log["jobs"]])


if __name__ == "__main__" and sys.argv[1:] == ["compare"]:
    compare()
