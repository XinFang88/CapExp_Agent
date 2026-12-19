"""Sparse DC expansion optimization for user-provided grids. One chronological hour per row."""
from types import SimpleNamespace
import time
import numpy as np
import pandas as pd
from scipy import sparse as sp
from primary import add_primary, primary_banded
from scipy.optimize import linprog, milp, Bounds, LinearConstraint

class Constraints:
    def __init__(self):
        self.n=0
        self.rows=[]
        self.cols=[]
        self.values=[]
        self.bounds=[]

    def add(self,rhs,*terms):
        # Each term pairs a block of indices with broadcastable coefficients.
        shape=np.broadcast_shapes(np.shape(rhs),*[np.shape(idx) for idx,c in terms])
        rows=np.arange(self.n,self.n+int(np.prod(shape)))
        self.n+=rows.size
        self.bounds.append(np.broadcast_to(rhs,shape).ravel())
        for idx,coef in terms:
            self.rows.append(rows)
            self.cols.append(np.broadcast_to(idx,shape).ravel())
            self.values.append(np.broadcast_to(coef,shape).ravel())

    def total(self,rhs,*terms):
        for idx,coef in terms:
            self.cols.append(idx.ravel())
            self.rows.append(np.full(idx.size,self.n))
            self.values.append(np.broadcast_to(coef,idx.shape).ravel())
        self.bounds.append(np.array([rhs]))
        self.n+=1

    def finish(self,n):
        A=sp.coo_matrix((np.concatenate(self.values),(np.concatenate(self.rows),np.concatenate(self.cols))),
                        shape=(self.n,n)).tocsr()
        A.eliminate_zeros()
        return A,np.concatenate(self.bounds)

