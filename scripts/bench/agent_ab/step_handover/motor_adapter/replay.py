"""Static motor adapter screen (mm, N, MPa, tonne). Generate only; never run CCX."""
import argparse
import json
import re
import runpy
from pathlib import Path

import gmsh as g
import numpy as np


# Thickness and maximum mesh size (mm), then material properties in MPa and kg/m³.
AL6061 = dict(metal="6061-T6", E=68900., nu=.33, rho=2700., sy=240.)
CASES = {
    "baseline": dict(t=7., h=3.5, **AL6061),
    "candidate": dict(t=2., h=2.3, **AL6061),
    "refined": dict(t=2., h=1.5, **AL6061),
    "sheet": dict(t=2., h=2.3, metal="5052-H32", E=70300., nu=.33, rho=2680., sy=160.),
}


def wrench(p, f):
    return np.r_[f.sum(axis=0), np.cross(p, f).sum(axis=0)]


def mesh(t, h):
    g.option.setNumber("General.NumThreads", 1)
    g.option.setNumber("General.Terminal", 0)
    m = g.model
    o, a = m.occ, m.mesh
    # Preserve the study's cylinder order for reproducible node numbering.
    holes = [(-29, -21, 2.75), (-13, -13, 1.65), (-29, 21, 2.75), (-13, 13, 1.65),
             (13, -13, 1.65), (29, -21, 2.75), (0, 0, 11.75), (13, 13, 1.65), (29, 21, 2.75)]
    box = o.addBox(-35, 0, -27, 70, t, 54)
    cuts = [(3, o.addCylinder(x, 0, z, 0, t, 0, r)) for x, z, r in holes]
    (solid, ), _ = o.cut([(3, box)], cuts)
    o.synchronize()
    volume = o.getMass(*solid)
    np.testing.assert_allclose(volume, t*(70*54 - np.pi*(4*2.75**2 + 4*1.65**2 + 11.75**2)))
    for k,v in [("MeshSizeMin",.32*h),("MeshSizeMax",h),("MeshSizeFromCurvature",13),
                ("MeshSizeExtendFromBoundary",0)]:
        g.option.setNumber("Mesh."+k,v)
    a.generate(3)
    a.setOrder(2)
    types, el, conn = a.getElements(3)
    if list(types)!=[11]:
        raise ValueError(types)
    q = float(min(a.getElementQualities(el[0],"minDetJac")))
    if q<=0:
        a.optimize("HighOrder")
        q = float(min(a.getElementQualities(el[0],"minDetJac")))
    ids, xyz, _ = a.getNodes()
    if not q>0 or len(ids)>40000:
        raise ValueError((q, len(ids)))
    p = np.zeros((int(max(ids))+1, 3))
    p[ids] = xyz.reshape(-1, 3)
    cells = conn[0].reshape(-1, 10)[:, [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]]
    fixed, walls = [], []
    uv,w = a.getIntegrationPoints(9,"Gauss6")
    N = a.getBasisFunctions(9,uv,"Lagrange")[1].reshape(-1,6)
    for d, i in m.getEntities(2):
        if m.getType(d,i)!="Cylinder": continue
        x, y, z, X, Y, Z = m.getBoundingBox(d, i)
        r = round((X-x)/2, 5)
        tri = a.getElements(2, i)[2][0].reshape(-1, 6)
        if r==2.75:
            fixed.append(tri.ravel())
        if r!=1.65:
            continue
        da = a.getJacobians(9, uv, i)[1].reshape(-1, len(w))*w
        np.testing.assert_allclose(da.sum(), 2*np.pi*r*t, rtol=.002)
        weights = np.zeros(len(p))
        np.add.at(weights, tri, (da@N)/da.sum())
        np.testing.assert_allclose(weights@p, [(X+x)/2, t/2, (Z+z)/2], atol=.01)
        walls.append(weights)
    if len(fixed)!=4 or len(walls)!=4: raise ValueError("bore count")
    return ids, p, cells, np.unique(np.concatenate(fixed)), np.array(walls), volume, q


