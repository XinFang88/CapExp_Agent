"""Primal-dual LP path following with a banded hourly block and a dense investment block.

This solver uses the exact same sparse LP as HiGHS. All units in the Newton
system are GW and millions of dollars. Return only after residual and gap tests.
"""
import time
import numpy as np
from scipy import sparse as sp
from scipy.optimize import linprog
from scipy.linalg import cholesky_banded, cho_solve_banded, qr


def reduce_schedule(s, arrays):
    c,b,A,a,B,b2,tech,av,scale=arrays
    t,g=av.shape
    n=g+3
    k=n+46
    q=g+2
    w=k+t*q
    # Express net battery injection as previous SOC minus end SOC.
    # Eliminate the last generator using the instantaneous power balance.
    I=sp.eye(w,format='csr')
    hour=np.arange(k,w).reshape(t,q)
    v=I[hour[:,:g-1].ravel()]
    e=I[hour[:,g-1:].ravel()]
    start=-A[t:t+3,:k]@I[:k]
    p=sp.vstack([start,e[:-3]])-e
    last=-sp.kron(sp.eye(t),np.ones((1,g-1)))@v-sp.kron(sp.eye(t),np.ones((1,3)))@p
    ix=np.arange(t*(n+3)).reshape(t,n+3)
    order=np.r_[ix[:,:g-1].ravel(),ix[:,g-1],ix[:,g:n].ravel(),ix[:,n:].ravel()]
    T=sp.vstack((I[:k],sp.vstack((v,last,p,e),format='csr')[np.argsort(order)]),format='csr')
    x0=np.zeros(len(c))
    x0[k+ix[:,g-1]]=a[:t]
    x0[k+ix[0,g:n]]=a[t:t+3]
    x0[k+ix[0,g-1]]-=sum(a[t:t+3])
    C=T.T@c/1e3
    lo=np.isfinite(b[:,0])
    hi=np.isfinite(b[:,1])
    G=sp.vstack((B@T,-T[lo],T[hi]),format='csr')
    h=np.r_[b2-B@x0,x0[lo]-b[lo,0],b[hi,1]-x0[hi]]/1e3
    E=(A[4*t:]@T).toarray()
    f=(a[4*t:]-A[4*t:]@x0)/1e3

    # A minimum energy share spans many hours. Convert each such row
    # to an equality with one additional nonnegative global slack.
    G.eliminate_zeros()
    dense=np.diff(G.indptr)>32
    m=int(dense.sum())
    if m:
        E=np.vstack([np.c_[np.zeros((len(f),m)),E],
                     np.c_[np.eye(m),G[dense].toarray()]])
        f=np.r_[f,h[dense]]
        G=sp.block_diag((-sp.eye(m),G[~dense]),format='csr')
        h=np.r_[np.zeros(m),h[~dense]]
        C=np.r_[np.zeros(m),C]
        T=sp.hstack([sp.csr_matrix((T.shape[0],m)),T],format='csr')
        k+=m
    if len(f):
        norm=np.maximum(np.linalg.norm(E,axis=1),1.)
        E/=norm[:,None]
        f/=norm
        # Combined renewable and component targets can be redundant.
        rank=np.linalg.matrix_rank(E)
        if rank<len(f):
            if np.linalg.matrix_rank(np.c_[E,f])>rank:
                raise ValueError('Inconsistent exact share or terminal constraints')
            keep=qr(E.T,mode='economic',pivoting=True)[2][:rank]
            E,f=E[keep],f[keep]
    G.sort_indices()
    return C,G,h,E,f,k,T,x0


