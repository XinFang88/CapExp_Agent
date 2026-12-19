"""Hourly upward reserve and sufficient frequency limits for a loss of any individual injection."""
import numpy as np
import pandas as pd
from scipy import sparse as sp
from types import SimpleNamespace
from structured import solve_reduced
from scipy.integrate import solve_ivp


def primary_controls(data):
    if not data.get('Frequency'):
        raise ValueError('Hourly primary response requires a complete Frequency row.')
    f = data['Frequency'][0]
    hz = data['Study'][0]['nominal_hz']
    R,N,S = (f[k] for k in ('rocof_limit_hz_s','nadir_drop_limit_hz','steady_limit_hz'))
    # The scheduled virtual coefficients share one upward power limiter.
    frac = 1.
    if f.get('ibr_m_s') is not None:
        frac = min(frac, f['ibr_m_s']*R/hz)
    if f.get('ibr_inverse_droop') is not None:
        frac = min(frac, f['ibr_inverse_droop']*S/hz)
    return SimpleNamespace(hz=hz, R=R, N=N, S=S, phi=f['turbine_fraction'],
        tau=f['governor_s'], d=f['damping_pu']/hz, inertia=f['sg_m_s']/hz,
        governor=f['sg_inverse_droop']*N/hz, frac=frac)


def inverter_limits(data,c):
    """Machine-base ceilings. Site and system limits apply simultaneously."""
    common=data['Frequency'][0]
    limits={}
    def tighter(a,b):
        return min((v for v in (a,b) if v is not None),default=None)
    for row in [r for r in data['Generators'] if r['kind']=='ibr']+data['Storage']:
        m=tighter(common.get('ibr_m_s'),row.get('ibr_m_max_s'))
        gain=tighter(common.get('ibr_inverse_droop'),row.get('ibr_inverse_droop_max'))
        share=1.
        if m is not None: share=min(share,m*c.R/c.hz)
        if gain is not None: share=min(share,gain*c.S/c.hz)
        limits[row['unit_id']]=dict(ibr_m_max_s=m,ibr_inverse_droop_max=gain,
            max_fraction=share,both_specified=m is not None and gain is not None)
    return limits


