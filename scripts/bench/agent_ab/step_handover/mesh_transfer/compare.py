from deck import *
from scipy.spatial import cKDTree

def volume(p):
    # Cubic-exact tetrahedron rule for quadratic map Jacobian
    D=np.vstack([-np.ones(3),np.eye(3)])
    edges=[[0,1],[1,2],[2,0],[0,3],[2,3],[1,3]]
    def det(b):
        grad=np.vstack([(4*b[:,None]-1)*D]+[4*(b[i]*D[j]+b[j]*D[i]) for i,j in edges])
        return np.linalg.det(p.transpose(0,2,1)@grad).sum()
    return (-.8*det(np.ones(4)/4)+.45*sum(det(b) for b in (1+2*np.eye(4))/6))/6

res={}
fields=[]
for name,r in zip(['original','refined'],[records[0],records[-1]]):
    d=np.load('step%d.npz'%r['step'])
    x=d['X']
    bore,land=map(np.unique,[d['bore'],d['land']])
    def extent(I):
        p=x[I]
        radius=np.linalg.norm(p[:,:2],axis=1)
        return [len(I),radius.min(),radius.max(),p[:,2].min(),p[:,2].max()]
    lines=open(name+'.inp').read().splitlines()
    assert lines[lines.index('*BOUNDARY')+1]=='BORE,1,3'
    assert np.array_equal(np.array(lines[lines.index('*NSET,NSET=BORE')+1:lines.index('*BOUNDARY')],int)-1,bore)
    loads=np.loadtxt(lines[lines.index('*CLOAD')+1:lines.index('*NODE PRINT,NSET=NALL')],delimiter=',')
    assert np.array_equal(loads[:,0]-1,land) and (loads[:,1]==3).all()
    f=np.zeros_like(x)
    f[land,2]=loads[:,2]
    w=integrate(x,d['land'])
    assert np.allclose(f[:,2],-10000*w/w.sum(),atol=1e-10,rtol=0)
    rows=np.loadtxt([l for l in open(name+'.dat') if len(l.split())==4 and l.split()[0].isdigit()])
    u,rf=np.split(rows,[len(x)])
    assert np.array_equal(u[:,0]-1,np.arange(len(x)))
    assert np.array_equal(np.sort(rf[:,0]-1),bore)
    u=u[:,1:]
    R=np.zeros_like(x)
    R[rf[:,0].astype(int)-1]=rf[:,1:]
    assert not u[bore].any()
    peak=abs(u[land,2]).max()
    fields.append((x,u,land))
    def resultant(F):
        return [F.sum(0).tolist(),np.cross(x,F).sum(0).tolist()]
    res[name]=dict(bore_count_r_z_ranges=extent(bore),land_count_r_z_ranges=extent(land),
        quadratic_volume=volume(x[d['T']]),bore_area=integrate(x,d['bore']).sum(),land_area=w.sum(),
        load_N_Nmm=resultant(f),reaction_N_Nmm=resultant(R),balance_N_Nmm=resultant(f+R),
        largest_positive_nodal_N=f.max(),peak_mm=peak,passes=bool(peak<=.05))
a,b=[res[n]['peak_mm'] for n in res]
res['peak_change_mm']=b-a
res['peak_change_percent']=100*(b-a)/a
(x,u,l),(y,v,m)=fields
for name,I,J in [('shared',np.arange(len(x)),np.arange(len(y))),('shared_land',l,m)]:
    distance,idx=cKDTree(y[J]).query(x[I])
    keep=distance<1e-8
    U=u[I[keep]]
    V=v[J[idx[keep]]]
    diff=V-U
    res[name]=dict(count=len(U),relative_l2=np.linalg.norm(diff)/np.linalg.norm(U),
        max_vector_mm=np.linalg.norm(diff,axis=1).max(),max_abs_Uz_delta_mm=abs(diff[:,2]).max())
print(json.dumps(res,indent=2))
with open('comparison.json','x') as out: json.dump(res,out,indent=2)