def newton_solver(G,GT,D,E,k):
    # Build only the sparse normal matrix. No time-by-time dense array.
    W=G.copy()
    W.data*=np.repeat(D,np.diff(G.indptr))
    H=GT@W
    del W
    count=len(E)
    J=np.block([[H[:k,:k].toarray(),E[:,:k].T],[E[:,:k],np.zeros((count,count))]])
    cross=np.vstack([H[:k,k:].toarray(),E[:,k:]])
    local=H[k:,k:].tocoo()
    offsets=local.row-local.col
    mask=offsets>=0
    width=int(offsets.max()+1)
    if width>40:
        raise RuntimeError('Unexpected long-range temporal coupling')
    band=np.zeros((width,G.shape[1]-k),order='F')
    band[offsets[mask],local.col[mask]]=local.data[mask]
    reg=1e-9
    for _ in range(10):
        try:
            band[0]+=reg
            factor=cholesky_banded(band,lower=True,check_finite=False)
            break
        except np.linalg.LinAlgError:
            reg*=10
    else:
        raise RuntimeError('Numerical factorization failed. Try HiGHS.')
    def invert(rhs):
        return cho_solve_banded((factor,True),rhs,check_finite=False)
    temp=invert(cross.T)
    schur=J-cross@temp
    schur[:k,:k]+=np.eye(k)*reg
    def solve(rhs,residual):
        local_sol=invert(rhs[k:])
        small=np.linalg.solve(schur,np.r_[rhs[:k],-residual]-cross@local_sol)
        return np.r_[small[:k],local_sol-temp@small],small[k:]
    return solve


def certificate(C,G,h,E,f,x,base,seconds=120,window=1e-5):
    if seconds<=0: return None
    active=(h-G@x)<window
    dual_matrix=sp.hstack([G[active].T,E.T],format='csc')
    cost=np.r_[h[active],f]
    bounds=np.zeros((len(cost),2))
    bounds[:,1]=np.inf
    bounds[active.sum():,0]=-np.inf
    fit=linprog(cost,A_eq=dual_matrix,b_eq=-C,bounds=bounds,method='highs-ds',
                options={'time_limit':float(min(seconds,120)),
                         'primal_feasibility_tolerance':1e-9,'dual_feasibility_tolerance':1e-9})
    if not fit.success: return None
    obj=(base+C@x)*1e6
    dual=(base-fit.fun)*1e6
    err=abs(dual_matrix@fit.x+C).max()
    if (err>1e-7 or fit.x[:active.sum()].min(initial=0)<-1e-8 or
            abs(obj-dual)>max(1.,abs(obj)*1e-9)): return None
    return dict(engine='banded primal-dual LP + HiGHS dual certificate',
                status='optimal within tolerance',objective_usd=obj,
                dual_estimate_usd=dual,absolute_gap_usd=abs(obj-dual),scaled_dual_max=err)


def solve(s,arrays,timeout=1800):
    start=time.monotonic()
    C,G,h,E,f,k,T,x0=reduce_schedule(s,arrays)
    base=arrays[0]@x0/1e6
    try:
        y,cert=solve_reduced(C,G,h,E,f,k,base,timeout-(time.monotonic()-start))
    except (RuntimeError,ArithmeticError,np.linalg.LinAlgError) as exc:
        # Near degeneracy can prevent the final normal equation factorization
        # or dual fit. Solve the same reduced program directly within budget.
        left=timeout-(time.monotonic()-start)
        if left<=0: raise
        r=linprog(C,G,h,E if len(f) else None,f if len(f) else None,bounds=(None,None),
                  method='highs-ipm',options={'time_limit':left,'primal_feasibility_tolerance':1e-9,
                    'dual_feasibility_tolerance':1e-9,'ipm_optimality_tolerance':1e-10})
        if not r.success: raise RuntimeError('Reduced HiGHS LP failed. '+r.message) from exc
        y=r.x
        cert=dict(engine='HiGHS IPM on reduced LP',status='optimal',iterations=r.nit,
                  objective_usd=(r.fun+base)*1e6,fallback_reason=str(exc))
    return T@(y*1000)+x0,cert