def add_primary(data, ub, p, ch, dis, energy, q, g, b, cf, floor, initial,
                initial_mwh, fixed_start, eta_out, upper, hi):
    c = primary_controls(data)
    gens = data['Generators']
    limits = inverter_limits(data,c)
    sg = [i for i,r in enumerate(gens) if r['kind']=='sync']
    inv = [i for i,r in enumerate(gens) if r['kind']=='ibr'] + list(range(len(g),q.shape[1]))
    for i,r in enumerate(gens):
        if r['kind']=='other':
            hi[q[:,i]]=0.
            continue
        ub.add(0,(q[:,i],1),(p[:,i],1),(g[i],-cf[:,i]))
        if i in sg:
            ub.add(0,(q[:,i],1),(p[:,i],-c.governor))
        else:
            frac=limits[r['unit_id']]['max_fraction']
            if frac==0: hi[q[:,i]]=0.
            elif frac<1: ub.add(0,(q[:,i],1),(g[i],-frac))
    if len(b):
        r = q[:,len(g):]
        ub.add(0,(r,1),(dis,1),(ch,-1),(b,-1))
        fractions=np.array([limits[x['unit_id']]['max_fraction'] for x in data['Storage']])
        hi[r[:,fractions==0]]=0.
        ub.add(0,(r,1),(b,-fractions))
        # Bound start-of-event power and end-of-hour energy. Sustaining
        # an incremental MW for a minute costs at most 1/(60*eta_out) MWh.
        a=1/(60*eta_out)
        ub.add(0,(r,a),(energy,-1),(b,floor))
        ub.add(0,(r[1:],a),(dis[1:],a),(ch[1:],-a),(energy[:-1],-1),(b,floor))
        # For a fixed initial state which might be below the chosen floor,
        # allow only interruption of charging during hour 1. The end bound
        # still requires replenishment. No energy below the floor is sold.
        required=np.multiply(floor,upper[b],out=np.zeros_like(floor),where=floor>0)
        uncertain=fixed_start & (initial_mwh < required)
        for j in range(len(b)):
            if uncertain[j]:
                ub.add(0,(r[0,j],1),(dis[0,j],1),(ch[0,j],-1))
            else:
                ub.add(initial_mwh[j],(r[0,j],a[j]),(dis[0,j],a[j]),(ch[0,j],-a[j]),
                       (b[j],floor[j]-initial[j]))
    for k in range(q.shape[1]):
        remaining=[j for j in sg if j!=k]
        Q=[(q[:,j],-1.) for j in inv if j!=k]
        # Signed net battery injection: charging is not a positive loss.
        loss=[(p[:,k],1.)] if k<len(g) else [(dis[:,k-len(g)],1.),(ch[:,k-len(g)],-1.)]
        def gov(coef):
            return [(q[:,j],coef) for j in remaining]
        def damping(drop):
            return [(j,-drop*c.d) for j in np.r_[g,b]]
        # A single pre-event schedule, independent of the identity of the lost unit.
        ub.add(0,*loss,*Q,*gov(-1.))
        ub.add(0,*loss,*Q,*[(p[:,j],-c.R*c.inertia) for j in remaining])
        ub.add(0,*loss,*Q,*gov(-c.phi),*damping(c.N))
        ub.add(0,*loss,*Q,*gov(-c.S/c.N),*damping(c.S))
        # Invariance and recovery-rate conditions for the delayed turbine state.
        if c.phi<.5:
            ub.add(0,*Q,*gov(1-2*c.phi),*damping(c.N))
        coef=(1-c.phi)*c.N-c.R*c.tau*c.phi
        if coef>0:
            ub.add(0,*gov(coef),*damping(c.N*c.R*c.tau))


