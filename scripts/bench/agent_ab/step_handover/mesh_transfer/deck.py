import numpy as np,json
records=json.load(open('adaptive.json'))
assert records[-1]['minSJ']>.1 and records[-1]['minDetJac']>0
def integrate(X,tri):
    w=np.zeros(len(X))
    u,g=np.polynomial.legendre.leggauss(4)
    for a,h in zip((u+1)/2,g/2):
        for v,j in zip((u+1)/2,g/2):
            b=v*(1-a)
            c=1-a-b
            p=X[tri]
            dx=np.array([1-4*c,4*a-1,0,4*(c-a),4*b,-4*b])@p
            dy=np.array([1-4*c,0,4*b-1,-4*a,4*a,4*(c-b)])@p
            area=np.linalg.norm(np.cross(dx,dy),axis=1)*h*j*(1-a)
            N=np.array([c*(2*c-1),a*(2*a-1),b*(2*b-1),4*c*a,4*a*b,4*b*c])
            np.add.at(w,tri,area[:,None]*N)
    return w

if __name__=='__main__':
    for name,r in zip(['original','refined'],[records[0],records[-1]]):
        d=np.load('step%d.npz'%r['step'])
        X,T=d['X'],d['T'].copy()
        T[:,[8,9]]=T[:,[9,8]]
        bore,land=map(np.unique,[d['bore'],d['land']])
        assert not np.intersect1d(bore,land).size
        assert np.allclose(np.linalg.norm(X[bore,:2],axis=1),10)
        assert np.allclose(X[land,2],8)
        w=integrate(X,d['land'])
        f=-10000*w/w.sum()
        print(name,len(bore),len(land),w.sum(),f.sum(),f.max(),np.cross(X,np.column_stack((0*f,0*f,f))).sum(0))
        with open(name+'.inp','x') as out:
            def line(*v): print(*v,file=out,sep=',')
            line('*NODE,NSET=NALL')
            for i,p in enumerate(X): line(i+1,*['%.13g'%x for x in p])
            line('*ELEMENT,TYPE=C3D10,ELSET=STEEL')
            for i,t in enumerate(T): line(i+1,*(t+1))
            line('*MATERIAL,NAME=MAT\n*ELASTIC\n210000.,0.30\n*SOLID SECTION,ELSET=STEEL,MATERIAL=MAT')
            line('*NSET,NSET=BORE')
            for i in bore: line(i+1)
            line('*BOUNDARY\nBORE,1,3\n*STEP\n*STATIC\n*CLOAD')
            for i in land: line(i+1,3,'%.13g'%f[i])
            line('*NODE PRINT,NSET=NALL\nU\n*NODE PRINT,NSET=BORE\nRF\n*END STEP')
