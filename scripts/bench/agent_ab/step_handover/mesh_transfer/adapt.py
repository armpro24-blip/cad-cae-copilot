from geometry import *
import json
from scipy.spatial import cKDTree
gmsh.initialize()
opt=gmsh.option.setNumber
opt("General.NumThreads",1)
opt("General.Terminal",0)
collar(4.5,4)
model=gmsh.model
mesh=model.mesh
records=[]
for k,params in enumerate([None,(9,3),(12,2.25),(14,1.8),(16,1.5),(10,1.125),(18,1.125)]):
    if params:
        mesh.clear()
        field=mesh.field
        field.removeAll() if hasattr(field,'removeAll') else [field.remove(i) for i in field.list()]
        ball=field.add("Ball")
        for key,value in zip(["XCenter","YCenter","ZCenter","Radius","Thickness","VIn","VOut"],[*center,*params[:1],5,params[1],4.5]):
            field.setNumber(ball,key,float(value))
        field.setAsBackgroundMesh(ball)
        mesh.generate(3)
        mesh.setOrder(2)
    ids,x,_=mesh.getNodes()
    assert np.array_equal(np.sort(ids),np.arange(1,len(ids)+1))
    X=x.reshape(-1,3)[np.argsort(ids)]
    tags,t=mesh.getElementsByType(11)
    T=t.reshape(-1,10)-1
    Q={key:mesh.getElementQualities(tags,key) for key in ["minSJ","minDetJac","minSICN","volume"]}
    sj=Q["minSJ"]
    bad=sj<.1
    worst=X[T[sj.argmin(),:4]].mean(0)
    if not k:
        assert bad.any()
        center=worst
        base=X
    rec=dict(step=k,ball_radius_size=params,center=center.tolist(),worst=worst.tolist(),
             nodes=len(X),tet=len(T),below=int(bad.sum()),volume_sum=float(Q["volume"].sum()),
             cad_volume=model.occ.getMass(*model.getEntities(3)[0]),
             **{a:float(b.min()) for a,b in Q.items()})
    if k:
        for name,A,B in [('original',base,X),('new',X,base)]:
            distance=cKDTree(B).query(A)[0]
            r=np.linalg.norm(A-center,axis=1)
            rec[name+'_total_matched_max_nn_mm']={str(cut):[int((r>cut).sum()),int(((r>cut)&(distance<1e-8)).sum()),float(distance[r>cut].max())] for cut in [0,params[0]+5,30,50]}
    errs={}
    for _,face in model.getEntities(2):
        tri=mesh.getElementsByType(9,face)[1].reshape(-1,6)-1
        P=X[tri]
        samples=np.vstack([X[np.unique(tri)],(4*P[:,3:].sum(1)-P[:,:3].sum(1))/9])
        box=np.round(model.getBoundingBox(2,face),4)
        if np.allclose(box,[-10,-10,0,10,10,24]):
            bore=tri
        if np.allclose(box,[-50,-50,8,50,50,8]):
            land=tri
        r=np.linalg.norm(samples[:,:2],axis=1)
        z=samples[:,2]
        typ=model.getType(2,face)
        if typ=='Plane': e=z-box[2]
        elif typ=='Cylinder': e=r-box[3]
        else:
            assert typ=='Torus'
            e=np.hypot(r-23,z-11)-3
        errs[str(box.tolist())]=[float(np.abs(a).max()) for a in np.split(e,[-len(P)])]
    rec['surface_abs_max_node_centroid']=errs
    records.append(rec)
    print(k,rec['nodes'],rec['minSJ'],rec['below'],rec['minDetJac'],rec.get('original_total_matched_max_nn_mm'))
    with open('adaptive.json','w') as f: json.dump(records,f,indent=2)
    np.savez('step%d.npz'%k,X=X,T=T,bore=bore,land=land)
    if sj.min()>.1 and rec['minDetJac']>0: break
gmsh.finalize()