def primary_banded(cost,lo,hi,A,a,U,d,eliminated,k,p,ch,dis,energy,flow,theta,q,
                   u,v,gb,sb,susceptance,demand,initial,initial_mwh,duration,cf,offset,gap,timeout):
    """Exact elimination of DC angles, nodal balance and lossless storage dynamics.

    The reduced variables are investments, all but the balancing generator,
    battery MWh and hourly reserves. Lift the answer and check the original LP.
    """
    hours,ng=p.shape
    nb=energy.shape[1]
    buses=demand.shape[1]
    stride=ng-1+nb+q.shape[1]
    width=k+hours*stride
    ids=np.arange(k,width).reshape(hours,stride)
    I=sp.eye(width,format='csr')
    gen=I[ids[:,:ng-1].ravel()]
    e=I[ids[:,ng-1:ng-1+nb].ravel()]
    first=sp.diags(initial)@I[ng:ng+nb]
    net=sp.vstack([first,e[:-nb]],format='csr')-e if nb else e
    last=-(sp.kron(sp.eye(hours),np.ones((1,ng-1)),format='csr')@gen
           +sp.kron(sp.eye(hours),np.ones((1,nb)),format='csr')@net)
    x0=np.zeros(len(cost))
    x0[p[:,-1]]=demand.sum(axis=1)
    x0[p[0,-1]]-=initial_mwh.sum()
    x0[dis[0]]=initial_mwh
    bus=np.eye(buses)
    D=bus[u]-bus[v]
    Y=D*susceptance[:,None]
    H=np.zeros_like(Y)
    H[:,1:]=np.linalg.solve((D.T@Y)[1:,1:],Y[:,1:].T).T
    H-=H[:,gb[-1],None]
    H[abs(H)<1e-10]=0
    flows=sp.kron(sp.eye(hours),sp.csr_matrix(H[:,gb[:-1]]),format='csr')@gen
    if nb:
        flows+=sp.kron(sp.eye(hours),sp.csr_matrix(H[:,sb]),format='csr')@net
    x0[flow]=-demand@H.T
    x0[flow[0]]+=H[:,sb]@initial_mwh
    seq=np.concatenate([np.arange(k),p[:,:-1].ravel(),p[:,-1],dis.ravel(),energy.ravel(),
                        q.ravel(),flow.ravel(),ch.ravel(),theta.ravel()])
    parts=[I[:k],gen,last,net,e,I[ids[:,ng-1+nb:].ravel()],flows,sp.csr_matrix((ch.size+theta.size,width))]
    tr=sp.vstack(parts,format='csr')[np.argsort(seq)]
    del I,gen,e,first,net,last,parts,flows,seq
    # Signed injection in the discharge column. The separate charge-power
    # inequality below replaces the original mode-specific sign constraints.
    lower=np.r_[np.arange(k),p.ravel(),q.ravel()]
    upper=np.r_[np.flatnonzero(np.isfinite(hi[:k])),q[hi[q]==0]]
    G=sp.vstack([U@tr,-tr[lower],tr[upper],-tr[dis.ravel()]-sp.kron(
        np.ones((hours,1)),tr[ng:ng+nb],format='csr')],format='csr')
    h=np.r_[d-U@x0,x0[lower]-lo[lower],hi[upper]-x0[upper],x0[dis.ravel()]]/1e3
    G.eliminate_zeros()
    G.sort_indices()
    C=tr.T@cost/1e3
    E=(A[eliminated:]@tr).toarray()
    f=(a[eliminated:]-A[eliminated:]@x0)/1e3
    # An exact annual energy target remains a global equality after elimination.
    if len(f):
        norm=np.maximum(np.linalg.norm(E,axis=1),1.)
        E/=norm[:,None]
        f/=norm
        if np.linalg.matrix_rank(E)<len(f):
            raise ValueError('Remove redundant equality targets or select the direct LP solver.')
    # Zero resource hours have neither solar dispatch nor solar reserve,
    # even when installed capacity is uncapped. Avoid the 0 * infinity case.
    avail=np.multiply(cf,hi[:ng],out=np.zeros_like(cf),where=cf>0)
    power=hi[ng:ng+nb]
    store=np.broadcast_to(power,energy.shape)
    reserve=np.minimum(np.column_stack([avail,store]),hi[q])
    hourly=np.column_stack([avail[:,:-1],store*duration,reserve])
    lower=np.r_[lo[:k],np.zeros(width-k)]/1e3
    upper=np.r_[hi[:k],hourly.ravel()]/1e3
    # Zero availability pins both generation and upward power at zero.
    # Remove these columns and their redundant rows before forming normals.
    # Otherwise the barrier can accumulate divergent weights at night.
    keep=upper>0
    keep[:k]=True
    if not keep.all():
        G=G[:,keep]
        rows=np.diff(G.indptr)>0
        if np.any(h[~rows]<-1e-10):
            raise ValueError('Fixed zero output contradicts a planning constraint')
        G,h=G[rows],h[rows]
        C,E=C[keep],E[:,keep]
    box_upper=upper[keep]
    # A cheaper plan has finite MW at every positively priced site. Use
    # that fact only in the dual certificate. Do not cap investment in the LP.
    idx=np.flatnonzero(np.isinf(hi[:ng+nb]))
    if len(idx):
        prices=cost[idx]/1e3  # million USD per GW
        committed=cost[:k]@lower[:k]/1e3
        def box_upper(objective):
            limits=upper.copy()
            limits[idx]=lower[idx]+max(objective-committed,0.)/prices
            hv=limits[k:].reshape(hours,stride)
            for j in idx:
                # Dispatch of the balancing generator was eliminated.
                # Battery state is MWh. All reserve variables are MW.
                if j<ng:
                    available=cf[:,j]*limits[j]
                    if j<ng-1: hv[:,j]=available
                else:
                    available=limits[j]
                    hv[:,j-1]=duration[j-ng]*available
                reserve_col=ng-1+nb+j
                hv[:,reserve_col]=np.minimum(hv[:,reserve_col],available)
            return limits[keep]
    box=(lower[keep],box_upper,offset/1e6,gap)
    y=np.zeros(width)
    y[keep],cert=solve_reduced(C,G,h,E,f,k,cost@x0/1e6,timeout,box)
    x=tr@(1000*y)+x0
    x[ch]=np.maximum(-x[dis],0)
    x[dis]=np.maximum(x[dis],0)
    inj=x[p]@bus[gb]+(x[dis]-x[ch])@bus[sb]-demand
    x[theta[:,1:]]=np.linalg.solve((D.T@Y)[1:,1:],inj[:,1:].T).T
    return SimpleNamespace(x=x,success=True,status=0,fun=cert['objective_usd']/1000),cert



