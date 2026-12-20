"""Run: python check.py PATH_TO_DESIGNER. Reads artifacts only; never runs design.py."""
import io
import json
import re
import sys
from pathlib import Path
from itertools import product

import cadquery as cq
import gmsh
import numpy as np
import trimesh
import vtk
from app.cnc_access import screen_cnc_access

BORES = [(0, 0, 12, 22)] + [(x, y, 5, 11) for x, y in product((-70, 70), (-42, 42))]
norm = np.linalg.norm


def require(ok, message):
    if not ok:
        raise ValueError(message)


def surface(vertices, faces):
    points = vtk.vtkPoints()
    for p in vertices:
        points.InsertNextPoint(*p)
    cells = vtk.vtkCellArray()
    for f in faces:
        cells.InsertNextCell(3, f)
    mesh = vtk.vtkPolyData()
    mesh.SetPoints(points)
    mesh.SetPolys(cells)
    dist = vtk.vtkImplicitPolyDataDistance()
    dist.SetInput(mesh)
    samples = np.vstack((vertices, vertices[faces].mean(axis=1)))
    return dist, samples


def deviation(target, samples):
    return max(abs(target.EvaluateFunction(p)) for p in samples)


def geometry(root):
    part = cq.Compound.makeCompound(cq.importers.importStep(str(root/'final.step')).vals())
    require(part.isValid() and len(part.Solids()) == len(part.Shells()) == 1,
            "Expected one valid solid without internal shells")
    part = part.Solids()[0]
    stock = cq.Solid.makeBox(180, 124, 12, (-90, -62, 0))
    for x, y, r, outer in BORES:
        hole = cq.Solid.makeCylinder(r, 12, (x, y, 0))
        stock = stock.cut(hole)
        ring = cq.Solid.makeCylinder(outer, 12, (x, y, 0)).cut(hole)
        require(abs(ring.intersect(part).Volume()-ring.Volume()) < 1e-4,
                f"Missing annulus at {x},{y}")
    volume = part.Volume()
    require(abs(stock.intersect(part).Volume()-volume) < 1e-4, "Outside drilled stock")
    reduction = 1-volume/stock.Volume()
    print("mass kg", volume*2.7e-6, "reduction", reduction)
    require(reduction >= .25, "Mass target")
    raw = (root/'final.stl').read_bytes()
    result = screen_cnc_access(raw, dict(tool_diameter_mm=6,
        directions=np.vstack((np.eye(3), -np.eye(3))).astype(int).tolist()))
    print("CNC", result)
    stl = trimesh.load_mesh(io.BytesIO(raw), file_type="stl")
    vertices, faces = part.tessellate(.001, .08)
    cad, samples = surface(np.array([p.toTuple() for p in vertices]), np.array(faces))
    other, points = surface(stl.vertices, stl.faces)
    errors = deviation(cad, points), deviation(other, samples)
    print("STL volume ratio, two-way sampled deviation mm", stl.volume/volume, errors)
    require(abs(stl.volume/volume-1) < .003 and max(errors) < .15, "STEP/STL mismatch")
    return cad, volume, result["status"]


# Gmsh Tet10 edges 01 12 20 03 23 13. Canonical faces retain edge assignments.
FACES = [[0,1,2,4,5,6], [0,1,3,4,9,7], [1,2,3,5,8,9], [2,0,3,6,7,8]]


def boundary(tets):
    seen, pairs, edges, reverse = {}, set(), {}, {}
    for row in tets:
        for cols in FACES:
            a,b,c,d,e,f = (row[i] for i in cols)
            key = tuple(sorted((a,b,c)))
            require(key not in pairs, f"Nonmanifold face {key}")
            for i,j,m in ((a,b,d),(b,c,e),(c,a,f)):
                edge = (min(i,j), max(i,j))
                require(edges.setdefault(edge,m) == m and reverse.setdefault(m,edge) == edge,
                        "Nonconforming Tet10 edge")
            if key in seen:
                del seen[key]
                pairs.add(key)
            else:
                i,j,k = key
                seen[key] = (i,j,k,edges[i,j],edges[j,k],edges[i,k])
    return set(seen.values())