def optimize_system(system,scenario,timeout=1800,gap=1e-4,primary=False,direct=False):
    start=time.monotonic()
    study=system['Study'][0]
    buses,lines,gens,stores=[system[k] for k in ('Buses','Lines','Generators','Storage')]
    records=gens+stores+lines
    T,B,L,G,S=map(len,[system['Profiles'],buses,lines,gens,stores])
    ids={b['bus_id']:i for i,b in enumerate(buses)}
    unit_ids=[r['unit_id'] for r in gens+stores]
    line_ids=[r['line_id'] for r in lines]
    def col(rows,key):
        return np.array([r[key] for r in rows],float)
    def places(rows,key='bus_id'):
        return np.array([ids[r[key]] for r in rows],int)
    u,v=places(lines,'from_bus'),places(lines,'to_bus')
    gb,sb=places(gens),places(stores)
    profiles=pd.DataFrame(system['Profiles'])
    def series(rows,key):
        return np.column_stack([profiles[r[key]].values if r[key] else np.ones(T) for r in rows])
    demand=series(buses,'load_profile')*col(buses,'load_mw')*scenario['load_factor']
    load=demand.sum(axis=1)
    cf=series(gens,'availability').astype(float,copy=False)
    w=study['annual_hours']/T
    old=col(records,'existing_mw')
    lower=old+np.array([r.get('min_new_mw',0) for r in records])
    upper=old+np.array([np.inf if r['max_new_mw'] is None else r['max_new_mw'] for r in records])
    # A finite fleet limit also bounds every site with a blank site maximum.
    if scenario['storage_max_mw'] is not None:
        for j,r in enumerate(stores):
            if r['max_new_mw'] is None: upper[G+j]=scenario['storage_max_mw']
    capital=col(records,'annual_usd_mw')
    mc=col(gens,'variable_usd_mwh')
    duration=col(stores,'duration_h')
    floor=duration*col(stores,'soc_floor')
    # Beginning energy is either proportional to installed MW or fixed in MWh.
    initial=duration*np.array([r.get('start_soc') or 0. for r in stores])
    fixed_start=np.array([r.get('start_mwh') is not None for r in stores],bool)
    initial_mwh=np.array([r.get('start_mwh') or 0. for r in stores])
    restore=np.array([r.get('terminal')!='free' for r in stores],bool)
    eta_in,eta_out=col(stores,'charge_eff'),col(stores,'discharge_eff')
    susceptance=study['base_mva']/col(lines,'x_pu')
    groups={k:np.array([r['renewable']=='yes' if k=='renewable' else r['technology']==k for r in gens])
            for k in ('renewable','solar','wind')}
    # An open PV site can supply no generation in a zero-resource hour.
    maximum=np.multiply(cf,upper[:G],out=np.zeros_like(cf),where=cf>0).sum(axis=1)
    diff=load-maximum-upper[G:G+S].sum()
    if diff.max()>1e-6:
        raise ValueError(f'Hour {1+diff.argmax()} is short by at least {diff.max():,.3f} MW at maximum build, even before network or SOC limits.')
    if restore.all() and load.sum()>maximum.sum()+1e-6:
        raise ValueError('Maximum available generation cannot supply the total load with cyclic storage.')
    if (scenario['storage_min_mw'] or 0)>upper[G:G+S].sum()+1e-7:
        raise ValueError('Storage floor exceeds total available battery power.')
    if scenario['storage_max_mw'] is not None and scenario['storage_max_mw']<lower[G:G+S].sum()-1e-7:
        raise ValueError('Storage ceiling is below existing plus mandatory battery power.')
    # Installed capacity variables come first. Bus 0 is only an angle reference.
    k=G+S+L
    g,b,l=np.split(np.arange(k),[G,G+S])
    stride=G+3*S+L+B+(G+S if primary else 0)
    size=k+T*stride
    h=np.arange(k,size).reshape(T,stride)
    p,ch,dis,energy,flow,theta,q=np.split(h,np.cumsum([G,S,S,S,L,B]),axis=1)
    lo=np.zeros(size)
    hi=np.full(size,np.inf)
    lo[:k],hi[:k]=lower,upper
    lo[flow]=-np.inf
    lo[theta]=-np.inf
    lo[theta[:,0]]=hi[theta[:,0]]=0.
    cost=np.zeros(size)
    cost[:k]=capital
    cost[p]=w*mc
    eq,ub=Constraints(),Constraints()
    ub.add(0,(p,1),(np.broadcast_to(g,p.shape),-cf))
    if L:
        eq.add(0,(flow,1),(theta[:,u],-susceptance),(theta[:,v],susceptance))
        ub.add(0,(flow,1),(l,-1))
        ub.add(0,(flow,-1),(l,-1))
    # One sparse nodal balance for each bus-hour, including empty transit buses.
    idx=np.arange(eq.n,eq.n+T*B).reshape(T,B)
    eq.n+=T*B
    eq.bounds.append(demand.ravel())
    for loc,x,sign in [(gb,p,1),(sb,ch,-1),(sb,dis,1),(u,flow,-1),(v,flow,1)]:
        eq.rows.append(idx[:,loc].ravel())
        eq.cols.append(x.ravel())
        eq.values.append(np.full(x.size,sign))
    eliminated=eq.n+T*S
    if S:
        ub.add(0,(ch,1),(dis,1),(b,-1))
        ub.add(0,(energy,1),(b,-duration))
        ub.add(0,(energy,-1),(b,floor))
        eq.add(initial_mwh,(energy[0],1),(b,-initial),(ch[0],-eta_in),(dis[0],1/eta_out))
        eq.add(0,(energy[1:],1),(energy[:-1],-1),(ch[1:],-eta_in),(dis[1:],1/eta_out))
        if restore.any():
            eq.add(initial_mwh[restore],(energy[-1,restore],1),(b[restore],-initial[restore]))
        # A fixed start must fit the built battery. It may be below its floor
        # before hour one, in which case the first dispatch must replenish it.
        if fixed_start.any():
            ub.add(-initial_mwh[fixed_start],(b[fixed_start],-duration[fixed_start]))
            ub.add(initial_mwh[fixed_start],(dis[0,fixed_start],1/eta_out[fixed_start]))
        frac=~fixed_start
        if frac.any():
            ub.add(0,(dis[0,frac],1/eta_out[frac]),(b[frac],(floor-initial)[frac]))
        ub.add(-initial_mwh,(ch[0],eta_in),(b,initial-duration))
        if T>1:
            ub.add(0,(dis[1:],1/eta_out),(energy[:-1],-1),(b,floor))
            ub.add(0,(ch[1:],eta_in),(energy[:-1],1),(b,-duration))
        if scenario['storage_min_mw'] is not None:
            ub.total(-scenario['storage_min_mw'],(b,-1))
        if scenario['storage_max_mw'] is not None:
            ub.total(scenario['storage_max_mw'],(b,1))
    for key,mask in groups.items():
        share=scenario[key]
        if share is None: continue
        if share and not mask.any(): raise ValueError(f'Positive {key} target without eligible generators')
        rows=eq if scenario['relation']=='exact' else ub
        if scenario['basis']=='capacity':
            rows.total(0,(g,share-mask.astype(float)))
        else:
            rows.total(-share*load.sum(),(p[:,mask],-1.))
    if primary:
        add_primary(system,ub,p,ch,dis,energy,q,g,b,cf,floor,initial,initial_mwh,fixed_start,eta_out,upper,hi)
    A,a=eq.finish(size)
    U,d=ub.finish(size)
    del eq,ub
    # A continuous relaxation is exact when storage modes are already exclusive.
    cert=None
    bound=None
    status='optimal'
    if (primary and not direct and T>336 and G>=2 and S and L and 2*(G+S)+S<=40
            and np.all(eta_in==1) and np.all(eta_out==1) and (scenario['basis']=='capacity' or scenario['relation']=='exact')
            and np.all(np.isfinite(upper[:G+S]) | (capital[:G+S]>0))):
        res,cert=primary_banded(cost,lo,hi,A,a,U,d,eliminated,k,p,ch,dis,energy,flow,theta,q,
                               u,v,gb,sb,susceptance,demand,initial,initial_mwh,duration,cf,old@capital,gap,timeout)
        engine=cert['engine']
        status=cert['status']
        bound=cert['dual_estimate_usd']-old@capital
    else:
        res=linprog(cost/1000,U,d,A,a,np.c_[lo,hi],method='highs-ipm' if size>=20000 else 'highs',
                    options={'time_limit':float(timeout)})
        engine='HiGHS LP'
    # At unit efficiency, cancelling equal charge/discharge leaves the nodal
    # injection, energy, objective and all capacity bounds unchanged.
    lossless=(eta_in==1)&(eta_out==1)
    if res.success and lossless.any():
        cancel=np.minimum(res.x[ch[:,lossless]],res.x[dis[:,lossless]])
        res.x[ch[:,lossless]]-=cancel
        res.x[dis[:,lossless]]-=cancel
    conflict=res.success and S and np.minimum(res.x[ch],res.x[dis]).max()>1e-7
    if conflict and gap>0:
        # The continuous relaxation gives a lower bound. A second LP with a
        # fixed mode in each interval gives a feasible upper bound. Compare
        # after subtracting sunk capital so that the reported gap is meaningful.
        bound=max(0.,res.fun*1000-old@capital)
        limits=hi.copy()
        charging=res.x[ch]>res.x[dis]
        limits[dis[charging]]=0.
        limits[ch[~charging]]=0.
        fixed=linprog(cost/1000,U,d,A,a,np.c_[lo,limits],method='highs-ipm' if size>=20000 else 'highs',
                      options={'time_limit':max(.01,(timeout-(time.monotonic()-start))*.4)})
        if fixed.success:
            feasible=fixed.fun*1000-old@capital
            if feasible>=bound-1e-4 and feasible-bound<=gap*abs(feasible):
                res=fixed
                engine='HiGHS LP bounds with exclusive battery modes'
                status='feasible_bounded'
                conflict=False
    if conflict and not np.isfinite(upper[b]).all():
        # Without a site upper bound a big-M mode constraint is invalid.
        # Branch directly on simultaneous flows. Each LP fixes a charging
        # or discharging variable to zero and preserves unlimited investment.
        engine='HiGHS LP branches with exclusive battery modes'
        pending=[((),res)]
        best=None
        while pending:
            fixed_zero,node=pending.pop()
            if node is None:
                remaining=timeout-(time.monotonic()-start)
                if remaining<=0: raise RuntimeError(engine+' time limit exceeded')
                node_hi=hi.copy()
                node_hi[list(fixed_zero)]=0.
                node=linprog(cost/1000,U,d,A,a,np.c_[lo,node_hi],method='highs',
                             options={'time_limit':remaining})
                if node.status==2: continue
                if not node.success: raise RuntimeError(engine+' failed. '+node.message)
                if lossless.any():
                    cancel=np.minimum(node.x[ch[:,lossless]],node.x[dis[:,lossless]])
                    node.x[ch[:,lossless]]-=cancel
                    node.x[dis[:,lossless]]-=cancel
            if best is not None and node.fun>=best.fun: continue
            overlap=np.minimum(node.x[ch],node.x[dis])
            if overlap.max()<=1e-7:
                best=node
                continue
            t,j=np.unravel_index(overlap.argmax(),overlap.shape)
            for col in (ch[t,j],dis[t,j]):
                pending.append((fixed_zero+(int(col),),None))
        if best is None: raise RuntimeError(engine+' is infeasible')
        res,bound,conflict=best,None,False
    if conflict:
        # A binding energy target or free curtailment can otherwise reward losses.
        z=np.arange(size,size+T*S).reshape(T,S)
        modes=Constraints()
        modes.add(0,(ch,1),(z,-upper[b]))
        modes.add(np.broadcast_to(upper[b],dis.shape),(dis,1),(z,upper[b]))
        M,m=modes.finish(size+T*S)
        pad=lambda mat: sp.hstack([mat,sp.csr_matrix((mat.shape[0],T*S))],format='csr')
        engine='HiGHS MILP with exclusive battery modes'
        # Offset the objective with one fixed variable to exclude existing
        # investment from the solver's relative gap calculation.
        offset=old@capital/1000
        extend=lambda mat: sp.hstack([mat,sp.csr_matrix((mat.shape[0],1))],format='csr')
        res=milp(np.r_[cost/1000,np.zeros(z.size),-offset],integrality=np.r_[np.zeros(size),np.ones(z.size),0],
                 bounds=Bounds(np.r_[lo,np.zeros(z.size),1],np.r_[hi,np.ones(z.size),1]),
                 constraints=[LinearConstraint(extend(pad(A)),a,a),LinearConstraint(extend(pad(U)),-np.inf,d),LinearConstraint(extend(M),-np.inf,m)],
                 options={'mip_rel_gap':gap,'time_limit':max(.01,timeout-(time.monotonic()-start))})
        if res.success:
            res.fun+=offset
            bound=max(0.,res.mip_dual_bound*1000)
            if res.mip_gap>1e-8: status='feasible_bounded'
    if not res.success or res.status!=0:
        raise RuntimeError(f'{engine} did not certify an optimum. {res.message}')
    x=res.x[:size]
    if not np.isfinite(x).all(): raise RuntimeError('Nonfinite solution')
    cap=x[:k]
    add=cap-old
    gen=x[p]
    net=x[dis]-x[ch]
    soc=x[energy]
    balance=-demand.copy()
    for at,values in [(gb,gen),(sb,net),(u,-x[flow]),(v,x[flow])]:
        np.add.at(balance.T,at,values.T)
    prev=np.vstack([initial*cap[b]+initial_mwh,soc[:-1]])
    residual=soc-prev-x[ch]*eta_in+x[dis]/eta_out
    annual=capital*add
    operating=gen.sum(axis=0)*mc*w
    total=annual.sum()+operating.sum()
    checks=dict(balance_mw=abs(balance).max(),eq_max=abs(A@x-a).max(),
        inequality_max=max(0.,float((U@x-d).max())),bound_max=max(0.,max(lo-x),max(x-hi)),
        soc_error_mwh=abs(residual).max(initial=0.),simultaneous_mw=np.minimum(x[ch],x[dis]).max(initial=0.),
        dc_flow_error_mw=abs(x[flow]-(x[theta][:,u]-x[theta][:,v])*susceptance).max(initial=0.),
        cost_error_usd=abs(total-(res.fun*1000-old@capital)))
    summary=dict(name=scenario['name'],system_id=study['system_id'],hours=T,
        annual_hours=study['annual_hours'],hour_weight=w,peak_mw=load.max(),peak_hour=int(load.argmax())+1,
        demand_mwh_window=load.sum(),generation_mw=cap[g].sum(),new_generation_mw=add[g].sum(),
        storage_mw=cap[b].sum(),new_storage_mw=add[b].sum(),storage_mwh=cap[b]@duration,
        line_additions_mw=add[l].sum(),generator_investment_usd_year=annual[g].sum(),
        storage_investment_usd_year=annual[b].sum(),line_investment_usd_year=annual[l].sum(),
        investment_usd_year=annual.sum(),operation_usd_year=operating.sum(),
        total_usd_year=total,average_usd_per_mwh=total/(load.sum()*w))
    for key,mask in groups.items():
        summary[key+'_mw']=cap[g][mask].sum()
        summary[key+'_capacity_pct']=100*cap[g][mask].sum()/cap[g].sum()
        summary[key+'_energy_pct']=100*gen[:,mask].sum()/load.sum()
        if scenario[key] is not None:
            delta=summary[key+'_'+scenario['basis']+'_pct']-100*scenario[key]
            checks[key+'_target_error_pct_points']=abs(delta) if scenario['relation']=='exact' else max(0.,-delta)
    if any(not np.isfinite(val) or val>(max(.05,abs(total)*1e-8) if key=='cost_error_usd' else 1e-4) for key,val in checks.items()):
        raise RuntimeError(f'Independent checks failed. {checks}')
    time_index=pd.RangeIndex(1,T+1,name='hour')
    ava=cf*cap[g]
    df=pd.DataFrame(dict(bus=[r['bus_id'] for r in gens+stores],
        carrier=[r['technology'] for r in gens]+['battery']*S,kind=[r['kind'] for r in gens]+['ibr']*S,
        renewable=[r['renewable'] for r in gens]+['no']*S,existing_mw=old[:G+S],new_mw=add[:G+S],
        capacity_mw=cap[:G+S],energy_mwh=np.r_[np.zeros(G),duration*cap[b]],
        annual_investment_usd=annual[:G+S],annual_operation_usd=np.r_[operating,np.zeros(S)],
        net_mwh_window=np.r_[gen.sum(axis=0),net.sum(axis=0)],
        unused_available_mwh=np.r_[np.maximum(0.,ava-gen).sum(axis=0),np.zeros(S)]),index=unit_ids)
    df.index.name='unit_id'
    line_table=pd.DataFrame(dict(from_bus=[r['from_bus'] for r in lines],to_bus=[r['to_bus'] for r in lines],
        existing_mw=old[l],new_mw=add[l],capacity_mw=cap[l],peak_abs_mw=abs(x[flow]).max(axis=0),
        annual_investment_usd=annual[l]),index=line_ids)
    line_table.index.name='line_id'
    agg=pd.DataFrame(dict(demand_mw=load,generation_mw=gen.sum(axis=1),renewable_mw=gen[:,groups['renewable']].sum(axis=1),
        charge_mw=x[ch].sum(axis=1),discharge_mw=x[dis].sum(axis=1),soc_mwh=soc.sum(axis=1)),index=time_index)
    generation=np.column_stack((gen,net))
    frames={'assets':df,'lines':line_table,'hourly':agg,'dispatch':pd.DataFrame(generation,index=time_index,columns=unit_ids),
            'flows':pd.DataFrame(x[flow],index=time_index,columns=line_ids),
            'loads':pd.DataFrame(demand,index=time_index,columns=list(ids))}
    if S:
        for key,val in [('charge',x[ch]),('discharge',x[dis]),('soc',soc)]:
            frames[key]=pd.DataFrame(val,index=time_index,columns=unit_ids[G:])
    # A battery may stop charging and discharge only its usable stored energy.
    headroom=np.column_stack((ava,np.minimum(cap[b],np.maximum(0.,prev-floor*cap[b])*eta_out*60)))
    oper=SimpleNamespace(units=df,hourly=agg,load=load,generation=generation,upward_ceiling=headroom,
                         settings=SimpleNamespace(hours=T,start=1))
    if primary:
        oper.procured=x[q]
        frames['reserve']=pd.DataFrame(x[q],index=time_index,columns=unit_ids)
    if bound is None: bound=total
    rel=max(0.,total-bound)/max(1e-12,abs(total))
    if total+max(.05,abs(total)*1e-8)<bound or (total-bound)>gap*abs(total)+.05:
        raise RuntimeError('The solver did not certify the requested cost gap.')
    solver=dict(engine=engine,status=status,seconds=time.monotonic()-start,
                lower_bound_usd_year=bound,relative_cost_gap=rel,requested_gap=gap)
    if cert: solver['certificate']=cert
    summary.update(solver_status=status,relative_cost_gap=rel,storage_max_mw=scenario['storage_max_mw'],
                   storage_sites_without_max=sum(r['max_new_mw'] is None for r in stores),
                   solar_sites_without_max=sum(r['technology']=='solar' and r['max_new_mw'] is None for r in gens))
    return summary,frames,checks,solver,oper