def primary_trace(c, loss, mass, damp, gov, fast):
    """MW/Hz form. One shared power limiter per IBR for inertia and droop."""
    K=damp+c.phi*gov/c.N
    H=(1-c.phi)*gov/c.N
    def rhs(t, state):
        z,u=state
        v=(loss-K*z-u-fast*z/c.S)/(mass+fast/c.R)
        # Identical gain-to-reserve ratios make all IBR limiters switch together.
        share=v/c.R+z/c.S
        if mass>1e-10 and (share>1 or share<0):
            v=(loss-K*z-u-fast*float(share>1))/mass
        return v,(H*z-u)/c.tau
    def turning(t,state):
        return rhs(t,state)[0]
    grid=np.linspace(0.,60.,1201)
    sol=solve_ivp(rhs,(0.,60.),[0.,0.],t_eval=grid,events=turning,method='Radau',
                  max_step=.2,rtol=2e-9,atol=1e-10)
    if not sol.success: raise RuntimeError('Primary response integration failed')
    z,u=sol.y
    slope=np.array([rhs(t,y)[0] for t,y in zip(grid,sol.y.T)])
    inv=fast*np.clip(slope/c.R+z/c.S,0,1)
    sg=u+c.phi*gov*z/c.N
    peak=max(z.max(),max((y[0] for y in sol.y_events[0]),default=0.))
    trace=pd.DataFrame(dict(seconds=grid,limited_hz=c.hz-z,limited_rocof_hz_s=-slope,
        ibr_response_mw=inv,governor_response_mw=sg,load_relief_mw=damp*z,
        sg_inertial_mw=mass*slope))
    if (abs(mass*slope+sg+inv+damp*z-loss).max()>1e-4 or sg.max()>gov+1e-5 or
            z.min() < -1e-6 or peak>c.N+1e-6 or abs(slope).max()>c.R+1e-6):
        raise RuntimeError('Primary response time trace violates a physical limit')
    return trace,c.hz-peak


