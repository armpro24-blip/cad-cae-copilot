"""Run from a fresh directory with PYTHONPATH pointing to aieng-ui/backend and aieng/src.
conda run -n aieng311 python replay.py
Frozen before meshing: planar steel cam follower rocker, CNC cut 6 mm plate. Fixed-drive hub bore diameter 20 centered at origin idealized bonded to locked shaft. Hub 36 square blends to 14-wide arm at x18; far shoe x86..110 width 32. R3 internal and R5 external tangent rounds. Uniform downward 250 N total on planar top shoe land x91..105 y16 (cam contact via flat pad); all bore nodes fixed xyz. Linear isotropic steel E210000 MPa nu0.30. Pass if mean downward displacement of land (area weighted) <=0.50 mm for mechanism clearance. Compare same node IDs before and after. No self weight. Units N mm.
"""
import json,sys
from pathlib import Path
import numpy as np
import gmsh as g
from app.curved_mesh_repair import repair_curved_tets
m=g.model
o=m.occ
mesh=m.mesh

def geometry():
    p=np.array([(-18,-18),(18,-18),(18,-7),(86,-7),(86,-16),(110,-16),
                (110,16),(86,16),(86,7),(18,7),(18,18),(-18,18)],float)
    arcs=[]
    for i,b in enumerate(p):
        u=b-p[i-1]; v=p[(i+1)%len(p)]-b
        u/=np.linalg.norm(u); v/=np.linalg.norm(v)
        r=3 if u[0]*v[1]-u[1]*v[0]<0 else 5
        a,c,d=[o.addPoint(*pt,0) for pt in (b-r*u,b-r*u+r*v,b+r*v)]
        arcs.append((a,o.addCircleArc(a,c,d),d))
    edges=[]
    for i,(a,arc,d) in enumerate(arcs):
        edges.extend([o.addLine(arcs[i-1][2],a),arc])
    face=o.addPlaneSurface([o.addCurveLoop(edges),o.addCurveLoop([o.addCircle(0,0,0,10)])])
    o.extrude([(2,face)],0,0,6)
    o.synchronize()
    def find(box):
        tag,=[t for _,t in m.getEntities(2) if np.allclose(m.getBoundingBox(2,t),box,atol=1e-5)]
        return tag
    return find([-10,-10,0,10,10,6]),find([91,16,0,105,16,6])

def faces(t):
    return mesh.getNodes(2,t,True)[0].astype(int)
def snapshot():
    ids,x,_=mesh.getNodes()
    idx=ids.argsort()
    e,c=mesh.getElementsByType(11)
    assert list(mesh.getElementTypes(3))==[11]
    j=e.argsort()
    return dict(n=ids[idx].astype(int),x=x.reshape(-1,3)[idx],e=e[j].astype(int),
                c=c.reshape(-1,10)[j].astype(int),sj=mesh.getElementQualities(e[j],"minSJ"),
                det=mesh.getElementQualities(e[j],"minDetJac"))
def quality(a):
    s=a['sj']
    return dict(nodes=len(a['n']),tets=len(s),minSJ=float(s.min()),below=int(sum(s<.1)),minDetJac=float(a['det'].min()))
def save():
    Path("evidence.json").write_text(json.dumps(report,indent=2,allow_nan=False))
def trial(size,algo):
    g.clear()
    m.add("rocker")
    hub,shoe=geometry()
    for k,v in dict(MeshSizeMin=size,MeshSizeMax=size,Algorithm=algo,Algorithm3D=1,
                    ElementOrder=2,SecondOrderLinear=0,HighOrderOptimize=0).items():
        g.option.setNumber("Mesh."+k,v)
    mesh.generate(3)
    fixed,load=faces(hub),faces(shoe)
    protected=np.union1d(fixed,load)
    a=snapshot()
    row['before']=quality(a)
    if not (0<a['sj'].min()<.1 and a['det'].min()>0):
        row['status']='not eligible'
        return False
    tri=mesh.getElementsByType(9,shoe)[1].reshape(-1,6).astype(int)
    row['status']='trigger'
    save()
    outcome=repair_curved_tets(g,protected_nodes=set(protected.tolist()))
    b=snapshot()
    row['after']=quality(b)
    print(str(outcome)[:400])
    row['repair']=outcome
    same=all(np.array_equal(a[k],b[k]) for k in ('n','e','c'))
    row['sameConnectivity']=same
    assert same
    moved=a['n'][np.any(a['x']!=b['x'],axis=1)]
    incident=np.isin(a['c'],moved).any(axis=1)
    row.update(moved=len(moved),incident=int(incident.sum()),protected=len(protected),
               protectedMoved=len(np.intersect1d(moved,protected)))
    if len(moved):
        row.update(incidentMinSJ=[float(s['sj'][incident].min()) for s in (a,b)],
                   maxShift=float(np.linalg.norm(a['x']-b['x'],axis=1).max()))
    if b['sj'].min()<.1 or b['det'].min()<=0:
        row['status']='not fully repaired'
        return False
    assert not row['protectedMoved']
    assert np.array_equal(tri,mesh.getElementsByType(9,shoe)[1].reshape(-1,6))
    for t,old in [(hub,fixed),(shoe,load)]:
        assert np.array_equal(np.sort(old),np.sort(faces(t)))
    dev=[]
    for s in (a,b):
        worst=0.
        for _,t in m.getEntities(2):
            pts=s['x'][np.searchsorted(s['n'],faces(t))]
            cad=m.getClosestPoint(2,t,pts.ravel())[0].reshape(-1,3)
            worst=max(worst,float(np.linalg.norm(pts-cad,axis=1).max()))
        dev.append(worst)
    row.update(surfaceNodeCADMax=dev,status='fully repaired')
    for label,s in zip(('before','after'),(a,b)):
        np.savez(label+'.npz',**s,tri=tri,fixed=fixed,load=load)
    return True

if __name__=='__main__' and len(sys.argv)==1:
    g.initialize()
    g.option.setNumber('General.Terminal',0)
    g.option.setNumber('General.NumThreads',1)
    report=dict(gmsh=g.__version__,threads=1,attempts=[])
    for algo in [6,5]:
        for size in [4,5,6,7,8,9,10,11,12,14]:
            row=dict(size=size,algorithm2D=algo)
            report['attempts'].append(row)
            try:
                done=trial(size,algo)
            finally:
                save()
                print(row)
            if done: break
        if done: break
    g.finalize()