def mesh(root, name, cad, volume):
    with np.load(root/f'{name}.npz', allow_pickle=False) as data:
        n,X,e,T = (data[k] for k in ('n','X','e','T'))
    require(n.ndim == e.ndim == 1 and X.shape == (len(n),3) and T.shape == (len(e),10)
            and all(a.dtype.kind in "iu" for a in (n,e,T)) and np.isfinite(X).all()
            and n.min()>0 and e.min()>0 and len(set(n))==len(n) and len(set(e))==len(e)
            and np.array_equal(np.unique(T), np.arange(len(n))), "Invalid NPZ")
    T = T.astype(int)
    require((np.diff(np.sort(T), axis=1)>0).all() and
            not np.intersect1d(T[:,:4], T[:,4:]).size, "Tet10 roles")
    model = gmsh.model
    model.add(name)
    entity = model.addDiscreteEntity(3)
    m = model.mesh
    m.addNodes(3, entity, n, X.ravel())
    m.addElementsByType(entity, 11, e, n[T].ravel())
    sj, det, sicn, vol = (m.getElementQualities(e, k) for k in
                           ('minSJ','minDetJac','minSICN','volume'))
    print(name, len(n), len(e), "minSJ minDetJac minSICN volume ratio",
          sj.min(), det.min(), sicn.min(), vol.sum()/volume)
    require(np.isfinite([sj,det,sicn,vol]).all() and det.min()>0 and sj.min()>0
            and abs(vol.sum()/volume-1)<.005, "Invalid mesh quality or volume")
    gmsh.model.remove()
    rows = n[T].tolist()
    elements = {tuple(sorted(row[:4])):row for row in rows}
    require(len(elements)==len(e), "Duplicate tetrahedron")
    skin = boundary(rows)
    idx = {int(tag):i for i,tag in enumerate(n)}
    faces = np.array([[idx[i] for i in face] for face in skin])
    error = deviation(cad, X[np.unique(faces)])
    print("max skin node to STEP tessellation mm", error)
    require(error < .05, "Skin off STEP")
    return dict(n=n, X=X, T=T, indices=idx, elements=elements, skin=skin, faces=faces,
                sj=sj.min(), sicn=sicn.min(), bad={tuple(sorted(r[:4]))
                    for r,q in zip(rows,sj) if q<.1})


def compare(a,b):
    require(a['sj']<.1<=b['sj'] and b['sicn']>=a['sicn'], "Repair quality")
    match = [b['indices'][int(i)] for i in a['n']]
    require(np.array_equal(a['X'],b['X'][match]) and a['skin']==b['skin'],
            "Old nodes or exterior changed")
    old,new = a['elements'],b['elements']
    common = old.keys() & new.keys()
    # Corner-preserving edge changes also belong to the patch.
    changed = {k for k in common if old[k]!=new[k] and boundary([old[k]])!=boundary([new[k]])}
    removed = (old.keys()-common)|changed
    added = (new.keys()-common)|changed
    print("removed, added, new nodes", len(removed),len(added),len(b['n'])-len(match))
    require(a['bad']<=removed and removed and added and len(removed)<len(old)
            and boundary(old[k] for k in removed)==boundary(new[k] for k in added),
            "Patch quadratic interface or coverage")
    return match


def weights(points,order=12):
    w=np.zeros(points.shape[:2])
    z,g=np.polynomial.legendre.leggauss(order)
    for a,h in zip((z+1)/2,g/2):
        for t,k in zip((z+1)/2,g/2):
            u,v=a,t*(1-a)
            l=1-u-v
            N=np.array([l*(2*l-1),u*(2*u-1),v*(2*v-1),4*l*u,4*u*v,4*v*l])
            du=np.array([1-4*l,4*u-1,0,4*(l-u),4*v,-4*v])
            dv=np.array([1-4*l,0,4*v-1,-4*u,4*u,4*(l-v)])
            w+=h*k*(1-a)*norm(np.cross(du@points,dv@points),axis=1)[:,None]*N
    return w