def controller_sensitivity(c,frames,cap,ids,sg,inv,ceiling,L,U,A,K,H,Q):
    """Minimize the common per-unit IBR ceiling for a fixed plan and governor schedule.

    A single allocation must cover every trip in each hour. The condition
    N*H <= R*T*K has no IBR term and was already checked in check_primary.
    Keep the procured allocation and its frequency trace unchanged.
    """
    names=np.asarray(['upward_mw','rocof','nadir','steady','governor_envelope'])
    terms=np.stack([L-U,L-c.R*A,L-c.N*K,L-c.S*(K+H),c.N*(H-K)],axis=-1)
    row=np.arange(len(L))
    trip,rule=np.unravel_index(terms.reshape(len(L),-1).argmax(axis=1),terms.shape[1:])
    demand=np.maximum(terms[row,trip,rule],0.)
    available=np.maximum(ceiling[:,inv],0.)
    def surviving(schedule):
        total=np.broadcast_to(schedule.sum(axis=1,keepdims=True),L.shape).copy()
        total[:,inv]-=schedule
        return total
    required=terms.max(axis=2)
    if np.any(surviving(available)<required-1e-5):
        raise RuntimeError('Inverter limits cannot cover the fixed-dispatch reserve requirement')
    # The deliverable sum is monotone in the common ceiling alpha.
    lower=np.zeros_like(demand)
    upper=(demand>0).astype(float)
    for _ in range(48):
        mid=(lower+upper)/2
        enough=(surviving(np.minimum(available,mid[:,None]*cap[inv]))>=required-1e-8).all(axis=1)
        upper=np.where(enough,mid,upper)
        lower=np.where(enough,lower,mid)
    allocation=np.minimum(available,upper[:,None]*cap[inv])
    if np.any(surviving(allocation)[:,:,None]<terms-1e-5):
        raise RuntimeError('Reallocated IBR response violates a contingency constraint')
    time=frames['dispatch'].index
    m=upper*c.hz/c.R
    gain=upper*c.hz/c.S
    frames['controller_check']=pd.DataFrame(dict(scheduled_ibr_mw=Q,minimum_surviving_ibr_mw=demand,common_gain_schedule_mw=allocation.sum(axis=1),
        minimum_survivor_margin_mw=(surviving(frames["reserve"].to_numpy()[:,inv])-required).min(axis=1),critical_trip=np.where(demand>0,ids[trip],''),
        criterion=np.where(demand>0,names[rule],''),paired_fraction=upper,
        virtual_m_s=m,virtual_inverse_droop=gain),index=time)
    if len(inv):
        frames['minimum_ibr_reserve']=pd.DataFrame(allocation,index=time,columns=ids[inv])
    j=int(np.argmax(upper))
    return dict(scope='Fixed investment, dispatch and governor schedule. Reallocate inverter response only.',
        median_m_s=float(np.median(m)),p95_m_s=float(np.percentile(m,95)),max_m_s=float(m[j]),
        max_inverse_droop=float(gain[j]),max_hour=int(time[j]) if upper[j]>0 else None,
        max_trip=ids[trip[j]] if upper[j]>0 else None,hours_above_90pct=int((upper>.9).sum()))