def solve_reduced(C,G,h,E,f,k,base,timeout,box=None):
    start=time.monotonic()
    GT=G.T.tocsr()
    x=np.full(len(C),.5)
    z=np.full(len(h),.1)
    y=np.zeros(len(f))
    sl=np.maximum(h-G@x,.25)
    def step(values,direction,margin=1.):
        return min(1.,margin/max(1e-14,(-direction/values).max()))
    incumbent=None
    for it in range(200):
        if time.monotonic()-start>timeout:
            if incumbent is not None: return incumbent
            raise RuntimeError('Structured LP time limit exceeded. No solution certified.')
        rp=G@x+sl-h
        rd=C+GT@z+E.T@y
        re=E@x-f
        mu=z@sl/len(z)
        obj=C@x+base
        dual=base-h@z-f@y
        err=max(abs(rp).max(),abs(re).max(initial=0.))
        gap=abs(obj-dual)
        # For the expanded hourly reserve LP, use the known finite variable box.
        # Minimize the Lagrangian over that box, including the full dual residual.
        # This gives a lower bound even when stationarity is not exact.
        if box is not None and err<1e-9 and z.min()>=0:
            lower,upper,reference,tolerance=box
            if callable(upper): upper=upper(obj)
            bound=dual+np.minimum(rd*lower,rd*upper).sum()
            usd_gap=(obj-bound)*1e6
            if -.01<=usd_gap<=max(.03,tolerance*abs(obj-reference)*1e6):
                # Keep the best certified feasible point while refining the gap.
                info=dict(engine='banded primal-dual LP with bounded Lagrangian certificate',
                    status='feasible_bounded',objective_usd=obj*1e6,dual_estimate_usd=bound*1e6,
                    absolute_gap_usd=abs(usd_gap),scaled_dual_max=abs(rd).max(),
                    iterations=it,scaled_primal_max=err)
                if incumbent is None or abs(usd_gap)<incumbent[1]['absolute_gap_usd']:
                    incumbent=x.copy(),info
                if usd_gap<=max(.03,min(tolerance,1e-6)*abs(obj-reference)*1e6):
                    return incumbent
        # Use a separate HiGHS dual solve. Fixing omitted multipliers to zero
        # gives a valid full LP dual whenever stationarity is satisfied.
        if box is None and err<1e-9 and (mu<2e-10 or gap<.0001):
            # Near a degenerate solution, a very narrow active set can miss
            # multipliers on nearly tight constraints. Widen only the dual
            # search. Primal feasibility and the cost-gap test stay unchanged.
            cert=certificate(C,G,h,E,f,x,base,timeout-(time.monotonic()-start),
                             window=1e-3 if mu<1e-11 else 1e-5)
            if cert is not None:
                cert.update(iterations=it,scaled_primal_max=err)
                return x,cert
        if not np.isfinite(mu) or mu>1e12 or abs(y).max(initial=0.)>1e15:
            break
        D=z/sl
        try:
            newton=newton_solver(G,GT,D,E,k)
        except (RuntimeError,np.linalg.LinAlgError):
            if incumbent is not None: return incumbent
            raise
        def direction(v):
            dx,dy=newton(-C-E.T@y-GT@(v/sl+D*rp),re)
            ds=-rp-G@dx
            dz=-z-(z*ds-v)/sl
            return dx,dy,ds,dz
        dx,dy,ds,dz=direction(0.)
        sig=(((sl+step(sl,ds)*ds)@(z+step(z,dz)*dz))/(len(z)*mu))**3
        dx,dy,ds,dz=direction(min(.5,sig)*mu-ds*dz)
        ap=step(sl,ds,.995)
        ad=step(z,dz,.995)
        x+=ap*dx
        sl+=ap*ds
        y+=ad*dy
        z+=ad*dz
        del newton
    if incumbent is not None: return incumbent
    raise RuntimeError('Structured LP did not converge. Check bounds or use HiGHS for an infeasibility determination.')