def loads(X,faces):
    force = np.zeros_like(X,dtype=float)
    regions = []
    for x,y,r,_ in BORES:
        wall = abs(norm(X[:,:2]-[x,y],axis=1)-r)<1e-5
        tri = faces[wall[faces].all(axis=1)]
        nodes = np.unique(tri)
        w = weights(X[tri])
        require(abs(w.sum()/(24*np.pi*r)-1)<.003 and np.array_equal(nodes,np.flatnonzero(wall)),
                f"Incomplete curved bore {x},{y}")
        if x==0:
            fix = set(nodes+1)
        else:
            total = -200 if x>0 else -100
            np.add.at(force[:,2], tri, total*w/w.sum())
            regions.append((nodes,total))
    return fix,force,regions

def blocks(path):
    blocks = []
    for line in path.read_text().upper().splitlines():
        s = line.strip().replace(" ","").rstrip(",")
        if not s or s.startswith("**"):
            continue
        if s.startswith("*"):
            key,*args = s[1:].split(",")
            opts = dict((v.split("=")+[""])[:2] for v in args)
            blocks.append((key,opts,[]))
        else:
            blocks[-1][2].append(s.split(","))
    return blocks


def deck(path, mesh):
    X,T = mesh['X'],mesh['T']
    fix,expect,regions = loads(X,mesh['faces'])
    nodes,els,bc,sets,prints = set(),set(),set(),{},set()
    section_ids = set()
    force = np.zeros_like(expect)
    cards = blocks(path)
    keys = [k for k,o,d in cards]
    for k in ("STEP","STATIC","ENDSTEP","MATERIAL","ELASTIC","SOLIDSECTION"):
        require(keys.count(k)==1, k)
    require(keys.index("STEP")<keys.index("STATIC")<keys.index("CLOAD")
            and keys[-1]=="ENDSTEP", "Static step")
    material = next(o["NAME"] for k,o,d in cards if k=="MATERIAL")
    section = next(o for k,o,d in cards if k=="SOLIDSECTION")
    xyz = np.empty_like(X)
    for k,o,data in cards:
        if k=="NODE":
            for i,*p in data:
                i=int(i)
                require(len(p)==3 and i>0 and i not in nodes, "Node ID")
                nodes.add(i)
                xyz[i-1]=list(map(float,p))
            if "NSET" in o:
                sets.setdefault(o["NSET"],set()).update(int(r[0]) for r in data)
        elif k=="ELEMENT":
            require(o["TYPE"]=="C3D10", "Element type")
            for row in data:
                i,*conn = map(int,row)
                require(i>0 and i not in els and conn==(T[i-1,[0,1,2,3,4,5,6,7,9,8]]+1).tolist(),
                        f"Connectivity element {i}")
                els.add(i)
                if o.get("ELSET")==section["ELSET"]:
                    section_ids.add(i)
        elif k in ("NSET","ELSET"):
            if k=="ELSET" and o[k]!=section["ELSET"]:
                continue
            target=section_ids if k=="ELSET" else sets.setdefault(o[k],set())
            for row in data:
                if "GENERATE" in o:
                    i,j,*step=map(int,row)
                    target.update(range(i,j+1,*step))
                else:
                    target.update(map(int,row))
        elif k=="BOUNDARY":
            for row in data:
                group,first,*tail = row
                last = tail[0] if tail and tail[0] else first
                require(len(tail)<2 or float(tail[1])==0, "Nonzero constraint")
                ids = sets[group] if group in sets else [int(group)]
                bc.update(product(ids,range(int(first),int(last)+1)))
        elif k=="CLOAD":
            require(not o, "CLOAD options")
            for node,d,value in data:
                i=int(node)
                require(i>0 and d=="3", "Load node or direction")
                force[i-1,2]+=float(value)
        elif k=="NODEPRINT":
            prints.update((o["NSET"],v) for row in data for v in row)
        elif k=="ELASTIC":
            require(not o and len(data)==1 and list(map(float,data[0]))==[69000,.33],"Elasticity")
        elif k=="DENSITY":
            require(np.isclose(float(data[0][0]),2.7e-9,atol=0), "Density mm N s")
        elif k=="SOLIDSECTION":
            require(o["MATERIAL"]==material, "Material")
        elif k=="STEP":
            require(o.get("NLGEOM","NO")=="NO", "Nonlinear step")
        else:
            require(k in ("HEADING","MATERIAL","STATIC","ENDSTEP","NODEFILE","ELFILE"),
                    f"Unsupported keyword {k}")
    require(len(nodes)==len(X) and len(els)==len(T) and els==section_ids and
            np.allclose(xyz,X,rtol=0,atol=1e-7),"Deck mesh")
    require(sets["NALL"]==nodes and sets["FIX"]==fix and bc==set(product(fix,[1,2,3]))
            and {("NALL","U"),("FIX","RF")}<=prints,"BC or output sets")
    totals = [force[idx,2].sum() for idx,_ in regions]
    print(path.name,"bore N",totals,"load max abs error N",abs(force-expect).max())
    require(np.allclose(totals,[t for _,t in regions],atol=1e-4,rtol=0)
            and not force[expect[:,2]==0].any()
            and np.allclose(force,expect,rtol=2e-4,atol=2e-5), "Consistent traction")
    return fix,force