def check_primary(data,scenario,frames,summary):
    """Rebuild reserve envelopes and continuum bounds from the exported schedules."""
    c=primary_controls(data)
    fleet=frames['assets']
    ids=fleet.index.to_numpy()
    cap=fleet.capacity_mw.to_numpy()
    G=len(data['Generators'])
    time=frames['dispatch'].index
    T=len(time)
    kinds=fleet.kind.to_numpy()
    sg=np.flatnonzero(kinds=='sync')
    inv=np.flatnonzero(kinds=='ibr')
    x=frames['dispatch'].to_numpy()
    q=frames['reserve'].to_numpy()
    if not (np.isfinite(q).all() and np.isfinite(x).all()):
        raise RuntimeError('Nonfinite primary response schedule')
    limits=inverter_limits(data,c)
    ceiling=np.zeros_like(q)
    prof=pd.DataFrame(data['Profiles'])
    for i,r in enumerate(data['Generators']):
        ava=cap[i]*(prof[r['availability']].to_numpy() if r['availability'] else 1.)
        if kinds[i]=='sync':
            ceiling[:,i]=np.minimum(ava-x[:,i],c.governor*x[:,i])
        if kinds[i]=='ibr':
            ceiling[:,i]=np.minimum(ava-x[:,i],limits[ids[i]]['max_fraction']*cap[i])
    for j,r in enumerate(data['Storage']):
        i=G+j
        floor=cap[i]*r['duration_h']*r['soc_floor']
        initial=r.get('start_mwh')
        if initial is None: initial=cap[i]*r['duration_h']*r['start_soc']
        energy=frames['soc'].iloc[:,j].to_numpy()
        start=np.r_[initial,energy[:-1]]
        start_mw=60*(start-floor)*r['discharge_eff']-x[:,i]
        if initial<floor: start_mw[0]=-x[0,i]
        ceiling[:,i]=np.minimum.reduce([cap[i]-x[:,i], np.full(T,cap[i]*limits[ids[i]]['max_fraction']),start_mw,
                                        60*(energy-floor)*r['discharge_eff']])
    violation=max(0.,float((q-ceiling).max()),float(-q.min()))
    if violation>1e-5:
        raise RuntimeError(f'Reserve exceeds the deliverable envelope by {violation} MW')
    q=np.maximum(q,0.)
    x=np.maximum(x,0.)
    base=cap.sum()
    damp=c.d*base
    Q=q[:,inv].sum(axis=1)
    U=q[:,sg].sum(axis=1,keepdims=True)-q*(kinds=="sync")
    A=c.inertia*(x[:,sg].sum(axis=1,keepdims=True)-x*(kinds=="sync"))
    K=damp+c.phi*U/c.N
    H=(1-c.phi)*U/c.N
    fast=Q[:,None]-q*(kinds=="ibr")
    margins=np.stack([fast+U-x,fast+c.R*A-x,fast+K*c.N-x,fast+(K+H)*c.S-x,
                      fast+(K-H)*c.N,K*c.R*c.tau-H*c.N],axis=-1)
    if margins.min() < -1e-5:
        raise RuntimeError(f'Frequency constraint shortfall of {-margins.min()} MW')
    # Frequency is bounded for the full response, not merely the sampled times.
    denom=A+fast/c.R
    initial=np.divide(x,denom,out=np.zeros_like(x),where=denom>1e-10)
    drop=x/(K+fast/c.N)
    rebound=H*drop/(c.tau*K)
    rate=np.maximum(initial,rebound)
    steady=x/(K+H+fast/c.S)
    active=x>1e-3
    if not active.any(): raise ValueError('No dispatched injection to assess')
    passed=(rate<=c.R+1e-6)&(drop<=c.N+1e-6)&(steady<=c.S+1e-6)
    if not passed[active].all(): raise RuntimeError('All-hour primary response audit failed')
    i,j=np.nonzero(active)
    events=pd.DataFrame(dict(hour=i+1,trip=ids[j],loss_mw=x[i,j],surviving_sg_mw=U[i,j],
        ibr_reserve_mw=fast[i,j],reserve_margin_mw=margins[i,j,0],sg_mass_mw_s_hz=A[i,j],
        rocof_bound_hz_s=rate[i,j],initial_rocof_hz_s=initial[i,j],
        nadir_lower_hz=c.hz-drop[i,j],steady_hz=c.hz-steady[i,j],passed=passed[i,j]))
    frames['outages']=events.set_index('hour')
    # The same IBR upward MW back both gains. Individual power clips at q_i.
    frac=np.divide(q,cap,out=np.zeros_like(q),where=cap>1e-8)
    for key,divisor in [('virtual_m_s',c.R),('virtual_inverse_droop',c.S)]:
        frames[key]=pd.DataFrame(frac[:,inv]*c.hz/divisor,index=time,columns=ids[inv])
    frames['governor_inverse_droop']=pd.DataFrame(frac[:,sg]*c.hz/c.N,index=time,columns=ids[sg])
    frames['hourly']['ibr_reserve_mw']=Q
    frames['hourly']['sg_reserve_mw']=q[:,sg].sum(axis=1)
    frames['hourly']['largest_sg_loss_mw']=x[:,sg].max(axis=1,initial=0.)
    frames['hourly']['largest_injection_mw']=x.max(axis=1)
    sensitivity=controller_sensitivity(c,frames,cap,ids,sg,inv,ceiling,x,U,A,K,H,Q)
    unspecified=[u for u in ids[inv] if not limits[u]['both_specified']]
    if len(inv):
        devices=pd.DataFrame.from_dict(limits,orient='index').rename_axis('unit_id')
        devices['max_scheduled_m_s']=frames['virtual_m_s'].max()
        devices['max_scheduled_inverse_droop']=frames['virtual_inverse_droop'].max()
        for value,limit in [('max_scheduled_m_s','ibr_m_max_s'),
                            ('max_scheduled_inverse_droop','ibr_inverse_droop_max')]:
            supplied=devices[limit].notna() & (devices.index.map(fleet.capacity_mw)>1e-6)
            if (devices.loc[supplied,value]>devices.loc[supplied,limit]+1e-4).any():
                raise RuntimeError('Scheduled machine gain exceeds '+limit)
        frames['inverter_limits']=devices
    result=dict(controller_sensitivity=sensitivity,incomplete_ibr_limits=unspecified,
        scope='Single positive generator and battery injections. Aggregate, 60 s upward response. No AC network or ANDES certification.',
        hours=T,active_hours=int(active.any(axis=1).sum()),outages_tested=len(events),failed_outages=0,
        max_envelope_violation_mw=violation,minimum_all_constraints_mw=float(margins.min()),
        worst_rocof_bound_hz_s=events.rocof_bound_hz_s.max(),lowest_nadir_bound_hz=events.nadir_lower_hz.min(),
        lowest_steady_hz=events.steady_hz.min(),max_ibr_m_s=frames['virtual_m_s'].to_numpy().max(initial=0.),
        max_ibr_inverse_droop=frames['virtual_inverse_droop'].to_numpy().max(initial=0.),
        settings=vars(c),limits_source=data['Frequency'][0])
    summary.update(primary_response=True,outages_tested=len(events),failed_outages=0,
                   worst_rocof_bound_hz_s=result['worst_rocof_bound_hz_s'],
                   lowest_nadir_bound_hz=result['lowest_nadir_bound_hz'],lowest_steady_hz=result['lowest_steady_hz'])
    f=data['Frequency'][0]
    at=(f.get('hour') or summary['peak_hour'])-1
    sensitivity['selected_hour_minimum_surviving_ibr_mw']=float(frames['controller_check'].minimum_surviving_ibr_mw.iloc[at])
    summary.update(ibr_limits_incomplete=len(unspecified),
        required_common_m_s=sensitivity['max_m_s'],required_common_inverse_droop=sensitivity['max_inverse_droop'])
    trip=scenario.get('trip') or f['trip']
    if trip in ('largest','largest_capacity'):
        candidates=np.where(active[at])[0]
        if len(candidates):
            ranking=x[at] if trip=='largest' else cap
            trip=ids[candidates[np.argmax(ranking[candidates])]]
    event=np.where((ids==trip)&active[at])[0]
    if not len(event):
        result['event_error']=f'{trip} is not dispatched at hour {at+1}. No replacement event was selected.'
        return result,None
    j=event[0]
    loss=x[at,j]
    trace,nadir=primary_trace(c,loss,A[at,j],damp,U[at,j],fast[at,j])
    if nadir<c.hz-drop[at,j]-1e-5:
        raise RuntimeError('Time trace escaped the calculated frequency bound')
    frames['frequency']=trace.set_index('seconds')
    primary=dict(hour=int(at+1),trip=trip,lost_mw=loss,base_mw=base,limited_nadir_60s_hz=nadir,
        limited_steady_hz=c.hz-steady[at,j],max_sampled_limited_rocof_hz_s=trace.limited_rocof_hz_s.abs().max(),
        ibr_up_mw=fast[at,j],surviving_sg_up_mw=U[at,j],reserve_margin_mw=margins[at,j,0],
        virtual_m_system_s=fast[at,j]*c.hz/(base*c.R),virtual_inverse_droop_system=fast[at,j]*c.hz/(base*c.S),
        limited_checks=dict(rocof=bool(rate[at,j]<=c.R+1e-6 and trace.limited_rocof_hz_s.abs().max()<=c.R+1e-6),
                            nadir=bool(nadir>=c.hz-c.N-1e-6),
                            steady=bool(steady[at,j]<=c.S+1e-6)),scope=result['scope'])
    peak=fleet[['bus','carrier','capacity_mw']].copy()
    peak['reserve_mw']=q[at]
    peak['available_after_trip_mw']=q[at]
    peak.loc[trip,'available_after_trip_mw']=0.
    peak['virtual_m_s']=np.where(kinds=='ibr',frac[at]*c.hz/c.R,0.)
    peak['inverse_droop']=np.where(kinds=='ibr',frac[at]*c.hz/c.S,frac[at]*c.hz/c.N)
    frames['response']=peak
    return result,primary