def build(args, folder):
    g.initialize(readConfigFiles=False)
    try:
        ids, p, cells, fix, W, V, q = mesh(args.t, args.h)
    finally:
        g.finalize()
    # Four wall resultants, least norm at actual centroids. CG Y=-36 mm, torque +Y.
    centers = W@p
    A = np.column_stack([wrench(centers, b.reshape(4, 3)) for b in np.eye(12)])
    weight = .180*9.80665
    target = np.array([0, 0, -weight, 36*weight, 140, 0])
    forces = np.linalg.lstsq(A, target, rcond=None)[0].reshape(4, 3)
    loads = W.T@forces
    motor = np.flatnonzero(np.any(W!=0, axis=0))
    np.testing.assert_allclose(wrench(p, loads), target, atol=1e-9)
    gravity = Path(__file__).resolve().parents[5] / "aieng/src/aieng/simulation/gravity_balance.py"
    vols = runpy.run_path(str(gravity))["_volumes"](p[cells])
    np.testing.assert_allclose(vols.sum(), V, rtol=.001)
    body = np.zeros_like(p)
    np.add.at(body[:, 2], cells, -9806.65*args.rho*1e-12*vols)
    with (folder/"plate.inp").open("x") as f:
        def out(*s): print(*s,file=f,sep=",")
        out("*NODE,NSET=ALLN")
        for i in ids: out(i,*("%.11e"%v for v in p[i]))
        out("*ELEMENT,TYPE=C3D10,ELSET=EALL")
        for i, row in enumerate(cells, 1): out(i, *row)
        for key,nodes in [("FIX",fix),("MOTOR",motor)]:
            out("*NSET,NSET="+key)
            for i in nodes: out(i)
        out("*MATERIAL,NAME=METAL\n*ELASTIC")
        out(args.E, args.nu)
        out("*DENSITY")
        out("%.11e"%(args.rho*1e-12))
        out("*SOLID SECTION,ELSET=EALL,MATERIAL=METAL\n*BOUNDARY\nFIX,1,3\n*STEP\n*STATIC\n*CLOAD")
        for i in motor:
            for j,v in enumerate(loads[i],1): out(i,j,"%.11e"%v)
        out("*DLOAD\nEALL,GRAV,9806.65,0.,0.,-1.")
        out("*NODE PRINT,NSET=ALLN\nU\n*NODE PRINT,NSET=FIX\nRF\n*EL PRINT,ELSET=EALL\nS\n*END STEP")
    info = dict(inputs=vars(args), nodes=len(ids), elements=len(cells), minDetJac=q,
                volume_mm3=V, mass_g=V*args.rho*1e-6, centers=centers.tolist(),
                forces_N=forces.tolist(), motor=wrench(p, loads).tolist(),
                plate=wrench(p, body).tolist(), fixed_gravity=wrench(p[fix], body[fix]).tolist())
    np.savez(folder/"mesh.npz",ids=ids,p=p,fix=fix,motor=motor,cells=cells)
    (folder/"inputs.json").write_text(json.dumps(info, indent=2, allow_nan=False))
    print(json.dumps(info, indent=2))


def post(folder):
    info = json.loads((folder/"inputs.json").read_text())
    meshdata = np.load(folder/"mesh.npz")
    p,fix,motor = (meshdata[k] for k in ("p","fix","motor"))
    blocks = re.split(r"\n\s*\n",(folder/"plate.dat").read_text().strip())
    def table(key, n, cols):
        k, = [i for i, b in enumerate(blocks) if b.strip().startswith(key)]
        return np.fromstring(blocks[k+1],sep=" ").reshape(n,cols)
    U = table("displacements",info["nodes"],4)
    R = table("forces",len(fix),4)
    S = table("stresses",info["elements"]*4,8)
    np.testing.assert_array_equal(np.sort(R[:, 0]), fix)
    np.testing.assert_array_equal(np.sort(U[:,0]),np.sort(meshdata["ids"]))
    u = np.zeros(len(p))
    u[U[:, 0].astype(int)] = np.linalg.norm(U[:, 1:], axis=1)
    x, y, z, xy, xz, yz = S[:, 2:].T
    vm = np.sqrt(.5*((x-y)**2+(y-z)**2+(z-x)**2)+3*(xy**2+xz**2+yz**2))
    peak = vm.argmax()
    raw = wrench(p[R[:, 0].astype(int)], R[:, 1:])
    # CCX RF includes body loads on constrained nodes; subtract these once.
    support = raw-info["fixed_gravity"]
    residual = support+info["motor"]+info["plate"]
    result = dict(motor_mm=u[motor].max(), global_mm=u.max(), vm_MPa=vm[peak],
                  element_ip=S[peak,:2].tolist(),yield_factor=info["inputs"]["sy"]/vm[peak],
                  raw_RF=raw.tolist(), support=support.tolist(), residual=residual.tolist())
    if not (np.max(abs(residual[:3])) < 1e-4 and np.max(abs(residual[3:])) < .005):
        raise ValueError(f"unbalanced reactions: {residual}")
    result["passes_screen"] = bool(result["motor_mm"] <= .05 and result["yield_factor"] >= 2)
    print(json.dumps(result, indent=2, allow_nan=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--case", choices=CASES, help="write plate.inp and metadata into a new folder")
    mode.add_argument("--post", action="store_true", help="read matching plate.dat and metadata in folder")
    args = parser.parse_args()
    if args.post:
        post(args.folder)
    else:
        args.folder.mkdir()
        build(argparse.Namespace(name=args.case, **CASES[args.case]), args.folder)


if __name__ == "__main__":
    main()