def results(path, X, fix, force):
    fields = {}
    current = None
    for line in path.read_text().lower().splitlines():
        if not line.strip():
            continue
        header = re.match(r"\s*(displacements|forces|total force)\b.*?for set\s+(\w+)\b",line)
        if header:
            current,group=header.groups()
            require(group==("nall" if current=="displacements" else "fix")
                    and current not in fields,"Unexpected DAT output")
            fields[current]={}
            continue
        if current is None and re.fullmatch(r"\s*(s\s+t\s+e\s+p|increment)\s+1\s*",line):
            continue
        row=line.split()
        i=0 if current=="total force" else int(row.pop(0))
        values=np.array(row,float)
        require(len(values)==3 and np.isfinite(values).all() and i not in fields[current],
                "Invalid DAT row")
        fields[current][i]=values
    data=fields["displacements"]
    require(data.keys()==set(range(1,len(X)+1)), "U coverage")
    U=np.array([data[i+1] for i in range(len(X))])
    peak=norm(U,axis=1).max()
    require(not U[np.array(list(fix))-1].any() and peak>0, "Support or zero field")
    if "forces" in fields:
        rf=fields["forces"]
        require(rf.keys()==fix,"RF coverage")
        R=np.array(list(rf.values()))
        reaction=R.sum(axis=0)
        moment=np.cross(X,force).sum(axis=0)+np.cross(X[np.array(list(rf))-1],R).sum(axis=0)
        print("moment residual N mm",moment)
        require(norm(moment)<1, "Moment equilibrium")
        if "total force" in fields:
            require(norm(fields["total force"][0]-reaction)<.01,"RF sum")
    else:
        reaction=fields["total force"][0]
        print("Total RF only: moment not checked")
    residual=force.sum(axis=0)+reaction
    print(path.name,"peak mm",peak,"pass",peak<=.10,"RF N",reaction,"residual N",residual)
    require(norm(residual)<.01,"Force equilibrium")
    return U,peak


def main(root):
    require((root/'design.py').stat().st_size>0 and json.loads((root/'evidence.json').read_text(
            encoding="utf-8-sig")), "Missing design/evidence")
    cad,volume,status=geometry(root)
    require(gmsh.__version__=="4.15.2","Gmsh version")
    gmsh.initialize([],readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.NumThreads",1)
        original = mesh(root,"original",cad,volume)
        patched = mesh(root,"patched",cad,volume) if (root/"patched.npz").exists() else None
    finally:
        gmsh.finalize()
    if patched is None:
        require(original["sj"]>=.1, "Unrepaired marginal mesh")
        fix,force=deck(root/"original.inp",original)
        _,peak=results(root/"original.dat",original["X"],fix,force)
        require(status=="clear" and peak<=.10,"CNC or displacement gate")
        print("Clean baseline verified. No local reconstruction tested.")
        return
    match=compare(original,patched)
    fields=[]
    for name,m in [("original",original),("patched",patched)]:
        fix,force=deck(root/f'{name}.inp',m)
        fields.append(results(root/f'{name}.dat',m["X"],fix,force))
    (u,p),(v,q)=fields
    diff=v[match]-u
    print("peak delta mm",q-p,"matched nodes",len(u),"max delta mm",norm(diff,axis=1).max(),
          "relative L2",norm(diff)/norm(u))
    require(status=="clear" and max(p,q)<=.10,"CNC or displacement gate")
    print("Artifact checks passed; trial history and solver provenance not certified.")


if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
