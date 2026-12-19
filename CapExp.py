#!/usr/bin/env python3
"""CapExp | Reproducible capacity expansion and contingency studies

Python 3.10+    python -m pip install numpy pandas "scipy>=1.9" openpyxl
Quick run      python CapExp.py demo
Full study     python CapExp.py paper --out annual
Follow-up      python CapExp.py review annual/PV50 --replan --battery-test
Custom grid    python CapExp.py example > grid.json
               python CapExp.py grid grid.json --validate
               python CapExp.py grid grid.json --out grid_run
Dynamics       python -m pip install andes==2.0.0
               python CapExp.py grid grid.json --andes-template grid.andes.json
               Review the generated network and machine settings before use.
               python CapExp.py grid grid.json --andes grid.andes.json --out tds
               A sibling <stem>.andes.json also activates validation automatically.
               Use --andes off to skip it. Python 3.11+ is required for ANDES.
New targets    python CapExp.py study --pv 35 45 --hours 168 --load-factor 1.05

Run with --help or a command followed by --help to see options.
Importable API includes Scenario, Controls, read_case, optimize, evaluate,
scan, experiment and investigate. No API key or external optimizer is required.
Only the grid command for a custom Excel file needs openpyxl.

Economic formulation and data adapted from Capacity39_final.ipynb, revision
3d5898ad38aee178875012140325bded0cf0abe1 in XinFang88/Capacity_Expansion.
https://github.com/XinFang88/Capacity_Expansion
https://doi.org/10.1109/TD48022.2026.11562562
The embedded 39-bus network, load and solar arrays use the notebook's row
order, costs, 20% SOC floor, storage locations and 2030 model timestamps.
They are transformed numerical inputs. The original file hashes are recorded.
For paper Table I battery locations use layout='table1' in a study config.
The 50% target is a generator capacity share, excluding batteries.
The continuous DC LP charges gross annualized capital plus variable cost.
The notebook objective deducts a fixed line reference offset of $23,515,200.
A sample annualizes operating costs by 8760/hours. It is a sensitivity only.

Frequency sizing is an aggregate interpretation of equations (4) through (6).
Nominal 60 Hz, 0.5 Hz/s and 0.2 Hz steady-state error come from the paper.
Other control defaults and a 59.5 Hz nadir threshold are illustrative.
The hourly reserve test and economic replanning are separate extensions.
The hourly test removes each dispatched synchronous unit in turn. It counts
the other dispatched units' spare power, renewable curtailment and one-minute
battery reserve, preserving the end-of-hour energy floor. It omits ramps,
further recovery, protection and post-outage line constraints. An hour with
no online synchronous unit is untested. The nameplate response screen uses
start-of-hour headroom. The optional battery-only control test uses stricter
end-of-hour reserve and zero SG droop. Test the implied gains and inverter
limits against an appropriate dynamic model before using engineering settings.
For custom grids with Frequency data and a companion parameter file, the
ANDES phase builds a GENCLS / TGOV1 / REGCV1 AC case per scenario. It
uses filtered BusFreq measurements and audits inverter power, MVA and SOC
after simulation. The defaults are illustrative. An incomplete simulation
cannot pass. See andes_result.json and andes_metrics.csv. A FAIL on a
completed run is a physical finding. A nonzero exit signals incomplete work.
The bundled IEEE benchmark uses the separate aggregate study only.
"""
import argparse
import hashlib
import io
import json
import math
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zipfile import BadZipFile

if __name__ == '__main__':
    for _key in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS','VECLIB_MAXIMUM_THREADS'):
        os.environ[_key]='1'

import numpy as np
import pandas as pd
import scipy
from scipy import sparse as sp
from scipy.integrate import solve_ivp
from scipy.linalg import cholesky_banded, cho_solve_banded, qr
from scipy.optimize import brentq, linprog, milp, Bounds, LinearConstraint



# MODEL
# All public bus numbers are one-based MATPOWER IDs.
@dataclass(frozen=True)
class Scenario:
    name: str = 'baseline'
    hours: int = 168
    start: int = 0
    target_pct: float | None = 50.
    basis: str = 'capacity'
    resource: str = 'solar'
    relation: str = 'exact'
    solar_pct: float | None = None
    wind_pct: float | None = None
    load_multiplier: float = 1.
    layout: str = 'notebook'
    slack_cost: str = 'coal'
    storage_hours: float = 4.
    min_soc_pct: float = 20.
    storage_min_mw: float = 600.
    storage_max_mw: float | None = None
    storage_site_limits: str = 'open'
    solar_min_mw: float = 400.
    solar_max_mw: float = 10000.
    wind_min_mw: float = 0.
    wind_max_mw: float = 0.
    wind_bus: int = 37
    wind_annual_cost: float | None = None
    solar_cost_factor: float = 1.
    storage_cost_factor: float = 1.
    fuel_cost_factor: float = 1.
    line_floor_mva: float = 0.
    terminal: str = 'free'
    minimums: str = 'notebook'
    storage_annual_cost: float | None = None
    solar_annual_cost: float | None = None
    line_annual_cost: float = 568.
    wind_cost_factor: float = 1.
    peak_reserve: str = 'off'

@dataclass
class Case:
    load: np.ndarray
    pv: np.ndarray
    demand: np.ndarray
    branches: np.ndarray
    incidence: np.ndarray
    ptdf: np.ndarray
    hashes: dict
    wind: np.ndarray | None = None

def read_case(folder=None, wind=None):
    def source(name):
        if folder is not None: return (Path(folder)/name).read_bytes()
        return (NETWORK if name=='case.json' else PROFILES).encode('utf-8')
    network = json.loads(source('case.json'))
    lines = np.array(network['lines'],float)
    demand = np.array(network['demand'],float)
    u,v=lines[:,:2].astype(int).T-1
    a=np.eye(39)[u]-np.eye(39)[v]
    b=a/lines[:,2,None]
    ptdf=np.zeros_like(a)
    ptdf[:,:-1]=np.linalg.solve((a.T@b)[:-1,:-1],b[:,:-1].T).T
    profiles=np.loadtxt(io.BytesIO(source('profiles.csv')),delimiter=',',skiprows=1)
    if (profiles.shape!=(8760,2) or not np.isfinite(profiles).all()
            or profiles.min()<0 or profiles.max()>1):
        raise ValueError("Invalid hourly profiles")
    hashes=network['sha256']
    for name in ('case.json','profiles.csv'):
        hashes[name]=hashlib.sha256(source(name)).hexdigest()
    if wind is not None:
        path=Path(wind)
        wind=pd.read_csv(path)['wind_cf'].to_numpy(float)
        if wind.shape!=(8760,) or not np.isfinite(wind).all() or wind.min()<0 or wind.max()>1:
            raise ValueError('wind_cf needs exactly 8760 finite hourly fractions in [0,1]')
        hashes['wind_cf_csv']=hashlib.sha256(path.read_bytes()).hexdigest()
    return Case(profiles[:,0],profiles[:,1],demand,lines,a,ptdf,hashes,wind)

def validate(s,case):
    enums=dict(storage_site_limits=('open','notebook'),peak_reserve=('off','battery'),resource=('solar','wind','renewable'), relation=('at_least','exact'),
               basis=('capacity','energy'),terminal=('free','restore'),
               layout=('notebook','table1'),slack_cost=('coal','nuclear'),
               minimums=('notebook','flexible'))
    if not isinstance(s.name,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,60}',s.name):
        raise ValueError('Use 1 to 60 letters, digits, underscores or hyphens for name')
    for field,values in enums.items():
        if getattr(s,field) not in values:
            raise ValueError(f'{field} must be one of {values}')
    for key,val in asdict(s).items():
        if key in enums or key=='name': continue
        if val is None and key in ('storage_max_mw','target_pct','solar_pct','wind_pct','wind_annual_cost',
                                    'storage_annual_cost','solar_annual_cost'): continue
        if type(val) not in (int,float) or not np.isfinite(val) or val<0:
            raise ValueError(f'{key} must be finite and nonnegative')
        if key.endswith('_pct') and val>100:
            raise ValueError(f'{key} must be a percentage in [0,100]')
    if any(type(k) is not int for k in (s.start,s.hours,s.wind_bus)) or not (1<=s.hours<=8760-s.start and 1<=s.wind_bus<=39):
        raise ValueError('Use whole hours within 0..8759 and a bus ID from 1 through 39')
    if not 0<s.load_multiplier or not 0<s.storage_hours or s.line_floor_mva>2000:
        raise ValueError('Positive demand and duration required. Line floor must be at most 2000 MVA.')
    if s.storage_hours!=4 and s.storage_annual_cost is None and s.storage_max_mw!=0:
        raise ValueError('Specify storage_annual_cost in $/MW-year for this duration. The original cost is for four hours.')
    ceiling=np.inf if s.storage_max_mw is None else s.storage_max_mw
    if s.storage_site_limits=='notebook': ceiling=min(ceiling,2600.)
    if ceiling<max(s.storage_min_mw,600 if s.minimums=='notebook' else 0):
        raise ValueError('Battery limits cannot accommodate the requested minimum')
    if s.solar_min_mw>s.solar_max_mw or s.solar_max_mw>10000 or (s.minimums=='notebook' and s.solar_max_mw<400):
        raise ValueError('Inconsistent solar bounds. Fleet maximum 10000 MW, notebook floor 400 MW.')
    if s.wind_min_mw>s.wind_max_mw:
        raise ValueError('Wind minimum exceeds maximum.')
    if not s.wind_max_mw and (s.wind_pct or (s.resource=='wind' and s.target_pct)):
        raise ValueError('Positive wind targets require wind_max_mw and a wind profile and cost.')
    if s.wind_max_mw and (case.wind is None or s.wind_annual_cost is None):
        raise ValueError('Supply 8760 wind_cf values and wind_annual_cost in $/MW-year. No wind data in the original case.')
    if s.resource=='solar' and s.target_pct is not None and s.solar_pct is not None or s.resource=='wind' and s.target_pct is not None and s.wind_pct is not None:
        raise ValueError('Specify each share only once.')
    if (s.solar_pct or 0)+(s.wind_pct or 0)>100:
        raise ValueError('The component percentages exceed 100%.')
    if s.basis=='capacity' and s.target_pct is not None and s.resource!='wind':
        max_ren=s.solar_max_mw+(s.wind_max_mw if s.resource=='renewable' else 0)
        if s.target_pct/100>max_ren/(max_ren+1400)+1e-10:
            raise ValueError('Requested share conflicts with the 1400 MW thermal floor and renewable upper bounds.')
    if s.basis=='capacity' and s.resource=='renewable' and s.relation=='exact' and s.target_pct is not None and s.wind_pct is not None and s.solar_pct is not None:
        if abs(s.solar_pct+s.wind_pct-s.target_pct)>1e-8:
            raise ValueError('Exact renewable share must equal solar plus wind.')
    # Necessary peak adequacy check, intentionally optimistic about storage energy.
    sl=slice(s.start,s.start+s.hours)
    supply=5999+ceiling+s.solar_max_mw*case.pv[sl]
    if s.wind_max_mw: supply=supply+s.wind_max_mw*case.wind[sl]
    gap=s.load_multiplier*case.demand.sum()*case.load[sl]-supply
    if gap.max()>1e-6:
        raise ValueError(f'Insufficient available MW at hour {s.start+int(gap.argmax())}. Short by at least {gap.max():.2f} MW before network and energy constraints.')

def assets(s):
    # name, bus, carrier, min, max, annual investment coefficient, dispatch cost
    slack=(394533.36,45.2053) if s.slack_cost=='coal' else (881927.28,18.395)
    g=[('gen_'+str(i),30+i,'solar',100,2500,123748.2*s.solar_cost_factor,0) for i in (0,2,4,7)]
    g += [('gen_1',31,'oil',300,1200,469006.2,184.2984),
          ('gen_3',33,'OCGT',300,1200,105000.2,92.43),
          ('gen_5',35,'CCGT',300,1200,122590.26,60.489),
          ('gen_6',36,'coal',300,1200,394533.36,45.2053),
          ('gen_slack',39,'nuclear',200,1199,*slack)]
    if s.wind_max_mw>0:
        g.append(('wind_1',s.wind_bus,'wind',s.wind_min_mw,s.wind_max_mw,s.wind_annual_cost,0))
    buses=[38,32,34] if s.layout=='notebook' else [38,30,32]
    site_max=(1000.,800.,800.) if s.storage_site_limits=='notebook' else (np.inf,)*3
    bat=[('Storage_'+str(i+1),b,'battery',200,site_max[i],140297.03*s.storage_cost_factor,0)
         for i,b in enumerate(buses)]
    table=pd.DataFrame(g+bat,columns=['name','bus','carrier','lower','upper','annual','variable']).set_index('name')

    if s.minimums=='flexible':
        table.loc[table.carrier.isin(['solar','battery']),'lower']=0
    if s.storage_annual_cost is not None:
        table.loc[table.carrier=='battery','annual']=s.storage_annual_cost*s.storage_cost_factor
    if s.solar_annual_cost is not None:
        table.loc[table.carrier=='solar','annual']=s.solar_annual_cost*s.solar_cost_factor
    table.loc[table.carrier=='wind','annual']*=s.wind_cost_factor
    return table

def matrices(case,s):
    validate(s,case)
    t = s.hours
    sl = slice(s.start,s.start+t)
    scale=case.load[sl]*s.load_multiplier
    demand=case.demand.sum()*scale
    tech=assets(s)
    n=len(tech)
    g=n-3
    l=len(case.branches)
    k=n+l
    avail=np.ones((t,g))
    avail[:,:4]=case.pv[sl,None]
    if s.wind_max_mw>0:
        avail[:,-1]=case.wind[sl]
    # Per hour [generator outputs, signed storage injection, end-of-hour SOC].
    # One signed variable is exact here since both efficiencies are 1 and throughput is free.
    h=n+3
    size=k+t*h
    hourly=np.arange(k,size).reshape(t,h)
    p=hourly[:,:n]
    soc=hourly[:,n:]
    c=np.r_[tech.annual.values,np.full(l,s.line_annual_cost),np.tile(np.r_[tech.variable.values*s.fuel_cost_factor*8760/t,[0.]*3],t)]
    bounds=np.zeros((size,2))
    bounds[:,1]=np.inf
    bounds[:n]=tech[['lower','upper']].values
    bounds[n:k]=[s.line_floor_mva,2000.]
    bounds[p[:,g:],0]=-np.inf
    def row(ids,weights):
        ids=np.asarray(ids).ravel()
        return sp.csr_matrix((np.broadcast_to(weights,ids.shape),(np.zeros(ids.size,int),ids)),shape=(1,size))
    def stack(ids,coeffs):
        ids=np.asarray(ids).reshape(len(ids),-1)
        return sp.csr_matrix((np.broadcast_to(coeffs,ids.shape).ravel(),ids.ravel(),np.arange(len(ids)+1)*ids.shape[1]),shape=(len(ids),size))
    eq=[stack(p,1)]
    rhs=[demand]
    bal=stack(np.c_[soc.ravel(),p[:,g:].ravel()],[1.,1.]).tolil()
    ids=np.arange(3,t*3)
    if len(ids): bal[ids,soc[:-1].ravel()]=-1.
    variable_start=s.minimums=='flexible' or s.storage_hours!=4
    if variable_start:
        for j in range(3): bal[j,g+j]=-s.storage_hours*s.min_soc_pct/100
    eq.append(bal.tocsr())
    initial=400. if s.minimums=='notebook' and s.storage_hours==4 else 0.
    rhs.append(np.r_[np.full(3,initial),np.zeros(3*t-3)])
    if s.terminal=='restore':
        # An end-of-horizon floor is redundant in variable-start mode.
        if variable_start:
            eq.append(stack(np.c_[soc[-1],np.arange(g,n)],[1.,-s.storage_hours*s.min_soc_pct/100]))
        else:
            eq.append(stack(soc[-1],1))
        rhs.append(np.full(3,initial))
    ub=[]; lim=[]
    def limit(A,b=0.):
        ub.append(A)
        lim.append(np.broadcast_to(b,(A.shape[0],)))
    targets=[(s.resource,s.target_pct),('solar',s.solar_pct),('wind',s.wind_pct)]
    for resource,pct in targets:
        if pct is None: continue
        target=pct/100.
        mask=np.isin(tech.carrier.values[:g],['solar','wind'] if resource=='renewable' else [resource])
        if s.basis=='capacity':
            r=row(np.arange(g),mask.astype(float)-target)
            z=0.
        else:
            r=row(p[:,:g][:,mask],1.)
            z=target*demand.sum()
        if s.relation=='exact':
            eq.append(r); rhs.append([z])
        else:
            limit(-r,-z)
    for idx,lo,hi in [(np.arange(4),s.solar_min_mw,s.solar_max_mw),(np.arange(g,n),s.storage_min_mw,s.storage_max_mw)]:
        if hi is not None: limit(row(idx,1),hi)
        limit(row(idx,-1),-lo)
    cap=np.broadcast_to(np.arange(n),(t,n))
    limit(stack(np.c_[p[:,:g].ravel(),cap[:,:g].ravel()],np.c_[np.ones(t*g),-avail.ravel()]))
    for idx,coeff in [(p[:,g:],[1,-1]),(p[:,g:],[-1,-1]),(soc,[1,-s.storage_hours])]:
        limit(stack(np.c_[idx.ravel(),cap[:,g:].ravel()],coeff))
    last=t-1 if variable_start and s.terminal=='restore' else t
    if last:
        limit(stack(np.c_[soc[:last].ravel(),cap[:last,g:].ravel()],[-1,s.storage_hours*s.min_soc_pct/100]))
    if s.peak_reserve=='battery':
        # The peak-hour battery fleet must cover loss of any dispatched SG for
        # 60 seconds. For each battery, response is bounded by power, energy
        # during the first minute and energy left at the end of this hour.
        # Sum of three minima = minimum over 27 linear forms. Enforcing each
        # keeps the hourly structure of the LP without introducing binaries.
        from itertools import product
        peak=int(demand.argmax())
        floor=s.storage_hours*s.min_soc_pct/100
        limits=[]
        for j in range(3):
            unit=g+j
            power=row([unit,p[peak,unit]],[1.,-1.])
            end=row([soc[peak,j],unit],[60.,-60.*floor])
            if peak:
                first=row([soc[peak-1,j],unit,p[peak,unit]],[60.,-60.*floor,-1.])
                constant=0.
            elif variable_start:
                first=row([p[peak,unit]],[-1.])
                constant=0.
            else:
                # A start below the floor cannot support a reserve guarantee.
                limit(row([unit],[floor]),initial)
                first=row([unit,p[peak,unit]],[-60.*floor,-1.])
                constant=60.*initial
            limits.append(((power,0.),(first,constant),(end,0.)))
        sync=np.flatnonzero(~tech.carrier.isin(['solar','wind','battery']))
        for combo in product(*limits):
            aggregate=sum(a for a,_ in combo)
            fixed=sum(value for _,value in combo)
            for i in sync:
                limit(row([p[peak,i]],[1.])-aggregate,fixed)
    # Subtracting a common shift from each PTDF row uses power balance to reduce fill.
    H=case.ptdf[:,tech.bus.values-1]
    shifts=np.array([min(v,key=lambda e:np.count_nonzero(abs(v-e)>1e-10)) for v in H])
    H=H-shifts[:,None]
    H[abs(H)<1e-10]=0
    offset=scale[:,None]*((case.ptdf-shifts[:,None])@case.demand)
    flow=sp.kron(sp.eye(t),sp.csr_matrix(np.c_[H,np.zeros((l,3))]),format='csr')
    ratings=sp.kron(np.ones((t,1)),sp.hstack([sp.csr_matrix((l,n)),-sp.eye(l)]),format='csr')
    for sign in [1,-1]:
        limit(sp.hstack([ratings,sign*flow],format='csr'),sign*offset.ravel())
    return c,bounds,sp.vstack(eq,format='csc'),np.concatenate(rhs),sp.vstack(ub,format='csc'),np.concatenate(lim),tech,avail,scale


# STRUCTURED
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


def structured_solve(s,arrays,timeout=1800):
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


# STUDY
@dataclass
class Result:
    settings: Scenario
    summary: dict
    units: pd.DataFrame
    lines: pd.DataFrame
    hourly: pd.DataFrame
    flows: pd.DataFrame
    solver: dict
    checks: dict
    available: np.ndarray
    generation: np.ndarray
    soc: np.ndarray
    load: np.ndarray


def optimize(case,s,engine='auto',timeout=1800):
    start=time.monotonic()
    arrays=matrices(case,s)
    c,b,A,a,B,h=arrays[:6]
    if engine=='auto':
        engine='highs' if s.hours<=336 else 'structured'
    if engine=='highs':
        r=linprog(c/1000,B,h,A,a,b,method='highs-ipm',options={'time_limit':float(timeout)})
        if not r.success or r.status!=0:
            raise RuntimeError(f'HiGHS stopped without an optimum. {r.message}')
        x=r.x
        report=dict(engine='HiGHS IPM',status='optimal',iterations=r.nit,objective_usd=r.fun*1000)
    elif engine=='structured':
        with np.errstate(over='raise',invalid='raise',divide='raise'):
            x,report=structured_solve(s,arrays,timeout)
    else:
        raise ValueError('Unknown solver')
    report['elapsed_seconds']=time.monotonic()-start
    return audit(case,s,arrays,x,report)


def audit(case,s,arrays,x,report):
    c,b,A,a,B,h,tech,avail,scale=arrays
    tech=tech.copy()
    n=len(tech)
    g=n-3
    k=n+len(case.branches)
    if x.shape!=c.shape or not np.isfinite(x).all():
        raise RuntimeError('Missing or nonfinite primal solution')
    caps=x[:n]
    ratings=x[n:k]
    op=x[k:].reshape(s.hours,n+3)
    gen=op[:,:n]
    soc=op[:,n:]
    # Rebuild nodal injections and flows from raw data and the actual dispatch.
    loads=scale[:,None]*case.demand
    load=loads.sum(axis=1)
    injections=gen@np.eye(39)[tech.bus.values-1]-loads
    flow=injections@case.ptdf.T
    initial=(np.full(3,400.) if s.minimums=='notebook' and s.storage_hours==4
             else caps[g:]*s.storage_hours*s.min_soc_pct/100)
    hours=s.hours
    weights=8760/hours
    tech['capacity_mw']=caps
    tech['variable']*=s.fuel_cost_factor
    tech['investment_usd_year']=tech.annual*caps
    tech['operation_usd_year']=tech.variable*gen.sum(axis=0)*weights
    tech['net_mwh_window']=gen.sum(axis=0)
    potential=avail*caps[None,:g]
    mask=np.isin(tech.carrier.values[:g],['wind','solar'])
    pv=tech.carrier.values[:g]=='solar'
    wind=tech.carrier.values[:g]=='wind'
    tech['curtailed_mwh_window']=np.r_[np.where(mask,np.maximum(0.,(potential-gen[:,:g]).sum(axis=0)),0.),np.zeros(3)]
    g_cost=tech.investment_usd_year.iloc[:g].sum()
    b_cost=tech.investment_usd_year.iloc[g:].sum()
    l_cost=ratings.sum()*s.line_annual_cost
    op_cost=tech.operation_usd_year.sum()
    total=g_cost+b_cost+l_cost+op_cost
    checks={
        'max_equality_residual':abs(A@x-a).max(),
        'max_inequality_violation':max(0.,float((B@x-h).max())),
        'max_bound_violation':max(0.,float((b[:,0]-x).max()),float((x-b[:,1]).max())),
        'max_nodal_mismatch_mw':abs(injections-flow@case.incidence).max(),
        'max_line_overload_mw':max(0.,float((abs(flow)-ratings).max())),
        'max_soc_transition_error_mwh':abs(np.diff(np.vstack([initial,soc]),axis=0)+gen[:,g:]).max(),
        'max_cost_error_usd':max(abs(total-c@x),abs(total-report['objective_usd']))}
    if s.peak_reserve=='battery':
        j=int(load.argmax())
        floor=caps[g:]*s.storage_hours*s.min_soc_pct/100
        start=soc[j-1] if j else initial
        available=np.minimum.reduce([caps[g:]-gen[j,g:],60*(start-floor)-gen[j,g:],60*(soc[j]-floor)])
        lost=gen[j,:g][~mask].max()
        checks['peak_reserve_gap_mw']=max(0.,lost-available.sum(),-available.min())
        checks['peak_initial_deficit_mwh']=max(0.,(floor-start).max())
    if not np.isfinite(list(checks.values())).all() or any(val>(.1 if key=='max_cost_error_usd' else 1e-4) for key,val in checks.items()):
        raise RuntimeError(f'Post-solve checks failed. {checks}')
    interval=pd.date_range('2030-01-01',periods=8760,freq='h')[s.start:s.start+hours]
    labels=['line_'+str(i) for i in range(len(ratings))]
    lines=pd.DataFrame(dict(from_bus=case.branches[:,0].astype(int),to_bus=case.branches[:,1].astype(int),
            rating_mva=ratings,peak_abs_mw=abs(flow).max(axis=0),
            above_900_mva=np.maximum(ratings-900,0),annual_cost_usd=ratings*s.line_annual_cost),index=labels)
    lines.index.name='line'
    hourly=pd.DataFrame(gen,index=interval,columns=tech.index)
    hourly['load_mw']=load
    hourly['solar_available_mw']=potential[:,pv].sum(axis=1)
    hourly['solar_mw']=gen[:,:g][:,pv].sum(axis=1)
    hourly['wind_available_mw']=potential[:,wind].sum(axis=1)
    hourly['wind_mw']=gen[:,:g][:,wind].sum(axis=1)
    hourly['battery_net_mw']=gen[:,g:].sum(axis=1)
    for i in range(3): hourly[f'Storage_{i+1}_soc_mwh']=soc[:,i]
    hourly.index.name='snapshot'
    flows=pd.DataFrame(flow,index=interval,columns=labels)
    flows.index.name='snapshot'
    peak=int(load.argmax())
    storage_mw=caps[g:].sum()
    active=caps[g:]>1e-5
    min_soc=100*(soc[:,active]/(s.storage_hours*caps[g:][active])).min() if active.any() else None
    summary=dict(name=s.name,hours=hours,start=s.start,scope='full year' if hours==8760 else 'annualized sample',
        peak_mw=load[peak],peak_time=str(interval[peak]),demand_mwh_window=load.sum(),
        generation_mw=caps[:g].sum(),thermal_mw=caps[:g][~mask].sum(),solar_mw=caps[:g][pv].sum(),
        wind_mw=caps[:g][wind].sum(),battery_mw=storage_mw,battery_mwh=storage_mw*s.storage_hours,
        battery_min_soc_pct=min_soc,line_ratings_mva=ratings.sum(),above_900_mva=lines.above_900_mva.sum(),
        renewable_capacity_pct=100*caps[:g][mask].sum()/caps[:g].sum(),
        renewable_energy_pct=100*gen[:,:g][:,mask].sum()/load.sum(),
        renewable_curtailment_mwh_window=tech.curtailed_mwh_window.sum(),
        generator_capex_usd_year=g_cost,battery_capex_usd_year=b_cost,line_capex_usd_year=l_cost,
        fixed_cost_usd_year=g_cost+b_cost+l_cost,variable_cost_usd_year=op_cost,
        gross_cost_usd_year=total,average_usd_per_mwh=total/(load.sum()*weights),
        line_reference_offset_usd_year=900*len(ratings)*s.line_annual_cost,
        notebook_style_objective_usd_year=total-900*len(ratings)*s.line_annual_cost)
    if s.peak_reserve=='battery':
        summary.update(peak_battery_reserve_mw=available.sum(),peak_max_loss_mw=lost)
    for name,sel in [('solar',pv),('wind',wind)]:
        summary[name+'_capacity_pct']=100*caps[:g][sel].sum()/caps[:g].sum()
        summary[name+'_energy_pct']=100*gen[:,:g][:,sel].sum()/load.sum()
    return Result(s,summary,tech,lines,hourly,flows,report,checks,potential,gen,soc,load)


# RESPONSE LIMITS
def battery_envelope(result):
    """Maximum additional constant net injection for one minute in each hour.
    Preserves the SOC floor through the event and at this hour's end.
    No provision for subsequent recovery or power delivery across the grid.
    """
    s=result.settings
    cap=result.units.capacity_mw.to_numpy()[-3:]
    floor=cap*s.storage_hours*s.min_soc_pct/100
    initial=np.full(3,400.) if s.minimums=='notebook' and s.storage_hours==4 else floor
    start=np.vstack([initial,result.soc[:-1]])
    p=result.generation[:,-3:]
    sustainable=np.minimum.reduce([cap-p,60*(start-floor)-p,60*(result.soc-floor)])
    return np.where(start>=floor-1e-6,np.maximum(0.,sustainable),0.)


def scan(result):
    """Scan all online SG trips and retain each hour's most negative MW margin."""
    if hasattr(result,'upward_ceiling'):
        raise ValueError('This diagnostic is specific to the 39-bus planning model.')
    units=result.units.iloc[:-3]
    sync=~units.carrier.isin(['wind','solar']).to_numpy()
    ids=units.index[sync].to_numpy()
    gen=result.generation[:,:-3]
    sg=gen[:,sync]
    online=sg>1e-3
    available=np.maximum(0.,result.available-gen)
    spare=np.where(online,available[:,sync],0.)
    renewable=available[:,~sync].sum(axis=1)
    battery=battery_envelope(result).sum(axis=1)
    total=renewable+battery+spare.sum(axis=1)
    # The unavailable headroom of the tripped machine must be removed.
    margins=np.where(online,total[:,None]-spare-sg,np.inf)
    tr=np.argmin(np.round(margins,5),axis=1)
    rows=np.arange(len(tr))
    valid=online.any(axis=1)
    def pick(a):
        return np.where(valid,a[rows,tr],np.nan)
    margin=pick(margins)
    return pd.DataFrame(dict(hour=rows+result.settings.start,load_mw=result.load,
        online_sg=online.sum(axis=1),events_tested=online.sum(axis=1),
        worst_trip=np.where(valid,ids[tr],''),loss_mw=pick(sg),battery_reserve_mw=battery,
        renewable_spare_mw=renewable,other_sg_spare_mw=spare.sum(axis=1)-pick(spare),
        surviving_headroom_mw=total-pick(spare),margin_mw=margin,
        shortfall_mw=np.maximum(0.,-margin),
        failed_events=(margins < -1e-4).sum(axis=1)),index=result.hourly.index)


# FREQUENCY
@dataclass(frozen=True)
class Controls:
    # 60, 0.5 and 0.2 are specified in Section III. Other defaults are examples.
    nominal_hz: float = 60.
    rocof_limit_hz_s: float = .5
    steady_limit_hz: float = .2
    nadir_drop_limit_hz: float = .5
    damping_pu: float = 1.
    governor_s: float = 5.
    turbine_fraction: float = .3
    sg_m_s: float = 8.
    sg_inverse_droop: float = 20.
    trip: str = 'largest'
    hour: int | None = None
    ibr_m_s: float | None = None
    ibr_inverse_droop: float | None = None
    allocation: str = 'nameplate'


def peak_drop(m,r,fast,d,tau,loss_hz):
    """Maximum drop of (1+sT)/[MTs²+(M+T(D+fast))s+D+R] for a step."""
    alpha=.5*(1/tau+(d+fast)/m)
    omega2=(d+r)/(m*tau)
    a=1/tau-alpha
    disc=omega2-alpha**2
    ss=loss_hz/(d+r)
    if disc>1e-12:
        w=np.sqrt(disc)
        tm=np.arctan2(w,-a)/w
    elif disc < -1e-12:
        w=np.sqrt(-disc)
        if a>=-w: return ss
        tm=np.arctanh(-w/a)/w
    else:
        if a>=0: return ss
        tm=-1/a
    return ss*(1+np.sqrt(max(0.,tau*(r-fast)/m))*np.exp(-alpha*tm))


def evaluate(result,c):
    dedicated=c.allocation=='battery_reserve'
    if c.allocation not in ('nameplate','battery_reserve'):
        raise ValueError('Use nameplate or battery_reserve allocation')
    if dedicated:
        if hasattr(result,'upward_ceiling') or any(x is not None for x in (c.ibr_m_s,c.ibr_inverse_droop)):
            raise ValueError('Battery reserve allocation requires the benchmark and automatic IBR sizing.')
    for key,v in asdict(c).items():
        if key in ['trip','allocation'] or (key in ['hour','ibr_m_s','ibr_inverse_droop'] and v is None): continue
        if type(v) not in (int,float) or not np.isfinite(v) or v<0:
            raise ValueError(f'Invalid {key}')
    if not (c.turbine_fraction<=1 and min(c.rocof_limit_hz_s,c.steady_limit_hz,c.damping_pu,
            c.governor_s,c.sg_m_s,c.nominal_hz)>0 and c.nadir_drop_limit_hz>c.steady_limit_hz):
        raise ValueError('Use positive time, damping and frequency limits, fraction in [0,1] and a nadir allowance above the steady deviation.')
    s=result.settings
    j=int(result.load.argmax()) if c.hour is None else c.hour-s.start
    if type(j) is not int or not 0<=j<s.hours: raise ValueError('Requested contingency hour outside the planning window')
    p=result.generation[j]
    units=result.units
    ids=units.index
    cap=units.capacity_mw.to_numpy()
    battery=(units.carrier=='battery').to_numpy()
    if 'kind' in units:
        ibr=(units.kind=='ibr').to_numpy() & (cap>1e-4)
        online=(units.kind=='sync').to_numpy() & (p>1e-3)
    else:
        ibr=units.carrier.isin(['solar','wind','battery']).to_numpy() & (cap>1e-4)
        online=~units.carrier.isin(['solar','wind','battery']).to_numpy() & (p>1e-3)
    if dedicated:
        ibr=battery & (cap>1e-4)
    if not online.any(): raise ValueError('No positively dispatched synchronous generator for a trip at this hour.')
    if c.trip=='largest':
        tr=int(np.argmax(np.where(online,np.round(p,5),-np.inf)))
    elif c.trip=='largest_capacity' and 'kind' in units:
        tr=max(np.flatnonzero(online),key=lambda i:(round(cap[i],5),round(p[i],5)))
    elif c.trip in ids and online[ids.get_loc(c.trip)]:
        tr=ids.get_loc(c.trip)
    else: raise ValueError('Specify an online synchronous generator name or largest')
    online[tr]=False
    if not online.any(): raise ValueError('The aggregate screen needs a surviving online synchronous unit.')
    base=cap.sum()
    loss=p[tr]/base
    f0=c.nominal_hz
    d=c.damping_pu
    T=c.governor_s
    sg_frac=cap[online].sum()/base
    m0=c.sg_m_s*sg_frac
    r0=c.sg_inverse_droop*sg_frac
    fg=r0*c.turbine_fraction
    ib_frac=cap[ibr].sum()/base
    # The IBR droop is instantaneous. Only the slower turbine part is delayed.
    need_r=max(0.,loss*f0/c.steady_limit_hz-d)
    ri=max(0.,need_r-r0)
    r=r0+ri
    floor=loss*f0/c.rocof_limit_hz_s
    def margin(m):
        return peak_drop(m,r,fg+ri,d,T,loss*f0)-c.nadir_drop_limit_hz
    required=floor
    if margin(floor)>0:
        ceiling=floor*2
        while margin(ceiling)>0 and ceiling<1e8: ceiling*=2
        required=brentq(margin,floor,ceiling)
    shortage_m,shortage_r=max(0.,required-m0),ri
    target_m=shortage_m/ib_frac if ib_frac else None
    target_r=shortage_r/ib_frac if ib_frac else None
    machine_m=target_m if c.ibr_m_s is None else c.ibr_m_s
    machine_r=target_r if c.ibr_inverse_droop is None else c.ibr_inverse_droop
    mi=(machine_m or 0.)*ib_frac
    ri=(machine_r or 0.)*ib_frac
    m=m0+mi
    r=r0+ri
    ideal_drop=peak_drop(m,r,fg+ri,d,T,loss*f0)
    ideal_rocof=f0*loss/m
    ideal_ss=f0*loss/(d+r)
    # At the beginning of this hour, upper bound extra power for a 60 s event.
    # Canceling charge is counted as upward response.
    horizon=60.
    if hasattr(result,'upward_ceiling'):
        available=result.upward_ceiling[j]
    else:
        start_soc=result.soc[j-1] if j else (np.full(3,400.) if s.minimums=='notebook' and s.storage_hours==4
                                       else cap[battery]*s.storage_hours*s.min_soc_pct/100)
        reserve=np.maximum(0.,start_soc-cap[battery]*s.storage_hours*s.min_soc_pct/100)
        available=np.r_[result.available[j],np.minimum(cap[battery],reserve*3600/horizon)]
    headroom=np.maximum(0.,available-p)
    if dedicated:
        headroom[battery]=battery_envelope(result)[j]
        if headroom[ibr].sum()<1e-5:
            raise ValueError('The batteries have no usable one-minute reserve at this hour.')
    h_i=headroom[ibr]/base
    h_g=headroom[online]/base
    wi=cap[ibr]/cap[ibr].sum() if ib_frac else np.array([])
    if dedicated:
        wi=h_i/h_i.sum()
    wg=cap[online]/cap[online].sum()
    grid=np.linspace(0,horizon,1201)
    def rhs(time,state,capped):
        y,u=state   # frequency drop in p.u. and delayed turbine power in p.u.
        if not capped:
            dy=(loss-(d+fg+ri)*y-u)/m
        else:
            balance=loss-d*y-np.minimum(h_g,wg*max(0.,fg*y+u)).sum()
            def residual(v):
                return m0*v+np.minimum(h_i,wi*max(0.,mi*v+ri*y)).sum()-balance
            # Monotone algebraic swing equation with clipped upward IBR response.
            dy=brentq(residual,(balance-h_i.sum())/m0-1e-9,balance/m0+1e-9)
        return (dy,((r0-fg)*y-u)/T)
    def trace(capped):
        sol=solve_ivp(rhs,(0,horizon),[0.,0.],args=(capped,),t_eval=grid,rtol=1e-8,atol=1e-11,
                      max_step=.15,dense_output=True,events=turning)
        if not sol.success: raise RuntimeError('Frequency integration failed')
        dy=np.array([rhs(t,v,capped)[0] for t,v in zip(grid,sol.y.T)])
        nadir=max(sol.y[0].max(),max((z[0] for z in sol.y_events[0]),default=0.))
        return sol.y,dy,nadir*f0
    def turning(time,state,capped):
        return rhs(time,state,capped)[0]
    ideal,rate,drop=trace(False)
    limited,slope,drop_limited=trace(True)
    if abs(rate[0]*f0-ideal_rocof)>1e-5 or drop>ideal_drop+.0001:
        raise RuntimeError('Analytic and simulated ideal response disagree')
    def steady(y):
        return d*y+np.minimum(h_g,wg*r0*y).sum()+np.minimum(h_i,wi*ri*y).sum()-loss
    actual_ss=f0*brentq(steady,0.,loss/d+1e-8)
    need_i=np.maximum(0.,mi*rate+ri*ideal[0]).max()*wi*base
    need_g=np.maximum(0.,fg*ideal[0]+ideal[1]).max()*wg*base
    names=ids[ibr|online]
    frame=units.loc[names,['bus','carrier','capacity_mw']].copy()
    frame['headroom_mw']=headroom[ibr|online]
    frame.loc[ids[ibr],'ideal_peak_response_mw']=need_i
    frame.loc[ids[online],'ideal_peak_response_mw']=need_g
    frame['shortfall_mw']=(frame.ideal_peak_response_mw-frame.headroom_mw).clip(lower=0)
    frame['virtual_m_system_s']=0.
    frame['virtual_inverse_droop_system']=0.
    frame.loc[ids[ibr],'virtual_m_system_s']=mi*wi
    frame.loc[ids[ibr],'virtual_inverse_droop_system']=ri*wi
    frame['machine_m_s']=frame.virtual_m_system_s*base/frame.capacity_mw
    frame['machine_inverse_droop']=frame.virtual_inverse_droop_system*base/frame.capacity_mw
    trace_data=pd.DataFrame(dict(seconds=grid,ideal_hz=f0*(1-ideal[0]),ideal_rocof_hz_s=-f0*rate,
        limited_hz=f0*(1-limited[0]),limited_rocof_hz_s=-f0*slope))
    def checks(rocof,nadir,ss):
        return dict(rocof=bool(rocof<=c.rocof_limit_hz_s+1e-6),
                    nadir=bool(nadir<=c.nadir_drop_limit_hz+1e-6),steady=bool(ss<=c.steady_limit_hz+1e-6))
    limited_rocof=abs(slope).max()*f0
    details=dict(scope='Aggregate screening only. Uniform SG settings and upward saturation. No ANDES or network dynamics.',
        controls=asdict(c),time=str(result.hourly.index[j]),trip=ids[tr],lost_mw=p[tr],base_mw=base,
        online_after_trip=list(ids[online]),loss_pu=loss,synchronous_m_s=m0,synchronous_inverse_droop=r0,
        total_rocof_m_floor_s=floor,required_total_m_s=required,required_total_inverse_droop=need_r,
        required_virtual_m_s=shortage_m,required_virtual_inverse_droop=shortage_r,
        proposed_machine_m_s=target_m,proposed_machine_inverse_droop=target_r,
        applied_machine_m_s=machine_m,applied_machine_inverse_droop=machine_r,
        ideal_rocof_hz_s=ideal_rocof,ideal_nadir_hz=f0-ideal_drop,ideal_steady_hz=f0-ideal_ss,
        ideal_checks=checks(ideal_rocof,ideal_drop,ideal_ss),max_sampled_limited_rocof_hz_s=limited_rocof,
        limited_nadir_60s_hz=f0-drop_limited,limited_steady_hz=f0-actual_ss,
        limited_checks=checks(limited_rocof,drop_limited,actual_ss),
        units_short_of_headroom=list(frame.index[frame.shortfall_mw>1e-3]))
    if dedicated:
        details['scope']='Aggregate battery reserve sensitivity. Unit-specific gains. No network dynamics or response speed limits.'
        details['allocation']='One-minute battery headroom weights. See response.csv for machine gains.'
        for key in ('proposed_machine_m_s','proposed_machine_inverse_droop','applied_machine_m_s','applied_machine_inverse_droop'):
            details[key]=None
    return details,trace_data,frame


# PLAN
def encode(o):
    return json.dumps(o,default=lambda x:x.item(),allow_nan=False,indent=2)


def run(case,scenario,dynamics,out,engine='auto',timeout=1800):
    result=optimize(case,scenario,engine,timeout)
    target=out/scenario.name
    target.mkdir()
    output=dict(scenario=asdict(scenario),summary=result.summary,solver=result.solver,
                checks=result.checks,inputs_sha256=case.hashes,
                versions=dict(numpy=np.__version__,scipy=scipy.__version__,pandas=pd.__version__),
                source_commit='3d5898ad38aee178875012140325bded0cf0abe1')
    for name,frame in [('assets',result.units),('lines',result.lines),('hourly',result.hourly),('flows',result.flows)]:
        frame.to_csv(target/(name+'.csv'),float_format='%.12g')
    if dynamics is not None:
        try:
            details,trace,allocation=evaluate(result,Controls(**dynamics))
            output['screen']=details
            trace.to_csv(target/'frequency.csv',index=False,float_format='%.12g')
            allocation.to_csv(target/'response.csv',float_format='%.12g')
        except (ValueError,TypeError,RuntimeError,ArithmeticError) as exc:
            output['screen_error']=str(exc)
    (target/'result.json').write_text(encode(output))
    return output


def experiment(cfg,out,wind=None,engine='auto',timeout=1800):
    if not isinstance(cfg,list) or not cfg: raise ValueError('Use a nonempty JSON array of scenario objects')
    case=read_case(wind=wind)
    names=set()
    runs=[]
    for obj in cfg:
        if not isinstance(obj,dict): raise ValueError('Expected scenario objects')
        data=dict(obj)
        controls=data.pop('screen',None)
        s=Scenario(**data)
        if s.name in names: raise ValueError('Each scenario needs a unique name')
        validate(s,case)
        if controls is not None: Controls(**controls)
        names.add(s.name)
        runs.append((s,controls))
    out=Path(out)
    out.mkdir(parents=True,exist_ok=False)
    (out/'request.json').write_text(encode(cfg))
    rows=[]
    errors={}
    for s,controls in runs:
        print(f'Running {s.name} over {s.hours} hours',file=sys.stderr,flush=True)
        try:
            result=run(case,s,controls,out,engine,timeout)
        except (ValueError,RuntimeError,ArithmeticError,np.linalg.LinAlgError) as exc:
            errors[s.name]=str(exc)
            print(encode({'name':s.name,'error':str(exc)}),flush=True)
            continue
        slim=result['summary'].copy()
        if 'screen_error' in result:
            errors[s.name]='Economic run complete. Screen unavailable. '+result['screen_error']
            slim['screen_error']=result['screen_error']
        if 'screen' in result:
            d=result['screen']
            for key in ['trip','lost_mw','limited_nadir_60s_hz','limited_steady_hz','max_sampled_limited_rocof_hz_s']:
                slim[key]=d[key]
            slim['limited_checks_pass']=all(d['limited_checks'].values())
        rows.append(slim)
        pd.DataFrame(rows).to_csv(out/'comparison.csv',index=False,float_format='%.12g')
        print(encode(slim),flush=True)
    if errors:
        (out/'errors.json').write_text(encode(errors))
        print(encode(errors),file=sys.stderr)
    return int(bool(errors))


# RESCREEN
def reload_result(path,wind=None):
    meta=json.loads((path/'result.json').read_text())
    case=read_case(wind=wind)
    if case.hashes!=meta['inputs_sha256']:
        raise ValueError('Input data hashes differ. Use the original files.')
    s=Scenario(**meta['scenario'])
    arrays=matrices(case,s)
    ids=arrays[6].index
    capacities=pd.read_csv(path/'assets.csv',index_col=0).loc[ids,'capacity_mw']
    lines=pd.read_csv(path/'lines.csv',index_col=0).loc[['line_'+str(i) for i in range(46)],'rating_mva']
    hours=pd.read_csv(path/'hourly.csv',index_col=0,parse_dates=True)
    schedule=hours[list(ids)+[f'Storage_{i}_soc_mwh' for i in range(1,4)]].to_numpy()
    x=np.r_[capacities,lines,schedule.ravel()]
    result=audit(case,s,arrays,x,meta['solver'])
    if not result.hourly.index.equals(hours.index): raise ValueError('Saved timestamps differ')
    return result


# INVESTIGATE
def examine(result,out,controls,battery_test=False):
    out.mkdir()
    table=scan(result)
    table.to_csv(out/'hourly_risk.csv',float_format='%.12g')
    peak=int(result.load.argmax())
    worst=None if table.margin_mw.isna().all() else int(np.nanargmin(table.margin_mw))
    stats=dict(hours_tested=len(table),hours_without_online_sg=int((table.online_sg==0).sum()),
               sg_outages_tested=int(table.events_tested.sum()),
               outage_pairs_short=int(table.failed_events.sum()),
               hours_short=int((table.failed_events>0).sum()),
               peak_time=str(table.index[peak]),peak_reserve_mw=table.battery_reserve_mw.iloc[peak],
               worst_time=str(table.index[worst]) if worst is not None else None,
               worst_shortfall_mw=table.shortfall_mw.iloc[worst] if worst is not None else None)
    events={}
    def screen(name,settings):
        try:
            details,trace,allocation=evaluate(result,settings)
        except (ValueError,ArithmeticError,RuntimeError) as exc:
            events[name]=dict(error=str(exc),controls=asdict(settings))
            return
        events[name]=details
        trace.to_csv(out/(name+'_frequency.csv'),index=False,float_format='%.12g')
        allocation.to_csv(out/(name+'_response.csv'),float_format='%.12g')
    screen('peak',controls)
    if worst is not None:
        w=table.iloc[worst]
        screen('weakest',replace(controls,hour=int(w.hour),trip=w.worst_trip))
    if battery_test:
        # A separate assumed counterfactual, never override baseline inputs.
        screen('battery_only',replace(controls,allocation='battery_reserve',
               sg_inverse_droop=0.,ibr_m_s=None,ibr_inverse_droop=None))
    answer=dict(scenario=asdict(result.settings),economics=result.summary,checks=result.checks,
                solver=result.solver,scan=stats,events=events)
    (out/'diagnostic.json').write_text(encode(answer))
    return answer


def investigate(source,out,wind=None,replan=False,battery_test=False,timeout=1800,controls=None):
    source,out=Path(source),Path(out)
    if timeout<=0: raise ValueError('Timeout must be positive')
    data=json.loads((source/'result.json').read_text())
    if 'system' in data: raise ValueError('Use only an IEEE benchmark folder with this tool.')
    if controls is None:
        controls=data.get('screen',{}).get('controls',{})
        if data.get('screen_error'):
            raise ValueError('Previous screen unavailable. Supply explicit --controls for this diagnostic.')
    c=Controls(**controls)
    if c.hour is not None:
        raise ValueError('Use a peak-hour screen here. Use evaluate with Controls(hour=...) for an arbitrary hour.')
    result=reload_result(source,wind)
    out.mkdir(parents=True,exist_ok=False)
    baseline=examine(result,out/'original',c,battery_test)
    event=baseline['events']['peak']
    failed='error' not in event and not all(event['limited_checks'].values())
    note=dict(inputs_sha256=data['inputs_sha256'],baseline=baseline['scan'],
              peak_limited_pass=None if 'error' in event else not failed,
              action='No new investment case requested.',
              scope='Hourly MW screen only. Frequency integration covers selected events. No network dynamic certification.')
    (out/'decision.json').write_text(encode(note))
    if replan:
        if 'error' in event:
            note['action']='Skipped investment change. The peak screen is unavailable.'
        elif result.settings.peak_reserve!='off':
            note['action']='Peak battery reserve is already imposed.'
        elif not failed:
            note['action']='Skipped investment change. The peak event passed the aggregate screen.'
        else:
            s=replace(result.settings,name='reserve_variant',peak_reserve='battery')
            note['action']='Peak event failed. Reoptimizing with one minute of battery reserve.'
            (out/'decision.json').write_text(encode(note))
            try:
                run(read_case(wind=wind),s,None,out,timeout=timeout)
                new=reload_result(out/s.name,wind)
                tested=examine(new,out/'recheck',c,battery_test)
                new_peak=tested['events']['peak']
                diff={k:new.summary[k]-result.summary[k] for k in
                      ('gross_cost_usd_year','battery_mw','solar_mw','thermal_mw','battery_mwh','line_ratings_mva')}
                note.update(action='Reoptimized with the peak reserve constraint and screened again.',
                            variant=tested['scan'],change_from_original=diff,
                            variant_peak_limited_pass=(None if 'error' in new_peak else all(new_peak['limited_checks'].values())))
            except (ValueError,RuntimeError,ArithmeticError,np.linalg.LinAlgError) as exc:
                note.update(action='Reserve variant incomplete. Retained original diagnostics.',error=str(exc))
                (out/'decision.json').write_text(encode(note))
                raise
    missing={k:v['error'] for k,v in baseline['events'].items() if 'error' in v}
    if 'variant' in note:
        missing.update({'variant_'+k:v['error'] for k,v in tested['events'].items() if 'error' in v})
    if missing: note['unavailable_events']=missing
    (out/'decision.json').write_text(encode(note))
    return note


# CHECK TRACE
def score(df,event,nominal=60.,window=.5,tail=5.,rocof=.5,nadir=59.5,steady=.2,settle=.02):
    if 'seconds' not in df or len(df.columns)<2: raise ValueError('Require seconds and at least one frequency column in Hz')
    t=df['seconds'].to_numpy(float)
    if (len(t)<3 or not np.isfinite(t).all() or np.any(np.diff(t)<=0)
            or not np.isfinite([event,nominal,window,tail,rocof,nadir,steady,settle]).all()
            or not min(window,tail,rocof,nominal,steady,nadir,settle)>0 or not nadir<nominal
            or event<t[0] or t[-1]-event<tail+window or np.diff(t).max()>window/2+1e-9):
        raise ValueError('Check event, limits, duration and sampling. Need at least two intervals per RoCoF window and a separate final tail.')
    time=np.r_[event,t[t>event]]
    # On a piecewise-linear trace the sliding secant slope reaches its
    # extrema at a sample time or when the other edge crosses a sample.
    ends=np.unique(np.r_[time[time>=event+window],time[time<=time[-1]-window]+window])
    end_time=np.r_[time[-1]-tail,time[time>time[-1]-tail]]
    results={}
    for col in df.columns:
        if col=='seconds' or col.endswith('_rocof_hz_s'): continue
        y=df[col].to_numpy(float)
        if not np.isfinite(y).all() or y.min()<=0: raise ValueError('All traces must be finite positive frequencies in Hz')
        f=np.interp(time,t,y)
        rates=(np.interp(ends,t,y)-np.interp(ends-window,t,y))/window
        last=np.interp(end_time,t,y)
        avg=np.sum(np.diff(end_time)*(last[1:]+last[:-1])/2)/tail
        stable=bool(np.ptp(last)<=settle+1e-9)
        ix=int(np.argmax(abs(rates)))
        qss=bool(abs(avg-nominal)<=steady+1e-9) if stable else None
        results[col]=dict(nadir_hz=float(f.min()),nadir_time_s=float(time[f.argmin()]),
            worst_signed_rocof_hz_s=float(rates[ix]),window_end_s=float(ends[ix]),
            final_mean_hz=float(avg),tail_range_hz=float(np.ptp(last)),settled=stable,
            passes=dict(nadir=bool(f.min()>=nadir-1e-9),rocof=bool(abs(rates[ix])<=rocof+1e-9),qss=qss))
    if not results: raise ValueError('No frequency channels')
    return results


# SYSTEM INPUT
FIELDS={
 'Study':'system_id base_mva annual_hours nominal_hz',
 'Buses':'bus_id load_mw load_profile',
 'Lines':'line_id from_bus to_bus x_pu existing_mw max_new_mw annual_usd_mw',
 'Generators':'unit_id bus_id technology kind renewable existing_mw min_new_mw max_new_mw annual_usd_mw variable_usd_mwh availability',
 'Storage':'unit_id bus_id existing_mw min_new_mw max_new_mw duration_h annual_usd_mw charge_eff discharge_eff soc_floor start_soc',
 'Profiles':'hour',
 'Scenarios':'name load_factor basis relation renewable solar wind storage_min_mw storage_max_mw',
 'Frequency':'trip hour rocof_limit_hz_s nadir_drop_limit_hz steady_limit_hz damping_pu governor_s turbine_fraction sg_m_s sg_inverse_droop ibr_m_s ibr_inverse_droop'
}
FIELDS={k:v.split() for k,v in FIELDS.items()}
OPTIONAL={'Lines','Storage','Frequency'}
IBR_CAPS={'ibr_m_max_s','ibr_inverse_droop_max'}
EXTRA_FIELDS={'Generators':IBR_CAPS,'Storage':{'start_mwh','terminal'}|IBR_CAPS,'Scenarios':{'trip'}}
def require(ok,msg):
    if not ok: raise ValueError(msg)

def read_file(path):
    path=Path(path)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    if path.suffix.lower()=='.json':
        def unique(pairs):
            result={}
            for key,val in pairs:
                require(key not in result,f'Duplicate JSON key {key}')
                result[key]=val
            return result
        return json.loads(path.read_text(encoding='utf-8-sig'),object_pairs_hook=unique),digest
    require(path.suffix.lower()=='.xlsx','Use the .xlsx or .json system template')
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException
    try: book=load_workbook(path,read_only=True,data_only=False,keep_links=False)
    except (BadZipFile,InvalidFileException,KeyError) as exc:
        raise ValueError('Unreadable Excel workbook') from exc
    data={}
    try:
        for sheet in book.worksheets:
            name=sheet.title
            if name in ('Guide','START.HERE'): continue
            require(name in FIELDS,f'Unexpected sheet {name}. Check the template sheet names.')
            # Data start in B8. Read the complete sheet, including appended rows and columns.
            sheet.reset_dimensions()
            # Study uses row 8 for input and rows 10 onward for its workbook map.
            rows=sheet.iter_rows(min_row=7,max_row=9 if name=="Study" else None)
            header=list(next(rows,()))[1:]
            keys=[str(c.value).strip() if c.value is not None else '' for c in header]
            while keys and not keys[-1]: keys.pop()
            require(keys and all(keys) and len(set(keys))==len(keys),f'{name} row 7 needs unique, nonblank headers starting at B7')
            expected=set(FIELDS[name])
            require(expected<=set(keys),f'{name} row 7 missing {sorted(expected-set(keys))}')
            if name!='Profiles':
                extra=set(keys)-expected-EXTRA_FIELDS.get(name,set())
                require(not extra,f'{name} row 7 unknown columns {sorted(extra)}')
            data[name]=[]
            empty=None
            for i,row in enumerate(rows,8):
                if name=='Study' and i==9:
                    require(all(c.value is None for c in row),'Study accepts one record in row 8 only')
                if all(c.value is None for c in row):
                    if empty is None: empty=i
                    continue
                require(empty is None,f'{name} row {empty} is blank before row {i}. Keep records together.')
                require(row[0].value is None and not any(c.value is not None for c in row[len(keys)+1:]),
                        f'{name} row {i} contains an entry outside the labeled columns')
                cells=row[1:len(keys)+1]
                for c in cells:
                    if c.data_type in ('f','e'):
                        raise ValueError(f'{name} {c.coordinate} needs a value. Paste calculated results as values.')
                data[name].append(dict(zip(keys,[c.value for c in cells]+[None]*len(keys))))
    finally: book.close()
    return data,digest

def ident(value,where):
    if type(value) in (int,float) and math.isfinite(value) and value==int(value): value=str(int(value))
    require(isinstance(value,str) and re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}',value),
            f'{where} needs a short ID using letters, digits, dots, underscores or hyphens')
    return value

def number(d,key,where,positive=False,limit=None):
    val=d.get(key)
    require(type(val) in (int,float) and math.isfinite(val) and val>=0 and (not positive or val>0),
            f'{where} {key} must be a finite {"positive" if positive else "nonnegative"} number')
    require(limit is None or val<=limit,f'{where} {key} exceeds {limit}. Use fractions for shares and efficiencies.')
    return val

def check_header(name,record,i):
    msg=f'{name} row {i+8}'
    require(isinstance(record,dict),f'{msg} needs a record')
    if name!='Profiles':
        extra=set(record)-set(FIELDS[name])-EXTRA_FIELDS.get(name,set())
        require(not extra,f'{msg} unknown fields {sorted(extra)}')
    return msg

def validate_grid(data):
    require(isinstance(data,dict),'Use a system object containing named tables.')
    require(not set(data)-set(FIELDS),f'Unknown tables {sorted(set(data)-set(FIELDS))}')
    for name in FIELDS:
        if name in OPTIONAL: data.setdefault(name,[])
        require(isinstance(data.get(name),list) and (data[name] or name in OPTIONAL),f'{name} needs rows')
        for i,row in enumerate(data[name]): check_header(name,row,i)
    require(len(data['Study'])==1,'Study needs exactly one system row')
    study=data['Study'][0]
    study['system_id']=ident(study.get('system_id'),'Study system_id')
    for key in ['base_mva','annual_hours','nominal_hz']: number(study,key,'Study row 8',True)
    require(study['annual_hours']>=len(data['Profiles']),'Study annual_hours is below the number of hourly rows')
    columns=set(data['Profiles'][0])-{'hour'}
    for key in columns: ident(key,'Profiles column')
    used=set()
    def profile(row,key,where):
        if row.get(key) in (None,''):
            row[key]=None
            return
        value=ident(row[key],where+' '+key)
        require(value in columns,f'{where} {key} points to missing Profiles column {value}')
        row[key]=value
        used.add(value)
    def new_id(row,field,where,seen):
        value=ident(row.get(field),where+' '+field)
        require(value not in seen,f'{where} duplicate {field} {value}')
        seen.add(value)
        row[field]=value
        return value
    buses=set()
    for i,row in enumerate(data['Buses']):
        loc=f'Buses row {i+8}'
        new_id(row,'bus_id',loc,buses)
        number(row,'load_mw',loc)
        profile(row,'load_profile',loc)
    def bus(row,key,loc):
        value=ident(row.get(key),loc+' '+key)
        require(value in buses,f'{loc} {key} references unknown bus {value}')
        row[key]=value
        return value
    graph={b:set() for b in buses}
    lines=set()
    for i,row in enumerate(data['Lines']):
        loc=f'Lines row {i+8}'
        new_id(row,'line_id',loc,lines)
        a,b=bus(row,'from_bus',loc),bus(row,'to_bus',loc)
        require(a!=b,f'{loc} cannot connect a bus to itself')
        graph[a].add(b)
        graph[b].add(a)
        for key in ('x_pu','existing_mw','max_new_mw','annual_usd_mw'):
            number(row,key,loc,key=='x_pu')
        require(row['existing_mw']+row['max_new_mw']>0,loc+' needs a positive maximum rating')
    seen=set()
    todo=[data['Buses'][0]['bus_id']]
    while todo:
        u=todo.pop()
        if u not in seen:
            seen.add(u)
            todo.extend(graph[u]-seen)
    require(seen==buses,f'Lines leave disconnected buses {sorted(buses-seen)}. Supply one connected system.')
    units=set()
    avail=set()
    for table in ('Generators','Storage'):
        for i,row in enumerate(data[table]):
            loc=f'{table} row {i+8}'
            new_id(row,'unit_id',loc,units)
            bus(row,'bus_id',loc)
            for key in ('existing_mw','min_new_mw','annual_usd_mw'): number(row,key,loc)
            if (table=='Storage' or str(row.get('technology','')).strip().lower()=='solar') and row.get('max_new_mw') is None:
                row['max_new_mw']=None
            else:
                number(row,'max_new_mw',loc)
                require(row['min_new_mw']<=row['max_new_mw'],loc+' min_new_mw exceeds max_new_mw')
            for key in sorted(IBR_CAPS):
                if row.get(key) is not None:
                    require(table=='Storage' or row.get('kind')=='ibr',loc+f' {key} requires an inverter')
                    number(row,key,loc)
            if table=='Generators':
                row['technology']=ident(row.get('technology'),loc+' technology').lower()
                require(row['technology']!='battery',loc+' use the Storage table for batteries')
                require(row.get('kind') in ('sync','ibr','other'),loc+' kind must be sync, ibr or other')
                require(row.get('renewable') in ('yes','no'),loc+' renewable must be yes or no')
                number(row,'variable_usd_mwh',loc)
                profile(row,'availability',loc)
                if row['technology'] in ('solar','wind'):
                    require(row['renewable']=='yes' and row['availability'],loc+' solar and wind need renewable yes and an availability column')
                if row['availability']: avail.add(row['availability'])
            else:
                number(row,'duration_h',loc,True)
                for key in ('charge_eff','discharge_eff','soc_floor'):
                    number(row,key,loc,key.endswith('_eff'),1)
                require(row.get('terminal') in (None,'free','restore'),loc+' terminal must be free or restore')
                if row.get('start_mwh') is None:
                    require(number(row,'start_soc',loc,limit=1)>=row['soc_floor'],loc+' start_soc below soc_floor')
                else:
                    require(row.get('start_soc') is None,loc+' specify start_mwh or start_soc, not both')
                    initial=number(row,'start_mwh',loc)
                    require(row['max_new_mw'] is None or initial<=row['duration_h']*(row['existing_mw']+row['max_new_mw']),
                            loc+' start_mwh exceeds maximum storage energy')
    require(columns==used,f'Unused profile columns {sorted(columns-used)}. Check the profile links or remove unused columns.')
    for i,row in enumerate(data['Profiles']):
        loc=f'Profiles row {i+8}'
        require(number(row,'hour',loc)==i+1,loc+f' needs consecutive hour {i+1}')
        require(set(row)==columns|{'hour'},loc+' has different profile columns')
        for col in columns: number(row,col,loc,limit=1 if col in avail else None)
    require(any(b['load_mw'] and (not b['load_profile'] or any(r[b['load_profile']]>0 for r in data['Profiles'])) for b in data['Buses']),
            'The supplied system has no positive demand.')
    def check_trip(row,loc):
        row['trip']=ident(row.get('trip'),loc+' trip')
        require(row['trip'] in ('largest','largest_capacity') or any(
            g['unit_id']==row['trip'] for g in data['Generators']+data['Storage']),
            loc+' trip must be largest, largest_capacity or a unit ID')
    names=set()
    reserved={'source.json','system.json','errors.json','comparison.csv','andes_parameters.json',
              'capexp_andes_validation.html','capexp_topology.html','capexp_topologies.pdf'}
    for i,row in enumerate(data['Scenarios']):
        loc=f'Scenarios row {i+8}'
        name=new_id(row,'name',loc,names).casefold()
        require(name not in reserved,loc+' use a distinct scenario name, ignoring letter case and output filenames')
        reserved.add(name)
        number(row,'load_factor',loc,True)
        if row.get('trip') is not None: check_trip(row,loc)
        require(row.get('basis') in ('capacity','energy'),loc+' basis must be capacity or energy')
        require(row.get('relation') in ('exact','at_least'),loc+' relation must be exact or at_least')
        for key in ('renewable','wind','solar','storage_min_mw','storage_max_mw'):
            if row.get(key) is None: row[key]=None
            else: number(row,key,loc,limit=None if key.startswith('storage') else 1)
        lo,hi=row['storage_min_mw'],row['storage_max_mw']
        require(hi is None or hi>=(lo or 0),loc+' storage_max_mw below storage_min_mw')
        if row['basis']=='capacity':
            require((row['solar'] or 0)+(row['wind'] or 0)<=1+1e-10,loc+' component shares exceed 100%')
    require(len(data['Frequency'])<=1,'Frequency takes one parameter row or no data')
    if data['Frequency']:
        row=data['Frequency'][0]
        loc='Frequency row 8'
        check_trip(row,loc)
        if row.get('hour') is not None:
            val=number(row,'hour',loc,True,len(data['Profiles']))
            require(int(val)==val,loc+' hour must be an integer')
            row['hour']=int(val)
        for key in FIELDS['Frequency'][2:]:
            if key.startswith('ibr_') and row.get(key) is None: continue
            number(row,key,loc,key not in ['turbine_fraction','sg_inverse_droop','ibr_m_s','ibr_inverse_droop'],1 if key=='turbine_fraction' else None)
        require(row['nadir_drop_limit_hz']>row['steady_limit_hz'],loc+' nadir_drop_limit_hz must exceed steady_limit_hz')
    return data


# PRIMARY RESPONSE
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


# NETWORK LP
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


# DYNAMICS
ANDES_VERSION = '2.0.0'


def dynamics_template(data):
    """Editable assumptions, deliberately identified as illustrative."""
    sync = {r['unit_id']: dict(mva_per_mw=1.15, xd1_pu=.2, damping_pu=1.,
                              valve_s=.1, m_s=None, inverse_droop=None)
            for r in data['Generators'] if r['kind']=='sync'}
    inv = {r['unit_id']: dict(mva_per_mw=1.15, xs_pu=.2, tc_s=.01, kv=0.,
                             kp_v=.5, ki_v=.02, kp_i=.2, ki_i=.01)
           for r in data['Generators']+data['Storage'] if r.get('kind','ibr')=='ibr'}
    return dict(format='CapExp-ANDES-1', system_id=data['Study'][0]['system_id'],
                parameters='illustrative', slack_unit='auto',
                timing=dict(event_s=1., end_s=21., step_s=.005, window_s=.5,
                            tail_s=5., settle_hz=.02, filter_s=.02, washout_s=.1,
                            rocof_method='sampled'),
                buses={r['bus_id']: dict(kv=110., voltage_pu=1., q_over_p=.1)
                       for r in data['Buses']},
                lines={r['line_id']: dict(r_pu=0., b_pu=0., tap=1., shift_deg=0.)
                       for r in data['Lines']}, synchronous=sync, inverters=inv)


def dynamics_config(data, path):
    require(data['Frequency'], 'ANDES requires a complete Frequency row with limits and controls.')
    require(Path(path).suffix.lower()=='.json','Supply an ANDES parameter JSON.')
    d, digest = read_file(path)
    template = dynamics_template(data)
    def check(obj, ref, loc):
        require(isinstance(obj,dict), f'{loc} requires an object')
        require(set(obj)==set(ref), f'{loc} missing {sorted(set(ref)-set(obj))}, unknown {sorted(set(obj)-set(ref))}')
        for k,v in obj.items():
            key=f'{loc}.{k}'
            if isinstance(ref[k],dict):
                check(v,ref[k],key)
            elif isinstance(ref[k],str):
                require(isinstance(v,str), f'{key} must be text')
            elif ref[k] is None and v is None:
                continue
            else:
                require(type(v) in (float,int) and math.isfinite(v), f'{key} needs a finite number')
                if k not in ('shift_deg','b_pu','q_over_p'):
                    zero=k in ('r_pu','damping_pu','inverse_droop','kv','ki_v','ki_i','kp_v','kp_i')
                    require(v>=0 if zero else v>0, f'{key} must be '+('nonnegative' if zero else 'positive'))
                if k=='mva_per_mw': require(v>=1, f'{key} must be at least one')
    check(d,template,'ANDES')
    for key in ('format','system_id'):
        require(d[key]==template[key], f'ANDES {key} must match {template[key]}')
    require(d['parameters'] in ('illustrative','user_provided'),'Declare illustrative or user_provided parameters')
    require(d['slack_unit']=='auto' or d['slack_unit'] in d['synchronous'],'slack_unit must be auto or a synchronous unit ID')
    t=d['timing']
    require(t['rocof_method'] in ('sampled','window'),'rocof_method must be sampled or window')
    require(t['event_s']>=5*t['step_s'] and t['step_s']<=t['window_s']/2,
            'Allow five pre-event steps and at least two steps per RoCoF window.')
    require(t['end_s']-t['event_s']>=t['tail_s']+t['window_s'],
            'Increase end_s to cover the event, window_s and tail_s.')
    require(len(d['synchronous'])>=2,'The trip needs at least two synchronous machines.')
    return d,digest


def event_controls(oper, c, d):
    """Use per-machine SG settings in the TDS and their weighted means for sizing."""
    j=int(np.argmax(oper.load)) if c.hour is None else c.hour-1
    p=oper.generation[j]
    units=oper.units
    online=[i for i,k in enumerate(units.index) if k in d['synchronous'] and p[i]>1e-3]
    if len(online)<2: return c
    trip=(units.index[max(online,key=lambda i:np.round(p[i],5))] if c.trip=='largest' else c.trip)
    if c.trip=='largest_capacity':
        trip=units.index[max(online,key=lambda i:(round(units.capacity_mw.iloc[i],5),round(p[i],5)))]
    survivors=[units.index[i] for i in online if units.index[i]!=trip]
    def mean(key, default):
        values=[d['synchronous'][k][key] for k in survivors]
        return float(np.average([v if v is not None else default for v in values],
                                weights=units.loc[survivors,'capacity_mw']))
    return replace(c,sg_m_s=mean('m_s',c.sg_m_s),sg_inverse_droop=mean('inverse_droop',c.sg_inverse_droop))


def load_andes():
    try:
        import andes
    except ImportError as exc:
        raise RuntimeError('ANDES unavailable. Use Python 3.11+ and python -m pip install andes==2.0.0. '+str(exc)) from exc
    require(andes.__version__==ANDES_VERSION,
            f'Validated with ANDES {ANDES_VERSION}, found {andes.__version__}. Install the pinned version.')
    # Avoid spawning a process for every CPU during first-use symbolic generation.
    from andes.utils.paths import get_pycode_path
    if not (Path(get_pycode_path())/'__init__.py').is_file():
        andes.prepare(quick=True, nomp=True)
    return andes


def andes_run(data, d, frames, screen, target):
    """Build a fresh AC and dynamic case for exactly one solved operating point."""
    andes=load_andes()
    from andes.io.json import write as write_case
    study=data['Study'][0]
    sb=float(study['base_mva'])
    fn=float(study['nominal_hz'])
    freq=data['Frequency'][0]
    t=d['timing']
    hour=screen['hour']
    trip=screen['trip']
    a=frames['assets']
    p=frames['dispatch'].loc[hour]
    loads=frames['loads'].loc[hour]
    caps=a.capacity_mw
    online=screen['online_after_trip']
    gen={g['unit_id']:g for g in data['Generators']}
    stores={s['unit_id']:s for s in data['Storage']}
    profile=data['Profiles'][hour-1]
    avail={k:float(caps[k]*(profile[g['availability']] if g.get('availability') else 1.)) for k,g in gen.items()}
    slack=d['slack_unit']
    if slack=='auto': slack=max(online,key=lambda k:avail[k]-p[k])
    require(slack in online,'Choose a dispatched surviving synchronous unit for the AC slack.')
    ss=andes.System(no_output=True,default_config=True)
    ss.config.mva=sb
    ss.config.freq=fn
    ss.PFlow.config.tol=1e-8
    ss.PQ.config.pq2z=0
    ss.PQ.config.p2p=ss.PQ.config.q2q=1.
    ss.PQ.config.p2z=ss.PQ.config.q2z=0.
    bids={b:i+1 for i,b in enumerate(d['buses'])}
    for b,i in bids.items():
        bus=d['buses'][b]
        ss.add('Bus',idx=i,name=b,Vn=bus['kv'],v0=bus['voltage_pu'])
        ss.add('BusFreq',idx=i,bus=i,fn=fn,Tf=t['filter_s'],Tw=t['washout_s'])
        if loads[b]>0:
            ss.add('PQ',bus=i,Vn=bus['kv'],p0=loads[b]/sb,q0=loads[b]*bus['q_over_p']/sb)
    for line in data['Lines']:
        k=line['line_id']
        cfg=d['lines'][k]
        u,v=line['from_bus'],line['to_bus']
        ss.add('Line',name=k,bus1=bids[u],bus2=bids[v],Sn=sb,fn=fn,
               Vn1=d['buses'][u]['kv'],Vn2=d['buses'][v]['kv'],x=line['x_pu'],
               r=cfg['r_pu'],b=cfg['b_pu'],tap=cfg['tap'],phi=math.radians(cfg['shift_deg']),
               trans=int(cfg['tap']!=1 or cfg['shift_deg']!=0 or d['buses'][u]['kv']!=d['buses'][v]['kv']))
    machines=[]
    fixed=[]
    sync=[]
    inv=[]
    for i,k in enumerate(a.index,1):
        b=a.at[k,'bus']
        bus=d['buses'][b]
        cap=float(caps[k])
        if cap<=1e-4:
            require(abs(p[k])<=1e-4, f'Unexpected dispatch of uninstalled unit {k}')
            continue
        kind=a.at[k,'kind']
        if kind=='sync' and k not in online+[trip]: continue
        if kind=='ibr':
            m=float(screen['applied_machine_m_s'])
            gain=float(screen['applied_machine_inverse_droop'])
            if m==0 and gain==0: kind='other'
            elif m<=0: raise ValueError('REGCV1 needs positive machine inertia. Specify ibr_m_s for droop-only sizing.')
        if kind=='other':
            if p[k]!=0: ss.add('PQ',bus=bids[b],Vn=bus['kv'],p0=-p[k]/sb,q0=0.)
            fixed.append(k)
            continue
        device=d['synchronous' if kind=='sync' else 'inverters'][k]
        ratio=device['mva_per_mw']
        sn=cap*ratio
        st='static'+str(i)
        ss.add('Slack' if k==slack else 'PV',idx=st,bus=bids[b],Sn=sn,Vn=bus['kv'],
               name=k,v0=bus['voltage_pu'],p0=p[k]/sb,pmax=cap/sb,pmin=-cap/sb if k in stores else 0.)
        common=dict(idx=k,gen=st,bus=bids[b],Sn=sn,fn=fn)
        if kind=='sync':
            m=device['m_s'] if device['m_s'] is not None else freq['sg_m_s']
            gain=device['inverse_droop'] if device['inverse_droop'] is not None else freq['sg_inverse_droop']
            ss.add('GENCLS',**common,Vn=bus['kv'],xd1=device['xd1_pu'],M=m/ratio,D=device['damping_pu']/ratio)
            if gain>0:
                ss.add('TGOV1',syn=k,Tn=sn,R=ratio/gain,T1=device['valve_s'],
                       T2=freq['turbine_fraction']*freq['governor_s'],T3=freq['governor_s'],
                       VMAX=avail[k]/sn,VMIN=0.)
            sync.append(k)
        else:
            # ANDES 2.0.0 multiplies kw by Sb/Sn (ipower) although its
            # REGCV1 Pref2 equation multiplies kw directly by speed error.
            # On the network base we need gain*installed_MW/Sb.
            ss.add('REGCV1',**common,M=m/ratio,kw=gain*cap*sn/(sb*sb),D=0.,
                   xs=device['xs_pu'],Tc=device['tc_s'],kv=device['kv'],
                   Kpvd=device['kp_v'],Kpvq=device['kp_v'],Kivd=device['ki_v'],Kivq=device['ki_v'],
                   KpId=device['kp_i'],KpIq=device['kp_i'],KiId=device['ki_i'],KiIq=device['ki_i'])
            inv.append(k)
        machines.append(dict(unit_id=k,model='GENCLS' if kind=='sync' else 'REGCV1',
                             bus=b,capacity_mw=cap,sn_mva=sn,scheduled_mw=p[k],
                             m_on_mw_base_s=m,inverse_droop_on_mw_base=gain,
                             m_network_s=m*cap/sb,gain_network=gain*cap/sb))
    ss.add('Toggle',model='GENCLS',dev=trip,t=t['event_s'])
    td=ss.TDS
    td.config.tf=t['end_s']
    td.config.tstep=t['step_s']
    td.config.no_tqdm=1
    td.config.tol=1e-6
    # The default rotor-difference stop can include the disconnected rotor,
    # whose frozen angle drifts relative to a coherent surviving system.
    # Instead check the entire recorded online angle spread below.
    td.config.criteria=0
    require(ss.setup() and ss.exit_code==0,'ANDES network setup failed.')
    params=pd.DataFrame(machines).set_index('unit_id')
    for model,ids in [(ss.GENCLS,sync),(ss.REGCV1,inv)]:
        if not ids: continue
        require(list(model.idx.v)==ids and np.allclose(model.M.v,params.loc[ids,'m_network_s']),
                'Unexpected machine IDs or inertia conversion.')
    if inv:
        require(np.allclose(ss.REGCV1.kw.v,params.loc[inv,'gain_network']),
                'Unexpected REGCV1 droop conversion.')
    if ss.TGOV1.n:
        require(np.allclose(1/ss.TGOV1.R.v,params.loc[list(ss.TGOV1.syn.v),'gain_network']),
                'Unexpected TGOV1 droop conversion.')
    params.to_csv(target/'andes_machines.csv')
    write_case(ss,str(target/'andes_case.json'),overwrite=True)
    require(ss.PFlow.run() and ss.PFlow.converged and ss.exit_code==0,'AC power flow failed to converge.')
    require(np.all(np.isfinite(ss.Bus.v.v)) and np.all(ss.Bus.v.v>0),'Nonphysical AC voltage.')
    slack_mw=float(ss.Slack.p.v[0]*sb)
    require(slack_mw>0, 'The AC slack reversed its scheduled direction. Review the operating point.')
    # Verify the trip during the actual run, not just the presence of a Toggle in the deck.
    success=td.run()
    require(td.initialized and td.test_ok,'ANDES dynamic initialization failed. Check machine data and dispatch.')
    ts=ss.dae.ts
    times=np.asarray(ts.t).ravel()
    require(success and ss.exit_code==0 and len(times)>2 and abs(times[-1]-t['end_s'])<1e-6,
            f'ANDES stopped at {float(ss.dae.t):.5g} s. {td.err_msg or "Check convergence."}')
    require(np.isfinite(times).all() and np.all(np.diff(times)>0) and np.isfinite(ts.x).all()
            and np.isfinite(ts.y).all(), 'Invalid or nonfinite ANDES trace.')
    require(all(bool(x)==(k!=trip) for k,x in zip(sync,ss.GENCLS.ue.v)),
            'ANDES did not disconnect exactly the selected unit.')
    return assess_dynamic(ss, frames, data, d, screen, target, params, list(bids), sync, inv,
                          fixed, avail, stores, slack, slack_mw)


def assess_dynamic(ss, frames, data, d, screen, target, params, buses, sync, inv,
                   fixed, avail, stores, slack, slack_mw):
    """Process only complete initialized runs. Enforce dispatch and resource checks."""
    ts=ss.dae.ts
    time=np.asarray(ts.t).ravel()
    sb=data['Study'][0]['base_mva']
    fn=data['Study'][0]['nominal_hz']
    freq=data['Frequency'][0]
    t=d['timing']
    event=t['event_s']
    hour=screen['hour']
    trip=screen['trip']
    pre=time<=event+1e-9
    after=time>event+1e-9
    require(pre.sum()>=3 and after.any() and abs(time[pre][-1]-event)<1e-6,
            'No samples bracketing the scheduled trip.')
    cols=['bus_'+k+'_hz' for k in buses]
    hz=pd.DataFrame(ts.y[:,ss.BusFreq.f.a]*fn,columns=cols)
    hz.insert(0,'seconds',time)
    drift=float(np.max(abs(hz.loc[pre,cols].to_numpy()-fn)))
    require(drift<.01, f'Pre-event frequency drift of {drift:.6g} Hz exceeds 0.01 Hz.')
    powers={'seconds':time}
    resource=[]
    problems=[]
    overload=[]
    dispatch=frames['dispatch'].loc[hour]
    for model,ids in [(ss.GENCLS,sync),(ss.REGCV1,inv)]:
        for j,k in enumerate(ids):
            p=ts.y[:,model.Pe.a[j]]*sb
            q=ts.y[:,model.Qe.a[j]]*sb
            expected=slack_mw if k==slack else float(dispatch[k])
            require(np.max(abs(p[pre]-expected))<max(.001,1e-5*abs(expected)),
                    f'{k} pre-event power differs from AC dispatch.')
            if k==trip:
                require(np.max(abs(p[after]))<.001 and p[pre][-1]>.001,
                        'Scheduled generator loss was not confirmed in ANDES electrical power.')
            powers[k+'_mw']=p
            powers[k+'_mvar']=q
            cap=float(params.loc[k,'capacity_mw'])
            sn=float(params.loc[k,'sn_mva'])
            upper=avail.get(k,cap)
            lower=-cap if k in stores else 0.
            limit_tol=max(.001,1e-5*cap)
            flags=[]
            if abs(expected-dispatch[k])>limit_tol and k!=slack: flags.append('dispatch')
            if expected>upper+limit_tol or expected<lower-limit_tol: flags.append('AC dispatch outside active limits')
            apparent=np.hypot(p,q)
            if apparent[pre].max()>sn+limit_tol: flags.append('pre-trip MVA')
            r=dict(unit_id=k,planned_mw=dispatch[k],ac_mw=expected,
                   initial_mvar=q[0],min_mw=p[after].min(),max_mw=p[after].max(),
                   available_mw=upper,peak_mva=apparent.max(),sn_mva=sn)
            if k in sync and k!=trip and apparent[after].max()>sn+limit_tol:
                r['review']='Post-trip SG MVA above nameplate'
                overload.append(dict(unit_id=k,peak_mva=float(apparent[after].max()),
                                     rating_mva=sn,peak_time_s=float(time[after][np.argmax(apparent[after])])))
            if k in inv:
                if p.max()>upper+limit_tol or p.min()<lower-limit_tol:
                    flags.append('inverter MW or resource availability')
                if apparent.max()>sn+limit_tol: flags.append('inverter MVA')
                if k in stores:
                    b=stores[k]
                    emax=cap*b['duration_h']
                    e0=frames['soc'].loc[hour-1,k] if hour>1 else (
                        b['start_mwh'] if b.get('start_mwh') is not None else emax*b['start_soc'])
                    rate=np.maximum(-p,0)*b['charge_eff']-np.maximum(p,0)/b['discharge_eff']
                    e=e0+np.r_[0,np.cumsum(np.diff(time)*(rate[1:]+rate[:-1])/7200)]
                    powers[k+'_mwh']=e
                    r.update(initial_mwh=e0,min_mwh=e.min(),max_mwh=e.max(),floor_mwh=b['soc_floor']*emax)
                    if e.min()<b['soc_floor']*emax-1e-6 or e.max()>emax+1e-6:
                        flags.append('storage energy')
            problems.extend(k+' '+f for f in flags)
            r['violations']=' | '.join(flags)
            resource.append(r)
    # The tripped rotor is no longer part of the network after the event.
    survive=[i for i,k in enumerate(sync) if k!=trip]
    angle=ts.x[:,ss.GENCLS.delta.a]
    spread=max(np.ptp(angle[pre],axis=1).max(),np.ptp(angle[after][:,survive],axis=1).max())
    spread_deg=float(np.rad2deg(spread))
    omega=ts.x[:,ss.GENCLS.omega.a][:,survive]
    coi=np.average(omega,axis=1,weights=ss.GENCLS.M.v[survive])*fn
    voltage=ts.y[:,ss.Bus.v.a]
    require(voltage.min()>0,'Nonpositive bus voltage in ANDES output.')
    # ANDES BusFreq channels are filtered local measurements. SG rotor COI is diagnostic only.
    tests=score(hz,event,nominal=fn,window=t['window_s'],tail=t['tail_s'],
                rocof=freq['rocof_limit_hz_s'],nadir=fn-freq['nadir_drop_limit_hz'],
                steady=freq['steady_limit_hz'],settle=t['settle_hz'])
    rates={}
    checks=[]
    for b,col in zip(buses,cols):
        v=tests[col]
        vals=hz[col].to_numpy()
        rate=np.diff(vals)/np.diff(time)
        rates[col[:-3]+'_rocof_hz_s']=np.r_[0.,rate]
        rate=rate[after[1:]]
        sampled=float(rate[np.argmax(abs(rate))])
        measured=sampled if t['rocof_method']=='sampled' else v['worst_signed_rocof_hz_s']
        checks.append(dict(bus=b,nadir_hz=v['nadir_hz'],nadir_time_s=v['nadir_time_s'],
                   sampled_rocof_hz_s=sampled,window_rocof_hz_s=v['worst_signed_rocof_hz_s'],
                   selected_rocof_hz_s=measured,final_mean_hz=v['final_mean_hz'],
                   tail_range_hz=v['tail_range_hz'],settled=v['settled'],
                   rocof_pass=bool(abs(measured)<=freq['rocof_limit_hz_s']+1e-9),
                   nadir_pass=v['passes']['nadir'],qss_pass=v['passes']['qss']))
    hz['surviving_sg_coi_hz']=coi
    hz['online_sg_spread_deg']=np.rad2deg(np.where(pre,np.ptp(angle,axis=1),np.ptp(angle[:,survive],axis=1)))
    for j,b in enumerate(buses): rates['voltage_'+b+'_pu']=voltage[:,j]
    hz=pd.concat([hz,pd.DataFrame(rates)],axis=1)
    hz.to_csv(target/'andes_frequency.csv',index=False,float_format='%.14g')
    pd.DataFrame(powers).to_csv(target/'andes_response.csv',index=False,float_format='%.14g')
    pd.DataFrame(checks).to_csv(target/'andes_metrics.csv',index=False)
    pd.DataFrame(resource).to_csv(target/'andes_limits.csv',index=False)
    criteria=[r[k] for r in checks for k in ('rocof_pass','nadir_pass','qss_pass')]
    fstatus='FAIL' if False in criteria else 'INCONCLUSIVE' if None in criteria else 'PASS'
    state='FAIL' if problems or spread_deg>=180. else fstatus
    if state=='PASS' and overload: state='INCONCLUSIVE'
    slow=[r['bus'] for r in checks if not r['settled']]
    return dict(status=state,frequency_status=fstatus,completed=True,version=ANDES_VERSION,
                parameters=d['parameters'],system_id=d['system_id'],hour=hour,trip=trip,
                trip_verified=True,event_s=event,lost_mw=float(powers[trip+'_mw'][pre][-1]),
                power_flow_converged=True,initialized=True,samples=len(time),end_s=time[-1],
                max_step_s=float(np.diff(time).max()),pre_event_drift_hz=drift,
                slack=slack,slack_adjustment_mw=slack_mw-dispatch[slack],
                static_injections=fixed,network_mva=sb,allocation_base_mw=screen['base_mw'],
                min_voltage_pu=voltage.min(),max_voltage_pu=voltage.max(),
                max_online_sg_spread_deg=spread_deg,online_sg_angle_pass=spread_deg<180.,
                resource_violations=problems,sg_overload_review=overload,unsettled_buses=slow,
                worst_nadir=min(checks,key=lambda r:r['nadir_hz']),
                worst_rocof=max(checks,key=lambda r:abs(r['selected_rocof_hz_s'])),
                worst_tail=max(checks,key=lambda r:abs(r['final_mean_hz']-fn)),
                method=t,thresholds=dict(frequency_hz=fn,nadir_hz=fn-freq['nadir_drop_limit_hz'],
                    abs_rocof_hz_s=freq['rocof_limit_hz_s'],steady_deviation_hz=freq['steady_limit_hz']),
                scope='All modeled bus frequencies. Inverter MW, MVA and SOC are audited after TDS. No current-limited control, protection, voltage or thermal security certification.')


def run_dynamics(data, d, digest, frames, output, row, target):
    try:
        require('screen' in output, 'Sizing unavailable. '+output.get('screen_error',''))
        details=andes_run(data,d,frames,output['screen'],target)
        row.update(andes_min_hz=details['worst_nadir']['nadir_hz'],
                   andes_peak_abs_rocof_hz_s=abs(details['worst_rocof']['selected_rocof_hz_s']),
                   andes_worst_tail_hz=details['worst_tail']['final_mean_hz'],
                   andes_frequency_status=details['frequency_status'],
                   andes_resource_violations=len(details['resource_violations']),
                   andes_sg_overloads=len(details['sg_overload_review']))
    except (Exception,SystemExit) as exc:
        details=dict(status='INCONCLUSIVE',completed=False,error=f'{type(exc).__name__}: {exc}',
                     parameters=d['parameters'])
    details['parameters_sha256']=digest
    output['andes']=details
    row['andes_status']=details['status']
    (target/'andes_result.json').write_text(json.dumps(details,default=lambda v:v.item(),allow_nan=False,indent=2))
    return details.get('error')


# TDS REPORT
def write_dynamic_report(root, data):
    import csv
    root=Path(root)
    def table(path):
        with path.open(encoding='utf8',newline='') as f: return list(csv.DictReader(f))
    items=[]
    for s in data['Scenarios']:
        folder=root/s['name']
        info=folder/'andes_result.json'
        if not info.exists(): continue
        r=json.loads(info.read_text())
        case=dict(name=s['name'],params=s,r=r)
        items.append(case)
        if not r['completed']: continue
        metrics=table(folder/'andes_metrics.csv')
        limits=table(folder/'andes_limits.csv')
        units=table(folder/'andes_machines.csv')
        # Limit embedded traces on large grids. Always include extrema.
        chosen=list(dict.fromkeys([r[k]['bus'] for k in ['worst_nadir','worst_rocof','worst_tail']]+
                                  [m['bus'] for m in metrics]))[:12]
        keys=['seconds']+[f'bus_{b}_hz' for b in chosen]+[f'bus_{b}_rocof_hz_s' for b in chosen]
        f=pd.read_csv(folder/'andes_frequency.csv',usecols=keys)
        case.update(metrics=metrics,units=units,limits=limits,buses=chosen,
                    rows={k:f[k].round(9).tolist() for k in keys},
                    screen=json.loads((folder/'result.json').read_text())['screen'])
    if not items: return
    payload=json.dumps(dict(study=data['Study'][0],items=items),allow_nan=False,separators=(',',':'))
    (root/'CapExp_ANDES_Validation.html').write_text(DYNAMIC_PAGE.replace('@@DATA@@',payload.replace('<',r'\u003c')),encoding='utf8')


DYNAMIC_PAGE=r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CapExp · ANDES frequency validation</title>
<style>
:root{--ink:#142f44;--gray:#52697a;--line:#d7e2e7;--bg:#f3f6f6;--teal:#006e65;--red:#ad3325}
*{box-sizing:border-box}body{font:15px/1.5 system-ui,sans-serif;color:var(--ink);background:var(--bg);margin:0}header{background:#102e43;color:white;padding:26px 0 29px}main,.head{width:min(1160px,93vw);margin:auto}.row{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px}
.brand{letter-spacing:2px;text-transform:uppercase;color:#96e0d1;font-size:12px;font-weight:700}
h1{font-size:clamp(25px,4vw,36px);line-height:1.2;font-weight:650;letter-spacing:-1px;margin:10px 0}h2{font-weight:650;font-size:19px;margin:0}p{margin:5px 0;color:var(--gray)}header p{color:#c3d5de}
button,select{font:inherit;font-weight:550;font-size:14px;padding:8px 13px;color:var(--ink);background:white;border:1px solid #b6c9ce;border-radius:6px;cursor:pointer}
button:hover,button.active{color:white;background:var(--teal);border-color:var(--teal)}button:focus-visible,select:focus-visible{outline:3px solid #f9bb38}
main{padding:23px 0 44px}.group{display:flex;gap:6px;flex-wrap:wrap}section,article{background:#fff;border:1px solid var(--line);padding:18px 20px;border-radius:10px}section{margin-top:16px}
#subject{margin:20px 0 12px}#subject h2{font-size:22px}#summary{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
b.value{display:block;font-size:clamp(21px,2.2vw,30px);letter-spacing:-.6px;line-height:1.45;font-variant-numeric:tabular-nums}
small,.hint{color:var(--gray);font-size:13px}article small{display:block;margin-top:5px}.tag{display:inline-block;font-size:11px;letter-spacing:.7px;font-weight:750;padding:3px 8px;border-radius:4px;background:#fff2d4;color:#825500}.FAIL{background:#ffeae5;color:var(--red)}.PASS{background:#dff6ef;color:#006858}
#plots{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin-top:14px}.chart{min-width:0}.chart h3{font-size:14px;margin:0 0 2px}.chart svg{display:block;width:100%;overflow:visible}svg text{font:11px system-ui;fill:#496377}#key{font-size:13px;min-height:1.7em;display:flex;gap:18px;flex-wrap:wrap;margin:3px 0 5px}
.dot{display:inline-block;height:9px;width:9px;border-radius:50%;margin-right:6px}.scroll{overflow:auto}table{width:100%;font-variant-numeric:tabular-nums;border-collapse:collapse;font-size:13px;margin:12px 0}td,th{text-align:right;border-bottom:1px solid #e5ecee;padding:9px 10px;white-space:nowrap}th{background:#f0f5f6;font-weight:600;color:var(--gray)}td:first-child,th:first-child{text-align:left}td.warn{color:var(--red);font-weight:600}td.issues{white-space:normal;text-align:left;min-width:185px}footer{margin-top:20px;font-size:13px}#note{padding:12px 16px;background:#eef5f6;border-left:3px solid #007e75;margin-top:12px;font-size:14px}
[hidden]{display:none!important}@media(max-width:820px){#summary{grid-template-columns:1fr 1fr}#plots{grid-template-columns:1fr}section,article{padding:12px}.row{align-items:flex-start}#subject h2{font-size:19px}}
@media print{header{background:white;color:#153348}header p,.brand{color:#244}button,select{display:none}section{break-inside:avoid}body{background:white}main,.head{width:100%}}
</style></head>
<body><header><div class="head"><div class="brand">CapExp &nbsp; / &nbsp; ANDES time-domain study</div><h1>Frequency after a generator trip</h1><p id="context"></p></div></header>
<main><p><a href="CapExp_Topology.html">View network topology and expansion capacity for each scenario</a></p>
<div class="row"><div class="group" id="cases"></div><button id="save">Export validation JSON</button></div>
<div id="subject" aria-live="polite"></div>
<div id="body"><div id="summary"></div>
<section><div class="row"><h2>Local bus response</h2><div class="group"><select id="bus" aria-label="Bus"></select><button id="zoom">Full duration</button></div></div>
<div id="plots"><div class="chart"><h3>Frequency · Hz</h3><svg id="freq" viewBox="0 0 518 242"></svg></div><div class="chart"><h3>Rate of change · Hz/s</h3><svg id="rate" viewBox="0 0 518 242"></svg></div></div>
<div id="key"></div><div class="hint" id="readout"></div><div id="note"></div></section>
<section><h2>Frequency criteria by bus</h2><p class="hint" id="method"></p><div class="scroll" id="metrics"></div></section>
<section><h2>Response capability</h2><p class="hint">The audit compares modeled inverter output with available MW, rated MVA and usable battery energy. A post-trip synchronous overload requires review against the short-term rating.</p><div class="scroll" id="limits"></div></section>
<section><h2>Machine settings</h2><p id="basis" class="hint"></p><div class="scroll" id="machines"></div></section>
</div><footer><p>CapExp uses GENCLS synchronous generators, TGOV1 governors where enabled, and REGCV1 virtual synchronous inverters where support is assigned. Changes in inverter output are checked after simulation. A resource violation means the simulated response cannot be credited as deliverable.</p><p>Results cover the selected operating point and contingency. They do not establish voltage, thermal or protection security.</p></footer>
</main>
<script>
const study=@@DATA@@, el=id=>document.getElementById(id),fmt=(x,n=3)=>Number(x).toFixed(n);
const colors=['#087b75','#d5890a','#355bc6','#87359a','#69798e','#c34c7d','#3f873e','#005077','#b23422','#677301','#724228','#444'];
let current,zoomed=true;
function span(s){return '<span class="tag '+s+'">'+s+'</span>'}
function table(id,heads,rows){
 const tbl=document.createElement('table');
 for(const [i,row] of [heads,...rows].entries()){
 const tr=tbl.insertRow();
 for(const cell of row){const td=document.createElement(i?'td':'th');td.textContent=Array.isArray(cell)?cell[0]:cell;
 if(Array.isArray(cell))td.className=cell[1];tr.append(td)}}
 el(id).replaceChildren(tbl)
}
function card(title,value,detail,status){return '<article><div class="row">'+title+(status?span(status):'')+'</div><b class="value">'+value+'</b><small>'+detail+'</small></article>'}
const pass=x=>x?'PASS':'FAIL';
function select(i){
 current=study.items[i];const {name,r,metrics,limits,units,buses,screen}=current;
 [...el('cases').children].forEach((b,j)=>{b.classList.toggle('active',i===j);b.setAttribute('aria-pressed',i===j)});
 el('body').hidden=!r.completed; el('subject').replaceChildren();
 if(!r.completed){el('subject').textContent=name+' · INCONCLUSIVE · '+r.error;return}
 const k=r.thresholds,m=r.method;
 el('subject').innerHTML='<div class="row"><h2>'+r.trip+' disconnected at '+fmt(r.event_s,2)+' s &nbsp; '+span(r.status)+'</h2><b>'+fmt(r.lost_mw,2)+' MW lost</b></div><p>Planning hour '+r.hour+' · Event verified in ANDES '+r.version+' · '+r.samples.toLocaleString()+' samples · '+fmt(1000*m.step_s,2)+' ms requested step</p>';
 const f=r.worst_nadir, v=r.worst_rocof,e=r.worst_tail,unsettled=r.unsettled_buses.length;
 const qstat=metrics.some(x=>x.qss_pass==='False')?'FAIL':unsettled?'INCONCLUSIVE':'PASS';
 el('summary').innerHTML=card('Peak |RoCoF|',fmt(Math.abs(v.selected_rocof_hz_s))+' Hz/s',v.bus+' · limit '+k.abs_rocof_hz_s+' Hz/s',pass(v.rocof_pass))+
 card('Nadir',fmt(f.nadir_hz)+' Hz',f.bus+' · floor '+fmt(k.nadir_hz,2)+' Hz',pass(f.nadir_pass))+
 card('Final deviation',fmt(Math.abs(e.final_mean_hz-k.frequency_hz),4)+' Hz',e.bus+' · limit '+k.steady_deviation_hz+' Hz',qstat)+
 card('Unit limits',r.resource_violations.length+' flags',limits.filter(x=>x.violations).length+' of '+limits.length+' units with violations',pass(!r.resource_violations.length))
 el('bus').replaceChildren(new Option(metrics.length>4?'Compare critical buses':'Compare buses',''));
 for(const b of buses)el('bus').add(new Option(b,b));
 el('method').textContent='The decision uses '+(m.rocof_method==='sampled'?'adjacent-sample':'sliding-window')+' RoCoF. The second estimate uses a '+m.window_s+' s window. The final '+m.tail_s+' s must stay within a '+m.settle_hz+' Hz peak-to-peak range.';
 const cell=(v,ok)=>[v,ok==='False'?'warn':''];
 table('metrics',['Bus','Nadir (Hz)','Time (s)','Sampled (Hz/s)','Window (Hz/s)','Final mean (Hz)','Settled','Result'],metrics.map(a=>[a.bus,cell(fmt(a.nadir_hz),a.nadir_pass),fmt(a.nadir_time_s),cell(fmt(a.sampled_rocof_hz_s),m.rocof_method==='sampled'?a.rocof_pass:'True'),cell(fmt(a.window_rocof_hz_s),m.rocof_method==='window'?a.rocof_pass:'True'),cell(fmt(a.final_mean_hz,4),a.qss_pass),a.settled==='True'?'Yes':'No',[([a.qss_pass,a.nadir_pass,a.rocof_pass].includes('False')?'FAIL':a.qss_pass?'PASS':'INCONCLUSIVE'),[a.qss_pass,a.nadir_pass,a.rocof_pass].includes('False')?'warn':'']]));
 table('limits',['Unit','Initial MW','Peak MW after trip','Available MW','Peak MVA','Rated MVA','Checks'],limits.map(a=>[a.unit_id,fmt(a.ac_mw,2),fmt(a.max_mw,2),fmt(a.available_mw,2),fmt(a.peak_mva,2),fmt(a.sn_mva,2),[a.violations||a.review||'No flag',(a.violations||a.review)?'warn issues':'issues']]));
 el('basis').textContent='Allocation base '+fmt(r.allocation_base_mw,2)+' MW · Network base '+r.network_mva+' MVA · Slack adjustment '+fmt(r.slack_adjustment_mw,4)+' MW at '+r.slack;
 table('machines',['Unit','Bus','Model','Installed MW','M (s) on MW base','1/R on MW base','Network M (s)','Network 1/R'],units.map(a=>[a.unit_id,a.bus,a.model,fmt(a.capacity_mw,2),fmt(a.m_on_mw_base_s),fmt(a.inverse_droop_on_mw_base),fmt(a.m_network_s),fmt(a.gain_network)]));
 el('note').textContent='Frequency criteria · '+r.frequency_status+'     /     Online rotor separation · '+fmt(r.max_online_sg_spread_deg,2)+'°     /     Terminal voltages · '+fmt(r.min_voltage_pu)+'–'+fmt(r.max_voltage_pu)+' pu. '+(r.sg_overload_review?.length?'Review short-term MVA ratings for '+r.sg_overload_review.map(x=>x.unit_id).join(', ')+'. ':'')+(unsettled?unsettled+' buses did not settle. ':'')+(r.resource_violations.length?'Review unit limits before crediting the simulated response.':'');
 plot()
}
function plot(){
 const {buses,rows,r}=current, active=el('bus').value?[el('bus').value]:buses.slice(0,4),t=rows.seconds;
 const start=zoomed?Math.max(0,r.event_s-.16):0, end=zoomed?Math.min(r.end_s,r.event_s+1.45):r.end_s;
 let first=t.findIndex(x=>x>=start),last=t.findIndex(x=>x>end); if(last<0)last=t.length;
 const X=x=>57+446*(x-start)/(end-start),txt=(x,y,s,anchor='middle')=>'<text x="'+x+'" y="'+y+'" text-anchor="'+anchor+'">'+s+'</text>';
 const line=(x,y,a,b,c,d='')=>'<line x1="'+x+'" y1="'+y+'" x2="'+a+'" y2="'+b+'" stroke="'+c+'" stroke-dasharray="'+d+'"/>';
 for(const [id,tail] of [['freq','_hz'],['rate','_rocof_hz_s']]){
 let series=active.map(b=>rows['bus_'+b+tail]),lim=r.thresholds;
 let guides=id==='freq'?[lim.nadir_hz,lim.frequency_hz-lim.steady_deviation_hz,lim.frequency_hz]:[-lim.abs_rocof_hz_s,lim.abs_rocof_hz_s];
 let hi=Math.max(...guides),lo=Math.min(...guides);
 for(const a of series)for(let i=first;i<last;i++){lo=Math.min(lo,a[i]);hi=Math.max(hi,a[i])}
 let pad=(hi-lo)*.09;hi+=pad;lo-=pad;const Y=y=>202-179*(y-lo)/(hi-lo);
 let svg='';
 for(let j=0;j<=4;j++){let v=lo+j*(hi-lo)/4,y=Y(v);svg+=line(57,y,503,y,'#dce5eb')+txt(50,y+4,fmt(v,2),'end')+txt(57+446*j/4,220,fmt(start+j*(end-start)/4,2))}
 for(const g of guides)svg+=line(57,Y(g),503,Y(g),g===lim.frequency_hz?'#839399':'#bc4c3e','5 4');
 svg+=line(X(r.event_s),19,X(r.event_s),202,'#466374','3 4')+txt(X(r.event_s)+4,13,'Trip','start')+txt(275,239,'Seconds');
 for(const [j,a] of series.entries()){
 let pts='';for(let i=first;i<last;i++)pts+=fmt(X(t[i]),2)+','+fmt(Y(a[i]),2)+' ';
 svg+='<polyline fill="none" points="'+pts+'" stroke="'+colors[buses.indexOf(active[j])]+'" stroke-width="1.9" stroke-linejoin="round"/>'}
 el(id).innerHTML=svg+'<line id="cursor'+id+'" y1="18" y2="202" stroke="#43616e" visibility="hidden"/>';
 el(id).onpointermove=ev=>{
 const rect=el(id).getBoundingClientRect(),v=(ev.clientX-rect.left)/rect.width*518;
 const x=start+(end-start)*Math.min(1,Math.max(0,(v-57)/446));
 let l=first,h=last-1;while(l<h){let mid=(l+h)>>1;if(t[mid]<x)l=mid+1;else h=mid}
 for(const n of ['freq','rate']){const z=el('cursor'+n);z.setAttribute('visibility','visible');for(const k of ['x1','x2'])z.setAttribute(k,X(t[l]))}
 el('readout').textContent=fmt(t[l],4)+' s  ·  '+active.map(b=>b+'   '+fmt(rows['bus_'+b+'_hz'][l])+' Hz   /   '+fmt(rows['bus_'+b+'_rocof_hz_s'][l])+' Hz/s').join('   ·   ')
 }
 }
 el('key').innerHTML=active.map(b=>'<span><i class="dot" style="background:'+colors[buses.indexOf(b)]+'"></i>'+b+'</span>').join('')+'<span>Red dashes show limits</span>';
 el('readout').textContent='Move over a curve to read local frequency and sampled RoCoF. '+(current.metrics.length>active.length?'All buses are evaluated in the table.':'');
 el('zoom').textContent=zoomed?'Full duration':'Zoom to trip'
}
el('context').textContent=study.study.system_id+'   ·   '+study.study.nominal_hz+' Hz   ·   '+study.items.length+' scenarios   ·   '+(study.items[0].r.parameters==='illustrative'?'Illustrative network and control settings':'User-provided dynamic settings');
study.items.forEach((a,i)=>{let b=document.createElement('button');b.textContent=a.name;b.onclick=()=>select(i);el('cases').append(b)});
el('zoom').onclick=()=>{zoomed=!zoomed;plot()};el('bus').onchange=plot;
el('save').onclick=()=>{let a=document.createElement('a');let url=URL.createObjectURL(new Blob([JSON.stringify(current,null,2)],{type:'application/json'}));a.href=url;a.download=current.name+'_ANDES.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1500)};
select(0)
</script></body></html>"""


# TOPOLOGY BEGIN
"""Plot custom-grid investment results and write an offline scenario viewer.

Uses only effective system.json and audited solver tables; no benchmark constants.
Run `python topology.py STUDY_FOLDER` to redraw a saved custom study without solving.
"""
import argparse
import base64
import json
from pathlib import Path

import numpy as np
import pandas as pd


def layout(data):
    """Deterministic schematic positions, independent of scenario capacities."""
    ids = [b['bus_id'] for b in data['Buses']]
    n = len(ids)
    angle = np.linspace(np.pi / 2, np.pi / 2 + 2 * np.pi, n, endpoint=False)
    xy = np.column_stack((np.cos(angle), np.sin(angle))) if n > 1 else np.zeros((1, 2))
    if 2 < n <= 200:
        index = {b: i for i, b in enumerate(ids)}
        adjacency = np.zeros((n, n))
        for line in data['Lines']:
            u, v = index[line['from_bus']], index[line['to_bus']]
            adjacency[u, v] = adjacency[v, u] = 1
        k = np.sqrt(4 / n)
        for step in range(160):
            delta = xy[:, None, :] - xy[None, :, :]
            distance = np.maximum(np.linalg.norm(delta, axis=2), .01)
            force = (delta * (k*k / distance**2 - adjacency * distance/k)[:, :, None]).sum(axis=1)
            length = np.maximum(np.linalg.norm(force, axis=1), .01)
            xy += force / length[:, None] * np.minimum(length, .12 * (1-step/160))[:, None]
            xy -= xy.mean(axis=0)
    xy /= max(1e-9, np.abs(xy).max())
    # The force layout can collapse short branches in a tight triangle.
    # Separate nearby markers before selecting any scenario-specific labels.
    if 10 < n <= 200:
        spacing = min(.17, 1.25/np.sqrt(n))
        for _ in range(24):
            delta = xy[:, None, :] - xy[None, :, :]
            distance = np.maximum(np.linalg.norm(delta, axis=2), 1e-9)
            separation = np.maximum(0., spacing/distance - 1)
            xy += .48 * (delta*separation[:, :, None]).sum(axis=1)
    return {b: xy[i].tolist() for i, b in enumerate(ids)}


def payload(data, scenario, frames, output, positions):
    assets, lines, loads = frames['assets'], frames['lines'], frames['loads']
    stores = {r['unit_id'] for r in data['Storage']}
    units = []
    for uid, r in assets.iterrows():
        units.append(dict(unit_id=str(uid), bus=str(r['bus']), technology=str(r['carrier']),
                          storage=uid in stores, **{k: float(r[k]) for k in
                          ('existing_mw', 'new_mw', 'capacity_mw', 'energy_mwh')}))
    buses = []
    for bus in data['Buses']:
        bid = bus['bus_id']
        row = dict(bus_id=bid, position=positions[bid], peak_load_mw=float(loads[bid].max()))
        for kind, storage in [('generation', False), ('storage', True)]:
            group = [r for r in units if r['bus'] == bid and r['storage'] == storage]
            row[kind] = {k: sum(r[k] for r in group) for k in
                         ('existing_mw', 'new_mw', 'capacity_mw', 'energy_mwh')}
        buses.append(row)
    branches = [dict(line_id=str(lid), from_bus=str(r['from_bus']), to_bus=str(r['to_bus']),
                     **{k: float(r[k]) for k in ('existing_mw', 'new_mw', 'capacity_mw')})
                for lid, r in lines.iterrows()]
    return dict(system_id=data['Study'][0]['system_id'], scenario=scenario,
                solver_status=output['solver']['status'], units=units, buses=buses, lines=branches,
                hours=len(data['Profiles']), hour_weight=data['Study'][0]['annual_hours']/len(data['Profiles']),
                summary=output.get('summary', {}),
                scope='Capacity planning schematic. Positions are not geographic; lines are not power-flow arrows.',
                power_unit='MW', energy_unit='MWh', generation_excludes_storage=True)


def compact_buses(ax, buses, xy, key, lines):
    """Keep the network legible by labelling only nonzero investments or ratings."""
    from matplotlib.transforms import Bbox
    for dim, setter in enumerate((ax.set_xlim, ax.set_ylim)):
        vals = [p[dim] for p in xy.values()]
        pad = max(.18, (max(vals)-min(vals)) * (.16 if dim == 0 else .10))
        setter(min(vals)-pad, max(vals)+pad)

    # Reserve space for bus IDs and choose a nearby callout away from branches.
    scale = ax.figure.dpi / 72
    centers = {bid: ax.transData.transform(p)/scale for bid, p in xy.items()}
    occupied = []
    for row in buses:
        bid = row['bus_id']
        x, y = centers[bid]
        w = max(11, 3.5*len(bid)+4)
        occupied.append(Bbox.from_extents(x-w, y-11, x+w, y+11))
        active = any(row[t][key] > 1e-6 for t in ('generation', 'storage'))
        ax.text(*xy[bid], bid, ha='center', va='center', weight='bold', color='white',
                fontsize=9, zorder=5, bbox=dict(boxstyle='round,pad=.36',
                facecolor='#007067' if active else '#18384e', edgecolor='white', linewidth=1))
    paths = np.vstack([np.linspace(centers[l['from_bus']], centers[l['to_bus']], 30)
                       for l in lines])
    bounds = ax.bbox.extents / scale
    for row in buses:
        bid = row['bus_id']
        parts = [f"{label} {row[t][key]:,.1f} MW" for label, t in
                 [('Gen', 'generation'), ('BESS', 'storage')] if row[t][key] > 1e-6]
        if not parts:
            continue
        x, y = centers[bid]
        w, h = 2.35*max(map(len, parts))+4, 5*len(parts)+3
        best = None
        for dy in (0, h+14, -h-14, h+34, -h-34):
            for dx in (0, w+14, -w-14):
                box = Bbox.from_extents(x+dx-w, y+dy-h, x+dx+w, y+dy+h)
                overflow = not (bounds[0] <= box.x0 and box.x1 <= bounds[2] and
                                bounds[1] <= box.y0 and box.y1 <= bounds[3])
                crossed = np.sum(np.all(abs(paths-[x+dx, y+dy]) < [w, h], axis=1))
                score = 10000*overflow + 1000*box.count_overlaps(occupied) + 15*crossed + np.hypot(dx, dy)
                if best is None or score < best[0]:
                    best = score, dx, dy, box
        score, dx, dy, box = best
        if score >= 1000:
            continue  # Full precision by bus remains in the adjacent table.
        occupied.append(box)
        ax.annotate('\n'.join(parts), xy[bid], xytext=(dx, dy), textcoords='offset points',
                    ha='center', va='center', fontsize=8, color='#005e55', zorder=4,
                    bbox=dict(boxstyle='round,pad=.26', facecolor='white', edgecolor='#bfdad6'),
                    arrowprops=dict(arrowstyle='-', color='#007067', shrinkB=8))


def figure(item, mode='added'):
    # Import lazily so validation remains usable without a plotting environment.
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.patches import FancyArrowPatch
    from matplotlib import patheffects

    key = 'new_mw' if mode == 'added' else 'capacity_mw'
    label = 'New capacity' if mode == 'added' else 'Total installed capacity'
    buses, lines = item['buses'], item['lines']
    height = max(7.2, .25 * len(buses) + 2.8)
    fig = Figure(figsize=(15, height), facecolor='#f5f8fa')
    FigureCanvasAgg(fig)
    ax = fig.add_axes([.025, .14, .59, .69])
    tab = fig.add_axes([.655, .17, .33, .64])
    ax.set_axis_off()
    tab.set_axis_off()
    xy = {r['bus_id']: np.array(r['position']) for r in buses}
    grouped = {}
    for line in lines:
        grouped.setdefault(tuple(sorted((line['from_bus'], line['to_bus']))), []).append(line)
    for (u, v), group in grouped.items():
        a, b = xy[u], xy[v]
        for i, line in enumerate(group):
            rad = (i - (len(group)-1)/2) * .24
            upgraded = line['new_mw'] > 1e-6
            color = '#007c72' if upgraded else '#9aa9b4'
            ax.add_patch(FancyArrowPatch(a, b, arrowstyle='-', connectionstyle=f'arc3,rad={rad}',
                         linewidth=2.5 if upgraded else 1.5, color=color, zorder=1))
            if len(lines) <= 18:
                delta = b-a
                mid = (a+b)/2 + rad*.5*np.array([delta[1], -delta[0]])
                if len(group) == 1:
                    normal = np.array([delta[1], -delta[0]]) / max(1e-9, np.linalg.norm(delta))
                    mid += normal * (.14 if mid @ normal >= 0 else -.14)
                text = f"{line['line_id']}  +{line['new_mw']:.1f} / {line['capacity_mw']:.1f} MW"
                ax.text(*mid, text, fontsize=8, ha='center', va='center', color='#476073', zorder=2,
                        bbox=dict(facecolor='#f5f8fa', edgecolor='none', pad=2))
    compact = len(buses) > 10
    if compact:
        compact_buses(ax, buses, xy, key, lines)
    for row in ([] if compact else buses):
        bid = row['bus_id']
        x, y = xy[bid]
        ax.plot([x-.055, x+.055], [y, y], color='#18384e', linewidth=6, solid_capstyle='round', zorder=4)
        title = ax.annotate(bid, (x, y), xytext=(0, 12), textcoords='offset points',
                            ha='center', fontsize=10, weight='bold', color='#18384e', zorder=5)
        text = f"Gen {'+' if mode == 'added' else ''}{row['generation'][key]:.1f} MW"
        for unit in item['units']:
            if unit['bus'] == bid:
                if mode == 'added' and abs(unit[key]) < 1e-6:
                    continue
                tech = 'BESS' if unit['storage'] else unit['technology']
                text += f"\n{unit['unit_id']} · {tech} {'+' if mode == 'added' else ''}{unit[key]:.1f} MW"
        artist = ax.annotate(text, (x, y), xytext=(0, -14), textcoords='offset points',
                             ha='center', va='top', fontsize=8, color='#007067', zorder=5,
                             bbox=dict(facecolor='#f5f8fa', edgecolor='none', pad=1))
        for t in (title, artist):
            t.set_path_effects([patheffects.withStroke(linewidth=3, foreground='#f5f8fa')])
    if not compact:
        ax.set_xlim(-1.45, 1.45)
        ax.set_ylim(-1.4, 1.4)
        ax.set_aspect('equal')
    rows = [[r['bus_id'], f"{r['generation'][key]:.2f}", f"{r['storage'][key]:.2f}",
             f"{r['peak_load_mw']:.2f}"] for r in buses]
    prefix = 'Added' if mode == 'added' else 'Installed'
    table = tab.table(cellText=rows, colLabels=['Bus', prefix+'\nGen MW', prefix+'\nBESS MW', 'Peak load MW'],
                      cellLoc='right', colLoc='right', loc='upper center', colWidths=[.31, .21, .22, .26],
                      bbox=[0, 0, 1, 1] if compact else None)
    table.auto_set_font_size(False)
    table.set_fontsize(8)
    table.scale(1, 1.6)
    for (i, j), cell in table.get_celld().items():
        if compact and i == 0:
            cell.set_height(1.6*cell.get_height())
        cell.set_edgecolor('#d9e3e8')
        cell.set_facecolor('#e5eff2' if i == 0 else 'white')
        if j == 0:
            cell.get_text().set_ha('left')
    gen = sum(r['generation'][key] for r in buses)
    storage = sum(r['storage'][key] for r in buses)
    fig.text(.035, .945, f"{item['system_id']}  /  {item['scenario']['name']}",
             fontsize=20, weight='bold', color='#18384e')
    fig.text(.035, .9, f"{label}  |  Generation {gen:.2f} MW  |  Battery power {storage:.2f} MW",
             fontsize=12, color='#007067')
    fig.text(.035, .855, f"Economic solver: {item['solver_status']}   ·   Demand factor {item['scenario']['load_factor']:g}"
             f"   ·   {item['hours']} hourly rows × {item['hour_weight']:g} weight",
             fontsize=10, color='#476073')
    legend = ('Teal buses show generation or storage capacity. Teal lines show added ratings.'
              if compact else 'Teal lines show transmission additions. Line labels give added / installed MW.')
    fig.text(.035, .085, legend+' Generation excludes batteries.', fontsize=10, color='#476073')
    fig.text(.035, .045, item['scope'], fontsize=9, color='#476073')
    return fig


def write_topology_scenario(data, scenario, frames, output, target, positions=None):
    target = Path(target)
    item = payload(data, scenario, frames, output, positions if positions is not None else layout(data))
    (target/'topology.json').write_text(json.dumps(item, indent=2, allow_nan=False), encoding='utf-8')
    files = ['topology.json']
    for mode, stem in [('added', 'topology'), ('installed', 'topology_installed')]:
        fig = figure(item, mode)
        try:
            for ext in ('svg', 'png', 'pdf'):
                name = stem+'.'+ext
                fig.savefig(target/name, dpi=150, facecolor=fig.get_facecolor())
                files.append(name)
        finally:
            fig.clear()
    return dict(status='complete', files=files, **{k: item[k] for k in
                ('power_unit', 'energy_unit', 'generation_excludes_storage', 'scope')})


def write_topology_report(root, data):
    from matplotlib.backends.backend_pdf import PdfPages
    root = Path(root)
    entries = []
    errors = json.loads((root/'errors.json').read_text()) if (root/'errors.json').exists() else {}
    for scenario in data['Scenarios']:
        folder = root/scenario['name']
        result = folder/'result.json'
        meta = json.loads(result.read_text()) if result.is_file() else {}
        entry = dict(name=scenario['name'], status='unavailable',
                     error=meta.get('topology_error') or errors.get(scenario['name']) or 'No solved capacity results.')
        if meta.get('topology', {}).get('status') == 'complete':
            entry.update(status='complete', data=json.loads((folder/'topology.json').read_text()), images={})
            for mode, stem in [('added', 'topology'), ('installed', 'topology_installed')]:
                entry['images'][mode] = base64.b64encode((folder/(stem+'.svg')).read_bytes()).decode('ascii')
        entries.append(entry)
    complete = [e for e in entries if e['status'] == 'complete']
    if complete:
        with PdfPages(root/'CapExp_Topologies.pdf') as pdf:
            for entry in complete:
                for mode in ('added', 'installed'):
                    fig = figure(entry['data'], mode)
                    try:
                        pdf.savefig(fig, facecolor=fig.get_facecolor())
                    finally:
                        fig.clear()
    encoded = json.dumps(dict(system_id=data['Study'][0]['system_id'], scenarios=entries), allow_nan=False)
    (root/'CapExp_Topology.html').write_text(TOPOLOGY_PAGE.replace('@@DATA@@', encoded.replace('<', r'\u003c')),
                                           encoding='utf-8')


def regenerate(root):
    """Regenerate figures without changing inputs, dispatch, economic or dynamic status."""
    root = Path(root)
    data = json.loads((root/'system.json').read_text(encoding='utf-8'))
    positions = layout(data)
    for s in data['Scenarios']:
        folder = root/s['name']
        if not (folder/'result.json').is_file():
            continue
        output = json.loads((folder/'result.json').read_text(encoding='utf-8'))
        frames = {k: pd.read_csv(folder/(k+'.csv'), index_col=0,
                                converters={0: str, 'bus': str, 'from_bus': str, 'to_bus': str})
                  for k in ('assets', 'lines', 'loads')}
        output['topology'] = write_topology_scenario(data, s, frames, output, folder, positions)
        output.pop('topology_error', None)
        (folder/'result.json').write_text(json.dumps(output, indent=2, allow_nan=False), encoding='utf-8')
    write_topology_report(root, data)


def topology_main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('study', type=Path, help='Custom study output folder containing system.json')
    args = parser.parse_args()
    regenerate(args.study)
    print(args.study/'CapExp_Topology.html')


TOPOLOGY_PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CapExp | Network expansion</title><style>
*{box-sizing:border-box}body{margin:0;background:#f3f6f7;color:#18384e;font:15px/1.5 system-ui,sans-serif}
main{max-width:1350px;margin:auto;padding:28px}header{background:#123248;color:white;padding:25px;border-radius:12px}
h1{margin:0 0 8px;font-size:30px}h2{font-size:19px}p{margin:6px 0}section{margin-top:18px;padding:20px;background:white;border:1px solid #d9e3e8;border-radius:12px}
.controls{display:flex;gap:16px;flex-wrap:wrap;align-items:center}select,a{font:inherit}select{padding:8px;border-radius:6px;border:1px solid #a6bdc8}a{color:#007067;margin-right:14px}
img{display:block;width:100%;min-width:800px}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;white-space:nowrap;font-variant-numeric:tabular-nums}td,th{padding:9px;text-align:right;border-bottom:1px solid #d9e3e8}td:first-child,th:first-child{text-align:left}th{background:#edf4f6}
#message{padding:12px;background:#edf6f4;border-left:4px solid #007c72}small{color:#476073}[hidden]{display:none!important}@media print{select,.links{display:none}section{break-inside:avoid}main{padding:0}img{min-width:0}}
</style></head><body><main><header><h1>Where to add generation and storage</h1><p id="system"></p><p>Network topology and capacity at each bus, from saved planning results.</p></header>
<section><div class="controls"><label>Scenario <select id="scenario"></select></label><label>Show <select id="mode"><option value="added">New capacity · MW</option><option value="installed">Total installed capacity · MW</option></select></label>
<span class="links"><a href="CapExp_Topologies.pdf">All figures · PDF</a><a id="download" download>Current figure · SVG</a></span></div><p id="message" role="status"></p>
<div id="content"><div class="scroll"><img id="network" alt="Network with generation and battery capacity associated with buses"></div><p><small>Generation excludes batteries. MW denotes power and MWh denotes energy. Positions are schematic; line capacities do not represent power flow. Planning output does not establish dynamic security.</small></p></div></section>
<div id="tables"><section><h2>Resources at each bus</h2><div class="scroll" id="assets"></div></section><section><h2>Transmission corridors</h2><div class="scroll" id="lines"></div></section></div>
<noscript><p>Enable JavaScript to select scenarios, or open CapExp_Topologies.pdf.</p></noscript></main>
<script>
const study=@@DATA@@,el=id=>document.getElementById(id),fmt=x=>Number(x).toFixed(2);
el('system').textContent=study.system_id;
study.scenarios.forEach((s,i)=>el('scenario').add(new Option(s.name,i)));
function table(id,headers,rows){const t=document.createElement('table');for(const [i,row] of [headers,...rows].entries()){const tr=t.insertRow();for(const value of row){const td=document.createElement(i?'td':'th');td.textContent=value;tr.append(td)}}el(id).replaceChildren(t)}
function render(){const entry=study.scenarios[Number(el('scenario').value)],mode=el('mode').value,ok=entry.status==='complete';el('content').hidden=!ok;el('tables').hidden=!ok;el('download').hidden=!ok;
if(!ok){el('message').textContent=entry.name+' · Figures unavailable: '+entry.error;return}
const d=entry.data,s=d.scenario,policies=['renewable','solar','wind'].filter(k=>s[k]!=null).map(k=>k+' '+(100*s[k]).toFixed(2)+'%');
el('message').textContent=entry.name+' · Economic solver: '+d.solver_status+' · Demand factor '+s.load_factor+' · '+d.hours+' hourly rows × '+fmt(d.hour_weight)+' weight'+(policies.length?' · '+s.relation+' '+s.basis+': '+policies.join(', '):'')+(d.summary.total_usd_year!=null?' · Annual cost $'+Number(d.summary.total_usd_year).toLocaleString(undefined,{maximumFractionDigits:0}):'')+' · Same bus positions in every scenario.';
const uri='data:image/svg+xml;base64,'+entry.images[mode];el('network').src=uri;el('download').href=uri;el('download').download=entry.name+'_'+mode+'.svg';
table('assets',['Bus','Resource','Technology','Existing MW','Added MW','Installed MW','Battery MWh'],d.units.map(u=>[u.bus,u.unit_id,u.storage?'battery':u.technology,fmt(u.existing_mw),fmt(u.new_mw),fmt(u.capacity_mw),u.storage?fmt(u.energy_mwh):'—']));
table('lines',['Line','From','To','Existing MW','Added MW','Installed MW'],d.lines.map(l=>[l.line_id,l.from_bus,l.to_bus,fmt(l.existing_mw),fmt(l.new_mw),fmt(l.capacity_mw)]));}
el('scenario').onchange=render;el('mode').onchange=render;render();
</script></body></html>'''


# TOPOLOGY END

# CUSTOM
def execute(path,out,validate_only=False,override=None,timeout=1800,gap=1e-4,andes_path=None,template=None,primary=False):
    raw,sha=read_file(path)
    require(isinstance(raw,dict),'Supply a system object with named tables')
    if override:
        # Explicit, whole-table replacement for a chat request, never a hidden merge.
        patch,_=read_file(override)
        require(isinstance(patch,dict) and set(patch)<=set(['Scenarios','Frequency']),
                'Custom --config must hold Scenarios and/or Frequency replacements')
        raw.update(patch)
    data=validate_grid(raw)
    if primary:
        caps=inverter_limits(data,primary_controls(data))
        require(not template and (andes_path is None or str(andes_path)=='off'),
                'Hourly primary response uses scheduled gains. Separate ANDES parameters need a separate study.')
    if template:
        require(andes_path is None,'Request a new parameter template or run ANDES separately.')
        with Path(template).open('x',encoding='utf-8') as dest:
            dest.write(encode(dynamics_template(data))+'\n')
        print('Illustrative ANDES parameters written to',template)
        return 0
    if andes_path is None and not primary:
        paired=Path(path).with_suffix('.andes.json')
        if paired!=Path(path) and paired.is_file(): andes_path=paired
    if str(andes_path)=='off': andes_path=None
    if andes_path:
        d,digest=dynamics_config(data,andes_path)
    identity=dict(system=data['Study'][0],source_sha256=sha,
        rows={k:len(v) for k,v in data.items()},scenarios=[r['name'] for r in data['Scenarios']],
        uncapped_solar_buses=sorted({r['bus_id'] for r in data['Generators']
                                     if r['technology']=='solar' and r['max_new_mw'] is None}),
        overridden=list(patch) if override else [])
    if primary:
        missing=[u for u,v in caps.items() if not v['both_specified']]
        identity.update(primary_response=True,reserve_duration_s=60,
                        inverter_limits=caps,incomplete_ibr_limits=missing,
                        equipment_review=('Missing inverter ceilings. Treat gains as design requirements.'
                            if missing else 'Specified limits applied. Hardware behavior requires separate validation.'),
                        contingency_set='all individual positive generator and battery injections',
                        simulation='aggregate only, no automatic ANDES companion')
    elif any(r.get(k) is not None for r in data['Generators']+data['Storage']
             for k in ('ibr_m_max_s','ibr_inverse_droop_max')):
        identity['warning']='Unit inverter ceilings apply only with --primary-response.'
    if andes_path:
        identity.update(andes_parameters_sha256=digest,parameter_source=d['parameters'],
                        andes_timing=d['timing'])
    hours=len(data['Profiles'])
    preflight=dict(**identity, hour_weight=data['Study'][0]['annual_hours']/hours,
                   targets=data['Scenarios'], frequency=data['Frequency'],
                   share_unit='fraction', power_unit='MW',
                   scope='Input validation only. Feasibility requires solving.')
    print(encode(preflight),flush=True)
    if validate_only: return 0
    out=Path(out)
    out.mkdir(parents=True,exist_ok=False)
    (out/'system.json').write_text(encode(data))
    (out/'source.json').write_text(encode(identity))
    if andes_path: (out/'andes_parameters.json').write_text(encode(d))
    errors={}
    rows=[]
    positions=layout(data)
    for s in data['Scenarios']:
        name=s['name']
        print(f'Solving {name}',file=sys.stderr,flush=True)
        try:
            summary,frames,checks,solver,oper=optimize_system(data,s,timeout,gap,primary=primary)
            if primary:
                audit,event=check_primary(data,s,frames,summary)
        except (ValueError,RuntimeError,ArithmeticError,np.linalg.LinAlgError) as exc:
            errors[name]=str(exc)
            continue
        output=dict(**identity,scenario=s,solver=solver,checks=checks,summary=summary,
                    versions=dict(scipy=scipy.__version__,numpy=np.__version__,pandas=pd.__version__))
        target=out/name
        target.mkdir()
        row=summary.copy()
        if primary:
            output['primary']=audit
            if event is None:
                row['screen_error']=output['screen_error']=audit['event_error']
                errors[name]=audit['event_error']
            else:
                output['screen']=event
                row.update(trip=event['trip'],trip_hour=event['hour'],lost_mw=event['lost_mw'],
                    limited_nadir_hz=event['limited_nadir_60s_hz'],limited_steady_hz=event['limited_steady_hz'],
                    limited_rocof_hz_s=event['max_sampled_limited_rocof_hz_s'],
                    limited_pass=all(event['limited_checks'].values()))
        elif data['Frequency']:
            try:
                controls=data['Frequency'][0].copy()
                if s.get('trip') is not None: controls['trip']=s['trip']
                c=Controls(nominal_hz=data['Study'][0]['nominal_hz'],**controls)
                if andes_path: c=event_controls(oper,c,d)
                screen,trace,allocation=evaluate(oper,c)
                screen['hour']=int(screen['time'])
                output['screen']=screen
                trace.to_csv(target/'frequency.csv',index=False)
                frames['response']=allocation
                row.update(trip=screen['trip'],trip_hour=screen['hour'],lost_mw=screen['lost_mw'],
                    limited_nadir_hz=screen['limited_nadir_60s_hz'],limited_steady_hz=screen['limited_steady_hz'],
                    limited_rocof_hz_s=screen['max_sampled_limited_rocof_hz_s'],
                    limited_pass=all(screen['limited_checks'].values()))
            except (ValueError,TypeError,RuntimeError,ArithmeticError) as exc:
                output['screen_error']=str(exc)
                row['screen_error']=str(exc)
                errors[name]='Economic solve succeeded. Screen unavailable. '+str(exc)
        for file,frame in frames.items():
            frame.to_csv(target/(file+'.csv'),float_format='%.12g')
        try:
            output['topology']=write_topology_scenario(data,s,frames,output,target,positions)
        except Exception as exc:
            output['topology_error']=str(exc)
            errors[name]=errors.get(name,'')+' Planning completed. Topology unavailable. '+str(exc)
        (target/'result.json').write_text(encode(output))
        if andes_path:
            print(f'Running ANDES for {name}',file=sys.stderr,flush=True)
            error=run_dynamics(data,d,digest,frames,output,row,target)
            if error: errors[name]='Planning completed. ANDES incomplete. '+error
            (target/'result.json').write_text(encode(output))
        print(encode(row),flush=True)
        rows.append(row)
        pd.DataFrame(rows).to_csv(out/'comparison.csv',index=False,float_format='%.12g')
    # Preserve solved economics if rendering fails; unavailable figures are explicit.
    if errors: (out/'errors.json').write_text(encode(errors))
    try:
        write_topology_report(out,data)
    except Exception as exc:
        errors['topology_report_error']=str(exc)
    if andes_path:
        try:
            write_dynamic_report(out,data)
        except Exception as exc:
            errors['report_error']=str(exc)
    if errors:
        (out/'errors.json').write_text(encode(errors))
        print(encode(errors),file=sys.stderr)
    return int(bool(errors))


def main():
    """Expose reproducible tasks and keep each run in a separate folder."""
    cli=argparse.ArgumentParser(description='CapExp • plan capacity, check a dispatch and test corrective options.',
         epilog='With no command, run the 48-hour demo. For the full-year study use paper. Outputs are local CSV and JSON files.')
    modes=cli.add_subparsers(dest='command')
    commands={}
    for name,desc in [
        ('demo','48-hour example with diagnostics and a conditional reserve replan'),
        ('paper','2030 annual IEEE 39-bus study at 30%, 40% and 50% PV capacity'),
        ('study','Choose IEEE benchmark targets or supply a complete JSON list'),
        ('review','Audit a benchmark scenario folder and search for vulnerable hours'),
        ('grid','Validate or solve your own grid from a CapExp JSON or Excel workbook')]:
        p=modes.add_parser(name,help=desc.replace('%','%%'),description=desc)
        p.add_argument('--out',type=Path,help='New directory, defaults to a timestamped folder')
        p.add_argument('--timeout',type=int,default=1800,help='Seconds per optimization solve')
        commands[name]=p
    modes.add_parser('example',help='Print an editable three-bus grid JSON document')
    modes.add_parser('settings',help='Print an editable benchmark scenario JSON document')
    topology=modes.add_parser('topology',help='Regenerate topology figures from a saved custom study without solving')
    topology.add_argument('source',type=Path,help='Output folder containing system.json and scenario tables')
    trace=modes.add_parser('trace',help='Check measured frequency traces in Hz with a seconds column')
    trace.add_argument('file',type=Path)
    trace.add_argument('--event',type=float,required=True)
    for key,value in dict(nominal=60.,window=.5,tail=5.,rocof=.5,nadir=59.5,steady=.2,settle=.02).items():
        trace.add_argument('--'+key,type=float,default=value)
    study=commands['study']
    study.add_argument('--pv',nargs='+',type=float,help='Exact PV shares in percent, default 50')
    study.add_argument('--hours',type=int,help='Number of consecutive hours, default 168')
    study.add_argument('--start',type=int,help='Zero-based hour of 2030, default 0')
    study.add_argument('--load-factor',type=float,help='Demand factor, default 1')
    study.add_argument('--config',type=Path,help='List of scenario objects. See settings for a full example.')
    study.add_argument('--wind',type=Path,help='CSV with 8760 wind_cf entries for configured wind studies')
    study.add_argument('--engine',choices=['auto','highs','structured'],default='auto')
    grid=commands['grid']
    grid.add_argument('file',type=Path)
    grid.add_argument('--primary-response',action='store_true',help='Co-optimize hourly reserve, virtual inertia and droop')
    grid.add_argument('--validate',action='store_true')
    grid.add_argument('--override',type=Path,help='JSON with complete Scenarios and/or Frequency replacements')
    grid.add_argument('--andes',help='ANDES JSON settings, automatically detected as <grid stem>.andes.json, or off')
    grid.add_argument('--andes-template',type=Path,help='Generate a new, illustrative parameter JSON for this grid, then exit')
    grid.add_argument('--gap',type=float,default=.0001)
    review=commands['review']
    review.add_argument('source',type=Path,help='One benchmark scenario folder containing result.json')
    review.add_argument('--wind',type=Path)
    review.add_argument('--controls',type=json.loads,help='Full replacement peak controls as a JSON object')
    review.add_argument('--replan',action='store_true',help='Reoptimize once after a failed peak test using 60 s battery reserve')
    review.add_argument('--battery-test',action='store_true',help='Also test battery-only controls weighted by available reserve')
    args=cli.parse_args(sys.argv[1:] or ['demo'])
    try:
        cmd=args.command
        if cmd=='topology':
            regenerate(args.source)
            print(args.source/'CapExp_Topology.html')
            return 0
        if cmd=='example':
            print(EXAMPLE.strip())
            return 0
        if cmd=='settings':
            print(encode([{**asdict(Scenario(name='PV50')), 'screen':asdict(Controls())}]))
            return 0
        if cmd=='trace':
            options=vars(args).copy()
            path=options.pop('file')
            options.pop('command')
            print(encode(dict(settings=options,results=score(pd.read_csv(path),**options))))
            return 0
        out=args.out or Path('CapExp_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        if args.timeout<=0: raise ValueError('Use a positive timeout')
        if cmd=='grid':
            if not 0<=args.gap<1: raise ValueError('Use a gap fraction in [0,1)')
            if not args.validate and not args.andes_template: print('Output folder',out.resolve(),file=sys.stderr)
            return execute(args.file,out,args.validate,args.override,args.timeout,args.gap,args.andes,args.andes_template,args.primary_response)
        print('Output folder',out.resolve(),file=sys.stderr)
        if cmd=='review':
            result=investigate(args.source,out,args.wind,args.replan,args.battery_test,args.timeout,args.controls)
            print(encode(result))
            return int(bool(result.get('unavailable_events')))
        if cmd=='demo':
            cfg=[dict(name='PV50',hours=48,target_pct=50,screen={})]
        elif cmd=='paper':
            cfg=[dict(name=f'PV{i}',hours=8760,target_pct=i,storage_max_mw=2600,storage_site_limits='notebook',screen={'trip':'gen_5'} if i==30 else {}) for i in (30,40,50)]
        elif args.config:
            if any(x is not None for x in (args.pv,args.hours,args.start,args.load_factor)):
                raise ValueError('Use a complete --config or specify direct study options separately.')
            cfg=json.loads(args.config.read_text(encoding='utf-8'))
        else:
            cfg=[dict(name='PV'+str(int(i) if float(i).is_integer() else i).replace('.','_').replace('-','m'),hours=168 if args.hours is None else args.hours,
                      start=0 if args.start is None else args.start,load_multiplier=1. if args.load_factor is None else args.load_factor,
                      target_pct=i,screen={}) for i in (args.pv or [50])]
        status=experiment(cfg,out,getattr(args,'wind',None),getattr(args,'engine','auto'),args.timeout)
        if status: return status
        if cmd=='demo':
            decision=investigate(out/'PV50',out/'review',replan=True,battery_test=True,timeout=args.timeout)
            print(encode(decision))
            return int(bool(decision.get('unavailable_events')))
        if cmd=='paper':
            ref=json.loads((out/'PV50'/'result.json').read_text())
            delta=ref['summary']['notebook_style_objective_usd_year']-2896901898.84114
            print('50% notebook objective difference in USD',round(delta,4))
            if abs(delta)>4.: raise RuntimeError('Check reconstruction against the saved notebook objective')
            for target in ('PV30','PV40','PV50'):
                decision=investigate(out/target,out/('review_'+target),timeout=args.timeout)
                print(encode(decision))
                status |= int(bool(decision.get('unavailable_events')))
        return status
    except (OSError,TypeError,KeyError,ValueError,RuntimeError,ArithmeticError,np.linalg.LinAlgError) as exc:
        print('Request incomplete.',exc,file=sys.stderr)
        return 2



# Adapted planning data and model license
# BSD 3-Clause License
#
# Copyright (c) 2026, Prasant Basnet
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are met:
#
# 1. Redistributions of source code must retain the above copyright notice, this
#    list of conditions and the following disclaimer.
#
# 2. Redistributions in binary form must reproduce the above copyright notice,
#    this list of conditions and the following disclaimer in the documentation
#    and/or other materials provided with the distribution.
#
# 3. Neither the name of the copyright holder nor the names of its
#    contributors may be used to endorse or promote products derived from
#    this software without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
# DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
# FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
# DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
# SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
# CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
# OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.


EXAMPLE = r"""{
  "Study": [
    {
      "system_id": "Demo_3bus",
      "base_mva": 100,
      "annual_hours": 8760,
      "nominal_hz": 60
    }
  ],
  "Buses": [
    {
      "bus_id": "North",
      "load_mw": 0,
      "load_profile": null
    },
    {
      "bus_id": "Coast",
      "load_mw": 30,
      "load_profile": "Coast_load"
    },
    {
      "bus_id": "Metro",
      "load_mw": 90,
      "load_profile": "City_load"
    }
  ],
  "Lines": [
    {
      "line_id": "L12",
      "from_bus": "North",
      "to_bus": "Coast",
      "x_pu": 0.08,
      "existing_mw": 28,
      "max_new_mw": 50,
      "annual_usd_mw": 8400
    },
    {
      "line_id": "L23",
      "from_bus": "Coast",
      "to_bus": "Metro",
      "x_pu": 0.1,
      "existing_mw": 32,
      "max_new_mw": 70,
      "annual_usd_mw": 11000
    },
    {
      "line_id": "L13",
      "from_bus": "North",
      "to_bus": "Metro",
      "x_pu": 0.16,
      "existing_mw": 30,
      "max_new_mw": 45,
      "annual_usd_mw": 10500
    }
  ],
  "Generators": [
    {
      "unit_id": "G1",
      "bus_id": "North",
      "technology": "CCGT",
      "kind": "sync",
      "renewable": "no",
      "existing_mw": 40,
      "min_new_mw": 0,
      "max_new_mw": 55,
      "annual_usd_mw": 99000,
      "variable_usd_mwh": 41,
      "availability": null
    },
    {
      "unit_id": "G2",
      "bus_id": "Metro",
      "technology": "OCGT",
      "kind": "sync",
      "renewable": "no",
      "existing_mw": 25,
      "min_new_mw": 0,
      "max_new_mw": 70,
      "annual_usd_mw": 68000,
      "variable_usd_mwh": 93,
      "availability": null
    },
    {
      "unit_id": "PV1",
      "bus_id": "Metro",
      "technology": "solar",
      "kind": "ibr",
      "renewable": "yes",
      "existing_mw": 0,
      "min_new_mw": 0,
      "max_new_mw": 95,
      "annual_usd_mw": 76000,
      "variable_usd_mwh": 0,
      "availability": "PV_metro"
    },
    {
      "unit_id": "PV2",
      "bus_id": "North",
      "technology": "solar",
      "kind": "ibr",
      "renewable": "yes",
      "existing_mw": 0,
      "min_new_mw": 0,
      "max_new_mw": 50,
      "annual_usd_mw": 87000,
      "variable_usd_mwh": 0,
      "availability": "PV_north"
    },
    {
      "unit_id": "W1",
      "bus_id": "Coast",
      "technology": "wind",
      "kind": "ibr",
      "renewable": "yes",
      "existing_mw": 0,
      "min_new_mw": 0,
      "max_new_mw": 85,
      "annual_usd_mw": 142000,
      "variable_usd_mwh": 0,
      "availability": "Wind_coast"
    }
  ],
  "Storage": [
    {
      "unit_id": "B1",
      "bus_id": "Metro",
      "existing_mw": 0,
      "min_new_mw": 0,
      "max_new_mw": 60,
      "duration_h": 4,
      "annual_usd_mw": 99000,
      "charge_eff": 0.95,
      "discharge_eff": 0.94,
      "soc_floor": 0.1,
      "start_soc": 0.5
    },
    {
      "unit_id": "B2",
      "bus_id": "North",
      "existing_mw": 0,
      "min_new_mw": 0,
      "max_new_mw": 30,
      "duration_h": 2,
      "annual_usd_mw": 74000,
      "charge_eff": 0.96,
      "discharge_eff": 0.96,
      "soc_floor": 0.15,
      "start_soc": 0.4
    }
  ],
  "Scenarios": [
    {
      "name": "Reference",
      "load_factor": 1,
      "basis": "capacity",
      "relation": "at_least",
      "renewable": null,
      "solar": null,
      "wind": null,
      "storage_min_mw": null,
      "storage_max_mw": null
    },
    {
      "name": "Clean68",
      "load_factor": 1,
      "basis": "energy",
      "relation": "at_least",
      "renewable": 0.68,
      "solar": 0.2,
      "wind": 0.15,
      "storage_min_mw": 15,
      "storage_max_mw": null
    },
    {
      "name": "Growth",
      "load_factor": 1.1,
      "basis": "energy",
      "relation": "at_least",
      "renewable": 0.68,
      "solar": 0.2,
      "wind": 0.15,
      "storage_min_mw": 15,
      "storage_max_mw": null
    }
  ],
  "Frequency": [
    {
      "trip": "largest",
      "hour": null,
      "rocof_limit_hz_s": 0.5,
      "nadir_drop_limit_hz": 0.5,
      "steady_limit_hz": 0.2,
      "damping_pu": 1,
      "governor_s": 5,
      "turbine_fraction": 0.3,
      "sg_m_s": 8,
      "sg_inverse_droop": 20,
      "ibr_m_s": null,
      "ibr_inverse_droop": null
    }
  ],
  "Profiles": [
    {
      "hour": 1,
      "Coast_load": 0.62,
      "City_load": 0.53,
      "PV_metro": 0,
      "PV_north": 0,
      "Wind_coast": 0.57
    },
    {
      "hour": 2,
      "Coast_load": 0.6,
      "City_load": 0.5,
      "PV_metro": 0,
      "PV_north": 0,
      "Wind_coast": 0.6
    },
    {
      "hour": 3,
      "Coast_load": 0.59,
      "City_load": 0.47,
      "PV_metro": 0,
      "PV_north": 0,
      "Wind_coast": 0.57
    },
    {
      "hour": 4,
      "Coast_load": 0.59,
      "City_load": 0.49,
      "PV_metro": 0,
      "PV_north": 0,
      "Wind_coast": 0.55
    },
    {
      "hour": 5,
      "Coast_load": 0.63,
      "City_load": 0.55,
      "PV_metro": 0,
      "PV_north": 0,
      "Wind_coast": 0.52
    },
    {
      "hour": 6,
      "Coast_load": 0.68,
      "City_load": 0.62,
      "PV_metro": 0,
      "PV_north": 0,
      "Wind_coast": 0.4
    },
    {
      "hour": 7,
      "Coast_load": 0.71,
      "City_load": 0.67,
      "PV_metro": 0.03,
      "PV_north": 0.01,
      "Wind_coast": 0.32
    },
    {
      "hour": 8,
      "Coast_load": 0.76,
      "City_load": 0.7,
      "PV_metro": 0.14,
      "PV_north": 0.09,
      "Wind_coast": 0.3
    },
    {
      "hour": 9,
      "Coast_load": 0.8,
      "City_load": 0.74,
      "PV_metro": 0.36,
      "PV_north": 0.25,
      "Wind_coast": 0.27
    },
    {
      "hour": 10,
      "Coast_load": 0.87,
      "City_load": 0.77,
      "PV_metro": 0.58,
      "PV_north": 0.52,
      "Wind_coast": 0.32
    },
    {
      "hour": 11,
      "Coast_load": 0.92,
      "City_load": 0.8,
      "PV_metro": 0.76,
      "PV_north": 0.73,
      "Wind_coast": 0.37
    },
    {
      "hour": 12,
      "Coast_load": 0.95,
      "City_load": 0.81,
      "PV_metro": 0.88,
      "PV_north": 0.79,
      "Wind_coast": 0.35
    },
    {
      "hour": 13,
      "Coast_load": 0.99,
      "City_load": 0.82,
      "PV_metro": 0.95,
      "PV_north": 0.85,
      "Wind_coast": 0.36
    },
    {
      "hour": 14,
      "Coast_load": 1,
      "City_load": 0.85,
      "PV_metro": 0.91,
      "PV_north": 0.8,
      "Wind_coast": 0.38
    },
    {
      "hour": 15,
      "Coast_load": 0.94,
      "City_load": 0.87,
      "PV_metro": 0.82,
      "PV_north": 0.69,
      "Wind_coast": 0.35
    },
    {
      "hour": 16,
      "Coast_load": 0.9,
      "City_load": 0.9,
      "PV_metro": 0.67,
      "PV_north": 0.56,
      "Wind_coast": 0.31
    },
    {
      "hour": 17,
      "Coast_load": 0.87,
      "City_load": 0.94,
      "PV_metro": 0.43,
      "PV_north": 0.37,
      "Wind_coast": 0.24
    },
    {
      "hour": 18,
      "Coast_load": 0.89,
      "City_load": 0.97,
      "PV_metro": 0.18,
      "PV_north": 0.11,
      "Wind_coast": 0.21
    },
    {
      "hour": 19,
      "Coast_load": 0.94,
      "City_load": 1,
      "PV_metro": 0.04,
      "PV_north": 0.01,
      "Wind_coast": 0.19
    },
    {
      "hour": 20,
      "Coast_load": 0.9,
      "City_load": 0.97,
      "PV_metro": 0,
      "PV_north": 0,
      "Wind_coast": 0.24
    },
    {
      "hour": 21,
      "Coast_load": 0.86,
      "City_load": 0.91,
      "PV_metro": 0,
      "PV_north": 0,
      "Wind_coast": 0.31
    },
    {
      "hour": 22,
      "Coast_load": 0.81,
      "City_load": 0.8,
      "PV_metro": 0,
      "PV_north": 0,
      "Wind_coast": 0.41
    },
    {
      "hour": 23,
      "Coast_load": 0.72,
      "City_load": 0.67,
      "PV_metro": 0,
      "PV_north": 0,
      "Wind_coast": 0.48
    },
    {
      "hour": 24,
      "Coast_load": 0.67,
      "City_load": 0.56,
      "PV_metro": 0,
      "PV_north": 0,
      "Wind_coast": 0.53
    }
  ]
}"""


NETWORK = r"""{
 "demand": [
  0.0,
  0.0,
  600.0,
  450.0,
  0.0,
  0.0,
  233.8,
  522.0,
  0.0,
  0.0,
  0.0,
  120.0,
  0.0,
  0.0,
  320.0,
  329.0,
  0.0,
  158.0,
  0.0,
  680.0,
  274.0,
  0.0,
  247.5,
  308.6,
  224.0,
  139.0,
  281.0,
  206.0,
  283.5,
  0.0,
  80.0,
  0.0,
  0.0,
  0.0,
  0.0,
  0.0,
  0.0,
  0.0,
  400.0
 ],
 "lines": [
  [
   1.0,
   2.0,
   0.0411
  ],
  [
   1.0,
   39.0,
   0.025
  ],
  [
   2.0,
   3.0,
   0.0151
  ],
  [
   2.0,
   25.0,
   0.0086
  ],
  [
   2.0,
   30.0,
   0.0181
  ],
  [
   3.0,
   4.0,
   0.0213
  ],
  [
   3.0,
   18.0,
   0.0133
  ],
  [
   4.0,
   5.0,
   0.0128
  ],
  [
   4.0,
   14.0,
   0.0129
  ],
  [
   5.0,
   6.0,
   0.0026
  ],
  [
   5.0,
   8.0,
   0.0112
  ],
  [
   6.0,
   7.0,
   0.0092
  ],
  [
   6.0,
   11.0,
   0.0082
  ],
  [
   6.0,
   31.0,
   0.025
  ],
  [
   7.0,
   8.0,
   0.0046
  ],
  [
   8.0,
   9.0,
   0.0363
  ],
  [
   9.0,
   39.0,
   0.025
  ],
  [
   10.0,
   11.0,
   0.0043
  ],
  [
   10.0,
   13.0,
   0.0043
  ],
  [
   10.0,
   32.0,
   0.02
  ],
  [
   12.0,
   11.0,
   0.0435
  ],
  [
   12.0,
   13.0,
   0.0435
  ],
  [
   13.0,
   14.0,
   0.0101
  ],
  [
   14.0,
   15.0,
   0.0217
  ],
  [
   15.0,
   16.0,
   0.0094
  ],
  [
   16.0,
   17.0,
   0.0089
  ],
  [
   16.0,
   19.0,
   0.0195
  ],
  [
   16.0,
   21.0,
   0.0135
  ],
  [
   16.0,
   24.0,
   0.0059
  ],
  [
   17.0,
   18.0,
   0.0082
  ],
  [
   17.0,
   27.0,
   0.0173
  ],
  [
   19.0,
   20.0,
   0.0138
  ],
  [
   19.0,
   33.0,
   0.0142
  ],
  [
   20.0,
   34.0,
   0.018
  ],
  [
   21.0,
   22.0,
   0.014
  ],
  [
   22.0,
   23.0,
   0.0096
  ],
  [
   22.0,
   35.0,
   0.0143
  ],
  [
   23.0,
   24.0,
   0.035
  ],
  [
   23.0,
   36.0,
   0.0272
  ],
  [
   25.0,
   26.0,
   0.0323
  ],
  [
   25.0,
   37.0,
   0.0232
  ],
  [
   26.0,
   27.0,
   0.0147
  ],
  [
   26.0,
   28.0,
   0.0474
  ],
  [
   26.0,
   29.0,
   0.0625
  ],
  [
   28.0,
   29.0,
   0.0151
  ],
  [
   29.0,
   38.0,
   0.0156
  ]
 ],
 "sha256": {
  "case39.mat": "a4a90f230e26dd319ecc38606e7b85aba7297db4a2e6620b789e246e7cca37d9",
  "hourly_solar_gen.xlsx": "968603a0e87636efcb32d3fb07174d809f1fc2034deab8f1453f648c9aceb653",
  "system_hourly_load_fixed.csv": "57711e316a735ca8b9159ab9ab7f05a87dc9288244ab2e303eaf8431109649aa"
 }
}"""


PROFILES = r"""load,pv
0.478790559,0
0.463551928,0
0.45209279899999999,0
0.44574001800000002,0
0.448393712,0
0.46130030999999999,0
0.47830806999999997,0.0002168323544691681
0.49346628599999998,0.008073794911080406
0.50645329900000002,0.076446796457891056
0.51473603800000001,0.19517957094343677
0.51944031199999996,0.30903600224243583
0.52124964799999995,0.4006463878884996
0.51948051900000003,0.46928208311686864
0.52346105899999995,0.41393773425965907
0.539061558,0.26802350154534244
0.56772948400000001,0.080160463280119193
0.61549595899999998,0.004365264557485888
0.65120019299999998,0
0.64255558700000004,0
0.62639218399999996,0
0.60476056499999997,0
0.57504724399999996,0
0.53789554100000003,0
0.50685537400000003,0
0.48811869200000002,0
0.47714205300000001,0
0.47380483299999998,0
0.47866993699999999,0
0.49427043500000001,0
0.53459852799999996,0
0.59503035699999995,0.00054006298778107526
0.63415222500000001,0.01591277982747338
0.627759238,0.16428848168922305
0.59800570900000005,0.40258760614145495
0.57315749299999996,0.57950152773252794
0.55502392300000003,0.65600005576737341
0.54806803100000001,0.64305065145097939
0.551927948,0.54584261566593706
0.56772948400000001,0.34058566015362457
0.59957380100000002,0.10411585231625346
0.64754131299999995,0.008159280424771315
0.68622090000000002,0
0.68179807800000003,0
0.66479031799999999,0
0.640866873,0
0.604840979,0
0.56165815600000002,0
0.52414458600000002,0
0.500743838,0
0.48687226099999997,0
0.481243215,0
0.48184632700000002,0
0.49551686700000003,0
0.53270877699999997,0
0.59084877999999996,0.00041862219365367296
0.62603031600000003,0.017837121112060164
0.62590969399999996,0.11698637515005793
0.60339351100000005,0.29346809959465975
0.58180209900000002,0.44016747822871072
0.57243375799999996,0.4748474468815761
0.57384102000000003,0.40790201672434084
0.58678782500000004,0.28083091919307501
0.59953359299999998,0.14154126345387866
0.61404848999999995,0.040328616587565126
0.64882795199999999,0.0047787502825057662
0.67448031799999997,0
0.66607695700000003,0
0.64565156199999996,0
0.61831048200000005,0
0.58075670499999998,0
0.534799566,0
0.49696433600000001,0
0.47356358799999998,0
0.45836516399999999,0
0.45100719700000003,0
0.45096699000000001,0
0.46451690699999998,0
0.50030155600000004,0
0.55803948400000003,0.0001074989506928363
0.59824695400000005,0.0048014975007410927
0.607293635,0.053166853047099984
0.60472035700000004,0.14130425211549119
0.59414579199999995,0.23520110008482548
0.57854529399999999,0.31307143213550936
0.56535724300000001,0.38694522469848924
0.56290458799999998,0.35042750094657815
0.57552973299999999,0.22819752510265576
0.59909131100000002,0.089750617110017
0.642515379,0.0067071273638762471
0.681154759,0
0.68240118999999999,0
0.67210807800000005,0
0.65288890700000002,0
0.62237143699999997,0
0.58377226500000001,0
0.54838969100000001,0
0.52748180600000005,0
0.51505769800000001,0
0.51075549799999997,0
0.51320815399999997,0
0.52776325800000001,0
0.56523662100000005,0
0.62410035799999997,0.0002707652751239358
0.66310160399999996,0.017238722516223895
0.65803546300000004,0.18072041173932518
0.63085521300000003,0.43496900508070147
0.60841944400000003,0.61191374548357647
0.59076836499999996,0.67824059806105552
0.58405371699999997,0.63734843748624148
0.59068794999999996,0.51080309420870418
0.60468014999999997,0.31335687303530085
0.62904587700000003,0.095802477832468647
0.66901210200000005,0.0073855081141528806
0.69490571300000004,0
0.68485384599999999,0
0.66836878300000002,0
0.64633508900000003,0
0.61770736999999998,0
0.57991234800000002,0
0.54436894400000002,0
0.51839491800000004,0
0.50203047700000003,0
0.49314462599999997,0
0.48968678399999999,0
0.49439105799999999,0
0.50806159799999995,0
0.53242732500000001,0.0011413967085509001
0.55896425599999999,0.012105555897986833
0.57798238899999999,0.10795352816692626
0.58148043900000002,0.23711003196350991
0.58377226500000001,0.26122061573050803
0.59732218199999998,0.21462440673787289
0.60661010800000004,0.15361013029019568
0.605805959,0.13685863851294811
0.60242853100000004,0.16121173697758398
0.61702384300000002,0.039241886580902434
0.64653612599999999,0.0018649050046815202
0.66704193599999995,0
0.65767359599999997,0
0.63885650000000005,0
0.61762695499999998,0
0.59104981700000003,0
0.55783844599999999,0
0.52848699300000002,0
0.50408105800000003,0
0.48675163799999999,0
0.47682039300000001,0
0.47288006100000002,0
0.47541313200000002,0
0.48618873400000001,0
0.50464396300000003,0.0002135303389188762
0.52812512599999994,0.00086109227739278446
0.55868280299999995,0.0062595208115033456
0.59088898700000003,0.0142217809751072
0.61569699700000002,0.020261167416591116
0.63769048299999997,0.019503171402490718
0.65453741300000001,0.010852991332576088
0.65839733,0.0074445775034414343
0.65795504800000004,0.0034201543288690048
0.65715089900000001,0.0012184437380577081
0.67962687499999996,0.00010199559144234982
0.70821438599999997,0
0.69691608699999996,0
0.67287202000000002,0
0.64428450800000003,0
0.60749467300000004,0
0.56499537600000005,0
0.52796429600000006,0
0.50516665999999999,0
0.49141570499999998,0
0.48630935600000003,0
0.48783724000000001,0
0.50444292499999999,0
0.53962446200000003,0
0.59667886299999995,0.0003599196949818171
0.63837401000000005,0.00098363374337028507
0.65731172900000001,0.011976410400908728
0.65574363700000005,0.034384621706422945
0.64842587799999996,0.061227439895979292
0.63809255799999998,0.09709136456893297
0.62590969399999996,0.13890919016967929
0.61798882200000005,0.1545963322678828
0.61509388399999998,0.11719476902034329
0.62683446600000003,0.041905879348754588
0.662659322,0.0031093979765248734
0.69965019500000003,0
0.698846046,0
0.68220015300000003,0
0.658316915,0
0.62462305500000004,0
0.58059587499999998,0
0.54505247099999998,0
0.52285794699999999,0
0.51019259400000005,0
0.50693578900000003,0
0.51043383899999994,0
0.52502914999999994,0
0.56242209799999998,0
0.623416831,6.897543593943079e-05
0.66225724699999999,0.0034711521245901797
0.67162558800000005,0.024933152529637438
0.67106268300000005,0.054308616646267571
0.66555425999999995,0.08038793546247304
0.661412891,0.082068661377571642
0.65686944599999997,0.088995189330233981
0.65449720600000005,0.0647921491278277
0.65079811799999998,0.036439576050554659
0.658638575,0.0080088552719246413
0.68425073400000003,0.00054519945641486219
0.70387197899999998,0
0.69365928200000004,0
0.67198745500000001,0
0.64026376100000004,0
0.59989546100000002,0
0.551606288,0
0.51180089299999998,0
0.48349483300000001,0
0.46487877399999999,0
0.45301757100000001,0
0.44835350400000001,0
0.45478669900000002,0
0.48389690800000001,0
0.53335209699999997,0.00025058629120548531
0.569458405,0.0025755721292276853
0.57573077100000003,0.051986932823795844
0.571669816,0.1484865028279925
0.56527682800000001,0.19871419514471569
0.55856218099999999,0.25858964311815857
0.55703429699999996,0.29003547098482224
0.55904467000000002,0.32827794752583644
0.56041172400000006,0.23875260125447254
0.58236500300000005,0.064212461953442809
0.61875276400000001,0.0050597884948972681
0.64959189399999995,0
0.64211330499999997,0
0.62321579299999996,0
0.59776446500000002,0
0.56314583200000001,0
0.52189296799999996,0
0.485987697,0
0.46238591099999998,0
0.448313297,0
0.44248321299999999,0
0.44280487299999999,0
0.45643520599999998,0
0.49310441900000002,0
0.55417956700000004,0.0001122685287099246
0.59414579199999995,0.0086920056002183967
0.60061919500000005,0.08248067954012446
0.59068794999999996,0.22111543552851304
0.57569056299999999,0.34069095776061653
0.56616139300000001,0.38372539264633843
0.57565035600000003,0.27619122045429878
0.58727031500000004,0.15629943851060019
0.58622492100000001,0.12261998056947281
0.59426641499999999,0.063530779187616002
0.62462305500000004,0.0090831109976196363
0.65743235099999997,0
0.65268786899999998,0
0.63463471500000002,0
0.61075147799999996,0
0.57661533499999995,0
0.53331188900000004,0
0.49784889999999998,0
0.47412649299999998,0
0.46146113900000002,0
0.45611354599999998,0
0.456716658,0
0.47058823500000002,0
0.50685537400000003,0
0.56676450499999997,0.00029241182150918275
0.60371516999999997,0.019588656916181665
0.59639741099999999,0.1835762882997112
0.56849342599999997,0.4428094575595608
0.54211732499999998,0.62352216459593568
0.52611475200000002,0.70475101335188428
0.51658558200000004,0.67729732228552153
0.518756785,0.58248508222752471
0.53009529200000005,0.40697231590162614
0.55972819699999998,0.14344065617652982
0.60126251500000005,0.012068499945700245
0.63334807599999998,0
0.625226167,0
0.60765550199999996,0
0.58654658000000004,0
0.55852197299999995,0
0.52309919199999999,0
0.489646576,0
0.46636645100000002,0
0.44964014299999999,0
0.44175947900000001,0
0.438462466,0
0.44212134600000003,0
0.454666077,0
0.477021431,0.00029057736842568724
0.50231192999999996,0.00054263122209796807
0.52973342400000001,0.011845430450747181
0.552571268,0.027815078323808914
0.56197981600000002,0.048349212359224174
0.55614973300000003,0.10105415011989949
0.54038840399999999,0.21220513001135888
0.52523018799999999,0.28135704033742187
0.52486832100000003,0.19719820311651537
0.53829761600000003,0.073874893234830374
0.567246994,0.00642792360456821
0.59390454699999995,0
0.58823529399999996,0
0.57440392399999995,0
0.55731574900000003,0
0.53765429600000003,0
0.51075549799999997,0
0.48470105699999999,0
0.46636645100000002,0
0.45317840100000001,0
0.445860641,0
0.44465441700000002,0
0.44951952099999998,0
0.463310683,0
0.48618873400000001,0.00025608965045597183
0.51003176400000005,0.019158661113410348
0.52153110000000003,0.1811357319174289
0.51618350700000004,0.41940146932354139
0.51722890099999996,0.5308254158338257
0.52945197200000005,0.40901076016800725
0.54987736700000001,0.29618015503329809
0.57022234699999996,0.17929944438084974
0.58264645599999998,0.094676490529819149
0.59494994199999995,0.046933014578765621
0.62711591799999999,0.0065390914614280532
0.660206666,0
0.65771380300000004,0
0.64207309700000004,0
0.623416831,0
0.59728197500000002,0
0.56616139300000001,0
0.535885167,0
0.51529894300000001,0
0.50255317399999999,0
0.49857263499999999,0
0.50018093399999997,0
0.51304732399999997,0
0.54239877800000003,0
0.58437537699999997,0.00023480999468742403
0.62003940300000004,0.01421884585017363
0.62960878099999995,0.14936630652683688
0.61630010899999998,0.38874445628278143
0.59860882199999998,0.5908226714920134
0.58481765900000005,0.68852784406268241
0.58103815700000006,0.69022434627429929
0.592376664,0.56669594453787908
0.61139479699999999,0.36544139876313847
0.64436492300000003,0.10300343996642182
0.68465280799999995,0.012420348047114692
0.71625587999999996,0
0.70741023700000005,0
0.68714567199999999,0
0.66165413500000003,0
0.62574886399999996,0
0.58220417400000002,0
0.54452977400000002,0
0.52245587199999999,0
0.50971010400000005,0
0.50464396300000003,0
0.50697599599999998,0
0.52193317500000003,0
0.55816010599999999,0
0.61167624899999995,0.00019188379253362928
0.64987334600000002,0.0020446814068640841
0.67355554699999998,0.012959677253662311
0.68634152199999998,0.02576379288584419
0.69518716599999997,0.031993228666778249
0.70258533999999995,0.023112274398959784
0.70672670999999998,0.015429217994663957
0.70278637799999999,0.010448677872973667
0.694262394,0.0059524333653261912
0.69317679200000004,0.0025766728010777795
0.71203409600000001,0.0018538982861805527
0.73258011300000003,0
0.72321177299999995,0
0.70371114999999995,0
0.67612882500000004,0
0.63937919700000001,0
0.59889027399999994,0
0.56527682800000001,0
0.54609786500000002,0
0.534719151,0
0.53130151599999997,0
0.53459852799999996,0
0.54959591500000005,0
0.58690844799999997,0
0.64661654099999999,4.0357967836901002e-05
0.68674359699999998,0.0034869284211082431
0.69751919900000003,0.035626913334566239
0.69112621100000005,0.08861178863578327
0.68031040200000004,0.12871660194716175
0.67242973699999997,0.14913296409461621
0.66539342999999995,0.15616002007625424
0.662900567,0.14255534911843468
0.663463472,0.094558718641858941
0.67556592000000004,0.035642689631084336
0.70576173099999995,0.0042100698266221703
0.74114430499999995,0
0.74070202200000002,0
0.72867998899999997,0
0.70656587999999998,0
0.67315347199999997,0
0.63141811699999995,0
0.59523139400000002,0
0.57372039699999999,0
0.56073338399999995,0
0.55534558300000003,0
0.55775803099999999,0
0.57203168299999996,0
0.60934421599999999,0
0.67029874199999995,4.4760655237290192e-05
0.70704836999999998,0.0058497039926504466
0.71203409600000001,0.047606625751025332
0.70905874300000005,0.086101889926944578
0.70447509100000005,0.10433231778010635
0.694021149,0.12877603822706676
0.68404969599999998,0.13244164237850761
0.67950625200000003,0.1220612061602399
0.67693297399999997,0.08139468331469539
0.68324554699999995,0.027698773998315291
0.70535965599999995,0.002501460224654457
0.73125326700000004,0
0.72642837000000005,0
0.71135056900000004,0
0.68666318199999998,0
0.64939085699999999,0
0.60685135300000004,0
0.56873467099999997,0
0.54613807199999997,0
0.53315105900000004,0
0.52760242899999998,0
0.52876844499999998,0
0.54207711800000002,0
0.57717823999999995,0
0.63375015099999998,4.0357967836901002e-05
0.67427928100000001,0.0035606734350647623
0.68782919899999995,0.025988329943264072
0.69088496600000004,0.059584503714400723
0.69305616999999997,0.067271595915480306
0.68610027699999998,0.07856669044117856
0.68248160499999999,0.085802507183718096
0.68047123200000004,0.065664981904954872
0.678782518,0.040176723872251678
0.68010936399999999,0.016637755686070774
0.69896666799999996,0.0019991869703933928
0.72144264400000002,0
0.71517027899999996,0
0.69977081699999999,0
0.67962687499999996,0
0.65329098100000005,0
0.61987857300000004,0
0.588114672,0
0.56821197400000001,0
0.55401873700000004,0
0.54879176600000001,0
0.54951550000000005,0
0.55606931800000003,0
0.57315749299999996,0
0.60098106200000001,3.7055952286609096e-05
0.63157894699999995,0.0061520218608105007
0.66072936400000004,0.038220463104012198
0.67769691600000004,0.086467312981176978
0.68006915700000004,0.12801914288481664
0.67721442600000004,0.15728233847273648
0.67295243500000002,0.15885739989022588
0.67303285000000002,0.1258922779798122
0.67472156299999997,0.070484823936530772
0.68638173000000002,0.026007041364715738
0.71082787199999997,0.0038589555064411272
0.734148205,0
0.72884081899999997,0
0.71496924100000003,0
0.69755940699999996,0
0.67263077500000001,0
0.64171122999999997,0
0.61151542000000003,0
0.58807446399999996,0
0.57271521000000003,0
0.56463350899999998,0
0.56254272000000005,0
0.56600056300000001,0
0.57758031399999998,0
0.59961400799999998,4.9163342637679409e-05
0.624904507,0.0075887655158041901
0.64914961199999999,0.057599992368675419
0.65582405200000005,0.15415789798092677
0.65429616800000001,0.21851491483734939
0.65051666600000002,0.24821617782160799
0.64452575300000003,0.2556005852639115
0.63744923799999997,0.23627975849792021
0.63958023399999997,0.17650373788160226
0.65703027599999997,0.073909747843417029
0.69506654300000004,0.0082869583593825815
0.73491214699999996,0
0.73338426300000004,0
0.71722085999999996,0
0.69486550599999997,0
0.65960355400000004,0
0.61923525400000001,0
0.58497848900000005,0
0.56479433899999998,0
0.55301354999999996,0
0.54915363299999997,0
0.552490853,0
0.56789031400000001,0
0.60681114599999997,0
0.67033894900000002,4.9530233254378494e-05
0.70849583900000002,0.0082975981872668633
0.70560090099999995,0.071807464609731239
0.68614048500000002,0.16459520224478336
0.663463472,0.2450891690954819
0.64203288999999997,0.32287144739815832
0.62534678899999996,0.38021424944452703
0.61987857300000004,0.37813618099154317
0.62896546200000003,0.22708731409652388
0.65272807700000002,0.064646126662381509
0.68413011099999999,0.007875673978062896
0.71782397200000003,0
0.70942061000000001,0
0.68614048500000002,0
0.65670861599999997,0
0.61951670599999997,0
0.57392143500000004,0
0.53504081100000001,0
0.50882554000000002,0
0.49322504099999998,0
0.48522375499999998,0
0.48462064300000002,0
0.498693257,0
0.53443769900000004,0
0.59519118699999995,0.00024398226010490149
0.63198102199999995,0.014366335878086672
0.63901732899999997,0.064312989982418522
0.63563990199999998,0.11859702495736731
0.63523782699999998,0.15015915714952377
0.63411201800000006,0.15712530928878915
0.62840255700000003,0.15201305543570437
0.62611073100000003,0.13443789422396718
0.625789072,0.098475642865738525
0.63286558599999998,0.04535428425510947
0.65783442599999997,0.0056713951529346563
0.68971895000000005,0
0.68445177099999999,0
0.66334284899999996,0
0.63724820100000001,0
0.60190583399999997,0
0.55916529299999995,0
0.52257649500000003,0
0.50203047700000003,0
0.48787744799999999,0
0.48180612,0
0.48200715700000002,0
0.49636122399999999,0
0.53206545800000005,0
0.58903944399999997,0.00033900692982996838
0.62968919599999995,0.0017053075864174149
0.64730006799999995,0.0082058755330920753
0.65578384499999998,0.015462605040783589
0.65803546300000004,0.025129072118954762
0.65843753800000004,0.033153336796780834
0.65514052499999997,0.039165940223245758
0.65272807700000002,0.031377586211957208
0.64838567000000003,0.021877687473767369
0.65023521399999995,0.0073036915066289872
0.66804712300000002,0.0006295842982556541
0.69088496600000004,0
0.68018977899999999,0
0.65900044199999996,0
0.63182019199999995,0
0.59306019099999996,0
0.54706284400000005,0
0.50814201299999995,0
0.48341441800000001,0
0.46572313100000001,0
0.45567126400000002,0
0.451891761,0
0.46162196900000002,0
0.49435085000000001,0
0.54967633000000005,9.245643540817319e-05
0.587793012,0.0034506062500550289
0.59917172600000002,0.04078356095227207
0.59551284599999998,0.10726193935444847
0.58369185000000001,0.18387053457430361
0.56877487800000004,0.24759649957000396
0.55928591500000002,0.25002054587453515
0.56322624700000001,0.18336569308572592
0.56439226399999998,0.14348761817546726
0.574524547,0.075132594268874919
0.60118210000000005,0.012764858336195117
0.63563990199999998,0
0.63258413400000002,0
0.61521450700000002,0
0.591894174,0
0.56009006500000003,0
0.51903823699999996,0
0.48421856800000002,0
0.46081781999999999,0
0.445860641,0
0.438784126,0
0.439588276,0
0.45374130499999998,0
0.48896304899999998,0
0.54654014699999998,7.8514591973607395e-05
0.59080857200000003,0.00094144132244988439
0.610148366,0.016779375464116671
0.61931566900000001,0.042245986950434682
0.623497246,0.070841441615962383
0.62016002599999998,0.098840699029353982
0.61489284700000002,0.11859665806675024
0.61139479699999999,0.092065696901388425
0.60701218300000004,0.063661025356544318
0.60962566799999995,0.030423303717922866
0.62623135399999996,0.0049060613265003447
0.64577218400000003,0
0.63399139599999998,0
0.61256081399999995,0
0.590165253,0
0.56230147600000002,0
0.52756222100000005,0
0.49543645200000003,0
0.46962325599999999,0
0.453942342,0
0.44497607700000003,0
0.44208113900000001,0
0.44650395999999998,0
0.46186321400000002,0
0.48755578799999999,0.00011850566919380931
0.51586184700000004,0.0081801931899231697
0.54135338300000002,0.059791063131602144
0.554380604,0.12631016639223241
0.56077359199999999,0.16281248073824223
0.56218085299999998,0.1750310389461727
0.56004985699999998,0.16818265869486734
0.55848176599999999,0.1536226045711632
0.55687346699999996,0.12404131481856488
0.56551807300000001,0.060130070061432117
0.59088898700000003,0.0071595034942662219
0.61601865600000005,0
0.60926380099999999,0
0.59084877999999996,0
0.57094608199999997,0
0.54694222199999998,0
0.517027864,0
0.48928470899999998,0
0.466165414,0
0.45000201000000001,0
0.44067387699999999,0
0.43697479,0
0.44007076499999997,0
0.45148968699999997,0
0.469904708,5.7601826821758696e-05
0.49825097499999998,0.0015420412619863077
0.53053757400000001,0.014765512869055294
0.55940653799999995,0.031295402713816582
0.58204334400000002,0.045882606743156105
0.59728197500000002,0.062227583717100902
0.60291102100000005,0.077809428208311424
0.605725544,0.068070683678650698
0.609826706,0.040848500591427861
0.61714446499999998,0.01617547350902996
0.63676571100000001,0.001711177836284594
0.658156085,0
0.65224558700000002,0
0.63222226699999995,0
0.6081782,0
0.57347915199999999,0
0.536045997,0
0.500904668,0
0.47850910699999999,0
0.465200434,0
0.45957138800000003,0
0.46130030999999999,0
0.47649873300000001,0
0.51264524899999997,0
0.56789031400000001,3.9624186603502797e-05
0.60773591699999996,0.0042324501542408098
0.62928712200000003,0.023098699446141922
0.63608218400000005,0.050272086081344147
0.63925857399999997,0.083772501401522106
0.64303807599999996,0.09416357744767398
0.64500824300000004,0.089368317087416771
0.64500824300000004,0.083605933061540724
0.64163081499999997,0.060371484087220241
0.64681757900000003,0.030116950052979031
0.66788629300000002,0.0058284243368818961
0.70009247699999999,0
0.69357886700000004,0
0.67122351300000005,0
0.64227413499999997,0
0.60685135300000004,0
0.56222106100000002,0
0.52390334100000002,0
0.50010051899999997,0
0.48647018600000003,0
0.47983595400000001,0
0.4811628,0
0.49652205399999999,0
0.534799566,0
0.59591492099999999,5.31991394213695e-05
0.63793172799999998,0.0099346641189782398
0.65128060799999998,0.05140431052447756
0.65381367899999998,0.10383884990064596
0.65345181100000005,0.14293251267240148
0.65244662499999995,0.15891500171704806
0.64834546299999996,0.16857743299843544
0.64653612599999999,0.16452512613699394
0.64750110599999999,0.12551217930091194
0.65646737200000005,0.060243439261992229
0.68119496599999996,0.010332740438096785
0.71364239500000004,0
0.70901853599999998,0
0.69076434399999997,0
0.66599654200000002,0
0.62936753599999995,0
0.58425475500000001,0
0.54766595600000001,0
0.52177234500000003,0
0.50661412900000002,0
0.499497407,0
0.50102528999999996,0
0.51316794700000001,0
0.55116400600000004,0
0.61075147799999996,4.1825530303697392e-05
0.64906919699999999,0.0086032180709772026
0.65908085699999996,0.040605252112556264
0.65723131400000001,0.077818967364345668
0.65598488200000005,0.099877898802762322
0.65120019299999998,0.1162577303852935
0.64689799400000003,0.12058006874062561
0.64492782800000004,0.10025799748166263
0.640786458,0.077347512921887546
0.64520928,0.044422382088693764
0.66418720600000003,0.0078529267598275269
0.693699489,0.0018814150824329849
0.68786940600000002,0
0.66776567099999995,0
0.640625628,0
0.60383579300000001,0
0.55884363299999995,0
0.51948051900000003,0
0.49684371399999999,0
0.48196694899999998,0
0.47493064200000001,0
0.474568775,0
0.48856097500000001,0
0.52442603799999998,0
0.58349081300000005,0.00014675624667964007
0.62064251500000001,0.0069973378416852312
0.62924691399999999,0.040043909469006739
0.62410035799999997,0.094582566531944121
0.61762695499999998,0.15520170178543621
0.61348558600000003,0.21876403356608845
0.61051023299999996,0.21532406714391761
0.61509388399999998,0.13304114164619404
0.61505367700000002,0.072451357642037847
0.61923525400000001,0.029577253955814689
0.63684612600000001,0.0053334888949547951
0.663463472,0.0045498105376855381
0.65791484099999997,0
0.63958023399999997,0
0.61095251500000003,0
0.57922882099999995,0
0.53580475299999997,0
0.49873346499999999,0
0.47384504,0
0.45985284100000001,0
0.45265570300000002,0
0.45253508100000001,0
0.465120019,0
0.49813035300000003,0
0.55510433800000003,6.0903842372050595e-05
0.59559326099999998,0.0048114035473919917
0.60934421599999999,0.032171170615877348
0.61376703799999999,0.079730834367964881
0.61071127000000003,0.1449529792985636
0.60303164300000001,0.18572956932911852
0.59732218199999998,0.17865628512977633
0.59430662199999995,0.17156685774329952
0.59048691200000003,0.1407054866290382
0.59494994199999995,0.079781098382452453
0.61625990100000005,0.017333380295332289
0.64106790999999996,0.0073352440996651063
0.63475533799999995,0
0.61706405099999995,0
0.59752322000000002,0
0.57219251299999996,0
0.53938321700000003,0
0.50786056000000002,0
0.48526396199999999,0
0.472437779,0
0.46524064199999998,0
0.46475815199999998,0
0.47086968800000001,0
0.48807848500000001,0
0.516062884,0.00037312775718298456
0.54396686900000002,0.034481480829231588
0.55582807300000003,0.21273235182755493
0.54818865299999997,0.45407886974209055
0.52876844499999998,0.59458146586009497
0.514092718,0.66923673543664319
0.50094487600000004,0.73026898952453878
0.49913553900000002,0.71153408707341548
0.51208234500000005,0.56798776639927606
0.54227815499999998,0.29633241463922849
0.58534035600000001,0.048011306101244322
0.62663342799999999,0.0069026800625768703
0.62932732899999999,0
0.61437014999999995,0
0.59800570900000005,0
0.57601222299999999,0
0.54830927600000001,0
0.52189296799999996,0
0.50211089200000003,0
0.49008885899999999,0
0.48341441800000001,0
0.48248964700000002,0
0.48779703299999999,0
0.50174902499999996,0
0.52470749100000003,0.00068865368754420853
0.54501226300000005,0.055992277686299656
0.54046881899999999,0.32865731242350255
0.52141047799999996,0.62090990340504082
0.50231192999999996,0.78191471407480551
0.49081259300000002,0.83805264733593354
0.48486188699999999,0.83941050950833873
0.48462064300000002,0.78055905324610109
0.49865304999999999,0.61944967875057511
0.53483977299999996,0.33371966915271745
0.58932089600000004,0.063058590963924299
0.64106790999999996,0.0082521037507961616
0.64862691500000003,0
0.63551927900000005,0
0.61244019100000002,0
0.58135981699999995,0
0.54420811400000002,0
0.51143902500000005,0
0.49165694999999998,0
0.48144425200000002,0
0.47943387900000001,0
0.482730891,0
0.499416992,0
0.54075027099999995,0
0.60480077200000004,0.00069379015617799535
0.63640384400000005,0.060170794919885577
0.61428973499999995,0.34012961511706719
0.57709782499999995,0.63032064772336993
0.54947529299999998,0.77925915979113747
0.53142213800000004,0.8285226635671753
0.52064653599999999,0.82812311968559027
0.52116923299999995,0.76919388261261545
0.53311085199999997,0.61954837232646787
0.56571911100000005,0.33943178916410588
0.61823006700000005,0.071156233765089921
0.66768525599999995,0.013039292517486015
0.67355554699999998,0
0.65755297300000004,0
0.63294600099999998,0
0.60017691299999998,0
0.55703429699999996,0
0.52193317500000003,0
0.50078404600000004,0
0.48892284200000002,0
0.48490209499999998,0
0.48747537299999999,0
0.503437739,0
0.54288126699999995,0
0.605564714,0.00081192893475510563
0.63845442500000005,0.045685586481988734
0.62361786799999996,0.24281297970948099
0.59068794999999996,0.44725543805272105
0.56624180800000001,0.56815360095802414
0.54798761600000001,0.62934178355801695
0.53548309299999997,0.64231907156128154
0.53576454500000004,0.62252055321234689
0.54360500199999995,0.51312037534377553
0.57171002400000004,0.29079750279570554
0.61867234900000001,0.064387835668225077
0.66438824299999999,0.010196624019301386
0.67070081599999998,0
0.65755297300000004,0
0.63455430000000002,0
0.60134293000000005,0
0.55824052099999999,0
0.52326002199999999,0
0.50094487600000004,0
0.489485746,0
0.48445981300000002,0
0.48671143100000003,0
0.50303566399999999,0
0.54175545800000002,0
0.60472035700000004,0.00068131587521022552
0.63447388500000002,0.056732662950798526
0.609585461,0.29319329852275172
0.570262555,0.54734319828823419
0.54356479400000002,0.69024966172685132
0.52446624600000002,0.74608564401043831
0.51429375600000005,0.75756491762571754
0.518113465,0.69649120489813587
0.539141973,0.50444011024329238
0.56612118499999997,0.23308560878893847
0.60592658099999996,0.059867376379875575
0.65120019299999998,0.011883587074883855
0.65570342999999998,0
0.64191226700000004,0
0.61891359400000001,0
0.58606409100000001,0
0.54533392300000005,0
0.51240400500000005,0
0.49097342300000002,0
0.47899159699999999,0
0.475051265,0
0.47746371300000001,0
0.49294358900000002,0
0.53307064500000001,0
0.59382413300000003,0.0013457547820522949
0.622612681,0.064900014969137138
0.59993566799999998,0.29881149453626388
0.56592014800000001,0.5314058367894442
0.53512122600000001,0.68869991576191547
0.50661412900000002,0.76934504154669381
0.49117445999999998,0.7866406321085061
0.490531141,0.73860804635149246
0.50062321600000004,0.59802987076644809
0.53419645400000004,0.33535746886566264
0.58240521099999998,0.068098934256136556
0.63069438300000003,0.011737931500054312
0.63941940399999997,0
0.627357163,0
0.60644927800000004,0
0.57605243100000003,0
0.535885167,0
0.50126653499999996,0
0.48212777899999998,0
0.46745205299999998,0
0.46270757099999998,0
0.463712758,0
0.476860601,0
0.51192151500000005,0
0.57038317699999996,0.0015086542158666879
0.60315226600000005,0.040411900757555845
0.61139479699999999,0.10742483878826288
0.61163604199999999,0.14125398810100318
0.59852840699999998,0.24241416960912923
0.56608097800000001,0.37971711265889968
0.53190462800000005,0.53031580476723017
0.50773993799999995,0.62001762542522576
0.51015238600000001,0.52887209019051917
0.53242732500000001,0.31832090307923971
0.57279562500000003,0.072841362367588938
0.61348558600000003,0.010222306362470332
0.61408869799999999,0
0.59583450599999999,0
0.57528848899999996,0
0.55056089399999997,0
0.516625789,0
0.48397732300000001,0
0.46045595299999997,0
0.44606167800000002,0
0.43797997700000002,0
0.43596960299999998,0
0.44123678199999999,0
0.45667645000000001,0
0.483937116,0.0007077319996125612
0.50621205400000002,0.051599863223178236
0.51031321600000001,0.2392647805553843
0.501065498,0.39446061209095401
0.48872180500000001,0.48560688110689332
0.47754412800000001,0.56624173395440691
0.47814723999999997,0.51289914030190775
0.47360379600000002,0.46683015312546816
0.472116119,0.41352131340970394
0.48723412799999999,0.25634537321581086
0.52068674400000003,0.054012902809208112
0.55984882000000002,0.004318669449165099
0.56181898600000002,0
0.54493184800000005,0
0.52531060299999999,0
0.50263358899999999,0
0.47517188700000002,0
0.447348317,0
0.42724458199999998,0
0.41345342000000002,0
0.40549234000000001,0
0.40360258900000001,0
0.407703751,0
0.42113304699999998,0
0.44264404299999999,0.0020960460932019586
0.46266736400000003,0.069245834323937716
0.47951429400000001,0.21893793971840383
0.48683205299999999,0.34084138291346311
0.490209481,0.40819883123325168
0.49322504099999998,0.44577063172694009
0.50492541499999999,0.3643304539757739
0.50822242799999995,0.33508963871547154
0.50621205400000002,0.31007466957831042
0.52201359000000003,0.23429011068356101
0.55816010599999999,0.068902424706707474
0.60455952700000004,0.0054879498445851325
0.59639741099999999,0
0.56447267899999998,0
0.54308230499999999,0
0.52346105899999995,0
0.49672309100000001,0
0.47678018599999999,0
0.45309798600000001,0
0.43986972800000002,0
0.43584898100000002,0
0.44043263199999999,0
0.45824454199999998,0
0.49708495800000002,0
0.56033131000000003,0.0010217903675069858
0.59121064700000003,0.076914948884799147
0.57717823999999995,0.29901291748483189
0.54308230499999999,0.59253605067199588
0.52313939899999995,0.69327834376770225
0.50231192999999996,0.79192055497342129
0.49680350600000001,0.77354337087358049
0.50335732399999999,0.67292618747817035
0.52153110000000003,0.42405731124945262
0.54264002300000003,0.22976671627027778
0.57866591599999995,0.065602610500115746
0.62393952799999997,0.010673214930393554
0.63246351199999995,0
0.61593824100000005,0
0.59076836499999996,0
0.55932612299999995,0
0.52044549900000003,0
0.48671143100000003,0
0.46604479100000001,0
0.45253508100000001,0
0.446262716,0
0.445780226,0
0.45872703100000001,0
0.48888263399999998,0
0.53186442,0.00020582563596819513
0.56801093599999997,0.005575636701976216
0.59744280500000002,0.020739592780766709
0.61959712099999997,0.036588166750317799
0.63580073199999998,0.048587324369461893
0.64693820099999999,0.053513564679880651
0.64890836699999999,0.055203095969780028
0.640706043,0.054642120216847126
0.62852317999999996,0.048945042720743459
0.62418077299999997,0.036555146594814916
0.63572031699999998,0.018562463861274262
0.66804712300000002,0.0023022386197868497
0.67017811900000002,0
0.65148164500000005,0
0.62486430000000004,0
0.59096940200000003,0
0.54939487799999998,0
0.51505769800000001,0
0.494551888,0
0.48301234399999998,0
0.47814723999999997,0
0.47979574600000002,0
0.49575811199999997,0
0.53508101799999996,0
0.59893048100000001,0.0008882421830285175
0.63387077300000005,0.042412922181032771
0.63145832499999999,0.17461902078361938
0.61778778499999998,0.31044816422610966
0.60375537800000001,0.39819188966278246
0.59088898700000003,0.45758157445971687
0.57910819800000002,0.4842152649977533
0.57717823999999995,0.48213316074798712
0.58031442200000005,0.40978820138479094
0.59997587600000002,0.25682930193923703
0.63974106399999997,0.07038356212632195
0.68183828599999996,0.01005647180372234
0.69184994600000005,0
0.67946604499999996,0
0.65887982,0
0.62820151999999996,0
0.58859716100000004,0
0.55325479499999997,0
0.53262836199999997,0
0.51952072699999996,0
0.514092718,0
0.51501748999999997,0
0.53021591400000001,0
0.56793052099999997,0
0.62848297200000003,0.0019929498299095126
0.65506010999999997,0.071942847247293051
0.63338828400000002,0.28181198470212793
0.60254915399999998,0.46179311184880434
0.58131960900000001,0.56287477876495773
0.56386956700000002,0.61786104238026707
0.554943509,0.62575139198299889
0.56025089500000003,0.57794297639278891
0.56475413100000005,0.48333215928335921
0.59129106200000003,0.21117086536288399
0.62864380200000003,0.046312969436544081
0.66720276599999995,0.011532472754702826
0.67094206099999998,0
0.65715089900000001,0
0.63407181099999999,0
0.60254915399999998,0
0.56181898600000002,0
0.52301877699999999,0
0.50022114100000004,0
0.48558562199999999,0
0.47750392000000003,0
0.47786578699999999,0
0.49165694999999998,0
0.52703952399999998,0
0.58324956800000005,0.00052832248804670224
0.61593824100000005,0.030758274850969096
0.62080334500000001,0.15928042477128007
0.61071127000000003,0.33401795122409356
0.59257770099999996,0.50399103612845209
0.574202887,0.59626109110334202
0.56013027199999998,0.63015701450832218
0.55578786499999999,0.61561934071223745
0.55739616400000003,0.53303189600265222
0.57327811500000003,0.3492108916616028
0.61010815799999996,0.10789739390257129
0.64995376100000002,0.013120375343776514
0.65606529700000005,0
0.63966064899999997,0
0.61875276400000001,0
0.59249728599999996,0
0.55799927599999999,0
0.52418479399999995,0
0.50094487600000004,0
0.48566603699999999,0
0.47782558000000003,0
0.47517188700000002,0
0.48112259299999999,0
0.49672309100000001,0
0.52434562299999998,0.0014749002791303797
0.55112379899999997,0.032135949116674188
0.57886695300000002,0.068271372845985168
0.59671907000000002,0.093116838518231465
0.592135419,0.20735373538674648
0.57524828100000003,0.35320816493053986
0.56656346700000004,0.33660416318120462
0.56507579100000005,0.27965356720408763
0.56833259599999997,0.22582374281261247
0.57778135200000003,0.15270757937311535
0.59655824099999999,0.066167255159215732
0.63262434199999995,0.0063919683241317159
0.643239114,0
0.62980981899999999,0
0.61400828299999999,0
0.59209521099999995,0
0.56487475399999998,0
0.53733263600000003,0
0.51839491800000004,0
0.50725744800000006,0
0.50315628599999995,0
0.50203047700000003,0
0.50645329900000002,0
0.51968155699999996,0
0.54111213899999999,0.002697379813971789
0.55892404799999995,0.074986571803428811
0.56740782400000001,0.25355443629458041
0.56583973300000001,0.4738891285907576
0.54730408900000005,0.679674406591116
0.53053757400000001,0.74977252781764592
0.52096819599999999,0.73881937534671061
0.52141047799999996,0.65416083310585993
0.53548309299999997,0.49882631691717816
0.56467371600000005,0.27087644298079577
0.60045836500000005,0.080585689504873589
0.63998230899999997,0.0082231193920769448
0.64746089799999995,0
0.63045313800000002,0
0.60769571,0
0.57942985800000002,0
0.54694222199999998,0
0.51626392200000004,0
0.49628080899999999,0
0.48502271699999999,0
0.48031844299999998,0
0.48180612,0
0.49503437700000003,0
0.52450645299999998,0
0.56423143399999998,0.0036237786211370097
0.58433516900000004,0.12639638568715642
0.57259458799999996,0.44462519922160409
0.55458164099999996,0.7119424363298027
0.53994612200000003,0.8406021702313774
0.52884885999999998,0.87591135629188066
0.52161151500000003,0.87575836290471765
0.52012383900000003,0.84433014578765597
0.52820554099999995,0.72608496893170227
0.55627035499999999,0.4713234625081803
0.60805757699999996,0.14635927103237126
0.66153351299999996,0.01384828632730753
0.67359575400000005,0
0.65932210199999997,0
0.63869567000000005,0
0.608097785,0
0.57042338500000001,0
0.538900728,0
0.52024446099999999,0
0.51027300900000006,0
0.50749869299999995,0
0.51176068500000005,0
0.52957259499999998,0
0.56833259599999997,0
0.62208998400000004,0.0041620071558345724
0.64508865699999995,0.14737849316556126
0.62410035799999997,0.47376511956231487
0.59012504499999996,0.72303720857878351
0.56789031400000001,0.83093240113765454
0.55052068700000001,0.86913672105453188
0.53849865299999999,0.87233417277906489
0.53475935799999996,0.83845035676443669
0.54038840399999999,0.7178501090398911
0.56467371600000005,0.46836595724696928
0.60854006699999996,0.15012907211895415
0.65964376199999997,0.016975661944050618
0.66989666699999995,0
0.66362430100000003,0
0.64255558700000004,0
0.61159583500000003,0
0.57291624799999996,0
0.53950383999999996,0
0.52060632900000003,0
0.51176068500000005,0
0.50834305000000002,0
0.51228338200000001,0
0.52836636999999997,0
0.56752844700000005,0
0.62164770199999997,0.0051680212268235062
0.64098749499999996,0.15059759143647902
0.61404848999999995,0.41956583631982236
0.58425475500000001,0.58712588163815194
0.56435205700000002,0.69632793857370534
0.54465039599999998,0.78603783082526857
0.52635599700000002,0.83794734972894014
0.52040529099999999,0.79818924805034375
0.52571267700000002,0.66677196427366014
0.55204857100000004,0.42340754796727847
0.60061919500000005,0.13494090125946176
0.65232600200000002,0.015822157845148673
0.66647903200000003,0
0.65148164500000005,0
0.627678823,0
0.59720156000000002,0
0.55759720199999996,0
0.52414458600000002,0
0.50199026999999996,0
0.49093321499999998,0
0.48671143100000003,0
0.48920429399999998,0
0.50416147300000003,0
0.54111213899999999,0
0.59482931900000002,0.0038149286324372228
0.61863214200000005,0.10464784371046709
0.60757508699999996,0.29158741829345958
0.58542077100000001,0.46671935215922378
0.56382935899999997,0.59830357116650501
0.54597724299999995,0.66312763977798783
0.53427686900000004,0.69674069051749121
0.53274898500000001,0.71408617820317632
0.538981143,0.59980121866387193
0.56399018899999998,0.29742831691130944
0.60033774299999998,0.069479910537391859
0.64126894800000001,0.012610397386564779
0.64858670699999998,0
0.63121707999999999,0
0.60737405,0
0.57561014799999999,0
0.535885167,0
0.499175747,0
0.47525230200000002,0
0.45997346300000003,0
0.45241445899999999,0
0.45201238399999999,0
0.46310964599999999,0
0.49419002099999998,0
0.54324313499999999,0.0013475892351357858
0.57898757599999995,0.025144848415472841
0.59804591699999998,0.07173261892392431
0.60584616599999996,0.10077347879812475
0.60616782599999997,0.13326531181299697
0.59607575099999999,0.19636976410400878
0.57826384099999995,0.27377377818086818
0.56772948400000001,0.28233663828400746
0.56511599899999998,0.21474401307891638
0.57014193199999996,0.13832179829234409
0.59036628999999996,0.042063642313935244
0.61774757700000005,0.0081713878151223711
0.61802902999999998,0
0.59836757699999998,0
0.57601222299999999,0
0.54842989799999997,0
0.51505769800000001,0
0.48401752999999997,0
0.46146113900000002,0
0.44714727999999998,0
0.43930682300000001,0
0.43802018399999998,0
0.44397089000000001,0
0.460777612,0
0.48663101600000003,0.0023741491806598763
0.50798118299999995,0.065275344070020225
0.52116923299999995,0.22382382206098581
0.51927948199999996,0.36021540881887615
0.51127819500000005,0.45447474471750876
0.49350649400000002,0.6258291727937404
0.474086285,0.70595111255910548
0.47239757100000002,0.71822176923460845
0.47569458399999998,0.68439775639050127
0.50279441899999999,0.47683195822730207
0.55220940100000004,0.16907163465912897
0.60701218300000004,0.014726622463685132
0.62812110499999996,0
0.61859193400000001,0
0.60673073099999997,0
0.587551767,0
0.56141691100000002,0
0.53580475299999997,0
0.51722890099999996,0
0.50669454400000002,0
0.50223151499999996,0
0.50190985499999996,0
0.50761931599999999,0
0.52197338299999996,0
0.54324313499999999,0.010916830299881771
0.54859072799999997,0.19090089257149176
0.52921072700000005,0.53035873096938446
0.50721724099999999,0.78885628454275236
0.48992802899999999,0.90400233635944793
0.47782558000000003,0.93223640376752692
0.47135217699999998,0.92387826862850475
0.46885931400000003,0.88664730951773008
0.480599895,0.74849354712783434
0.51437417100000005,0.48859190316435808
0.56776969200000005,0.17097689763164708
0.62574886399999996,0.017242391422390875
0.64657633400000003,0
0.63447388500000002,0
0.61207832399999995,0
0.58031442200000005,0
0.54195649599999995,0
0.50894616199999998,0
0.48723412799999999,0
0.47545333899999997,0
0.46938201099999999,0
0.47095010300000001,0
0.483213381,0
0.51960114199999996,0
0.57766072899999998,0.0043307768395161499
0.60319247300000001,0.091352828433141964
0.59913151899999995,0.21742855172130421
0.58260624800000005,0.35009142914168201
0.53540267799999997,0.62967198511304567
0.50195006200000003,0.81618413212758523
0.48566603699999999,0.84926115567609106
0.48204736399999998,0.8211023008444357
0.48968678399999999,0.6797742008388592
0.51176068500000005,0.42675102215725846
0.55474247099999996,0.14567061734482675
0.60616782599999997,0.017202400345170642
0.62502513000000004,0
0.60837923699999996,0
0.58365164199999997,0
0.55164649600000004,0
0.51369064399999997,0
0.48015761299999998,0
0.46025491499999999,0
0.45016284000000001,0
0.44686582800000002,0
0.44988138799999999,0
0.46612520600000001,0
0.50488520800000003,0.00024765116627189251
0.56197981600000002,0.0091267709810068515
0.58123919400000001,0.13299381275663938
0.55606931800000003,0.35488155303330493
0.52092798799999995,0.56480865920557932
0.48827952200000002,0.75071983938996478
0.46873869200000001,0.82524596346943557
0.457199148,0.84345731301053128
0.46069719799999997,0.75794391563276864
0.47533271700000002,0.57918600180216551
0.50568935699999995,0.32139874846272781
0.54686180699999998,0.095318182218425987
0.59068794999999996,0.016565478234581005
0.60480077200000004,0
0.58823529399999996,0
0.56210043799999998,0
0.52820554099999995,0
0.48723412799999999,0
0.45000201000000001,0
0.427606449,0
0.41465964399999999,0
0.40641711200000002,0
0.40472839900000002,0
0.416750432,0
0.44972055799999999,4.5861327087387496e-05
0.50641309199999995,0.00055143659689874613
0.54481122599999998,0.0039055506147619053
0.56133649600000002,0.015990927528830294
0.56957902800000004,0.031472977772298939
0.57480599899999996,0.049263503776038234
0.57641429799999999,0.063827593696525534
0.57014193199999996,0.087555877440923149
0.56720678700000005,0.080196051669939192
0.56451288600000005,0.071498909601087124
0.56523662100000005,0.051442467148614231
0.58107836400000001,0.014765145978438626
0.60644927800000004,0.0012470612061602382
0.60552450599999996,0
0.58397330199999997,0
0.55755699400000003,0
0.52374251100000002,0
0.48679184599999997,0
0.457038318,0
0.44276466599999997,0
0.436733545,0
0.43898516300000001,0
0.446343131,0
0.46737163799999998,0
0.50906678500000002,0.00039734253788512518
0.57122753400000004,0.012613699402115099
0.58718990000000004,0.18835063589481629
0.56551807300000001,0.45631726939457173
0.54702263699999998,0.57603331073287078
0.54211732499999998,0.59897901679185073
0.54296168199999995,0.61350641765066827
0.53978529200000003,0.63461693684491693
0.53829761600000003,0.61360731257026002
0.54284105999999999,0.58074748826683742
0.56551807300000001,0.41444661154502005
0.60922359400000003,0.17693446746560762
0.65819629300000004,0.019532522651826655
0.67890313999999996,0
0.66844919800000002,0
0.64931044199999999,0
0.61810944499999998,0
0.57705761700000002,0
0.54304209699999995,0
0.51903823699999996,0
0.50585018699999995,0
0.501065498,0
0.50291504200000003,0
0.51730931599999996,0
0.553898114,0.00042412555290415955
0.60785654,0.016245916507436148
0.61831048200000005,0.19462666678407153
0.589521933,0.468866762938765
0.55747657900000003,0.68786010314029045
0.53017570700000005,0.82111991159403563
0.50898637000000002,0.86905747268132671
0.49238068400000001,0.91207356303621201
0.48707329799999999,0.89209013181646279
0.492581722,0.77296735260536298
0.51602267700000004,0.5209021253239644
0.56017048000000003,0.18700194598783082
0.60568533599999996,0.020506984129779467
0.62064251500000001,0
0.609987536,0
0.59281894599999996,0
0.56628201499999997,0
0.53234691000000001,0
0.50038197100000004,0
0.47629769599999999,0
0.46009408499999999,0
0.45152989399999999,0
0.44702665800000002,0
0.45076595200000003,0
0.46423545500000002,0.00014051910619575532
0.48695267599999997,0.0071455616508316611
0.50637288400000002,0.086016771303870407
0.52108881799999995,0.20431257906492778
0.52760242899999998,0.29979843029518555
0.533995416,0.29975366963994765
0.54392666199999995,0.22432169262784643
0.54951550000000005,0.17257947584538902
0.54947529299999998,0.14623269376961032
0.54991757500000005,0.09079698914884303
0.55514454599999996,0.039923569346729353
0.56744803200000005,0.011730593687720363
0.58437537699999997,0.003830338038338604
0.58220417400000002,0
0.56439226399999998,0
0.54352458699999995,0
0.51759076800000003,0
0.48703309099999997,0
0.45756101500000002,0
0.434361304,0
0.41811748599999998,0
0.40826665600000001,0
0.40291906199999999,0
0.40468819099999997,0
0.41522254800000002,0.00010052802897555341
0.43383860699999999,0.0051650861018898951
0.45341964499999998,0.059717685008262238
0.46930159599999999,0.15765840135485359
0.47090989500000002,0.30154776475560657
0.45454545499999999,0.51577703029929411
0.44131719699999999,0.62615497166136869
0.44043263199999999,0.64392972136858939
0.43990993499999997,0.63639965835145651
0.44272445799999999,0.58498837690526373
0.45993325600000001,0.41215794787805116
0.49535603700000003,0.16917436403180464
0.53817699299999999,0.020037364140404648
0.56069317699999999,0
0.54750512600000001,0
0.52446624600000002,0
0.49378794599999998,0
0.45768163699999997,0
0.42648064000000002,0
0.40633669700000002,0
0.39471673800000001,0
0.39053516100000002,0
0.39351051399999998,0
0.40742229899999999,0
0.44501628399999998,0.00011777188796041111
0.50174902499999996,0.017280181155910901
0.52868802999999998,0.1380114088306168
0.52563226200000002,0.27961247545501711
0.51529894300000001,0.41844608615765805
0.50971010400000005,0.49652481207862614
0.50440271800000003,0.53414063944631851
0.49732620300000002,0.52706442012204258
0.49728599600000001,0.54158008048112583
0.49740661800000002,0.47408504818007668
0.51365043600000004,0.29694842398466686
0.54392666199999995,0.10439615674741144
0.58292790800000005,0.014158308898418261
0.59901089600000001,0
0.58393309500000001,0
0.56017048000000003,0
0.52551163999999995,0
0.48586707400000001,0
0.45140927199999997,0
0.42897350299999998,0
0.41727312900000002,0
0.41120180099999998,0
0.41184512099999998,0
0.425475453,0
0.46130030999999999,8.1082826290501103e-05
0.51751035300000003,0.0036890851509094481
0.552249608,0.035790913440230589
0.56350769999999994,0.081258566895899526
0.56640263800000001,0.11928090906689413
0.56893570800000004,0.15461687814241792
0.57243375799999996,0.1650307014068054
0.57279562500000003,0.15957980751450648
0.57315749299999996,0.14420965890913129
0.57384102000000003,0.099435795609639888
0.57798238899999999,0.077075280084296566
0.59080857200000003,0.02860242558724517
0.61541554399999998,0.0069393691242467768
0.61690322099999995,0
0.60258936100000005,0
0.57613284499999995,0
0.54046881899999999,0
0.496562261,0
0.459330144,0
0.43532628400000001,0
0.421816574,0
0.41441839899999999,0
0.41441839899999999,0
0.42676209199999998,0
0.46210445900000002,9.2823326024872317e-05
0.51835471,0.01099644556370544
0.54690201400000005,0.090022483056991121
0.54851031299999997,0.1856583925494788
0.54127296899999999,0.2765493056961964
0.53122110099999997,0.35747180078719998
0.52840657800000002,0.37262621770995585
0.53110047800000004,0.31048998975641368
0.536930562,0.21800787200507188
0.54501226300000005,0.13442175103683268
0.55474247099999996,0.066281725031625813
0.571991476,0.025993833302514591
0.59671907000000002,0.0071070381360782793
0.60150375899999997,0
0.58421454699999997,0
0.56061276199999999,0
0.52764263600000005,0
0.48872180500000001,0
0.45378151300000003,0
0.43178802599999999,0
0.419524748,0
0.412850308,0
0.41301113699999997,0
0.42680230000000002,0
0.46230549599999998,5.7968717438457795e-05
0.52032487599999999,0.0020986143275188484
0.55711471199999996,0.030480171763511258
0.56982027300000004,0.076991995914305833
0.57448433899999995,0.12364727429622996
0.572232721,0.17752589513972611
0.56616139300000001,0.22000852653793171
0.56101483699999999,0.23598441155147742
0.56258292799999998,0.19875785512810287
0.56230147600000002,0.1486992993856783
0.570262555,0.089890402434979352
0.58650637299999997,0.036023888981834611
0.60950504599999999,0.010885277706845612
0.61750633300000002,0
0.60451931999999997,0
0.58397330199999997,0
0.55204857100000004,0
0.51308753200000001,0
0.47850910699999999,0
0.45398254999999998,0
0.44143781900000001,0
0.43596960299999998,0
0.43822122200000002,0
0.45301757100000001,0
0.490129066,0.00031038946172743862
0.54131317599999995,0.033117381516344302
0.54477101800000005,0.27969796096870747
0.51240400500000005,0.60238045969926657
0.48072051799999999,0.82228772442699138
0.46009408499999999,0.91164466790529264
0.44698644999999998,0.93228850223509663
0.43830163599999999,0.93913908383010392
0.43777893899999998,0.90841382913463686
0.44509669899999998,0.80136395255663995
0.469904708,0.57448099653361651
0.51208234500000005,0.2481864596816564
0.55687346699999996,0.031533881614671015
0.58051545999999998,0
0.57070483699999996,0
0.55598890300000003,0
0.533915001,0
0.50440271800000003,0
0.47645852599999999,0
0.45595271599999998,0
0.44264404299999999,0
0.43512524600000002,0
0.43327570300000001,0
0.438944956,0
0.45390213499999998,0.00010346315390914622
0.47521209399999997,0.01633580470852744
0.50014072600000004,0.077525821761603095
0.52848699300000002,0.11432384994467296
0.54493184800000005,0.14554037117589877
0.54412769900000002,0.20476055250791719
0.53725222100000003,0.26076273624086749
0.53741305100000003,0.25828622457814904
0.536206827,0.24836403474013827
0.54211732499999998,0.17092700050777637
0.55506413099999996,0.093315326341865484
0.571508986,0.02837311895180825
0.59113023200000003,0.0061465185015600254
0.59470869699999995,0
0.57858550099999995,0
0.55860238799999995,0
0.533834586,0
0.50408105800000003,0
0.47577499899999998,0
0.45386192800000003,0
0.446021471,0
0.43818101399999998,0
0.42796831699999999,0
0.42426922900000003,0
0.42881267299999998,0.00023370932283732666
0.44143781900000001,0.0092757285713866641
0.456636243,0.085283356961088963
0.47247798600000002,0.25195589387762268
0.47818744699999999,0.39768411304927165
0.471955289,0.46339018670329762
0.472357364,0.46547155717183053
0.47734309000000003,0.4771926117035164
0.47895138900000001,0.47944458630881487
0.48160508200000002,0.41291557700153486
0.48952595399999999,0.26228092961276789
0.51139881799999998,0.11518897801884888
0.54641952500000002,0.015923419655357606
0.572634796,0
0.58228458800000005,0
0.56600056300000001,0
0.53777491899999996,0
0.50263358899999999,0
0.46926138899999997,0
0.44879578599999997,0
0.43613043299999998,0
0.43335611800000001,0
0.43681396,0
0.45225362899999999,0
0.49041051800000002,0.00013171373139497691
0.55212898600000004,0.025882665445654745
0.59442724499999999,0.16830006369221065
0.59531180900000003,0.4067646558125747
0.57400185000000004,0.5535506206321672
0.55570744999999999,0.58915331918603109
0.54300188999999999,0.57862135714306651
0.53483977299999996,0.55185705354548442
0.52929114200000005,0.56851682266855763
0.51473603800000001,0.56527167516385279
0.51626392200000004,0.44792097763141164
0.53745325899999996,0.21587073416279912
0.57705761700000002,0.031676235173950254
0.60455952700000004,0
0.61903421700000005,0
0.60395641499999997,0
0.57211209799999996,0
0.52957259499999998,0
0.49113425300000002,0
0.46688914799999998,0
0.45112782000000001,0
0.44493586899999998,0
0.445699811,0
0.45868682399999999,0
0.49427043500000001,0.00040137833466881483
0.55293313499999996,0.043557620905133876
0.58461662199999997,0.30082132133454265
0.56109525100000002,0.61776565081992718
0.51931969,0.8278996833000194
0.48498250999999998,0.90961025943569362
0.46262715599999998,0.92991692128875603
0.44541835899999999,0.92574097228948637
0.43709541200000002,0.89827737517647388
0.43359736199999999,0.79832683203160704
0.44356881500000001,0.56938011628964935
0.47533271700000002,0.2612950945256981
0.52338064399999995,0.039282978329972712
0.56274375799999998,0
0.58055566700000005,0
0.56579952600000005,0
0.53536247000000003,0
0.49583852699999997,0
0.46150134700000001,0
0.43890474899999998,0
0.42696313000000002,0
0.42286196799999998,0
0.42519400099999999,0
0.44031200999999998,0
0.47782558000000003,0.00087760235514424464
0.53894093499999995,0.058239849604198417
0.571428571,0.30294855313016372
0.54891238799999997,0.59660963718920768
0.50589039400000002,0.80017926275531848
0.47107072500000002,0.87733746011898994
0.45124844200000003,0.89868865955779498
0.43637167799999999,0.89716753106096037
0.43009931200000001,0.85335382050537067
0.42941578499999999,0.70901281475546041
0.44119657400000001,0.4733622736651783
0.47151300699999998,0.20934411698233923
0.516706204,0.032669041182737994
0.55076193200000001,0
0.56825218099999997,0
0.55401873700000004,0
0.52410437899999995,0
0.48466084999999998,0
0.44903703099999998,0
0.42652084800000001,0
0.41313176000000001,0
0.407542921,0
0.40874914600000001,0
0.42294238299999998,0
0.45908889899999999,0.00087576790206075059
0.52088778099999999,0.052753367322080129
0.554621849,0.25638829941796448
0.53873989799999999,0.47073643752146327
0.50773993799999995,0.70008122958253693
0.469824293,0.86650134575478377
0.44059346199999999,0.90016502739939208
0.42358570200000001,0.88869676050261137
0.419042258,0.85049133991388359
0.418961843,0.75064756193847493
0.43287362800000001,0.53235681726792683
0.463954003,0.2365519913355108
0.50576977199999995,0.034440755970778066
0.536206827,0
0.55409915200000004,0
0.54066985599999995,0
0.51083591299999997,0
0.47247798600000002,0
0.43781914700000002,0
0.41409673899999999,0
0.39909935299999999,0
0.39246512,0
0.39125889600000002,0
0.40263760999999998,0
0.43343653300000001,0.0001060313882260399
0.48904346399999998,0.015508099477254308
0.52925093499999998,0.05876633763916158
0.54288126699999995,0.14885229277284179
0.539141973,0.29214802715577526
0.53089944099999997,0.36927540570764417
0.52362188899999995,0.34720693511319317
0.52378271899999995,0.30158922339529315
0.52780346600000005,0.20647136345358502
0.52896948300000002,0.15022666502299648
0.52699931600000005,0.095533180119811364
0.53556350799999997,0.058466954895935112
0.54883197299999997,0.015351070293307041
0.55635076999999999,0
0.55795906900000003,0
0.54243898499999998,0
0.51734952400000001,0
0.48441960499999998,0
0.45241445899999999,0
0.42981786,0
0.41353383500000002,0
0.40537171799999999,0
0.40303968499999998,0
0.40826665600000001,0
0.42366611700000001,0.001165978379869737
0.45024325500000001,0.057826730769795116
0.47312130600000002,0.28053006888738152
0.47549354700000002,0.53135960857173881
0.45836516399999999,0.71312309033434018
0.43802018399999998,0.76845313045749808
0.42262072299999998,0.72139720752213965
0.420851594,0.63726588709748366
0.41751437400000002,0.56713547949668419
0.41622773499999999,0.53534147243477437
0.41771541200000001,0.39264853933507721
0.43914599300000001,0.19253062069086913
0.47328213600000002,0.033491976835994107
0.501306743,0
0.51690724099999996,0
0.50645329900000002,0
0.48727433599999997,0
0.46113947999999999,0
0.43255196800000001,0
0.412287403,0
0.39712918699999999,0
0.38852478800000001,0
0.38466487100000002,0
0.38627317,0
0.39656628199999999,0.00020252362041790319
0.41614731999999999,0.0062668586238373084
0.441478027,0.042339544057693058
0.470065538,0.13616264701306954
0.48659080900000001,0.32528448698418877
0.47657914800000001,0.52064053231425689
0.45144947899999999,0.59830393805712501
0.43757790200000002,0.57914087425631344
0.43488400100000002,0.54133903334595368
0.43383860699999999,0.47268902938353485
0.44264404299999999,0.37574882374868301
0.46206425200000001,0.2114020064514045
0.494873548,0.033888952483262492
0.52036508400000003,0
0.54030798899999999,0
0.52925093499999998,0
0.500583008,0
0.46548188699999998,0
0.43359736199999999,0
0.41445860600000001,0
0.40344175900000001,0
0.39893852299999999,0
0.40082827399999998,0
0.41586586800000003,0
0.45317840100000001,0.0012074370195567345
0.51453500100000005,0.050355737141951649
0.55108359100000004,0.25668438014564021
0.54243898499999998,0.54238173647861343
0.50954927400000005,0.66100884646654878
0.489887821,0.65733957340894267
0.48715371299999999,0.7026557010399147
0.47404607799999998,0.74121040149573969
0.46262715599999998,0.73890155884485287
0.454505247,0.69072295062239197
0.46351172000000002,0.48983933126113649
0.490209481,0.22497072212878721
0.534558321,0.041155588037604912
0.56704595700000004,0
0.58642595799999997,0
0.57042338500000001,0
0.53934300999999996,0
0.49825097499999998,0
0.46335089099999999,0
0.44115636699999999,0
0.42925495600000002,0
0.42483213399999997,0
0.42664147000000002,0
0.44139761199999999,0
0.47963491600000002,0.00099427357125455532
0.54284105999999999,0.064261992186697342
0.57327811500000003,0.30350842821124646
0.55606931800000003,0.54272404542399388
0.52269711699999999,0.69516232708445169
0.492742552,0.78744192121537493
0.472518194,0.77755715422027027
0.46817578700000001,0.72064581553913709
0.47404607799999998,0.65057851312441228
0.47557396200000002,0.58857620024596302
0.48220819399999998,0.40607636901564742
0.51159985500000005,0.19363019186911695
0.55172691100000004,0.037053750942908935
0.58288770099999998,0.005206177850960227
0.59704073000000002,0
0.58196292900000002,0
0.54935467000000004,0
0.50568935699999995,0
0.46910055899999997,0
0.44710707199999999,0
0.43359736199999999,0
0.42724458199999998,0
0.427606449,0
0.44063366999999998,0
0.47525230200000002,0.00049456855131038561
0.53516143299999996,0.029506810957408463
0.57018214,0.13543877182632236
0.56768927700000005,0.38007006143216493
0.53849865299999999,0.64428083568877104
0.50769973099999999,0.55681411266770486
0.50717703300000005,0.50069195570309322
0.50838325799999995,0.45040079130968169
0.503598569,0.29468250753593267
0.50392022800000003,0.20701729669123337
0.51525873499999997,0.17078538072973098
0.54408749099999998,0.089988729120254893
0.57476579100000003,0.016366990410946854
0.59129106200000003,0.0031108655389916681
0.59555305400000003,0
0.57971130999999998,0
0.55228981499999996,0
0.51240400500000005,0
0.4811628,0
0.46507981199999998,0
0.45563105599999998,0
0.45337943800000002,0
0.45675686500000001,0
0.47372441799999998,0
0.51340919100000004,0.00059803170521952834
0.57685657999999995,0.061019046025693975
0.61115355199999999,0.28090796622258213
0.60009649799999998,0.54796104208675744
0.57339873699999999,0.73132526761001604
0.54706284400000005,0.80120655648207539
0.52350126699999999,0.82738970534280776
0.50745848599999999,0.84108096248616826
0.494793133,0.82771330286673583
0.48518354699999999,0.77000691221921869
0.49374773799999999,0.59481150627676471
0.52185276000000003,0.29989565630861059
0.56986048,0.052690262136007929
0.609826706,0.006402608152015995
0.63101604300000003,0
0.62313537900000004,0
0.59897068899999995,0
0.55828072900000003,0
0.52354147399999995,0
0.500904668,0
0.48799807000000001,0
0.481886535,0
0.48417835999999997,0
0.49857263499999999,0
0.53395520900000004,0.0014235355927924994
0.592215834,0.092134672337327889
0.61625990100000005,0.3910008335754811
0.59334164300000003,0.69536485070487031
0.55554662099999996,0.88235432241173573
0.52330022899999995,0.91518846437198642
0.50709661900000003,0.79077952515548788
0.50375939800000002,0.65432886900830867
0.50544811199999995,0.62204616364495602
0.50295524899999999,0.59192774602951082
0.50375939800000002,0.45325776854191768
0.52752201399999998,0.18539496508668871
0.56853363400000001,0.02748120786261269
0.59334164300000003,0.0037940158672853936
0.60069961000000005,0
0.58521973400000005,0
0.55816010599999999,0
0.52362188899999995,0
0.49057134800000002,0
0.46773350499999999,0
0.45285674100000001,0
0.446182301,0
0.44405130500000001,0
0.44943910599999998,0
0.463954003,0.00022637151050334471
0.48835993700000002,0.0036564318860232222
0.516786619,0.014798166133941533
0.55128462899999997,0.029998444383785249
0.57922882099999995,0.051574914661242664
0.59503035699999995,0.065215540899498201
0.60323268100000005,0.074571618515942073
0.60202645700000001,0.076867253104628289
0.59438703699999995,0.048315458422487904
0.590406498,0.032750857790262045
0.59028587499999996,0.01442797350169211
0.59651803299999995,0.0037499889932814806
0.60805757699999996,0.0019529587526893092
0.60934421599999999,0.00024434915072160061
0.60186562700000001,0
0.58067628999999998,0
0.55088255399999997,0
0.518756785,0
0.490691971,0
0.46817578700000001,0
0.45494752900000002,0
0.44955972799999999,0
0.44984118000000001,0
0.45543001900000002,0
0.46889952200000001,0.00070846578084595802
0.49093321499999998,0.039439273732686471
0.51348960600000004,0.17376820144349431
0.52623537499999995,0.35849249048285725
0.51903823699999996,0.54418023428167095
0.50295524899999999,0.71214495995021998
0.48128342200000002,0.80847539338011942
0.45788267500000002,0.83952497938074855
0.44179968600000002,0.81564223468671915
0.43536649100000002,0.73412831192159789
0.4434884,0.55724704359541044
0.47271923100000002,0.30683172341730719
0.517027864,0.072365505237730263
0.55731574900000003,0.0052637796777819778
0.587069277,0
0.58184230599999998,0
0.55450122599999996,0
0.517027864,0
0.48413815300000002,0
0.46270757099999998,0
0.45056491500000001,0
0.446101886,0
0.44883599400000002,0
0.46652728100000002,0
0.50480479300000003,0.002028538219729321
0.56571911100000005,0.06934599546229675
0.59800570900000005,0.2486292966560118
0.58847653899999997,0.47885499308778101
0.55743637199999996,0.6648876140662936
0.52961280200000005,0.77242288693018124
0.50866471000000002,0.78985826281695937
0.49483334000000001,0.80211351008655762
0.48373607800000001,0.78256300979451188
0.47593582899999998,0.70899226888092559
0.47987616100000002,0.53993824497139742
0.50400064300000003,0.29204383022063324
0.54887218000000004,0.072915107381545594
0.58863736899999997,0.0058790552419863782
0.61380724499999995,0
0.60258936100000005,0
0.56998110199999996,0
0.52772305100000005,0
0.49024968800000002,0
0.46656748799999997,0
0.45358047499999998,0
0.44738852499999998,0
0.44819267400000001,0
0.46166217700000001,0
0.49704475100000001,0.00096088652513493748
0.55731574900000003,0.033666616769542919
0.59080857200000003,0.13805360125153693
0.58759197500000004,0.24638282540996381
0.57259458799999996,0.31921318105905144
0.56475413100000005,0.37093044927957325
0.55425998200000004,0.37955824902186897
0.54678139199999998,0.35421821479831228
0.55015882000000005,0.27618058062641382
0.55333520999999997,0.19311984702128818
0.56093442199999999,0.11494389508689412
0.57810301200000003,0.058683420359787665
0.60254915399999998,0.013897082779328508
0.61565678899999998,0.002123195998837691
0.62024044099999998,0
0.60122230700000001,0
0.56547786600000005,0
0.52036508400000003,0
0.48100197,0
0.45735997699999997,0
0.44284508099999997,0
0.43492420900000001,0
0.43464275699999999,0
0.44771018499999998,0
0.48269068399999998,0.0010162870082565023
0.54300188999999999,0.039645833149888093
0.57657512799999999,0.14683549505284663
0.57573077100000003,0.25656991027323001
0.56523662100000005,0.37780451187404784
0.55204857100000004,0.4889727356244925
0.53262836199999997,0.6494374833064771
0.50014072600000004,0.6717187504586124
0.48478147199999999,0.58591294125934523
0.481082385,0.41561772639352351
0.50444292499999999,0.22739146641776778
0.53005508400000001,0.077454644981963791
0.56157774100000002,0.014777987150023025
0.57741948499999995,0.0031992861776161518
0.58224438099999998,0
0.56302521000000005,0
0.52981383900000001,0
0.48663101600000003,0
0.44911744599999998,0
0.42623939500000002,0
0.41224719599999998,0
0.40509026599999998,0
0.40476860599999998,0
0.41679063999999999,0
0.44988138799999999,0.00054006298778107461
0.50842346500000002,0.0064517714946536707
0.54891238799999997,0.04869812533570498
0.56242209799999998,0.10070120134663518
0.56567890300000001,0.13184984781377221
0.56937799,0.11989581774048173
0.571830646,0.14077299450251088
0.56756865400000001,0.12526856393142333
0.56439226399999998,0.099602730840238032
0.55992923500000003,0.09379155036234095
0.55655180699999995,0.046277381046724381
0.56897591599999997,0.020723449593631951
0.58465682900000004,0.0077212130284325569
0.58590326100000001,0.0011938620667388711
0.58397330199999997,0
0.56559848800000001,0
0.53500060299999996,0
0.49680350600000001,0
0.46061678299999997,0
0.43701499700000002,0
0.421655744,0
0.41558441600000001,0
0.41618752799999997,0
0.42732499699999998,0
0.45756101500000002,0.00040174522528551421
0.50428209599999996,0.015482050243468607
0.54187608099999995,0.046961265156251576
0.56483454600000005,0.098026935641515142
0.57548952600000003,0.18457753279268302
0.56736761700000005,0.31276397779871534
0.54352458699999995,0.4880624800044609
0.51079570600000002,0.6496132239118757
0.48088134799999999,0.60252061191484485
0.472437779,0.55332975248091387
0.47336255100000002,0.43679061699261129
0.48912387899999998,0.23064468551603845
0.52285794699999999,0.062418366837784407
0.54830927600000001,0.0036795459948752674
0.56664388200000004,0
0.55908487799999995,0
0.53785533399999996,0
0.50693578900000003,0
0.47517188700000002,0
0.45100719700000003,0
0.43532628400000001,0
0.42712396000000002,0
0.42511358599999999,0
0.42961682299999998,0
0.443086325,0.0051713232423737845
0.46604479100000001,0.11902481941643812
0.48224840200000002,0.40022262922621304
0.47947408600000002,0.69747924132890859
0.46049615999999999,0.88163521680300205
0.43560773600000002,0.94771661955791187
0.41486068100000001,0.96664267202033494
0.39877769299999999,0.96435657658768437
0.385871095,0.94625749557530003
0.38140806599999999,0.8636645475064636
0.39355072200000002,0.645732988749666
0.42607856500000002,0.3248721019310184
0.47103051699999998,0.064618976756745508
0.50713682599999999,0.0075601480477016586
0.52699931600000005,0
0.52161151500000003,0
0.50239234399999999,0
0.472920269,0
0.44280487299999999,0
0.418559768,0
0.40251698800000002,0
0.39326926899999998,0
0.38989184199999999,0
0.392706365,0
0.40436653099999997,0.0030308833845512704
0.42511358599999999,0.059853067645824286
0.44803184400000001,0.22197946293083962
0.46194362900000002,0.52063429517377369
0.44489566200000003,0.79487145620353272
0.419122673,0.85554085547151359
0.40561296299999999,0.8234727811189273
0.39865707,0.84248725421997606
0.37963893700000001,0.8205497635756861
0.36773752599999998,0.79840901552974719
0.36781794099999998,0.63584308528592393
0.39371155200000002,0.33215194554756095
0.43564794299999998,0.071203929545260988
0.47529250899999997,0.0065178118056595158
0.50580997900000002,0
0.50737807099999999,0
0.48570624400000001,0
0.45305777800000002,0
0.42362590999999999,0
0.40472839900000002,0
0.39596316999999998,0
0.39399300399999998,0
0.39885810799999999,0
0.41445860600000001,0
0.452293836,0.0060573640817021251
0.51083591299999997,0.08008488381307928
0.54404728400000002,0.23132380004754868
0.54239877800000003,0.30985270075520738
0.53238711800000005,0.37774837760969271
0.52896948300000002,0.42151622683819501
0.52321981399999995,0.40951523476596702
0.51835471,0.44559929380894059
0.50516665999999999,0.57224699956853542
0.47054802800000001,0.51036062412496519
0.46869848400000003,0.29290125359185915
0.50287483399999999,0.20709581128320714
0.52603433700000002,0.066013161100202111
0.54633911000000002,0.0046077792551239959
0.56696554200000004,0
0.556913675,0
0.52583329999999995,0
0.48558562199999999,0
0.45048450000000001,0
0.42672188500000002,0
0.41409673899999999,0
0.40931204999999998,0
0.409915162,0
0.42294238299999998,0
0.45784246699999998,0.0052307595222790514
0.516143299,0.074689390403902531
0.54505247099999998,0.22416979991253322
0.53998632899999999,0.35810468710100612
0.52193317500000003,0.43832385287979814
0.51083591299999997,0.61590918429942987
0.483374211,0.6351683734418152
0.47935346400000001,0.46889758175056667
0.49394877599999998,0.41072047044182408
0.494873548,0.29613612815929474
0.51035342400000006,0.19655027428742486
0.534236661,0.10831821743992502
0.56193960799999998,0.028192241877775533
0.57870612399999999,0.0029362256054428957
0.58534035600000001,0
0.56837280400000001,0
0.535885167,0
0.492340477,0
0.45575167900000002,0
0.43247155300000001,0
0.41823810900000002,0
0.41156366900000002,0
0.41192553599999998,0
0.425475453,0.00020252362041790319
0.46142093200000001,0.0070927294020269906
0.518113465,0.043084332009592149
0.55703429699999996,0.08604722322505641
0.57267500299999996,0.13557158622956764
0.57597201600000003,0.16260665510227434
0.57995255499999998,0.1685811019046026
0.58493828199999998,0.17843468319729019
0.58767239000000004,0.17591891423858452
0.58964255600000004,0.17183248654978994
0.58674761799999997,0.11519154625316627
0.59285915300000003,0.063972515490121826
0.60866068900000003,0.030293791330228054
0.625226167,0.0087118176935201443
0.62940774399999999,0.00092566502593182873
0.62655301399999996,0
0.60858027400000003,0
0.57657512799999999,0
0.53359334199999997,0
0.49567769699999997,0
0.47215632699999999,0
0.45848578699999998,0
0.45088657500000001,0
0.45120823399999999,0
0.46089823499999999,6.8975435939430804e-05
0.487756825,0.00058665809610185867
0.53568413000000004,0.0098113888717673483
0.572554381,0.027954863648771259
0.59157251399999999,0.053727461909416283
0.59515097900000002,0.10046639135194764
0.59338184999999999,0.16647845178029969
0.58397330199999997,0.22876620555853969
0.572554381,0.2410904282640785
0.56121587399999995,0.23836222963830409
0.55023923399999997,0.21284278590318198
0.551927948,0.13965984837144582
0.56286438000000005,0.068139659114590176
0.57922882099999995,0.024007487503705637
0.587793012,0.0024431246165993051
0.59864902900000005,0
0.58791363399999996,0
0.55864259599999999,0
0.516545374,0
0.47999678299999998,0
0.45740018500000001,0
0.44336777799999999,0
0.43665313,0
0.43621084799999998,0
0.44787101400000001,0.000154094059013622
0.47963491600000002,0.0070831902459928394
0.53114068599999997,0.089307413245044653
0.556913675,0.27186521319279944
0.54975674500000005,0.4399077196720888
0.53262836199999997,0.4664452848685493
0.52832616300000002,0.39155227017238065
0.53190462800000005,0.3480955441868383
0.53592537500000004,0.3276714773364327
0.53186442,0.3397667602971518
0.52506935799999999,0.3447755509963279
0.51730931599999996,0.24368067601797444
0.52880865300000002,0.11376544242605648
0.55377749200000004,0.033956093466118463
0.56579952600000005,0.0026687623458692502
0.57629367499999995,0
0.56652325999999997,0
0.54139359099999995,0
0.50858429500000002,0
0.47525230200000002,0
0.45112782000000001,0
0.43480358699999999,0
0.42607856500000002,0
0.42326404200000001,0
0.42772707199999999,0.00019261757376702748
0.44272445799999999,0.005572701577042604
0.46580354600000001,0.080355649088203224
0.48506292499999998,0.24162168587705893
0.49475292500000001,0.39599238041567253
0.500904668,0.4206595372482026
0.50621205400000002,0.46674503450239319
0.50014072600000004,0.48910078044971911
0.489807406,0.49242737767132977
0.47613686599999999,0.47250741852826866
0.47557396200000002,0.42487877934024249
0.48112259299999999,0.30707790702111193
0.499416992,0.16546766813129357
0.52635599700000002,0.054703757840452567
0.54420811400000002,0.0037613626023991716
0.55799927599999999,0
0.54999799000000005,0
0.52828595599999995,0
0.49929636900000002,0
0.469985123,0
0.447750392,0
0.43174781899999998,0
0.42302279799999998,0
0.42012786000000002,0
0.42350528700000001,0.00020949454213518609
0.43448192699999999,0.0088472003310821144
0.45177113899999999,0.10069129529998409
0.465361264,0.24949259027710521
0.472437779,0.37854159512299618
0.472679024,0.45707856742422226
0.47593582899999998,0.49616599305549547
0.47050782000000002,0.54017122051300115
0.46206425200000001,0.57209840886877428
0.44879578599999997,0.59557500565011601
0.43633147,0.59428795336673479
0.43202927099999999,0.52118830000498984
0.456475413,0.28216750170971061
0.49788910800000002,0.073316485716214283
0.52981383900000001,0.0045105532416987327
0.54879176600000001,0
0.54485143300000005,0
0.519400105,0
0.48341441800000001,0
0.45305777800000002,0
0.43335611800000001,0
0.42245989299999998,0
0.41908246599999999,0
0.42221864799999997,0
0.43914599300000001,0.00031185702419423501
0.47746371300000001,0.019354580702727622
0.53230670300000005,0.17979584738524407
0.54569579000000001,0.46952863361128921
0.51232359000000005,0.711575178822486
0.47404607799999998,0.9116520057176235
0.446262716,0.96379229881919815
0.42804873100000002,0.96877173826903973
0.41389570199999998,0.95548956416329756
0.40927184300000002,0.81072406596986901
0.42390736200000001,0.20730237070040852
0.490289896,0.48020808568216822
0.46278798599999998,0.27033491243054758
0.49515500000000001,0.087457183865031124
0.52382292600000002,0.0096653664063211259
0.54340396400000002,0
0.53568413000000004,0
0.50548831999999999,0
0.46656748799999997,0
0.43086325399999997,0
0.40798520399999999,0
0.394596116,0
0.38932893699999999,0
0.39097744400000001,0
0.40452736099999997,0.00052832248804670387
0.44091512199999999,0.020195127105585239
0.49495396200000003,0.19205879935779441
0.51051425399999995,0.50715693525994887
0.483454626,0.77160435396432714
0.45181134699999997,0.91908814473688161
0.42957661499999999,0.96394088951896462
0.41510192600000001,0.97439910654797257
0.40629649000000001,0.96978509015236192
0.40275823199999999,0.94043640905075265
0.40500985099999998,0.8426343773572712
0.41811748599999998,0.63035843745689069
0.44598126300000002,0.33427734289009992
0.48747537299999999,0.088800370412766338
0.518274295,0.011012955641456913
0.53865948299999999,0
0.53234691000000001,0
0.50022114100000004,0
0.45526918900000002,0
0.42467130400000003,0
0.40163242300000002,0
0.38932893699999999,0
0.383498854,0
0.38454424799999998,0
0.39769209100000003,0.00019812093301751398
0.43391902199999999,0.017688530412297006
0.48795786299999999,0.1355048121373284
0.51228338200000001,0.37067069072295078
0.49849221999999999,0.58737353280442373
0.47637811099999999,0.69653192975659117
0.46202404400000002,0.75176731210064029
0.45611354599999998,0.65320214792442566
0.45812391899999999,0.53451816989090062
0.47332234299999998,0.40353528460438864
0.48723412799999999,0.28888857091702125
0.49616018699999997,0.17330922128200332
0.51361022899999997,0.073853246688445284
0.53833782299999999,0.023284712988808361
0.54947529299999998,0.0039338011922477479
0.55409915200000004,0
0.53910176499999996,0
0.50585018699999995,0
0.463954003,0
0.427928109,0
0.40384383400000001,0
0.38989184199999999,0
0.38229263000000002,0
0.38176993300000001,0
0.393028025,0.0001493244809965337
0.42660126300000001,0.0040324947681397889
0.48136383700000002,0.0366010079219024
0.51867637,0.079645348854273754
0.533995416,0.1004887716795662
0.54239877800000003,0.13669573907913365
0.54995778200000001,0.15683253057666377
0.55204857100000004,0.13591279450309779
0.54674118500000002,0.14589698885533073
0.54469060400000002,0.17525080642557514
0.534638736,0.16012794209585524
0.53061798900000001,0.10620089169095454
0.54022757399999999,0.056722390013530861
0.554219774,0.017051975192324074
0.56097462899999995,0.00077670743555199309
0.56338707700000001,0
0.54814844600000001,0
0.51517831999999997,0
0.474247115,0
0.4364923,0
0.41272968500000001,0
0.39733022400000001,0
0.38916810699999999,0
0.38776084599999999,0
0.39704877199999999,0.00013758398126216249
0.42756624199999999,0.0011333251149835161
0.47830806999999997,0.009527415534442257
0.519239275,0.02418249432787109
0.54151421300000002,0.062023592534216097
0.55128462899999997,0.10861429816760126
0.55136504399999997,0.1301834306327245
0.54762574900000005,0.15948514973539818
0.54183587300000002,0.14499590550071759
0.53873989799999999,0.10851266946677579
0.53311085199999997,0.088562992183762304
0.52354147399999995,0.10486064026815275
0.52929114200000005,0.10892578830117856
0.52880865300000002,0.051157760030055704
0.52671786399999998,0.002830561107833556
0.52965300999999998,0
0.52370230399999995,0
0.49953761400000002,0
0.46475815199999998,0
0.43231072300000001,0
0.40774395899999999,0
0.392223875,0
0.382935949,0
0.37959872900000002,0
0.38277512000000002,0.00025608965045597178
0.39769209100000003,0.021186832442522972
0.41630814999999999,0.13572237827303102
0.428651844,0.29591012353940838
0.43528607600000002,0.40035984631685795
0.43528607600000002,0.5390180833047149
0.43343653300000001,0.59706825046007983
0.42346507999999999,0.60119723746041209
0.41908246599999999,0.56018400298208693
0.41992682199999998,0.4969992016460193
0.42591773599999999,0.38842159254008668
0.43830163599999999,0.27359913824731913
0.45957138800000003,0.16237844913868757
0.48196694899999998,0.053842298672443091
0.49969844400000002,0.0033354025964115091
0.51300711700000001,0
0.50934823699999998,0
0.48711350599999997,0
0.45884765399999999,0
0.43110449899999997,0
0.40927184300000002,0
0.39463632300000001,0
0.38691648899999997,0
0.383016364,0
0.38607213200000001,0.00046888620814144913
0.39737043100000002,0.027356098162318328
0.41124200900000002,0.2059470767623221
0.412609063,0.51044831098235699
0.40223553499999998,0.73692218396775977
0.38936914500000003,0.79187139163078546
0.383981344,0.7457778227830284
0.39656628199999999,0.56894388334639412
0.41687105499999999,0.42525814423790931
0.43508503900000001,0.48206161707772988
0.43138595200000002,0.36044544923554694
0.45157010199999997,0.1593710467536045
0.48015761299999998,0.061078115414982578
0.50500582999999999,0.025957144240844693
0.51091632799999998,0.0039525126136994021
0.51373085100000004,0
0.50504603800000003,0
0.47657914800000001,0
0.44167906400000001,0
0.41011619999999999,0
0.390253709,0
0.37867395799999998,0
0.37292428900000002,0
0.374210928,0
0.38747939399999998,0.0004354991620218315
0.41988661500000002,0.020372335273450982
0.463149853,0.14101844432508245
0.483695871,0.34391409182831817
0.47798640999999997,0.57677002709120284
0.46009408499999999,0.7584117011690602
0.43946765300000001,0.8452092157052673
0.43150657399999998,0.84415844097903969
0.42631981000000002,0.76269991869704246
0.43432109699999999,0.70589791341968333
0.43621084799999998,0.6469855533150779
0.44469462399999998,0.5004967698950108
0.46214466599999998,0.3155794963912632
0.487595995,0.09275214924523241
0.50987093400000005,0.009130439887173835
0.52410437899999995,0
0.51952072699999996,0
0.48779703299999999,0
0.44827308900000001,0
0.41349362699999997,0
0.38928873000000003,0
0.374773833,0
0.368260223,0
0.36926541000000002,0
0.38229263000000002,0.00039770942850182381
0.41634835799999997,0.02974382229579613
0.46069719799999997,0.22235442514110598
0.47617707399999998,0.53090870000381651
0.45715894000000001,0.77555870103111146
0.43170761099999999,0.89733116427600723
0.41441839899999999,0.92300653652322695
0.40392424900000001,0.91638416089180796
0.40018495399999998,0.90048532290776928
0.401753046,0.84930958523749556
0.40517068099999998,0.76915169019169383
0.41574524499999999,0.5930243820828236
0.44236259100000003,0.34614295232476505
0.48035865100000003,0.097837253192681856
0.50721724099999999,0.0096272097821844278
0.52229504199999999,0
0.51863616300000004,0
0.48787744799999999,0
0.44867516400000002,0
0.41289051500000001,0
0.38936914500000003,0
0.37521611500000002,0
0.36898395699999997,0
0.36926541000000002,0
0.38172972500000002,0.00041128438131969017
0.41538337800000003,0.034149077930502224
0.45965180300000003,0.22784751145432483
0.474568775,0.52282976862410191
0.456314583,0.77415204240668567
0.42977765299999998,0.88770872407184132
0.41413694699999998,0.89941436919762496
0.41132242400000002,0.89244931773020897
0.41421736199999998,0.81381145050939019
0.42069076399999999,0.68061401346048311
0.43114470700000002,0.48765669898239195
0.45024325500000001,0.33142183322033053
0.47086968800000001,0.17273320301378611
0.501467573,0.055108438190671613
0.52088778099999999,0.0064084784018831669
0.53270877699999997,0
0.52386313399999995,0
0.49338587099999998,0
0.454987737,0
0.421414499,0
0.39982308700000002,0
0.38699690399999997,0
0.38000080400000003,0
0.37935748499999999,0
0.39089702900000001,0.0004090830376194963
0.42354549499999999,0.01830050396095113
0.47131197000000002,0.090162268381953611
0.50765952299999995,0.18354069990989161
0.52523018799999999,0.26430983472311503
0.52937155700000005,0.31443846657332986
0.53025612200000005,0.33170287143272281
0.53097985599999997,0.33239482713581703
0.53130151599999997,0.32071486435320079
0.52973342400000001,0.29360091399790444
0.52796429600000006,0.24630761283354005
0.53049736599999997,0.19377217853777923
0.536367657,0.12596272097821826
0.54911342500000004,0.045399044910346832
0.55305375700000003,0.0033185256280433566
0.55811989900000003,0
0.54851031299999997,0
0.51795263599999997,0
0.47726267500000003,0
0.44135740400000001,0
0.41775561900000002,0
0.40255719499999998,0
0.39439507899999998,0
0.39230429,0
0.40352217400000001,0.00037753044458337375
0.43319528800000001,0.020194026433735159
0.47541313200000002,0.11462726848468301
0.501547988,0.33881944872483433
0.49378794599999998,0.64018596951579121
0.46162196900000002,0.81621751917370278
0.43838205099999999,0.86280382211968942
0.425716698,0.88113367732997727
0.418961843,0.81036928274351971
0.42270113799999998,0.74984150325358623
0.42961682299999998,0.62257778814855302
0.43476337900000001,0.44240367653749157
0.454264002,0.22908429972321762
0.48514333999999998,0.069474774068757961
0.50661412900000002,0.0091601580271264572
0.51783201300000004,0
0.51244421200000001,0
0.48831973000000001,0
0.455148567,0
0.42443005900000003,0
0.400707651,0
0.38494632299999998,0
0.37589964199999998,0
0.372321177,0
0.375256323,0.00015776296518061299
0.38792167599999999,0.0030209773379003902
0.41100076400000002,0.020814805357190019
0.439025371,0.060383224586954526
0.46861806900000003,0.12991119779513396
0.48341441800000001,0.22115469282449982
0.48072051799999999,0.34985551847514357
0.45816412699999998,0.36392834185987172
0.44417192700000002,0.38176582986254787
0.44107595199999999,0.40659625301950963
0.43717582700000002,0.41977863287750811
0.43166740399999998,0.38169942266092532
0.44051304699999999,0.23055956689296458
0.463793173,0.077282940173348316
0.47987616100000002,0.0073106624283462655
0.49238068400000001,0
0.49270234400000001,0
0.47288006100000002,0
0.44590084800000002,0
0.41892163599999999,0
0.3988179,0
0.38595151,0
0.38040287900000003,0
0.37887499499999999,0
0.384061759,0.0013138352983994726
0.39648586699999999,0.048990170266597424
0.407542921,0.2425778028241769
0.40911101300000002,0.51539949985471156
0.40275823199999999,0.68694361037977614
0.39684773400000001,0.74078003880235122
0.39781271400000001,0.68423192183175363
0.40834707100000001,0.61124967346735137
0.42121346100000001,0.53196754632360921
0.42812914600000002,0.44843976096342558
0.43343653300000001,0.37895874975418364
0.438784126,0.29218838512361234
0.45985284100000001,0.18258494985339005
0.48932491700000003,0.085056618559969058
0.50902657699999998,0.01142717514771021
0.52390334100000002,0
0.52498894299999999,0
0.496481846,0
0.459169314,0
0.42575690599999999,0
0.40553254799999999,0
0.39616420699999999,0
0.39371155200000002,0
0.39716939400000001,0
0.41365445699999998,0.00075872979533373613
0.45173093199999997,0.044477048790581925
0.501467573,0.24741085291795389
0.51039363100000001,0.56926161062045522
0.48425877499999997,0.83473668994220707
0.45305777800000002,0.95438962609443456
0.43126532899999998,0.97982395120648502
0.41695146999999999,0.9863102104191086
0.40645732000000001,0.98324410553535446
0.39966225700000002,0.96684776387506899
0.39672711199999999,0.89469395452317346
0.40565317000000001,0.69562057346471096
0.43440151199999999,0.40693122415255539
0.478629729,0.12197682131839917
0.51332877600000004,0.016391572082265719
0.533915001,0
0.53705118399999996,0
0.50874512500000002,0
0.46809537200000001,0
0.43351694699999999,0
0.41240802500000001,0
0.40195408300000002,0
0.39733022400000001,0
0.39998391700000002,0
0.41526275600000001,0.00084531598087472348
0.45366088999999998,0.047884361947866438
0.50279441899999999,0.25250329467773713
0.50922761400000005,0.56318480133606919
0.47762454300000001,0.81662623532070611
0.44356881500000001,0.94722975570955192
0.419444333,0.98354092004426241
0.40517068099999998,0.99056320644788542
0.39560130300000002,0.98735438111423357
0.392384705,0.96810913381528152
0.39198263,0.89458095221323142
0.403562382,0.69237762730370656
0.43311487300000001,0.39506598160850737
0.47609665899999998,0.11922367413068913
0.51035342400000006,0.016391205191648991
0.53110047800000004,0
0.53319126699999997,0
0.50251296700000003,0
0.46170238400000002,0
0.425395038,0
0.40275823199999999,0
0.390012464,0
0.38313698699999998,0
0.383338024,0
0.394998191,0.00044797344298960041
0.42796831699999999,0.025027810308745842
0.478790559,0.087815269106929342
0.51224317500000005,0.1649602584083987
0.52394354899999995,0.22963940522628282
0.52354147399999995,0.30575489945729495
0.50834305000000002,0.40036791791042575
0.492662137,0.57198283832451347
0.47119134699999998,0.67240080011505754
0.45317840100000001,0.64088929882800683
0.45040408500000001,0.52073152118719845
0.46439628500000002,0.38316625134648913
0.482811306,0.23843083818362723
0.50412126599999996,0.10026203327844624
0.52092798799999995,0.012714594321707335
0.53516143299999996,0
0.53845844600000003,0
0.50999155600000001,0
0.47239757100000002,0
0.43834184399999998,0
0.41723292200000001,0
0.40637690500000001,0
0.401994291,0
0.40480881299999999,0
0.42020827500000002,0.00088310571439473035
0.45812391899999999,0.050947531706687199
0.50709661900000003,0.27566803443488547
0.51562060200000004,0.60395552111675832
0.489807406,0.85594443514988205
0.456394998,0.96611251507920382
0.43178802599999999,0.99213129694365754
0.41570503800000003,0.99352327994341283
0.40464798400000002,0.98621591953061838
0.39901893799999999,0.97169182068734761
0.39628482999999998,0.90476400127971512
0.40432632400000001,0.71126295490767499
0.43090346200000001,0.42105321087992109
0.47175425199999999,0.13020691163219339
0.50725744800000006,0.016785979495217197
0.53254794699999997,0
0.53946363200000003,0
0.51497728300000001,0
0.47549354700000002,0
0.44151823400000001,0
0.41948454000000002,0
0.40838727800000002,0
0.40440673900000002,0
0.40661815000000001,0
0.42129387600000001,0.0010489402731427228
0.45607333799999999,0.058724145218241271
0.500743838,0.28027948259617674
0.50544811199999995,0.5926263057637049
0.47706163800000001,0.83766961353210001
0.445297736,0.95242896263879528
0.420771179,0.97820266157129121
0.40549234000000001,0.97865944038908159
0.39359092899999998,0.97522534421677776
0.38711752599999999,0.96203232453089627
0.386031925,0.88972405422936895
0.39371155200000002,0.69868741212969698
0.41948454000000002,0.41526074182347544
0.456475413,0.13082402164948126
0.48727433599999997,0.016998042271669303
0.50564914999999999,0
0.51377105899999997,0
0.492260062,0
0.45880744600000001,0
0.428410599,0
0.40657794200000003,0
0.39391258899999998,0
0.38760001599999999,0
0.38695669700000002,0
0.39367134399999998,0.00172108388293547
0.40850790100000001,0.063166089914617168
0.42354549499999999,0.27965980434457166
0.42342487200000001,0.58875084017951185
0.409995577,0.82161374636411311
0.39101765100000002,0.92209994980936516
0.37376864599999998,0.95311211296708753
0.36427968300000002,0.96126442247014277
0.357243376,0.94982954261948283
0.35282055400000001,0.87796741130786204
0.35672067899999998,0.73241236450729519
0.37654296199999998,0.52420597532734015
0.40834707100000001,0.30033372370494926
0.44031200999999998,0.11164077886475224
0.46548188699999998,0.014418434345657953
0.4811628,0
0.48401752999999997,0
0.46431587000000002,0
0.43508503900000001,0
0.40722126199999997,0
0.38631337700000001,0
0.37159744300000003,0
0.36395802300000002,0
0.36058059599999998,0
0.36287242199999997,0.00072130695243042794
0.37187889499999999,0.046398821840851825
0.38386072100000002,0.16396745239961122
0.39785292100000003,0.25938799710009641
0.41646897999999999,0.30599337835814977
0.428651844,0.3862371258082602
0.430219935,0.53140767124252641
0.41679063999999999,0.64780482006216555
0.39166097100000002,0.74669945201217625
0.37630171699999998,0.77652142200932917
0.37670379199999998,0.63972735624491872
0.40046640700000002,0.37013099462578603
0.44614209300000002,0.1454240668504054
0.48671143100000003,0.045500306720555737
0.50697599599999998,0.0079828060381390217
0.51473603800000001,0
0.50765952299999995,0
0.47661935599999999,0
0.43777893899999998,0
0.40283864699999999,0
0.38148848099999999,0
0.36753648799999999,0
0.36126412299999999,0
0.36106308599999998,0
0.37171806499999999,0.0014609584356958061
0.40320051499999998,0.059608351604485993
0.45024325500000001,0.21484417421727528
0.47553375399999998,0.40103382437973428
0.47444815200000001,0.53875685718562583
0.46881910700000001,0.62028288734110071
0.46455711500000002,0.62830935336262561
0.46491898199999998,0.60988447348261376
0.46922118099999999,0.54595965377266298
0.47388524799999998,0.64729704344865402
0.46250653400000002,0.64970311211296772
0.46025491499999999,0.52847694899633424
0.47846889999999997,0.32758672560397473
0.50745848599999999,0.1177285948676402
0.52559205499999995,0.016317460177692467
0.53443769900000004,0
0.53190462800000005,0
0.49712516600000001,0
0.45289694800000002,0
0.41240802500000001,0
0.38760001599999999,0
0.37139640499999999,0
0.36307345899999999,0
0.36182702700000002,0
0.37131599100000001,0.00049273409822689091
0.40082827399999998,0.015248340920631343
0.45249487399999999,0.081730021338358105
0.48642997900000001,0.19763737118470423
0.49535603700000003,0.30932988162641106
0.492581722,0.38687551548131588
0.49246109900000001,0.47143206213072314
0.487595995,0.55991103636326256
0.47436773799999998,0.59648819639507977
0.465200434,0.48976632002841075
0.46902014400000003,0.35526568750898913
0.47875035199999999,0.21347567221698746
0.49515500000000001,0.12616120880185264
0.516706204,0.05750019812093303
0.52876844499999998,0.0073480852712495721
0.534960396,0
0.52860761499999998,0
0.49543645200000003,0
0.45273611800000002,0
0.41618752799999997,0
0.39226408299999999,0
0.37831208999999999,0
0.37027059600000001,0
0.368421053,0
0.37919665499999999,0.00044577209928940508
0.41240802500000001,0.014885852991332589
0.46516022699999998,0.072745970807247151
0.49889429499999999,0.16945980493159674
0.50416147300000003,0.28510409420576932
0.49953761400000002,0.42403823293738463
0.48687226099999997,0.51408896657186187
0.47497085,0.53460292162335832
0.46789433499999999,0.53379502848538773
0.462828193,0.47465116040164235
0.46242611900000002,0.44615770132755744
0.46857786200000001,0.39698628709631045
0.47834827699999999,0.28807187240424875
0.49760765600000001,0.11787314977061961
0.51525873499999997,0.016508977079609407
0.52832616300000002,0
0.53053757400000001,0
0.501467573,0
0.45804350399999999,0
0.42008765199999998,0
0.39527964300000001,0
0.38016163400000003,0
0.372401592,0
0.37131599100000001,0
0.38217200800000001,0.0013042961423652924
0.41365445699999998,0.034927986709754409
0.46310964599999999,0.10780420368592983
0.49270234400000001,0.20304864089039892
0.49459209500000001,0.30294048153659614
0.489646576,0.45206867605319656
0.47746371300000001,0.56988312332514446
0.46005387800000003,0.64124114692941825
0.44650395999999998,0.69144609202790663
0.44376985200000002,0.69948173031485184
0.44706686499999998,0.63831115846446063
0.46081781999999999,0.47635793555052691
0.48405773800000002,0.26772411880211672
0.51011217900000005,0.097017252664359274
0.52498894299999999,0.017331178951632064
0.53266857000000001,0
0.53029632900000001,0
0.49961802900000002,0
0.45744039199999997,0
0.418720598,0
0.39230429,0
0.376663584,0
0.36846126000000001,0
0.36729524299999999,0
0.37758835600000001,0.0013519919225361786
0.40681918700000003,0.037301035218564114
0.45152989399999999,0.14449253157460623
0.48248964700000002,0.25256529919196008
0.490289896,0.36294470811650081
0.483615456,0.47625006970921752
0.47191508199999999,0.55441501492511092
0.45848578699999998,0.63510526825574265
0.44216155400000001,0.71098191669528321
0.42443005900000003,0.75104783960129295
0.41309155199999997,0.72889828618055175
0.416589602,0.6027484509878156
0.43838205099999999,0.3590101731430197
0.46881910700000001,0.12424310465774932
0.48984761399999999,0.020789123014021062
0.50186964700000003,0
0.50661412900000002,0
0.48441960499999998,0
0.44951952099999998,0
0.41490088899999999,0
0.39021350199999999,0
0.37425113599999998,0
0.36492300300000002,0
0.36186723500000001,0
0.36576735999999999,0.004288951309212463
0.37742752600000001,0.069657485595874272
0.39069599100000002,0.2558570418049837
0.39934059700000002,0.50533532334803899
0.40002412399999998,0.68654700162312465
0.394917776,0.77204278825128414
0.38695669700000002,0.81814222734890707
0.38092557599999999,0.79393918714650058
0.376904829,0.71192005600218444
0.37915644700000001,0.6190486673065243
0.38659482899999997,0.53245477706258648
0.40074785899999998,0.41070212591098976
0.41851956099999998,0.26747389940152771
0.44541835899999999,0.1182139911535332
0.46463753000000002,0.022931397324927109
0.477021431,0
0.48357524800000001,0
0.46540147199999998,0
0.43697479,0
0.408025411,0
0.38446383299999998,0
0.36914478699999997,0
0.35985686099999997,0
0.35631860399999998,0
0.357162961,0.00087319966774385366
0.36560652999999999,0.031977452370260256
0.37835229799999998,0.094924141696091022
0.39986329500000001,0.17561256057364039
0.42479192599999999,0.21635613044869226
0.44565960399999999,0.2604336353576886
0.456877488,0.29595488419464583
0.46580354600000001,0.30160683414489542
0.47107072500000002,0.27701745812310519
0.47561416899999998,0.23601009389464625
0.47714205300000001,0.1710058819903667
0.48735475099999997,0.11396099512475723
0.50436251099999996,0.068853628254686619
0.52233525000000003,0.025861018899269523
0.52768284300000001,0.0028356975764673468
0.52788388100000005,0
0.51730931599999996,0
0.48659080900000001,0
0.44746893999999998,0
0.412287403,0
0.389851634,0
0.37602026500000002,0
0.368340638,0
0.368581883,0
0.38040287900000003,0.00091685965113104558
0.41297093000000001,0.03575862706596114
0.46246632599999998,0.13372612642757117
0.49133528999999998,0.26652328581366053
0.49310441900000002,0.41765506998805424
0.48309275899999998,0.53657018911009724
0.46688914799999998,0.63668399857940117
0.45486711400000002,0.71321444609789875
0.45056491500000001,0.71033031896002663
0.45559084900000002,0.68497414154933411
0.46274777900000003,0.58396328452220547
0.46958304899999997,0.46851931752475107
0.48920429399999998,0.29804872894414819
0.52040529099999999,0.12520839387028462
0.53781512600000003,0.023352954643514393
0.54686180699999998,0
0.54774637100000001,0
0.51582163999999997,0
0.47143259199999998,0
0.42796831699999999,0
0.40062723700000002,0
0.38285553500000002,0
0.37296449700000001,0
0.36962727699999998,0
0.37863374999999999,0.0033654876269808448
0.40529130299999999,0.071957889762577554
0.44811225900000001,0.29581326441659961
0.46580354600000001,0.58684997989439414
0.45241445899999999,0.81223969110745309
0.43520566100000002,0.9262579211684131
0.42471151099999999,0.96989258910305576
0.42121346100000001,0.9656641747455974
0.42008765199999998,0.94148828444882815
0.425395038,0.93115884602628018
0.43174781899999998,0.85172959574524321
0.44871537099999997,0.67379168244296317
0.480921555,0.41222398818905831
0.518435125,0.1532212262364947
0.54167504300000002,0.024930584295320569
0.54847010600000001,0
0.54686180699999998,0
0.51590205499999997,0
0.46793454200000001,0
0.42515379399999997,0
0.39628482999999998,0
0.37915644700000001,0
0.36906437199999997,0
0.365968397,0
0.37417072099999998,0.0050983120096506724
0.40090868899999998,0.081249761521099098
0.44489566200000003,0.18312317838808795
0.47875035199999999,0.1516722140527911
0.50814201299999995,0.17218800355737113
0.52209400500000003,0.19018252074399503
0.52824574800000001,0.24199261229054142
0.52748180600000005,0.25509244175978324
0.51944031199999996,0.25844985779319668
0.51481645300000001,0.28236672331457718
0.50721724099999999,0.27278464107824713
0.50765952299999995,0.18853921767179999
0.52925093499999998,0.12673062303896895
0.55007840500000005,0.056056116653605562
0.55482288599999996,0.0087873971605601491
0.552169193,0
0.54396686900000002,0
0.51244421200000001,0
0.46757267499999999,0
0.42640022500000002,0
0.39917976799999999,0
0.38233283699999998,0
0.372723252,0
0.37039121899999999,0
0.37935748499999999,0.0025539255828424391
0.40726146899999999,0.047941963774688325
0.45217321399999999,0.18841630931520575
0.477021431,0.40909881391601416
0.469904708,0.59238966131593496
0.45740018500000001,0.65729774787863848
0.45587230099999998,0.71115031948834906
0.45193196899999999,0.72844187425337692
0.45157010199999997,0.59653038881600096
0.465441679,0.55758715119709024
0.46294881599999999,0.6269812093301752
0.45265570300000002,0.4737845647650003
0.472437779,0.27324141989603773
0.50034176299999999,0.10978944881288856
0.51658558200000004,0.020240621542055956
0.52679827899999998,0
0.52836636999999997,0
0.49997989599999998,0
0.45740018500000001,0
0.41900205099999999,0
0.39334968399999998,0
0.37770897799999997,0
0.36950665399999999,0
0.36813960000000001,0
0.37754814799999997,0.003623778621137011
0.40569337799999999,0.041417547937928054
0.45337943800000002,0.14960955500570852
0.48357524800000001,0.37214228898653057
0.47794620199999999,0.55266641424592322
0.45892806899999999,0.72587584128018479
0.44762976999999998,0.80299111244170152
0.438542881,0.77322857872445461
0.43520566100000002,0.70686503708530535
0.43355715500000003,0.66636911837652324
0.43034055700000001,0.56600692395971819
0.44019138800000002,0.44378575349059712
0.46178279900000002,0.27514007883745489
0.48441960499999998,0.10737237343007486
0.49829118300000003,0.021284425346564894
0.50572956499999999,0
0.51047404600000001,0
0.48924450200000003,0
0.45398254999999998,0
0.41980620000000002,0
0.39523943499999997,0
0.37967914400000002,0
0.37103453800000002,0
0.368340638,0
0.372240762,0.004337747761233442
0.384142174,0.074636558155097704
0.39825499599999997,0.2736438989025568
0.40549234000000001,0.51366117211279094
0.40376341900000001,0.6693412992624046
0.39387238099999999,0.68261173286840926
0.390414539,0.62551915022262916
0.394676531,0.58880257175646689
0.40114993399999999,0.58087296485775042
0.40010453899999998,0.60615062767646677
0.39556109499999997,0.52502267384011181
0.401270556,0.36538086181138252
0.42209802600000002,0.25327046295725558
0.44762976999999998,0.10697503089218985
0.46636645100000002,0.020065981608507175
0.47927304900000001,0
0.48663101600000003,0
0.469985123,0
0.44151823400000001,0
0.41180491299999999,0
0.38888665500000003,0
0.374532588,0
0.366290057,0
0.36267138399999999,0
0.36520445499999998,0.0062848362640555702
0.372562422,0.076311046929712384
0.38249366699999998,0.22090887611131119
0.39540026499999997,0.37847959060877367
0.40971412499999998,0.51369529294014471
0.41289051500000001,0.63819705548266725
0.407784166,0.64295562678125406
0.40444694599999997,0.59840116407055022
0.401270556,0.52874844805269205
0.403481967,0.46693691829492756
0.40420570099999997,0.43714833534389363
0.41043785900000002,0.3944407999976528
0.42820956100000002,0.22680884411844993
0.455228982,0.088433112905450736
0.47690080800000001,0.015927822342758052
0.49049093300000002,0
0.49676329899999999,0
0.47368421100000002,0
0.43605001799999998,0
0.40223553499999998,0
0.380965783,0
0.36938603199999998,0
0.36415906100000001,0
0.36431989100000001,0.0012474280967769401
0.377065659,0.0055198693282379344
0.40870893800000002,0.078698404172573636
0.454746492,0.28152581002110311
0.47215632699999999,0.58017770713910366
0.455068152,0.81808902820948626
0.43162719599999999,0.90294715894582045
0.42479192599999999,0.87859589493426815
0.42467130400000003,0.82953638234111438
0.42254030799999998,0.81701734071810572
0.42398777700000001,0.80088149139567977
0.42636001800000001,0.7673388836545838
0.44163885600000002,0.61202197821550253
0.47127176199999998,0.3489731465419828
0.50335732399999999,0.11574628486561506
0.52551163999999995,0.022677509018171373
0.53367375699999997,0.0062852031546722816
0.53307064500000001,0
0.500502593,0
0.45599292299999999,0
0.41634835799999997,0
0.39005267199999999,0
0.37513570000000002,0
0.36701379099999998,0
0.36516424800000002,0.000176107496015568
0.37602026500000002,0.0034274921412029945
0.40472839900000002,0.054983328490377237
0.45092678200000003,0.18981966592407981
0.47633790399999998,0.41834482434744835
0.46970367099999999,0.64128150489725588
0.45136906399999999,0.81520343350914759
0.43842225899999998,0.89535986099248188
0.43424068199999999,0.91898248023927176
0.434602549,0.943444178326452
0.44304611799999999,0.91353085256574063
0.45289694800000002,0.80936693757869871
0.47332234299999998,0.61089635780347185
0.50158819499999996,0.36192145018652649
0.53202525000000001,0.14043398757268058
0.54448956599999998,0.031698615501568918
0.54915363299999997,0.0064436999010862922
0.54991757500000005,0
0.52108881799999995,0
0.47420690799999998,0
0.43291383500000002,0
0.40500985099999998,0
0.38788146800000001,0
0.37754814799999997,0
0.37537694500000002,0.0001016287008256507
0.38502673799999998,0.005033739261111639
0.41240802500000001,0.067570978658706551
0.457199148,0.21232473635240254
0.48671143100000003,0.35815018153747757
0.49290338099999997,0.45484090155297419
0.49636122399999999,0.48195008233025394
0.50633267699999995,0.41913070404841707
0.51626392200000004,0.37583871194977408
0.52430541600000002,0.34880877954570139
0.52800450300000001,0.3380541148984007
0.52454666100000003,0.31261428642710204
0.52309919199999999,0.24521060988960963
0.53118089300000004,0.15152765914981164
0.54276064499999999,0.073347304528017063
0.54565558300000006,0.012757887414477824
0.54597724299999995,0.0018740772700990035
0.54203690999999998,0
0.51296690899999997,0
0.46877889900000003,0
0.429737445,0
0.401994291,0
0.38434321100000002,0
0.37553777500000002,0
0.37252221499999999,0.00010933340377633181
0.380965783,0.0032660602698553884
0.40943267300000002,0.030148502646015138
0.45900848399999999,0.082613127052753019
0.49676329899999999,0.12471309153774106
0.51369064399999997,0.15444517333380284
0.51895782199999996,0.23284749677869998
0.51775159800000004,0.29152541377923707
0.517108279,0.34727444298666665
0.51260504200000001,0.35564835442220516
0.51063487600000002,0.35818687059914733
0.50617184699999995,0.34613891652798173
0.50412126599999996,0.3048901382737354
0.50910699199999998,0.21881943404920967
0.52193317500000003,0.10914922468674826
0.52913031200000005,0.023209133521768344
0.53218608000000001,0.0020208335167786404
0.53290981500000001,0
0.50729765599999999,0
0.46383338000000002,0
0.42430943700000001,0
0.39733022400000001,0
0.38000080400000003,0
0.37087370800000002,0
0.36813960000000001,0.0002003222767177086
0.377387319,0.0056706613717012752
0.40291906199999999,0.061873167381369498
0.44722769499999998,0.18818149932051811
0.47501105700000001,0.42393293533039283
0.46789433499999999,0.71654654667875861
0.447669977,0.89164252526408727
0.436251055,0.90784661624122009
0.43629126299999998,0.87135017214507904
0.43802018399999998,0.8398148229679383
0.44706686499999998,0.78378182042318534
0.45884765399999999,0.66605506000862869
0.472839854,0.49666312984112143
0.490691971,0.32228552308328928
0.50757910799999995,0.14496435290768117
0.51517831999999997,0.031656056190031812
0.51835471,0.0045443071784350532
0.51968155699999996,0
0.49724578800000002,0
0.46121989499999999,0
0.42394756900000002,0
0.39716939400000001,0
0.37774918600000001,0
0.36705399900000002,0
0.36054038799999999,0.00026159300970645831
0.36194765000000001,0.0049372470289197699
0.37047163399999999,0.056655615921291688
0.38591130200000001,0.13566440955559245
0.40971412499999998,0.20624645950554887
0.43279321300000001,0.2853135887479048
0.44666478999999998,0.31241212969730026
0.45462586900000002,0.30703901661574146
0.45832495699999998,0.32490438830528717
0.45462586900000002,0.34909678867980981
0.447669977,0.32072477039985159
0.44654416800000002,0.26336289004141444
0.454585662,0.18863974570077552
0.46861806900000003,0.11752093477858865
0.48506292499999998,0.068549109042826337
0.49302400400000002,0.019499502496323699
0.49306421099999997,0.0023125115570544253
0.49382815299999999,0
0.47340275799999998,0
0.44409151200000002,0
0.41281010000000001,0
0.38828354300000001,0
0.37139640499999999,0
0.36186723500000001,0
0.35655984899999998,3.52214992031136e-05
0.35728358300000002,0.001523696731151353
0.363676571,0.037084569754711666
0.37505528500000002,0.11270696299687978
0.394274456,0.20433422561131254
0.41578545300000003,0.30878614973246288
0.42708375199999998,0.39664691327586404
0.42917454100000002,0.45396476676029751
0.432753006,0.47718050431316544
0.43524586900000001,0.47467390761987677
0.437376865,0.43910276165905016
0.44063366999999998,0.3522766296547411
0.44730810999999998,0.28309830320427626
0.46407462500000002,0.19289897887003563
0.48888263399999998,0.097920537362672644
0.50420168099999996,0.022032515314014366
0.51180089299999998,0.0018883860041502669
0.51256483500000005,0
0.48823931500000001,0
0.447991637,0
0.40890997499999998,0
0.383498854,0
0.368018978,0
0.36050018099999998,0
0.35977644600000003,0.00027149905635733397
0.37087370800000002,0.0051287639308367017
0.40026536899999998,0.06417870801670679
0.44819267400000001,0.17255599484592055
0.47802661699999999,0.33998726155778747
0.48104217799999999,0.57264104009087147
0.46885931400000003,0.76761295094525717
0.452374251,0.84889609951247658
0.44473483200000002,0.87835338023662879
0.44099553699999999,0.91040090871467871
0.44135740400000001,0.89569519901614725
0.448313297,0.81039790021162095
0.46620562100000001,0.63086181138300179
0.49760765600000001,0.40368497597600267
0.53230670300000005,0.17826738107607493
0.55148566600000004,0.039300222188957554
0.55828072900000003,0.0061289077519584602
0.55671263699999995,0
0.52913031200000005,0
0.47943387900000001,0
0.43492420900000001,0
0.40601503799999999,0
0.38848458000000002,0
0.37815126100000002,0
0.374371758,0.00026195990032315742
0.383016364,0.008654582757315071
0.40878935300000002,0.080424257633525981
0.45249487399999999,0.21388548903584031
0.48136383700000002,0.45188706519793048
0.48104217799999999,0.71354464765292802
0.47058823500000002,0.86320923625114077
0.46310964599999999,0.93347649405196975
0.46773350499999999,0.94684085165585119
0.48176591200000002,0.92125059803170595
0.50424188800000003,0.85469113680323838
0.53041695099999997,0.72981551272230005
0.56491496100000005,0.51377380753211854
0.59655824099999999,0.28049668184126231
0.62208998400000004,0.11654647330063579
0.62956857399999999,0.027102576746179278
0.62136625000000001,0.0035819530908333141
0.61296288899999996,0
0.58011338499999998,0
0.52555184799999999,0
0.47661935599999999,0
0.44163885600000002,0
0.41876080599999999,0
0.40444694599999997,0
0.39761167600000002,0.00019922160486761129
0.40464798400000002,0.0066495255370544824
0.42909412600000002,0.068071050569267294
0.47545333899999997,0.23140451598322251
0.50910699199999998,0.46777673091655086
0.51855574800000004,0.68651765037378976
0.52273732500000003,0.86923871664597496
0.53110047800000004,0.93815288185241419
0.54316271999999999,0.95923074778177908
0.55900446299999995,0.93451332693476241
0.58377226500000001,0.89004838553453125
0.60894214099999999,0.77066548087619469
0.63933898899999997,0.6225135822906307
0.67122351300000005,0.40288588821283211
0.693779904,0.16588629032494748
0.69743878400000003,0.033361730667065964
0.68601986199999998,0.0047644415484545113
0.67311326400000004,0
0.63676571100000001,0
0.57573077100000003,0
0.51996300900000003,0
0.48015761299999998,0
0.454585662,0
0.438542881,0
0.42985806799999998,0.00018711421451654098
0.43520566100000002,0.0098807311983234846
0.45836516399999999,0.08346431328349474
0.503598569,0.20561320630112598
0.539141973,0.37374743543458949
0.55803948400000003,0.40997238047437445
0.57745969200000002,0.38249667597101333
0.60576575099999996,0.28519581685994444
0.623014756,0.24153143078535105
0.624743677,0.31551785876765792
0.60069961000000005,0.46543303365707789
0.58131960900000001,0.5430769941972583
0.58341039800000005,0.50610726120557303
0.609665876,0.34939580453241986
0.63342849099999998,0.16535650027443397
0.65007438399999995,0.042593065473831987
0.64557114699999996,0.002685272423620713
0.642515379,0
0.61107313699999999,0
0.55196815600000004,0
0.49776848499999998,0
0.45788267500000002,0
0.43182823399999998,0
0.41369466399999999,0
0.403562382,0.0010041796179054367
0.40714084699999997,0.011620893393327307
0.42519400099999999,0.1003750355883896
0.46491898199999998,0.32171170615877315
0.49515500000000001,0.58707708518613078
0.50271400399999999,0.78911494242752489
0.50524707499999999,0.90613763974863593
0.51159985500000005,0.92022844077358301
0.51952072699999996,0.87836805586129674
0.52559205499999995,0.83867892961863866
0.54034819700000003,0.8716191029671172
0.55385790700000004,0.77037710485146804
0.57898757599999995,0.58841917106201769
0.61235977600000002,0.40411240354445682
0.63873587700000001,0.17203244193589076
0.64464637499999999,0.037420274668991421
0.62980981899999999,0.0067724338936486902
0.61388765999999995,0
0.58353102000000001,0
0.53375417199999997,0
0.48486188699999999,0
0.445378151,0
0.41731333700000001,0
0.39897873,0
0.38647420700000001,0.00023480999468742397
0.38285553500000002,0.012932527348026593
0.382935949,0.10754114311375654
0.39326926899999998,0.33554751820511242
0.40517068099999998,0.61162940525563447
0.41164408299999999,0.82586013836178851
0.411965743,0.94266086685979644
0.41136263099999998,0.97551922360075194
0.41598648999999999,0.97569679865923731
0.42527441599999999,0.95071741791189346
0.43761810899999998,0.90621028409074378
0.457279563,0.80356859827238492
0.47955450100000002,0.60744978735019772
0.51220296700000001,0.37611975016216531
0.54087089399999999,0.18573360512590192
0.55317437999999997,0.048158429238540676
0.55096296899999997,0.0056148939979630231
0.54690201400000005,0
0.52474769799999998,0
0.48795786299999999,0
0.45080616000000001,0
0.420932009,0
0.39994371000000001,0
0.38800209099999999,0
0.381046198,0.00017904262094916077
0.37975955900000002,0.0042328170448575064
0.38281532699999998,0.065588301766064769
0.39053516100000002,0.18442894209291999
0.40287885499999998,0.42774639640036227
0.41417715399999999,0.68909615762795084
0.421575329,0.8309070856851033
0.42873225799999998,0.86632303691506607
0.44630292300000002,0.86417525924491001
0.46761288200000001,0.78611341029231019
0.49016927300000002,0.73146835495052964
0.50556873499999999,0.66297538017205626
0.52816533300000001,0.51348873352294233
0.56041172400000006,0.32743740112297826
0.58783321899999996,0.14451968148024197
0.59764384199999998,0.037771388989172462
0.58835591700000001,0.0034924317803587319
0.58300832300000005,0
0.56298500299999998,0
0.52579309200000002,0
0.48695267599999997,0
0.455228982,0
0.43251176099999999,0
0.41695146999999999,0
0.40854810800000002,0.00022710529173674288
0.40822644800000002,0.0030092368381660225
0.41421736199999998,0.03169531348601861
0.42627960300000001,0.073583948975787891
0.445217321,0.122468454744776
0.46958304899999997,0.1806371275693347
0.49467251000000001,0.23448052691362822
0.51035342400000006,0.24640373817511546
0.52193317500000003,0.28022591656613882
0.52808491800000001,0.31459512886665952
0.52595392200000002,0.29768037076498161
0.52941176499999998,0.25607864373747075
0.54971653700000001,0.16584373101341027
0.57492662100000003,0.089626608081572981
0.59486952699999995,0.041834702569114979
0.59418599999999999,0.0081798262993064315
0.587390937,0.00090805427633027208
0.57959068800000002,0
0.55076193200000001,0
0.50725744800000006,0
0.46704997799999998,0
0.43999034999999997,0
0.42201761100000001,0
0.412206988,0
0.40931204999999998,0.00022930663543693747
0.41908246599999999,0.0013285109230674313
0.44935869099999998,0.034503127375616879
0.501467573,0.13255134267290047
0.53853886100000004,0.27782278302675895
0.552088778,0.43914348651750346
0.55719512699999996,0.58463799636631486
0.56218085299999998,0.70293637236169049
0.56684491999999997,0.75361277190263654
0.57842467099999995,0.75791162925849909
0.587712597,0.76023367997158708
0.59816653900000005,0.70824931538210822
0.61517429899999998,0.59231995209876098
0.63994210100000004,0.38493613168144541
0.66503156299999999,0.16477754688128257
0.67009770400000002,0.037331854030366957
0.65598488200000005,0.0036634028077405121
0.64082666600000004,0
0.60399662300000001,0
0.54625869500000002,0
0.49278275900000001,0
0.45261549600000001,0
0.42764665699999999,0
0.41248844000000001,0
0.40424590900000001,0.00023077419790373387
0.40874914600000001,0.011952929401440007
0.42997869,0.10088244531128435
0.47468939700000001,0.32446852225264938
0.50327690899999999,0.56633455728043058
0.50725744800000006,0.73674167378434563
0.50464396300000003,0.76604963002750315
0.51216276000000005,0.71642694033771603
0.52643641200000002,0.70917608107989216
0.53339230400000004,0.70256654662005746
0.53938321700000003,0.6887831999319044
0.54227815499999998,0.70071374900572736
0.55003819700000001,0.61222890452332057
0.574444132,0.40082359605636592
0.60375537800000001,0.17018184566526051
0.61493305499999995,0.040527104411199416
0.60994732799999996,0.0036692730576076984
0.60146355200000001,0
0.57287604000000003,0
0.52181255299999996,0
0.47388524799999998,0
0.44059346199999999,0
0.41799686400000002,0
0.40476860599999998,0
0.39901893799999999,0.00036578994484900263
0.40529130299999999,0.008868846877467338
0.427767279,0.052830414351586939
0.472035704,0.10597452018045139
0.50468416999999999,0.15797832997261507
0.51377105899999997,0.29696420028118475
0.51232359000000005,0.3912701312881382
0.50922761400000005,0.44024635971130194
0.501628403,0.46417276438871607
0.494551888,0.49623937117883515
0.49246109900000001,0.52620589607896662
0.48864139000000001,0.54393478445910148
0.48691246799999999,0.46471282737649522
0.49563748899999999,0.3102390365745919
0.51642475200000004,0.15824175743540511
0.53286960699999997,0.044747814065705875
0.537091392,0.0033665882988309385
0.53672952399999996,0
0.51437417100000005,0
0.472035704,0
0.43130553700000002,0
0.403321137,0
0.38534839799999998,0
0.374452173,0
0.37071287800000002,0.00059289523658574489
0.37859354299999998,0.014504286749965558
0.40106951899999999,0.1114965908523896
0.44011097300000002,0.34136090002670938
0.46017449999999999,0.6055452581589138
0.454746492,0.81253026847587695
0.44457400200000002,0.91852643520271482
0.44015117999999998,0.90539285179673501
0.44385026700000002,0.85532952647629368
0.45345985300000002,0.8131473784931661
0.46254674099999998,0.78479076961910776
0.469663463,0.69549839888934806
0.48703309099999997,0.55687464961946187
0.51312773899999997,0.3750183445308346
0.53797595600000003,0.17117868747083231
0.54903301000000004,0.042703866440075094
0.54637931699999998,0.0061696326104120555
0.53966466999999996,0
0.51968155699999996,0
0.48003699100000002,0
0.439186201,0
0.40742229899999999,0
0.38635358400000003,0
0.372723252,0
0.36568694499999999,0.00013758398126216249
0.36576735999999999,0.013861861280125409
0.36962727699999998,0.10716581401287327
0.38185034800000001,0.32389470532813208
0.39367134399999998,0.597303060454768
0.401994291,0.81189077813097377
0.40050661399999998,0.92362914989976619
0.400948896,0.96063850707805454
0.40625628200000002,0.96569462666678418
0.412609063,0.95912361572170379
0.42398777700000001,0.93413139380277777
0.44260383599999997,0.85005253873631148
0.47231715699999999,0.6796927511219506
0.51047404600000001,0.44140426649760411
0.55019902700000001,0.18397986797808003
0.57126774199999997,0.046668486444125558
0.56571911100000005,0.0058042095561797553
0.554380604,0
0.53295002199999997,0
0.492662137,0
0.45157010199999997,0
0.41759478900000002,0
0.39624462199999999,0
0.38168951800000001,0
0.37179847999999999,0.00012804482522798592
0.37139640499999999,0.012752384055227323
0.36938603199999998,0.091000980331727724
0.37521611500000002,0.30175248971972451
0.38386072100000002,0.55516053665824294
0.39463632300000001,0.75207880223421775
0.403160307,0.85283540406397318
0.41634835799999997,0.88656916181637246
0.43323549500000003,0.8663699989140029
0.45707852500000001,0.8183847420465451
0.47979574600000002,0.770012048687854
0.50046238600000004,0.73434000780743203
0.52362188899999995,0.60856953751236442
0.56419122700000002,0.38575576531915079
0.60837923699999996,0.15870477339367942
0.62615093899999996,0.042359723041611397
0.61863214200000005,0.0048209427034261688
0.61256081399999995,0
0.589441518,0
0.53600579000000004,0
0.48683205299999999,0
0.45301757100000001,0
0.43198906399999998,0
0.41815769400000002,0
0.41144304599999998,0.00022453705741984925
0.42274134499999999,0.011966504354257872
0.44787101400000001,0.079423380031170859
0.49081259300000002,0.20973192036419019
0.52458686799999998,0.42831727819994625
0.53343251199999997,0.65327736050084961
0.53303043699999997,0.83065393115957964
0.53853886100000004,0.91547977552164583
0.54649994000000002,0.93788505170222725
0.55900446299999995,0.93862396940425807
0.57609263799999999,0.89023329840534593
0.59671907000000002,0.79795663939935668
0.62381890600000001,0.63201164657573694
0.65586425999999998,0.40077626716681203
0.68517550599999999,0.17087380136835531
0.69233243499999997,0.04011325179556282
0.67693297399999997,0.0051852650858083731
0.65510031800000001,0
0.61790840700000005,0
0.55803948400000003,0
0.50355836099999995,0
0.463954003,0
0.43797997700000002,0
0.42052993399999999,0
0.41140283900000002,0.00017500682416547069
0.41618752799999997,0.012971417753396698
0.43572835799999998,0.10353102867323517
0.47911221900000001,0.31188087208432019
0.50729765599999999,0.57168088734697098
0.50958948199999998,0.77147520846724904
0.50757910799999995,0.89451931458962675
0.51115757299999998,0.93536304560303429
0.52008363199999996,0.91542364125729059
0.534799566,0.89139744233213158
0.554139359,0.86191741438974578
0.57355956699999999,0.76512946836082119
0.59917172600000002,0.60306801271496191
0.63282537900000002,0.37978168540743945
0.65932210199999997,0.16396928685269443
0.66406658399999996,0.048457445091150429
0.64850629199999998,0.0058900619604873462
0.63387077300000005,0
0.60126251500000005,0
0.54654014699999998,0
0.49607977199999997,0
0.45912910600000001,0
0.43488400100000002,0
0.419444333,0
0.41248844000000001,6.3105186072245204e-05
0.41859997599999998,0.010863264269843671
0.44175947900000001,0.087800960372878184
0.48647018600000003,0.22695596725574596
0.52161151500000003,0.43691022333365648
0.534397491,0.6206681224886339
0.53894093499999995,0.73994609643059472
0.54702263699999998,0.78647039486235859
0.56117566600000002,0.8306256805820954
0.572071891,0.86061348513799585
0.58956214100000004,0.82811504809202197
0.61750633300000002,0.72094886718853135
0.64910940500000003,0.55805603740523257
0.68336616900000002,0.35044841371172919
0.70443488399999998,0.15800254475331707
0.70117807899999995,0.038019773936677756
0.69080455100000004,0.0043285754958159797
0.67962687499999996,0
0.64838567000000003,0
0.59289936099999996,0
0.53974508499999996,0
0.50094487600000004,0
0.47750392000000003,0
0.46431587000000002,0
0.45707852500000001,0.00037276086656628539
0.46310964599999999,0.010196257128684695
0.48715371299999999,0.052864535178939936
0.53524184799999996,0.13077375763499355
0.57814321899999999,0.19975799894922536
0.59897068899999995,0.25085522202752542
0.61087210000000003,0.30096771069060557
0.62011981800000004,0.38105883164416909
0.62635197600000003,0.4171450920308421
0.62599010899999996,0.47097308196923365
0.63177998499999999,0.45743371754118689
0.63214185199999995,0.38164438906842052
0.640625628,0.2561876102506303
0.65493948800000001,0.13483413609000236
0.66973583699999995,0.055327471888840997
0.66466969600000003,0.016189415352464511
0.65067749600000002,0.0024849501469030029
0.640545213,0
0.61115355199999999,0
0.56250251299999998,0
0.51461541600000005,0
0.47814723999999997,0
0.45281653300000002,0
0.43729645,0
0.42881267299999998,0.00015776296518061299
0.43387881499999997,0.0065057044153084389
0.454746492,0.064051030082095214
0.49788910800000002,0.18473676332033093
0.53355313400000004,0.30466853634124919
0.552088778,0.40493643986956385
0.55884363299999995,0.54865153022738344
0.56073338399999995,0.7049399620194835
0.56616139300000001,0.72218859058235874
0.57878653899999999,0.67754277210809466
0.60576575099999996,0.68493892005013268
0.62148687199999997,0.60298472854496898
0.63656467400000005,0.45123987015007322
0.65658799400000001,0.2798648961993061
0.67130392800000005,0.11298433230310448
0.65912106500000001,0.027173019744585507
0.63901732899999997,0.0056497486065494396
0.62108479800000005,0
0.59080857200000003,0
0.54444935900000002,0
0.49788910800000002,0
0.46061678299999997,0
0.42929516299999998,0
0.410719312,0
0.39970246500000001,0.0002582909941561664
0.39540026499999997,0.0076140809683564268
0.39672711199999999,0.072370641706364175
0.410880142,0.2631530286086628
0.42889308799999998,0.49736132268470035
0.44389047500000001,0.66628803555023497
0.45152989399999999,0.69229507691494985
0.46230549599999998,0.64728970563631993
0.47802661699999999,0.60714123234155459
0.48530416999999998,0.55412333688483462
0.48852076700000002,0.58992012057493226
0.49157653499999998,0.59797300272086151
0.49780869300000002,0.5221792715606941
0.51698765599999996,0.36923504773980648
0.53797595600000003,0.17018331322772753
0.554461019,0.044298006169632712
0.55220940100000004,0.005158848961406037
0.54376583199999995,0
0.52804471100000006,0
0.49427043500000001,0
0.45860640899999999,0
0.43017972700000001,0
0.409673917,0
0.39636524499999998,0
0.38776084599999999,0.00012180768474410122
0.38506694499999999,0.012118763960187994
0.38575047200000001,0.059935984925198388
0.39620441499999998,0.08786993580881737
0.42237947799999997,0.084142327143154672
0.45667645000000001,0.12035589857382253
0.48309275899999998,0.12657726276118939
0.49776848499999998,0.12800410036953189
0.50444292499999999,0.19064810493658668
0.50158819499999996,0.35734522352443843
0.47633790399999998,0.51608485152670491
0.44296570299999999,0.60739512064830936
0.44795142900000001,0.57387672768791442
0.47372441799999998,0.413849680511651
0.51469582999999997,0.18708633082967149
0.54087089399999999,0.041829199209864533
0.54344417199999995,0.0035261857170950472
0.53737284399999996,0
0.51706807099999996,0
0.47529250899999997,0
0.43468296400000001,0
0.40432632400000001,0
0.38852478800000001,0
0.37726669600000001,0
0.37465321099999999,0.00023591066653752129
0.38285553500000002,0.0098488117146706654
0.40734188399999999,0.083300313177830279
0.452293836,0.30292397145884514
0.48015761299999998,0.54696456717180164
0.48397732300000001,0.7381376925808848
0.48064010299999999,0.81709402085699678
0.483454626,0.8265275123935657
0.49547666000000001,0.78917584626989801
0.51039363100000001,0.71800016730212191
0.52543122499999995,0.65594502217486916
0.53829761600000003,0.57419078605580764
0.55136504399999997,0.45462186785480563
0.571991476,0.31143033040701301
0.59169313700000004,0.16024718154628206
0.59430662199999995,0.044586382194358211
0.587873427,0.0058904288511040419
0.57693699499999995,0
0.55148566600000004,0
0.50235213700000003,0
0.455148567,0
0.42250010100000002,0
0.40243657300000002,0
0.38932893699999999,0
0.38386072100000002,0.00025168696305558259
0.39150014100000002,0.014087865900012058
0.41200595099999998,0.090609874934326443
0.45591250900000002,0.29802194592912828
0.48437939800000002,0.54363173280970611
0.48787744799999999,0.67497967425983529
0.48912387899999998,0.60868364049415824
0.50363877599999995,0.59565352024208862
0.51738973099999996,0.60391663071138568
0.52265691000000003,0.59454551057965765
0.53106027099999997,0.54610971203489278
0.53290981500000001,0.5453183289746717
0.54079047899999999,0.43683904655401651
0.55811989900000003,0.28440626825280713
0.57376060500000003,0.139765512869055
0.58433516900000004,0.038005098312009801
0.58389288699999997,0.0038765662560426863
0.57918861300000002,0
0.55739616400000003,0
0.50926782199999998,0
0.46351172000000002,0
0.43303445800000001,0
0.41140283900000002,0
0.39909935299999999,0
0.395159021,0.00023444310407072489
0.40243657300000002,0.011623094737027537
0.42511358599999999,0.089429587820405471
0.46709018499999999,0.26208464313283464
0.49953761400000002,0.4799123718451076
0.50713682599999999,0.65053265179732345
0.50685537400000003,0.67028861083472013
0.52153110000000003,0.65233701985024894
0.54054923399999999,0.68031316315479018
0.54806803100000001,0.66428371211120685
0.554380604,0.67882468792284112
0.55795906900000003,0.66420336306614913
0.571669816,0.52778022371522293
0.59571388400000003,0.33631138446908015
0.61593824100000005,0.17047462437738656
0.62647259899999996,0.047234598665692393
0.62120542000000001,0.0047233497993842063
0.61252060600000002,0
0.587873427,0
0.53757388100000003,0
0.489566161,0
0.45362068300000002,0
0.42668167699999998,0
0.41003578499999999,0
0.40215511999999998,0.00025278763490567987
0.40677898000000001,0.012829797975350847
0.42668167699999998,0.09426960883589991
0.46970367099999999,0.31220667095194926
0.50034176299999999,0.56753722472197077
0.50906678500000002,0.78121542055937854
0.50886574699999998,0.88319119990842543
0.51763097599999996,0.92596697690937346
0.531944835,0.92391128878400708
0.55015882000000005,0.92343543165415021
0.57323790799999996,0.89863435974652162
0.59796550199999998,0.80604327548202082
0.63395118800000005,0.6480366949319204
0.67110289099999998,0.41666960179160067
0.70170077600000003,0.19769313855844248
0.70600297499999998,0.048236576939897587
0.695830485,0.0052564418654479968
0.67689276700000001,0
0.64910940500000003,0
0.59370350999999999,0
0.53765429600000003,0
0.496562261,0
0.46769329700000001,0
0.45024325500000001,0
0.43995014300000002,0.00022820596358684022
0.44376985200000002,0.013565046771215849
0.46455711500000002,0.10153551060900901
0.50677495900000002,0.27754357926745155
0.54432873599999998,0.43487544797344319
0.57066462900000003,0.54009784238966219
0.58932089600000004,0.59466254868638424
0.61445056499999995,0.60924755137202502
0.64014313899999997,0.62018896334322404
0.65759318099999997,0.60720213618392727
0.660447911,0.55821820305781367
0.65481886499999997,0.42276182048188937
0.66507176999999995,0.29316358038279838
0.678300028,0.18343173339673174
0.68171766300000003,0.10732651210298753
0.66957500700000006,0.029380233694647238
0.65288890700000002,0.0034190536570189128
0.63793172799999998,0
0.61123396699999999,0
0.57046359199999996,0
0.52655703399999998,0
0.490531141,0
0.463310683,0
0.44525752899999999,0
0.43424068199999999,0.00034707852339734864
0.42845080600000002,0.0057033146365874851
0.428491014,0.070370720954737287
0.43850267399999998,0.27415424375038489
0.45422379499999999,0.53341896560327084
0.46853765400000003,0.751190560051189
0.47376462499999999,0.84373578298860374
0.47199549699999999,0.86485327310457127
0.47143259199999998,0.89816657421023072
0.46950263399999997,0.91700860872142997
0.47034699000000002,0.89997167604439277
0.47907201199999999,0.85632636828186937
0.49989948099999998,0.69335245567227588
0.53085923400000001,0.46856004238320353
0.56600056300000001,0.21561317694987681
0.58312894500000001,0.057311616343949746
0.57762052200000003,0.0096492232191863463
0.56025089500000003,0
0.54014715899999999,0
0.50239234399999999,0
0.46130030999999999,0
0.42828997600000002,0
0.404044872,0
0.38800209099999999,0
0.37758835600000001,0.00042229109982066322
0.37388926900000002,0.016675912310207496
0.372723252,0.1131017373004479
0.37931727700000001,0.3449373497582926
0.38864541000000002,0.61697169952539022
0.39616420699999999,0.82605128837308983
0.39688794199999999,0.92530217111191215
0.39700856400000001,0.96597272975424264
0.40062723700000002,0.98170243116398537
0.40718105399999999,0.97894744952319013
0.41707209200000001,0.93730866654339162
0.43432109699999999,0.84140162488516346
0.46057657499999999,0.6410973258076742
0.501306743,0.41525193644867414
0.537091392,0.1955196785451169
0.552088778,0.064390770793158913
0.55349603999999997,0.010802360427471611
0.55269188999999996,0
0.53672952399999996,0
0.49507458500000001,0
0.45325881499999998,0
0.42491254899999997,0
0.40565317000000001,0
0.394676531,0
0.39113827299999998,0.0002755348531410241
0.39990350200000002,0.0085536878377228242
0.42205781799999997,0.070207087739689686
0.46262715599999998,0.22753455375828127
0.498371597,0.46896839163958998
0.51618350700000004,0.64947417236814586
0.52354147399999995,0.78229077695692084
0.535885167,0.86556687535404908
0.54814844600000001,0.80515613397084262
0.571348156,0.73851375546300135
0.60090064700000001,0.66931158112245015
0.62796027499999996,0.52845750379365053
0.65337139600000005,0.38963783493444365
0.678058783,0.32179792545369745
0.698765631,0.17486667194989103
0.70656587999999998,0.056509960346462149
0.69856459299999996,0.0088842562833687123
0.68248160499999999,0
0.65304973700000002,0
0.60258936100000005,0
0.55156608100000004,0
0.51244421200000001,0
0.48506292499999998,0
0.46676852600000002,0
0.45816412699999998,0.00065086395402420318
0.46319006099999999,0.014941987255687563
0.48413815300000002,0.10266846883337571
0.52760242899999998,0.25968774673394007
0.57412247199999999,0.46750119606340934
0.60198624899999997,0.68394097757271033
0.62723654100000004,0.83090561812263453
0.66241807699999999,0.90222695266524033
0.70371114999999995,0.91694733798844186
0.74283301800000001,0.89787966574797329
0.78195488700000004,0.85909125596931202
0.81580957700000001,0.74583065503183066
0.84825700599999998,0.59052512320187012
0.88054360499999995,0.40021345696079558
0.90615576399999997,0.19132611879624645
0.90458767200000001,0.056763481762601369
0.88002090799999999,0.0085889093369259321
0.84797555400000002,0
0.80704434899999999,0
0.73889268600000002,0
0.67086164599999998,0
0.61766716300000002,0
0.57858550099999995,0
0.55269188999999996,0
0.534236661,0.0002832395560917052
0.53029632900000001,0.014424304595525119
0.54107193099999995,0.098405933648565563
0.574604962,0.28117065990413831
0.61525471399999998,0.50694780760842995
0.65003417600000002,0.71415515363911442
0.68252181300000003,0.84643499725565841
0.72594588100000002,0.89136735730156558
0.76981223099999996,0.89658380808979099
0.81034136099999998,0.89819188966278463
0.84974468299999995,0.83445271660488329
0.88283543099999995,0.6716321642730706
0.91198584699999996,0.44664309761345061
0.93570825499999999,0.23504590535396114
0.93848257000000002,0.10752133102045455
0.91363435299999995,0.045455179174701717
0.88569016099999998,0.0083812492478742527
0.85726347999999997,0
0.81564874799999998,0
0.74689397300000004,0
0.68006915700000004,0
0.63029230800000002,0
0.59414579199999995,0
0.56841301099999997,0
0.552088778,0.0002135303389188762
0.55052068700000001,0.011989251572493224
0.56644284499999997,0.095157851018928416
0.60801737,0.25065343218834057
0.65912106500000001,0.46967685742043647
0.70290699999999995,0.64305982371639592
0.74086285200000002,0.77028464841605937
0.78203530200000004,0.80814335737200682
0.82188090499999999,0.86930622451944806
0.85637891499999996,0.85449998679193839
0.89759157300000003,0.80943114343661959
0.93096377299999999,0.66272809589640125
0.95621406499999995,0.46345769457676894
0.97165373300000002,0.34065206735524678
0.96316995699999997,0.14476916709959728
0.95440472799999998,0.031580109832375136
0.92826987299999997,0.0057289969797564479
0.89055526500000004,0
0.82678621699999999,0
0.75397048799999999,0
0.68790961399999995,0
0.63732861600000001,0
0.60021712000000005,0
0.57396164199999999,0
0.55743637199999996,0.00099684180557145464
0.55570744999999999,0.0098524806208376437
0.56728720200000005,0.068336679375757534
0.60689156,0.2044740109362751
0.65465803499999997,0.41787447057683919
0.69233243499999997,0.6320292573253371
0.72100036199999995,0.77869928471005423
0.748823931,0.82909317847614261
0.771983435,0.81713804773100263
0.78915202399999995,0.76566806378613372
0.80354629899999996,0.66263050299236004
0.81560854000000005,0.51758323280530472
0.82702746199999999,0.33245242896263782
0.82759036600000002,0.14030410829436959
0.81018053199999995,0.068874907910455224
0.769772024,0.029516350113442665
0.73406779,0.0054453905330480359
0.70728961400000001,0
0.67737525600000004,0
0.63246351199999995,0
0.58389288699999997,0
0.54473081099999998,0
0.51658558200000004,0
0.49857263499999999,0
0.48739495799999999,0.0001339150750951715
0.48482167999999998,0.0027685565936114128
0.48723412799999999,0.032005702947746038
0.50283462700000003,0.0932331428437249
0.52695910899999998,0.16076779933137822
0.55711471199999996,0.24793917540600133
0.58208355099999998,0.33608684741166039
0.60009649799999998,0.37899397125338619
0.61911463099999997,0.37005358070566169
0.63523782699999998,0.36447867778491999
0.64352056599999996,0.27048863959894442
0.65445699800000001,0.18851096709431403
0.65594467499999998,0.13986897602296391
0.65124040000000005,0.12105959477665125
0.64553094,0.085752610059847134
0.63013147800000002,0.034016997308490553
0.61658156099999994,0.0020109274701277631
0.60870089699999996,0
0.58903944399999997,0
0.55562703599999996,0
0.51698765599999996,0
0.48687226099999997,0
0.46415504000000002,0
0.44887620099999997,0
0.439588276,0.00015849674641401119
0.43637167799999999,0.0020303726728128153
0.438542881,0.021315611048984325
0.45209279899999999,0.062813141141352585
0.47661935599999999,0.11986940161607976
0.51127819500000005,0.17796543009853155
0.54127296899999999,0.28533119949750618
0.56242209799999998,0.43935408173148988
0.58646616500000004,0.51195513074514032
0.61879297200000005,0.5846365288038482
0.64742069099999999,0.59888545968459317
0.678782518,0.52081333779472361
0.72071890999999999,0.36427872239881887
0.75557878700000003,0.18757979870913161
0.77733102799999998,0.074990607600212408
0.77154115199999995,0.024003451706921943
0.75521691899999999,0.0048154393441756857
0.73567608900000003,0
0.70519882599999995,0
0.65526114800000002,0
0.60327288800000001,0
0.56600056300000001,0
0.53998632899999999,0
0.52285794699999999,0
0.514092718,0.0002175661357025663
0.51831450300000004,0.0069177225778615289
0.54143379800000002,0.064893044047419898
0.58525994100000001,0.22003861156850152
0.62679425799999999,0.42648539335076752
0.64327932099999996,0.61182642551680111
0.64746089799999995,0.69153341199468155
0.65988500699999997,0.65988726185129987
0.67572675000000004,0.64258323280530427
0.68778899100000002,0.60641552270172339
0.693779904,0.54200383914341255
0.69595110800000004,0.50438581043202158
0.70262554799999999,0.41324981435334868
0.71026496699999997,0.27276226075062898
0.72007558999999999,0.12846271364040607
0.71460737399999996,0.038310718195720114
0.693860319,0.0048128711098587885
0.67037915599999998,0
0.64014313899999997,0
0.589119858,0
0.535965582,0
0.49700454300000002,0
0.469743878,0
0.45249487399999999,0
0.44220176100000003,0.0005389623159309777
0.44493586899999998,0.010711738445146954
0.462908608,0.092122931837593444
0.50488520800000003,0.30287957769422402
0.54163483599999995,0.56201662161249921
0.56089421399999995,0.77171332047748875
0.57408226399999995,0.89840211798615144
0.59434682999999999,0.95048921194830516
0.62229102199999997,0.95077795486364969
0.65107957100000002,0.88848726596047733
0.68823127299999998,0.82904988538337121
0.72112098400000002,0.77892308798624144
0.75473442999999996,0.63305214836469503
0.79220779200000002,0.395528997566781
0.81966949499999997,0.20512377421844941
0.81842306300000001,0.064231907156128129
0.79642957700000006,0.0096778406872888769
0.76522857899999996,0
0.72675003000000005,0
0.66672027700000003,0
0.605243054,0
0.56037151699999999,0
0.52784367300000001,0
0.50617184699999995,0
0.49402919099999998,0.00069415704679469717
0.49563748899999999,0.011963936119940967
0.51316794700000001,0.098294398901088972
0.55385790700000004,0.2954379353157166
0.59700052299999995,0.50580604400926232
0.62699529600000004,0.69410751656144154
0.64838567000000003,0.79032091188461406
0.67528446799999997,0.80253286606144392
0.71215471799999996,0.78356682252180165
0.73917413899999995,0.75400571175312203
0.77946202399999998,0.74011009653625892
0.81351775199999998,0.68999724098256299
0.83490812599999997,0.53516096225135734
0.85762534700000004,0.34852077041159252
0.87435165500000001,0.16725736055955182
0.86856177899999998,0.050044980789607556
0.840617587,0.0076995664820473158
0.80756704599999996,0
0.75730770800000002,0
0.68280326499999999,0
0.61678259800000002,0
0.56169836399999995,0
0.53166338300000004,0
0.51047404600000001,0
0.49989948099999998,0.00022086815125285821
0.50190985499999996,0.0014565557482954206
0.51851554,0.030604547682572251
0.55293313499999996,0.13461913818861687
0.58003296999999998,0.32871564803155806
0.59402516999999999,0.61142834919768385
0.59828716199999998,0.77520465158599494
0.609665876,0.79513011408830514
0.62703550299999999,0.76935641515581243
0.64967230899999995,0.74040837860763575
0.67331430199999998,0.72849800851773205
0.68855293299999998,0.70192412115021763
0.70865666800000005,0.60524440785322131
0.73712355799999996,0.41916409109453773
0.75959953400000002,0.1962710705281166
0.75799123499999999,0.058830176606467388
0.733987375,0.009924391181710672
0.69639339,0
0.65337139600000005,0
0.59330143499999999,0
0.53512122600000001,0
0.48606811100000002,0
0.45374130499999998,0
0.43347674000000003,0
0.421012424,0.00024031335393791048
0.42073097199999998,0.012695516009638948
0.43359736199999999,0.098035374125699529
0.46431587000000002,0.32156311545900895
0.48562582900000001,0.591594609349547
0.48827952200000002,0.818662478243386
0.48015761299999998,0.93542138121108964
0.47842869199999999,0.98197393022034085
0.48080093299999999,1
0.48474126499999998,0.99619791253914758
0.49736641100000001,0.97196808932172485
0.51236379700000001,0.89850668181191251
0.53729242899999996,0.72822944458630856
0.57227292799999996,0.49551292775777023
0.60620803300000003,0.23148046234087932
0.62028064800000005,0.054139480071969344
0.60805757699999996,0.006820496564436276
0.58682803299999997,0
0.56350769999999994,0
0.52490852799999999,0
0.483615456,0
0.45068553700000002,0
0.428008524,0
0.41433798399999999,0
0.40726146899999999,0.00015996430888080761
0.40718105399999999,0.0065493643986956175
0.411965743,0.055520823243841472
0.42483213399999997,0.11214121766592981
0.44851433400000001,0.20505112987634286
0.47770495800000001,0.2930898353688422
0.49752724100000001,0.33069062022124923
0.51308753200000001,0.2967946968162693
0.51952072699999996,0.26487337871036504
0.52281774000000003,0.33409903405038449
0.51574122499999997,0.37440710476341443
0.51477624499999997,0.32904474891473751
0.52832616300000002,0.27342266386068731
0.551686703,0.18426787711218925
0.57118732699999997,0.085270515789504425
0.58119898699999994,0.020771145373802927
0.57995255499999998,0.0019026947382015304
0.58148043900000002,0
0.57267500299999996,0
0.55019902700000001,0
0.52394354899999995,0
0.50283462700000003,0
0.48618873400000001,0
0.47420690799999998,0
0.46793454200000001,0.00014749002791303819
0.46781391999999999,0.0029395276209931891
0.47340275799999998,0.040825386482575755
0.48647018600000003,0.13190598207812673
0.51284628700000001,0.25705053698110658
0.55092276100000004,0.42512422916281434
0.59181375899999999,0.57310552361161216
0.62960878099999995,0.6177825277882949
0.67102247599999998,0.64976401595533939
0.70942061000000001,0.53653570139212903
0.74420007200000005,0.32767294489889953
0.75915725099999998,0.18820314586690323
0.74878372400000004,0.12399875550702785
0.73036870300000001,0.11843192417985249
0.72477986400000005,0.10780126856099616
0.70950102500000001,0.051555836349174364
0.69044268399999997,0.0056328716381812641
0.67576695799999997,0
0.65530135499999997,0
0.60845965199999996,0
0.55952716000000002,0
0.518113465,0
0.48940533200000003,0
0.46853765400000003,0
0.457038318,0.0002113289952186816
0.45756101500000002,0.011371040883355214
0.47376462499999999,0.096219632463655738
0.50918740699999998,0.29051683147393093
0.54227815499999998,0.50949953184757357
0.55811989900000003,0.70330326297838919
0.56322624700000001,0.8098644412549425
0.57335853000000003,0.80641603634858627
0.58867757600000004,0.76501646605087659
0.60090064700000001,0.74486169691312865
0.609746291,0.73797662760015481
0.61549595899999998,0.68189629616584635
0.62603031600000003,0.58843751559285129
0.64657633400000003,0.44339758321812894
0.67564633500000004,0.21431952063539556
0.69156849300000001,0.051762028875759168
0.68228056800000003,0.0056633235593672952
0.660447911,0
0.63330786900000002,0
0.58023400700000005,0
0.52687869399999998,0
0.48401752999999997,0
0.45551043400000002,0
0.43556752799999998,0
0.42575690599999999,0.00014785691852973733
0.42700333699999998,0.011491014115015817
0.44167906400000001,0.094347389646640162
0.47661935599999999,0.29890578542475721
0.50778014599999999,0.56550024801805721
0.52370230399999995,0.78120698207519224
0.53093964900000001,0.91409476344360741
0.54296168199999995,0.95503938937660893
0.55860238799999995,0.95008709983240514
0.57621325999999995,0.9441845635909516
0.60118210000000005,0.90130202142054228
0.62731695499999995,0.82146405499250075
0.65803546300000004,0.67727053927050263
0.69482529900000001,0.46692444401395916
0.72449841199999998,0.21151464187073113
0.73073056999999997,0.052239353568084713
0.71348156500000004,0.0067764696904323799
0.68187849300000003,0
0.64573197699999996,0
0.591894174,0
0.53584496000000004,0
0.492501307,0
0.46254674099999998,0
0.44224196900000001,0
0.43251176099999999,0.000139418434345658
0.43383860699999999,0.013736017798597617
0.448232882,0.10178609690021458
0.483776286,0.301208757825777
0.51871657800000004,0.54703427638897439
0.54223794800000003,0.74363114578472089
0.55683326,0.87097997951282846
0.56941819800000004,0.92497967425983418
0.58835591700000001,0.93203388014710886
0.60640907099999997,0.92350110507453553
0.62691488100000003,0.89832910675343103
0.643078284,0.81918603115341548
0.66647903200000003,0.63820622774808278
0.69872542299999996,0.44670033254965491
0.716215673,0.22000522452238169
0.71191347400000005,0.058754230248810657
0.69193036100000005,0.0089902876715947672
0.66149330500000003,0
0.63029230800000002,0
0.58381247199999997,0
0.53556350799999997,0
0.49515500000000001,0
0.46688914799999998,0
0.44863495599999997,0
0.43930682300000001,0
0.43789956200000002,0.0040181860340885358
0.44284508099999997,0.048990904047830873
0.45715894000000001,0.15328029562578313
0.47613686599999999,0.29261728025453343
0.494793133,0.44166622639792663
0.50605122400000002,0.61653509969151743
0.51960114199999996,0.68819287292963571
0.55482288599999996,0.73945593056668379
0.58674761799999997,0.71998284419476311
0.61424952799999999,0.61773446511750896
0.63640384400000005,0.48872655202068649
0.658316915,0.37803858808750168
0.66977604400000001,0.26670526355954299
0.68670338900000005,0.14808549138394059
0.68288367999999999,0.054368419816789561
0.67138434300000005,0.0037800740238508228
0.66121185299999996,0
0.642434964,0
0.61573720399999998,0
0.57830404899999999,0
0.54404728400000002,0
0.51799284300000004,0
0.50182943999999996,0
0.49390856799999999,5.2465358187971301e-05
0.49660246899999999,0.0013718040158379253
0.51212255200000001,0.02271162984552438
0.53962446200000003,0.092336095285895883
0.56990068800000004,0.20810329291666291
0.60049857299999998,0.30616838518231498
0.62582927899999996,0.38040319811212736
0.65103936299999998,0.47214089480218735
0.66796670800000002,0.56300539182450349
0.68336616900000002,0.66012427318968814
0.70889791300000005,0.65801722037798693
0.74098347499999995,0.55246278995365383
0.77363194099999999,0.41983146512631264
0.80189779299999997,0.24648702234510581
0.81605082200000001,0.098598184331716063
0.803023602,0.028843472722416448
0.78171364200000004,0.0030668386649877759
0.76165011500000002,0
0.73165534200000004,0
0.68638173000000002,0
0.63773069000000004,0
0.59880985900000006,0
0.56949861300000004,0
0.55023923399999997,0
0.53821720100000003,0
0.534236661,0.0014859069976313436
0.53902134999999995,0.015045450409596687
0.55369707700000004,0.039947417236814838
0.58140002400000002,0.097132089427386131
0.61252060600000002,0.19802957725395565
0.63720799299999997,0.3032486696546236
0.64951147899999995,0.38931313673866519
0.66700172899999999,0.4808549138394077
0.68388886699999996,0.50368578313535917
0.70419363899999998,0.4468724042488863
0.72252824599999999,0.44953639701673848
0.73776687699999999,0.3810001291454968
0.76016243800000005,0.23838350929407326
0.78352297900000001,0.11755285426224113
0.78734268799999996,0.037709017584333489
0.77503920199999998,0.0035625078881482584
0.76100679500000001,0
0.73881227100000002,0
0.69711712400000003,0
0.64886816000000003,0
0.60749467300000004,0
0.57404205699999999,0
0.55188774100000004,0
0.536206827,9.2089544791474091e-05
0.52848699300000002,0.0050528175731799916
0.52398375600000002,0.058596467283629883
0.53045715900000001,0.17645861033574867
0.55084234700000001,0.3644474920825006
0.58156085400000002,0.54599267392816508
0.61364641600000003,0.66150194745539237
0.64963210199999999,0.6947591142966999
0.68698484199999998,0.71767950490312482
0.716617748,0.72574302687693959
0.73780708500000003,0.70682027643006629
0.76317799799999997,0.68199829175728854
0.79136343499999995,0.56019757793490577
0.83209360300000001,0.38869749428384465
0.86976800300000001,0.19329338628298692
0.88082505700000002,0.05805126782721514
0.86864219399999998,0.0068997449376432705
0.84126090600000003,0
0.80406899600000004,0
0.73873185600000002,0
0.67214828500000001,0
0.62152708000000001,0
0.58493828199999998,0
0.56121587399999995,0
0.54678139199999998,0.00012474280967769398
0.54629890199999998,0.0076206849994569989
0.56338707700000001,0.075069489082802643
0.60669052300000004,0.25417411454618516
0.65743235099999997,0.49871551595093672
0.69285513200000004,0.69556920877837081
0.72409633699999998,0.83292094828016316
0.75791081999999999,0.87914879909363219
0.79329339399999999,0.85643350034194199
0.82365003400000003,0.82134664999515783
0.856338708,0.77585001218076866
0.88114671700000002,0.71637777699507776
0.90490933200000001,0.59815534735736053
0.93208958200000003,0.40588081631694684
0.94861485300000004,0.18893582642845147
0.95432431299999998,0.04809128825568474
0.93188854499999996,0.0071429934165147804
0.90326082600000002,0
0.857826384,0
0.78661895400000004,0
0.71718065200000003,0
0.66752442599999995,0
0.62864380200000003,0
0.60258936100000005,0
0.58646616500000004,0.0001111678568598273
0.58509911100000001,0.0069988054041520247
0.60303164300000001,0.076958608868186396
0.642676209,0.21671274812812394
0.68851272600000002,0.3952131047458039
0.72574484299999997,0.50901413556168029
0.76008202300000005,0.56557582748509694
0.80081219100000001,0.63467197043742096
0.83149049100000005,0.75145618885768017
0.83655663199999997,0.78334852260486687
0.85903260800000003,0.71037544650588058
0.89208314899999996,0.62617148173911941
0.92147480999999998,0.51499115059832457
0.94483534999999996,0.29752517603411754
0.95404286100000002,0.13109735515892204
0.93775883599999998,0.040490782240146142
0.91447871000000003,0.005183063742108183
0.89630493300000003,0
0.85219733799999997,0
0.785653975,0
0.72192513400000002,0
0.67580716500000004,0
0.64223392700000004,0
0.61903421700000005,0
0.60588637400000001,6.5306529772439799e-05
0.60741425800000004,0.0023150797913713194
0.627437578,0.041350773845688818
0.67082143900000002,0.15283122151094358
0.71718065200000003,0.29412776892348408
0.75401069499999995,0.46703671254266904
0.78356318599999997,0.61274328516793253
0.81709621600000004,0.68722684993586758
0.856419123,0.67346771802841809
0.88874592900000005,0.67779519285238321
0.91234771400000003,0.64218772472050356
0.92557597199999997,0.56127660323861761
0.94121667799999997,0.42875901450245379
0.95195207299999995,0.28502044314516256
0.946121989,0.1287819084769341
0.93032045399999996,0.028193709440242423
0.90792489200000004,0.0044474480556264875
0.88223231899999999,0
0.83941136299999997,0
0.77491858000000002,0
0.714084677,0
0.66925334700000005,0
0.640384383,0
0.623014756,0
0.61324434100000003,0
0.61839089700000005,0.0013549270474697644
0.643078284,0.018732334216805983
0.68803023600000002,0.051980695683311796
0.73298218800000003,0.12518674732389942
0.76092638000000001,0.23720982621125256
0.77407422299999995,0.37824441372347045
0.78907161000000003,0.55217955039756383
0.80511438999999996,0.70246014834121384
0.82304692199999996,0.772616605175799
0.84974468299999995,0.76286612014640387
0.87913634399999996,0.69303105949204724
0.90466808700000001,0.53807627509164957
0.927264686,0.34652928814414979
0.93180812999999996,0.15685637846674916
0.924249125,0.040457395194026531
0.90181335699999998,0.0049493544192708485
0.87065256700000004,0
0.82992239999999995,0
0.76084596500000001,0
0.69321699999999997,0
0.64239475700000004,0
0.60331309600000005,0
0.57733906999999995,0
0.56165815600000002,0
0.56017048000000003,0.0043238059177988864
0.57528848899999996,0.058033657077613501
0.61730529499999998,0.19385656337961987
0.66627799399999998,0.35189909921015794
0.70379156399999998,0.55020457820787039
0.72477986400000005,0.72446221173404246
0.751276587,0.6643097613449912
0.78766434799999996,0.60808414122647048
0.81484459799999998,0.57430745727191856
0.82859555299999998,0.57527531471877058
0.83213380999999997,0.53941579273321816
0.84307024200000003,0.44879050839298945
0.86518435100000002,0.31229289024687296
0.87797032699999999,0.14967449464486443
0.87664348000000003,0.040315775415980734
0.86196775400000003,0.0035401275605296111
0.838004101,0
0.80800932800000003,0
0.75413131799999999,0
0.70033372199999999,0
0.65538176999999997,0
0.62188894699999997,0
0.59740259699999998,0
0.58244541800000005,0
0.57581118600000003,0.0017192494298519771
0.57754010700000002,0.024893528343033981
0.589200273,0.098705683282408779
0.61179687199999999,0.22403588483743817
0.64231434200000004,0.30409582008858183
0.66744401099999995,0.37070517844092082
0.68618069199999998,0.52701085409200454
0.69458405400000001,0.57785859155094754
0.70519882599999995,0.5749392429138751
0.72437778900000005,0.61337910660667372
0.732017209,0.58712661541938604
0.75590044599999995,0.46301926028981538
0.78874995000000003,0.31546099072206957
0.81693538700000001,0.15533598375114804
0.822524225,0.043684931949128571
0.80784849800000003,0.0045714570840707826
0.78472920300000004,0
0.75698604800000002,0
0.70797314099999997,0
0.65654778700000005,0
0.61107313699999999,0
0.57593180799999999,0
0.55056089399999997,0
0.53319126699999997,0.0001368502000287643
0.52197338299999996,0.0067698656593317861
0.51566080999999997,0.074165837493873024
0.52265691000000003,0.24845722495677985
0.54754533400000005,0.4958776170307696
0.58075670499999998,0.69560883296497544
0.61384745299999999,0.80802375103096069
0.64593301400000003,0.86212837649434659
0.68006915700000004,0.87988037898333227
0.71207430299999996,0.89066439487996718
0.73969683600000002,0.86873240759492931
0.76860600700000004,0.79491731753061945
0.804913353,0.63548500004402775
0.84423625899999999,0.41159550456265154
0.87937758799999999,0.1920521953266939
0.88858509900000004,0.05150997502208695
0.86920509800000001,0.0063406036377938466
0.838727836,0
0.79731414099999998,0
0.73483173199999996,0
0.67283181199999997,0
0.62631176899999996,0
0.59301998300000003,0
0.56965944300000004,0
0.556913675,0.00023591066653752129
0.56029110199999999,0.0057477084012080857
0.58288770099999998,0.069399928382951628
0.62695508799999999,0.1956323139644438
0.67612882500000004,0.35557791142379991
0.71420529899999996,0.57291730872524615
0.74194845399999998,0.74529389405960023
0.78621687900000004,0.79291372787282655
0.83434522099999997,0.82690614350999869
0.87648265000000003,0.80092258314475118
0.91081983,0.7330236042747158
0.93844236299999995,0.63914987041423466
0.96136062099999997,0.51315669751482929
0.97189497800000002,0.33695931329817058
0.95323871199999999,0.17931155177120109
0.94728800599999996,0.05471953413697065
0.93261227899999999,0.0049262403104188141
0.91564472699999999,0
0.87290418599999997,0
0.80644123700000003,0
0.74110409700000002,0
0.69261388800000001,0
0.65345181100000005,0
0.62671384299999999,0
0.61163604199999999,0
0.60978649799999995,0.002816986155015693
0.62643239100000003,0.050101481944579043
0.66704193599999995,0.2002228493605826
0.71500944899999996,0.42129168978077558
0.74516505200000005,0.61366234616276394
0.767078123,0.77889006783073811
0.79502231499999998,0.86103063976918315
0.82763057399999995,0.88320514175185694
0.858389289,0.90106794520708833
0.89381206999999996,0.87447828154305318
0.927103856,0.78768627036609851
0.95854609800000001,0.626317504204568
0.99171726100000002,0.39732162511997321
1,0.14404932770963391
0.99248120299999998,0.030169782301783781
0.962406015,0.004400852947305702
0.93357725899999999,0
0.87672389500000003,0
0.805154598,0
0.73941538299999998,0
0.68983957200000001,0
0.65204454999999995,0
0.62406015000000004,0
0.605323469,0
0.60069961000000005,0.0053309206606379162
0.61276185100000002,0.057450667887678587
0.65176309799999999,0.22573055259597125
0.69960998799999996,0.44930488903760246
0.73503276900000003,0.62830751890954217
0.76185115199999998,0.64164399282655415
0.79333360100000005,0.62407213363036851
0.82393148599999999,0.70297893167322556
0.84616621800000003,0.80242720156383374
0.87069277499999997,0.80301532722240354
0.89795343999999999,0.67036015450497644
0.93088335799999999,0.40499110657145065
0.96264726,0.17226578436811163
0.95561095299999999,0.056718721107363895
0.92597804699999997,0.02129616584629928
0.89425435200000003,0.0038842709589933678
0.86538538899999995,0
0.82119737800000003,0
0.75811185699999994,0
0.69747899199999996,0
0.65047645899999995,0
0.61658156099999994,0
0.59462828199999995,0
0.58381247199999997,0
0.58743114500000004,0.00079321751330345099
0.60978649799999995,0.028279194953933284
0.65063728799999998,0.13807011132928881
0.68501467599999999,0.28286349320958826
0.70757106700000005,0.46640272555701279
0.71846729099999995,0.57871491425032573
0.73249969800000003,0.70248839891870019
0.74291343300000001,0.70220075667520798
0.76201198199999998,0.73234669108690631
0.77632584100000002,0.80161820775401271
0.79671102900000002,0.73066229626564005
0.82549957799999996,0.59138217968247819
0.84849825099999998,0.39615454606825296
0.85517269100000004,0.19960500556206154
0.84355273200000003,0.057297674500515199
0.81790036600000005,0.0052993680676017936
0.78971492899999995,0
0.749226006,0
0.68328575400000002,0
0.62024044099999998,0
0.57126774199999997,0
0.53315105900000004,0
0.50745848599999999,0
0.490129066,0.0001236421378275967
0.485746452,0.0049687996219559133
0.49708495800000002,0.069602085112752773
0.52756222100000005,0.26784776093994367
0.55824052099999999,0.53555793789862594
0.57287604000000003,0.75731102931896188
0.57770093700000003,0.89460846900948454
0.58658678799999997,0.94290118021373626
0.60182541899999997,0.93515868752953468
0.62120542000000001,0.90423788013536832
0.64693820099999999,0.85108753716601993
0.67238953000000001,0.77363289218405729
0.69952957299999996,0.64008874350236766
0.73044911700000004,0.43189152658783003
0.75477463700000003,0.19668675759683671
0.75779019700000005,0.046984746155720174
0.74098347499999995,0.0048693722648304513
0.71054642000000001,0
0.678541273,0
0.62771902999999996,0
0.57713803200000002,0
0.534799566,0
0.503678984,0
0.481404045,0
0.46640665799999997,0
0.46021470799999997,0.0061325766581254351
0.45896827600000001,0.071328672354938769
0.46926138899999997,0.24810134105858209
0.49141570499999998,0.48084720913645673
0.51473603800000001,0.64615711430256983
0.53564392299999997,0.73696034059189708
0.56274375799999998,0.78226582839498571
0.59330143499999999,0.77461652592742625
0.60829882199999996,0.7883862976627608
0.62430139500000004,0.80065291854147924
0.64319890599999996,0.7114845568401621
0.67303285000000002,0.5447797335493586
0.71151139900000004,0.34018318114710538
0.74130513399999998,0.15208716734027786
0.74001849500000005,0.040224786543039251
0.72425716699999998,0.0044933093827138728
0.70921957300000005,0
0.68469301599999999,0
0.64219371999999997,0
0.59901089600000001,0
0.56077359199999999,0
0.53210566500000001,0
0.51216276000000005,0
0.498371597,0
0.49113425300000002,0.0023847890085441515
0.48920429399999998,0.042996278261584246
0.49503437700000003,0.18132101167886203
0.51554018700000004,0.42029081217841996
0.54054923399999999,0.63019113533567417
0.56475413100000005,0.78519838509426154
0.587230107,0.87990275931094974
0.61308351100000003,0.8674303127962627
0.64271641700000004,0.83249572205540923
0.66756463399999999,0.81673850384941704
0.68581882500000002,0.72326688210483681
0.71054642000000001,0.57381802518924219
0.73921434600000002,0.39973980117463687
0.767721443,0.18872192919891637
0.77648667100000002,0.046074857426306425
0.76221301900000005,0.0038996803648947325
0.74138554899999998,0
0.70680712499999998,0
0.65111977799999998,0
0.59527160099999998,0
0.553978529,0
0.52342085199999999,0
0.50375939800000002,0
0.49065176300000002,0
0.49278275900000001,0.0050726296664817348
0.51115757299999998,0.076200979744702635
0.54513288599999998,0.25051291308214513
0.58433516900000004,0.48210380949865228
0.609987536,0.68900553564562517
0.62960878099999995,0.80402464330894419
0.65550239200000004,0.82225543805272183
0.68855293299999998,0.79646376148000708
0.72071890999999999,0.75732423738116295
0.74942704400000004,0.67958048259324089
0.77306903599999999,0.56440361196474242
0.79112219100000003,0.40614314310788674
0.80422982600000004,0.2631519279368128
0.80607936999999996,0.13746474181173512
0.80085239799999997,0.039705269429793369
0.79321297899999998,0.0029718139952627076
0.78279924400000001,0
0.749547666,0
0.69273450999999997,0
0.63732861600000001,0
0.59696031500000002,0
0.56837280400000001,0
0.54999799000000005,0
0.53865948299999999,0
0.54083068599999995,0.00027773619684121872
0.56197981600000002,0.012659193838585764
0.59760363500000002,0.055259964015368437
0.63391098099999998,0.12703881115699678
0.65690965400000001,0.22228104701776624
0.66732338899999999,0.26685201980622308
0.67773712399999997,0.28771231959988397
0.68646214500000002,0.34067004499546549
0.68332596199999995,0.35046455689886458
0.68549716500000002,0.35855889768447985
0.68891480000000005,0.3572982615255017
0.69273450999999997,0.30645529364457358
0.70391218700000002,0.22404395643100553
0.71541152299999999,0.11599870560990413
0.714165092,0.032034687306465186
0.70716899200000005,0.0013318129386177299
0.69675525699999996,0
0.66913272499999998,0
0.62273330400000004,0
0.57424309399999995,0
0.53797595600000003,0
0.51429375600000005,0
0.499497407,0
0.49318483400000002,0
0.499336577,0.000548134581348454
0.52330022899999995,0.023284712988808444
0.56189940100000002,0.084136456893287456
0.60134293000000005,0.13136114951232872
0.62820151999999996,0.16737293110381227
0.64138956999999996,0.19399708248581596
0.65212496499999995,0.21122516517415521
0.65871899,0.23106294081907577
0.66261911500000004,0.25620742234393218
0.66672027700000003,0.25756345006325199
0.66555425999999995,0.24481069911740785
0.66893168800000002,0.18276215802125609
0.68002894899999999,0.11472229315440786
0.68718587900000005,0.060228029856090805
0.68396928099999998,0.015520206867605316
0.681154759,0.0013123677359326786
0.67299264199999997,0
0.64802380299999995,0
0.60423786700000004,0
0.55872301099999999,0
0.52486832100000003,0
0.50211089200000003,0
0.48920429399999998,0
0.483535041,0
0.49065176300000002,0.00039183917863463877
0.51714848599999996,0.022672372549537644
0.55928591500000002,0.079695245978144952
0.60295122800000001,0.16171694535677866
0.63238309699999995,0.22240065335880987
0.65401471600000005,0.29187579431818483
0.67496280799999997,0.36357869510215696
0.68827148100000002,0.40004432038649679
0.69699650199999996,0.4926005500424121
0.70624421999999998,0.53786861500259753
0.71364239500000004,0.52298276201126526
0.72385509199999998,0.42240593658369097
0.73644003099999999,0.28825385015013122
0.74214949100000005,0.1391043759777631
0.73591733299999995,0.043461128672941982
0.72224679300000005,0.0031504897255951667
0.70226368100000003,0
0.66784608599999995,0
0.61256081399999995,0
0.55349603999999997,0
0.50842346500000002,0
0.478870974,0
0.45949097300000002,0
0.44915765299999999,0
0.45080616000000001,0.0034458366720379434
0.46781391999999999,0.059059483241904173
0.49929636900000002,0.23743619772175548
0.53202525000000001,0.50546960531374996
0.54678139199999998,0.72582961306248051
0.55015882000000005,0.88246328892489245
0.55880342599999999,0.94373695703857663
0.57351936000000003,0.94960133665589497
0.59217562599999995,0.91031322185728802
0.62108479800000005,0.86194272984229503
0.64906919699999999,0.78596225135822817
0.67950625200000003,0.61543369406018866
0.70962164800000005,0.41634233536150511
0.72992641999999996,0.18948616235350058
0.73008724999999997,0.047099949809363773
0.71183305900000005,0.0058386972741494691
0.68650235199999998,0
0.65276828399999998,0
0.60291102100000005,0
0.552651683,0
0.51051425399999995,0
0.47995657600000002,0
0.45856620199999998,0
0.44441317200000002,0
0.43866350399999998,0.0032447806140868409
0.43995014300000002,0.067803954200310546
0.44903703099999998,0.24531333926228543
0.46889952200000001,0.49791496062529966
0.49431064299999999,0.71127579607926006
0.51357002100000004,0.85572907035787971
0.533995416,0.8820325593408872
0.56121587399999995,0.86931099409746326
0.58405371699999997,0.85396616094463818
0.60472035700000004,0.8225775680141808
0.62800048200000003,0.73379957792903427
0.65634674900000001,0.56886720320750506
0.68782919899999995,0.36923981731782407
0.71521048600000003,0.17248738630059784
0.71826625399999999,0.046058714239171628
0.70105745600000002,0.0050201643082937817
0.67930521499999996,0
0.64770214299999995,0
0.60158417399999997,0
0.554219774,0
0.51461541600000005,0
0.48462064300000002,0
0.463310683,0
0.447911222,0
0.44047283999999998,0.0025458539892750489
0.438703711,0.06237580752624735
0.44175947900000001,0.22183821004341056
0.46009408499999999,0.45286556247266763
0.48482167999999998,0.64246325957364414
0.50782035299999995,0.79077769070240556
0.536448072,0.76766981899084441
0.569297575,0.7210978247789116
0.60138313700000001,0.73692365153022688
0.61935587599999997,0.67482337885712174
0.63133770300000003,0.57353295118006831
0.64697840900000003,0.42515468108400029
0.67279160500000001,0.27668872413054224
0.69008081700000001,0.11259102556200307
0.68851272600000002,0.02935308378901149
0.678058783,0.0040937655011285554
0.66708214399999999,0
0.63648425900000005,0
0.58956214100000004,0
0.54392666199999995,0
0.50858429500000002,0
0.48502271699999999,0
0.46918097399999997,0
0.46302923099999999,0
0.46994491599999999,0.0010408686795753436
0.49575811199999997,0.021327718439335366
0.53323147400000004,0.075759243442196922
0.567327409,0.15044276359623232
0.59036628999999996,0.21198866454750614
0.60375537800000001,0.24508550018931502
0.61424952799999999,0.28986083105127325
0.62132604199999997,0.34874383990654523
0.624824092,0.38896165552786721
0.62932732899999999,0.38331007246823517
0.62880463200000003,0.34337953219978734
0.63258413400000002,0.27282793417101786
0.64910940500000003,0.16482854467700392
0.66848940499999998,0.085533209471060842
0.67238953000000001,0.022874162388722096
0.66430782799999999,0.0020854062653176829
0.65670861599999997,0
0.63105624999999999,0
0.58658678799999997,0
0.54324313499999999,0
0.51220296700000001,0
0.49221985400000001,0
0.481725705,0
0.47967512400000001,0
0.48892284200000002,0.00058959322103545114
0.51807325800000004,0.028409074232244796
0.56153753399999995,0.10626362998641015
0.60765550199999996,0.2197792199024951
0.64155039999999997,0.3279668242828756
0.66495114799999999,0.41102168763813435
0.69104579600000005,0.54200604048711243
0.71275783000000004,0.64047838133730228
0.73571629599999999,0.71077242215314806
0.766595633,0.73143753613872553
0.79100156799999999,0.66359102262687664
0.82200152800000004,0.52279234578119937
0.85296128000000004,0.33641704896668961
0.873065015,0.15166707758415726
0.86908447600000005,0.032327099127974497
0.84194443299999999,0.003952145723082702
0.81383941100000001,0
0.77129990800000003,0
0.70897832800000005,0
0.65111977799999998,0
0.60773591699999996,0
0.57854529399999999,0
0.56149732600000002,0
0.55313417200000004,0
0.55791886099999999,0.0014550881858286238
0.585018696,0.04316724928896614
0.627276748,0.12062886519264686
0.67182662500000001,0.24777627597218632
0.70728961400000001,0.31523131719601594
0.73362550800000004,0.41034110554415709
0.75903662900000002,0.52060494392443735
0.77548148400000005,0.54847652340321884
0.78283945200000005,0.50032689953947906
0.80342567600000003,0.44813450797033116
0.81914679700000004,0.36909562930546164
0.83655663199999997,0.27488288851514969
0.85050862500000002,0.17684017657711629
0.855534558,0.068656241102902471
0.84439708899999999,0.013385637259649976
0.82590165299999996,0.0029578721518281428
0.805074183,0
0.766756463,0
0.71207430299999996,0
0.658799405,0
0.61690322099999995,0
0.58674761799999997,0
0.56559848800000001,0
0.55353624700000004,0
0.55594869499999999,0.00096382165006852669
0.57669574999999995,0.040442352678741932
0.61734550300000002,0.16178078432408466
0.66635840899999998,0.38946062676657817
0.69840376299999996,0.62308336341836346
0.72731293500000005,0.76190963630866826
0.76136866199999997,0.83496783103072736
0.79823891300000005,0.83982472901458949
0.83567206800000005,0.83845475945183612
0.87045152999999997,0.79900484589126464
0.893450203,0.70944831391748064
0.91950464399999998,0.5533132424031626
0.946604479,0.36303422942697566
0.95657593200000002,0.16258977813390579
0.95126854599999999,0.036159271619396596
0.92533472699999997,0.0039686558008341652
0.90036588799999995,0
0.84990551199999997,0
0.78066824800000001,0
0.714406337,0
0.66008604400000004,0
0.62108479800000005,0
0.59414579199999995,0
0.57693699499999995,0
0.57456475399999996,0.0017108109456678963
0.59004462999999996,0.059215778644618022
0.623175586,0.21586192878799867
0.66961521499999999,0.43618928327184225
0.71320011299999997,0.63193459954622988
0.75360861999999995,0.76614355402537559
0.79365526099999995,0.82773384874127165
0.83611435000000001,0.812265740341237
0.87563829400000004,0.77431053915309844
0.90945277599999996,0.7048530089433257
0.92203771499999998,0.5350031992861769
0.93389891800000002,0.34606076882662451
0.93647219699999995,0.23847046237023034
0.91600659399999995,0.10482982145635
0.88625306599999998,0.026257627655921247
0.86747617700000001,0.0031787403030810015
0.84576414300000002,0
0.80583812499999996,0
0.75332716799999999,0
0.70230388799999999,0
0.66245828500000004,0
0.63266454900000002,0
0.61207832399999995,0
0.59973463100000002,0
0.59450765999999999,0.00031919483652821711
0.59917172600000002,0.027113950355296939
0.61099272199999999,0.11412939791782201
0.63986168600000004,0.25384244542868856
0.67721442600000004,0.43611113557048614
0.71227534100000001,0.58894052262834529
0.74070202200000002,0.66073404539464264
0.77194322699999995,0.66127484216365739
0.79679144400000002,0.66241330374727381
0.81576937000000005,0.66560195009700818
0.83362148700000005,0.64876680725915137
0.85288086500000004,0.50100307894605478
0.88452414499999998,0.25610322540878933
0.88818302400000004,0.093795953049741393
0.86429978699999999,0.020065247827273758
0.83868762799999996,0.0031354472103105099
0.81641268899999997,0
0.78010534399999998,0
0.73165534200000004,0
0.68119496599999996,0
0.64026376100000004,0
0.60693176800000004,0
0.58332998300000005,0
0.56817176599999997,0
0.56173857100000002,0.00047769158294222664
0.56173857100000002,0.023394046392584734
0.56913674599999997,0.090517785389535005
0.589521933,0.22235992850035635
0.61899400900000001,0.32824272602663274
0.65606529700000005,0.41435488889084604
0.68758795399999995,0.51570218461348749
0.71106911699999997,0.59580798119171952
0.73475131699999996,0.56068994514251536
0.75501588200000003,0.48522127906874341
0.76169032199999998,0.34079552158637583
0.76868642200000004,0.24063071432135466
0.77158135999999999,0.12122286110108245
0.77507941000000002,0.07163465912926574
0.76044389000000001,0.023438807047821954
0.74480318400000001,0.0014191329053921172
0.73314301800000004,0
0.70057496699999999,0
0.65204454999999995,0
0.60287081300000001,0
0.56704595700000004,0
0.53962446200000003,0
0.52326002199999999,0
0.51445458600000005,0
0.51956093400000003,0.0012041350040064411
0.54223794800000003,0.045487832439587907
0.57987213999999998,0.20946445710461645
0.62426118799999997,0.46081865037085323
0.65723131400000001,0.67957167721844114
0.680350609,0.82647578081661066
0.70857625300000004,0.88565817241510991
0.73869164899999995,0.87951532281971601
0.77109886999999999,0.82969414530629659
0.81090426599999998,0.73935760388140725
0.84097945399999996,0.64336104091270774
0.86550601100000002,0.44051895943950914
0.88066422700000002,0.22959427768042973
0.894173938,0.10156522874896155
0.87696514000000003,0.023250959052072057
0.85971613499999999,0.0046749202379799317
0.83052551200000002,0
0.78251779200000005,0
0.72104056900000002,0
0.66410679100000003,0
0.62156728699999997,0
0.59181375899999999,0
0.569940895,0
0.55836114400000003,0
0.56004985699999998,0.00014345423112934816
0.58244541800000005,0.011490647224399159
0.61831048200000005,0.045813264416600025
0.65011459100000002,0.0903622237680545
0.66953479999999999,0.11838239394659818
0.67721442600000004,0.16576081373403623
0.68336616900000002,0.22409899002350997
0.68521571299999995,0.31595519238276337
0.68340637699999995,0.34020409391225759
0.68851272600000002,0.30437722519159094
0.68521571299999995,0.29368236371481132
0.680752684,0.23011672991860865
0.67427928100000001,0.15277618791843836
0.67970728999999996,0.060487788412713843
0.67492260100000001,0.0095200777221082552
0.66724297399999999,0.00075579467040014562
0.65393430100000005,0
0.62156728699999997,0
0.57806280399999999,0
0.53315105900000004,0
0.49748703300000002,0
0.47147280000000003,0
0.45510835900000002,0
0.44698644999999998,0
0.44992159500000001,0.00051364686337873849
0.47022636800000001,0.012951972550711646
0.50601101699999995,0.072696073683376369
0.536528487,0.20883890860314439
0.55140525100000004,0.34563150680508714
0.55506413099999996,0.44830181009154696
0.55667243,0.4800345464204685
0.56262313500000005,0.4934686132415233
0.56668408999999997,0.51434799134725095
0.57046359199999996,0.52650527882219322
0.57331832299999996,0.5076969982477304
0.57802259700000003,0.44987870596211837
0.59088898700000003,0.32758672560397506
0.609987536,0.14573885899953309
0.62003940300000004,0.02613912198672742
0.61654135300000001,0.0014690300292631961
0.61127417500000003,0
0.58212375900000002,0
0.53753367399999996,0
0.49483334000000001,0
0.46286840099999998,0
0.44083470699999999,0
0.42644043300000001,0.00094034065059978955
0.42008765199999998,0.045960020663279713
0.42559607599999999,0.17043903598756655
0.447509147,0.32974954578941656
0.48200715700000002,0.48659051485026517
0.51698765599999996,0.57867969275112185
0.53367375699999997,0.61978134786807204
0.53813678600000003,0.59874053789099546
0.54710305199999998,0.54345452464184085
0.55916529299999995,0.4696742891861192
0.56941819800000004,0.37748054745950205
0.58441558400000004,0.25377787268014979
0.59503035699999995,0.12522893974482002
0.60082023200000001,0.05290122424060982
0.61296288899999996,0.0076584747329770117
0.62418077299999997,0.0019613972368733887
0.61831048200000005,0
0.60930400900000004,0
0.60110168500000005,0
0.57496682899999996,0
0.53697076899999996,0
0.500743838,7.5579467040014602e-05
0.47271923100000002,0.0082653118129973422
0.45518877400000002,0.055179981860927922
0.44364923000000001,0.12613552645868309
0.438623296,0.23034566966342904
0.446021471,0.35467315916301984
0.47163363000000003,0.44230755119591741
0.51027300900000006,0.4702081150334172
0.55317437999999997,0.47095437054778305
0.58718990000000004,0.43306484278003388
0.61380724499999995,0.33488051106395278
0.63608218400000005,0.22811974429191559
0.66024687400000004,0.12590732049509654
0.68742712399999994,0.045464351440119205
0.71472799600000003,0.0044324055403418168
0.73298218800000003,0
0.75139721000000004,0
0.76792247999999996,0
0.77741144299999998,0
0.77017409800000003,0.00089007663611201577
0.75770978200000005,0.016918060117228909
0.74544650400000001,0.10938733669698607
0.71726106700000003,0.32725909228326255
0.676329862,0.5878798418554686
0.63230268199999995,0.73214416746648814
0.59503035699999995,0.77929034549355547
0.56793052099999997,0.81048301883469398
0.54790720100000001,0.82488164108705275
0.53451811299999996,0.8172987458211165
0.52876844499999998,0.7490548897713829
0.53419645400000004,0.58713798902850312
0.54597724299999995,0.37632704336060041
0.569780065,0.13560423949445372
0.59667886299999995,0.021947763581556867
0.62542720399999996,0
0.65232600200000002,0
0.67500301600000001,0
0.69008081700000001,0
0.70290699999999995,0
0.71947247800000003,0
0.74029994799999999,0.00068791990631081052
0.76418318500000004,0.042699463752674742
0.77970326899999998,0.21518024602217159
0.77150094499999999,0.47364367876818619
0.74210928399999998,0.66775596490764677
0.71207430299999996,0.81968867129829337
0.67090185400000002,0.84477628477756361
0.61987857300000004,0.81985303829457434
0.571750231,0.75933406417944316
0.53411603900000004,0.65036938547289258
0.50243255200000003,0.68383861509065225
0.47746371300000001,0.59369909392693365
0.45949097300000002,0.38732679093985639
0.44859474900000001,0.13690706807435232
0.44501628399999998,0.019897945706059007
0.44795142900000001,0
0.46222508099999998,0
0.48257006200000002,0
0.50094487600000004,0
0.519239275,0
0.53950383999999996,0
0.56656346700000004,0
0.587793012,0.0005510697062820456
0.60415745200000004,0.032942741582795573
0.61710425800000002,0.21451654089656269
0.64882795199999999,0.49499964778500766
0.68469301599999999,0.71253019509775517
0.69562944800000004,0.815997751694302
0.67677214399999996,0.7942260956087589
0.66149330500000003,0.73204840901552892
0.625789072,0.67158960496153353
0.57741948499999995,0.62132779181745956
0.52977363200000005,0.49201205749322791
0.49310441900000002,0.39644402276482832
0.46495918899999999,0.31506474885603486
0.446262716,0.11055808465487331
0.43653250799999999,0.020213104745803505
0.43986972800000002,0
0.45920952100000001,0
0.490129066,0
0.52330022899999995,0
0.538820313,0
0.54227815499999998,0
0.55196815600000004,0
0.57303687000000003,0
0.59961400799999998,0
0.62410035799999997,0.00049163342637679336
0.63177998499999999,0.036167343212963943
0.63624301400000005,0.20985556250201753
0.64701861599999999,0.480928658853364
0.66804712300000002,0.70667058505845359
0.66740380399999999,0.85395552111675666
0.65083832600000002,0.91038843443371142
0.63580073199999998,0.89919863751500484
0.59832736900000005,0.89295562678125362
0.54907321799999997,0.82465233445161579
0.50263358899999999,0.69977047323019381
0.469663463,0.52132918600180156
0.445699811,0.30858069098711122
0.43042097200000001,0.11922147278698889
0.42314341999999999,0.021891996207818596
0.42812914600000002,0
0.44939889799999999,0
0.483937116,0
0.51618350700000004,0
0.52824574800000001,0
0.52816533300000001,0
0.53198504300000005,0
0.54300188999999999,0
0.55980861199999998,0
0.58582284600000001,0.00077634054493529376
0.61147521199999999,0.032520083592358154
0.64159060800000001,0.1678304437028359
0.67355554699999998,0.39815703505419719
0.698443971,0.6283012817690582
0.70077600399999995,0.80166406908109977
0.69036226899999997,0.88430948250812236
0.67295243500000002,0.87281736772125829
0.63282537900000002,0.83466331181886744
0.57971130999999998,0.77464220827059527
0.53009529200000005,0.65774535443101234
0.49354670099999998,0.46975904091857695
0.46745205299999998,0.2628165899131496
0.45052470700000002,0.099700690634896436
0.44119657400000001,0.013558809630731953
0.44441317200000002,0
0.46572313100000001,0
0.49796952300000003,0
0.53218608000000001,0
0.55092276100000004,0
0.55980861199999998,0
0.574444132,0
0.59382413300000003,0
0.61899400900000001,0
0.65003417600000002,0.0002278390729701411
0.67419886600000001,0.028374586514275057
0.698846046,0.13270433606006421
0.72071890999999999,0.30124141109066316
0.73648023799999995,0.4589104522734011
0.73028828800000001,0.6139441181563895
0.714004262,0.72469041769762921
0.69430260099999996,0.74203663916454599
0.65144143799999998,0.71847235552581312
0.59716135299999995,0.61848659088174096
0.54553496000000001,0.48307313450797051
0.50838325799999995,0.27549339450133653
0.48064010299999999,0.15508026099130889
0.463793173,0.076924488040833267
0.454585662,0.013673279503142064
0.45740018500000001,0
0.47814723999999997,0
0.51119778100000002,0
0.54400707699999995,0
0.56797072900000001,0
0.58389288699999997,0
0.59913151899999995,0
0.61955691400000001,0
0.64621446699999996,0
0.67970728999999996,0.00011373609117672101
0.70954123300000005,0.014053745072659057
0.72104056900000002,0.075630831726352224
0.71947247800000003,0.16211942436329804
0.70913915800000005,0.28236819087704457
0.69603152300000004,0.41849524950029493
0.68473322299999995,0.57818182218426128
0.66836878300000002,0.68449644996639192
0.63173977699999995,0.73009361580975651
0.58389288699999997,0.69869658439511428
0.537171807,0.58615105326958394
0.49929636900000002,0.43060484119506537
0.47734309000000003,0.25509060730670008
0.46097864999999999,0.10402706478701239
0.45253508100000001,0.01673167968394576
0.456234168,0
0.47682039300000001,0
0.51650516700000004,0
0.54686180699999998,0
0.57106670400000004,0
0.58031442200000005,0
0.58674761799999997,0
0.587712597,0
0.60053878000000005,0
0.61682280599999995,0.0002175661357025663
0.63676571100000001,0.015072600315232415
0.65646737200000005,0.087639528501530561
0.67612882500000004,0.18546137228831133
0.68835189600000002,0.27976179993601408
0.67974749700000003,0.39011772786108584
0.66997708199999995,0.54423856988972807
0.65449720600000005,0.67152099641621332
0.62016002599999998,0.73179598827124237
0.57561014799999999,0.69409137337430904
0.53805637100000003,0.55866874473512107
0.48924450200000003,0.35980559200002304
0.47734309000000003,0.19159651718075346
0.46138072499999999,0.0786103504245656
0.450363878,0.01178892929577552
0.44682561999999998,0
0.45518877400000002,0
0.46757267499999999,0
0.490691971,0
0.52313939899999995,0
0.54444935900000002,0
0.54428852900000002,0
0.54440915099999998,0
0.54625869500000002,0
0.54875155799999997,6.1270732988749694e-05
0.56121587399999995,0.0083951910913088248
0.58445579199999997,0.047917748993986042
0.60504201700000004,0.11407032852853363
0.62345703799999996,0.18708963284522173
0.62450243299999997,0.26870114851438637
0.61678259800000002,0.2146834761271614
0.60898234900000003,0.34337439573115391
0.58457641400000004,0.35418923043959322
0.54951550000000005,0.32438010161402497
0.50649350599999998,0.2512272491128581
0.48285151399999998,0.17384378091053418
0.47143259199999998,0.11335489182597012
0.45989304800000003,0.040341090868532957
0.45430420999999999,0.0047970948133407203
0.44883599400000002,0
0.456636243,0
0.46479836000000002,0
0.48679184599999997,0
0.51521852800000001,0
0.533915001,0
0.55108359100000004,0
0.55558682800000003,0
0.57729886200000002,0
0.57689678700000002,8.6953076157686703e-05
0.57569056299999999,0.0098902703543576678
0.58453620699999997,0.074370195567374175
0.59519118699999995,0.18874797843270155
0.60938442400000004,0.27983407738750343
0.605564714,0.31184748503820059
0.61364641600000003,0.30623369171208725
0.6081782,0.38344141930901299
0.58228458800000005,0.42443777681897055
0.54344417199999995,0.4677972767910879
0.50613163900000002,0.39186926366520786
0.47891118199999999,0.29543720153448289
0.46359213500000002,0.16837821139356765
0.455228982,0.063876757039163359
0.45000201000000001,0.0074100897854717258
0.46081781999999999,0
0.491536327,0
0.53483977299999996,0
0.57018214,0
0.59607575099999999,0
0.61605886399999998,0
0.63700695600000001,0
0.65461782800000001,0
0.66724297399999999,0
0.66684089899999999,0.00019115001130023108
0.67938562999999996,0.012181502255643524
0.70556069300000002,0.077405114748708995
0.72618712600000002,0.23481696560914106
0.74411965700000005,0.47437232353295156
0.73989787299999998,0.60019819431114241
0.72365405500000002,0.62797034643279592
0.70105745600000002,0.62740460110184637
0.65622612700000005,0.60546600978570708
0.60174500399999997,0.56263446541102025
0.55027944200000001,0.4894078678958963
0.51308753200000001,0.35191194038174256
0.48244943899999998,0.22490688316148172
0.46045595299999997,0.087931940323039554
0.45056491500000001,0.010504812137328649
0.44887620099999997,0
0.46672831799999998,0
0.498934502,0
0.52506935799999999,0
0.53295002199999997,0
0.52426520799999998,0
0.52872823800000002,0
0.53307064500000001,0
0.53958425499999996,0
0.54951550000000005,0.00025168696305558264
0.55108359100000004,0.027733995497518427
0.56206023100000002,0.15324507412658014
0.57432350899999995,0.38703144399341355
0.589119858,0.62166276295050482
0.58847653899999997,0.73910885204328858
0.58638575000000004,0.73024881054062063
0.57528848899999996,0.73306726425810365
0.53825740799999999,0.75617550286027924
0.49644163899999999,0.7443832715489539
0.45852599399999999,0.64883138000769081
0.43106429200000002,0.52566509930995109
0.41289051500000001,0.28835107616355682
0.39793333600000003,0.093751559285120745
0.39700856400000001,0.01127161352622978
0.40163242300000002,0
0.42221864799999997,0
0.45735997699999997,0
0.48015761299999998,0
0.490450726,0
0.48739495799999999,0
0.489968236,0
0.49953761400000002,0
0.50958948199999998,0
0.51783201300000004,0.00057381692451739092
0.52599412999999995,0.027259972820743151
0.54581641299999994,0.17632689660435366
0.56358811499999995,0.4319194102746976
0.58678782500000004,0.68151472992448003
0.59623658099999999,0.77783562419834196
0.59068794999999996,0.76697125925664988
0.57967110300000002,0.74081892920772319
0.54609786500000002,0.71636787094842769
0.50516665999999999,0.68642409326653042
0.45981263300000003,0.57058388440303986
0.43090346200000001,0.46206534468639726
0.409754332,0.28858845439256131
0.39757146900000001,0.097862201754617323
0.39218366799999999,0.01167702765768228
0.39917976799999999,0
0.42483213399999997,0
0.45659603599999998,0
0.48478147199999999,0
0.48647018600000003,0
0.483695871,0
0.48880221899999998,0
0.50158819499999996,0
0.51879699199999996,0
0.52253628699999999,0.00027370040005752865
0.53548309299999997,0.027801870261607766
0.54710305199999998,0.19279184680995942
0.569458405,0.47185361944931137
0.59084877999999996,0.70738308663608362
0.59880985900000006,0.85440312766913074
0.59406537699999995,0.9152079095746708
0.58485786699999998,0.85341729258205801
0.55015882000000005,0.78506850581595011
0.51135861000000005,0.78869595334325338
0.47099031000000002,0.73646760649367038
0.43693458200000002,0.58478952219101177
0.41546379300000003,0.34845876589737096
0.40352217400000001,0.1071104135297517
0.39833541099999997,0.013484330835542065
0.40577379299999999,0
0.42378674,0
0.459330144,0
0.48667122400000001,0
0.49772827800000002,0
0.49704475100000001,0
0.50014072600000004,0
0.51188130799999998,0
0.52711993899999998,0
0.549636122,0.00023957957270451233
0.55972819699999998,0.029272734743954452
0.58059587499999998,0.1821975133621562
0.61179687199999999,0.45722972635830134
0.63817297299999998,0.7024616159036815
0.64066583600000004,0.85594590271234849
0.624904507,0.91836683778445072
0.60805757699999996,0.91552857197366677
0.57464516899999996,0.87002056055016042
0.53282940000000001,0.84767655510256668
0.492260062,0.7614774391621979
0.45764143000000002,0.58608354539610974
0.42881267299999998,0.3367377113656842
0.41799686400000002,0.10065900892571476
0.408025411,0.010903255347063876
0.40549234000000001,0
0.41256885500000001,0
0.42382694700000001,0
0.44043263199999999,0
0.454344417,0
0.47014595300000001,0
0.47673997800000001,0
0.48976719899999999,0
0.50902657699999998,0
0.52615495999999995,0.00027149905635733403
0.54613807199999997,0.030715348648815321
0.57802259700000003,0.17613758104613675
0.61051023299999996,0.41989126829683476
0.64384222599999996,0.62248386415067869
0.65055687299999998,0.74027189529822357
0.63604197699999998,0.74689830672642488
0.61935587599999997,0.71022502135303467
0.58594346799999997,0.71731811764567743
0.54585662000000001,0.65468622046897396
0.50504603800000003,0.57714388862961985
0.463391098,0.43536488005611945
0.44525752899999999,0.23487199920164545
0.42965703,0.069851203841491419
0.41775561900000002,0.0089513972662246637
0.412930723,0
0.41518234100000001,0
0.41747416700000001,0
0.43094366899999997,0
0.45848578699999998,0
0.472276949,0
0.49628080899999999,0
0.52072695099999999,0
0.54887218000000004,0
0.571348156,0.0001768412772489662
0.59354267999999999,0.013872501108009713
0.62184873900000004,0.10662428346262544
0.65184351299999999,0.29793682730605353
0.67994853399999999,0.51518266750024344
0.68461260099999999,0.67605869956354581
0.679104178,0.75230664130718672
0.66149330500000003,0.68579781098382508
0.62241164400000004,0.51349937335082674
0.57359977500000003,0.36415874916715818
0.52486832100000003,0.29662409267950501
0.492662137,0.23602036683191399
0.47074906500000002,0.18562573928459247
0.45571147099999998,0.078331880446491059
0.447750392,0.010595801010270042
0.45201238399999999,0
0.48136383700000002,0
0.51819388,0
0.54951550000000005,0
0.56873467099999997,0
0.58107836400000001,0
0.59326122800000003,0
0.61662176800000001,0
0.642917454,0
0.67890313999999996,0.00022123504186955732
0.69635318199999996,0.018206579963076178
0.68831168799999998,0.13528908045470917
0.69136745600000005,0.35957701914582002
0.69546861800000004,0.59987826569337976
0.68987978000000005,0.81515647151021053
0.68131558800000003,0.89748929413180467
0.66072936400000004,0.89945325960299416
0.61774757700000005,0.87472519892809442
0.56374894499999995,0.83732950593042277
0.51582163999999997,0.73258920578454489
0.47838848499999997,0.55796101273550802
0.45534960400000002,0.3029885442073843
0.44047283999999998,0.092386726191000107
0.43287362800000001,0.0079714324290213884
0.43785935399999998,0
0.463149853,0
0.50327690899999999,0
0.53335209699999997,0
0.54834948299999997,0
0.55212898600000004,0
0.55787865400000003,0
0.57697720200000002,0
0.60234811600000004,0
0.63238309699999995,0.00033020155502919
0.66145309799999996,0.01234733681439152
0.69522737300000004,0.10538235872509899
0.732017209,0.32262636446620307
0.75774998999999998,0.53319699678016885
0.75654376599999995,0.65949065309464927
0.74556712599999997,0.71527490380128134
0.71886936599999995,0.66518112655965178
0.66889147999999998,0.6451444962004802
0.61071127000000003,0.63512764858336235
0.56073338399999995,0.60708436429596635
0.52764263600000005,0.4750712501577613
0.49636122399999999,0.27488472296823274
0.48023802799999998,0.071588797802178347
0.472035704,0.0049761374342898838
0.47919263400000001,0
0.50810180500000002,0
0.55811989900000003,0
0.59382413300000003,0
0.61509388399999998,0
0.63925857399999997,0
0.67275139699999997,0
0.70982268500000001,0
0.74773833000000001,0
0.77359173299999995,0.0002278390729701411
0.79482127800000002,0.019263958720402947
0.81601061500000005,0.15091972139794105
0.837762856,0.36052763273368693
0.855775803,0.54025010199559131
0.84733223400000002,0.65986194639874762
0.82614289699999999,0.71258926448704307
0.79325318600000005,0.72432022506538019
0.73266052800000003,0.7007023753966104
0.65924168699999997,0.68005193703569988
0.59100960999999996,0.62062299494278161
0.54770616400000005,0.49561382267736176
0.51051425399999995,0.30417213333685572
0.48835993700000002,0.083738747464785684
0.47364400299999998,0.0057414712607242067
0.472920269,0
0.49740661800000002,0
0.53262836199999997,0
0.552088778,0
0.55482288599999996,0
0.55180732600000004,0
0.552571268,0
0.55868280299999995,0
0.56624180800000001,0
0.57484620600000003,0.000223803276186451
0.58196292900000002,0.024025832034540583
0.59587471400000003,0.18003579384856463
0.61493305499999995,0.45894347242890399
0.63576052400000005,0.70750856322699451
0.63861525500000005,0.86025833502102977
0.63057376099999995,0.92372197322579053
0.61308351100000003,0.93525591354295934
0.57488641399999996,0.9238133289893482
0.52909010499999998,0.88500510711738367
0.48285151399999998,0.77632330107631142
0.45816412699999998,0.59703816542951127
0.42925495600000002,0.32821447544914728
0.41506171800000002,0.088609587292082972
0.408105826,0.0095200777221082829
0.412287403,0
0.43464275699999999,0
0.47143259199999998,0
0.49599935699999997,0
0.50331711599999995,0
0.49945719900000002,0
0.49628080899999999,0
0.49519520700000003,0
0.49809014499999998,0
0.50802139000000002,5.31991394213695e-05
0.52217442000000003,0.011524034270518754
0.54549475300000005,0.085287025867255853
0.57637408999999995,0.22373466764112823
0.60371516999999997,0.41460510829143443
0.60588637400000001,0.57845038611568567
0.59679948500000002,0.64496031711089707
0.58131960900000001,0.61233346834907976
0.55108359100000004,0.53906577908488795
0.51300711700000001,0.46251735392616916
0.47509147200000001,0.39045966991585046
0.44557918899999999,0.28761582736769137
0.42459088900000003,0.15813719360964582
0.412528648,0.042135552874808212
0.40496964299999999,0.0043784726196870617
0.403321137,0
0.40842748600000001,0
0.427526034,0
0.44698644999999998,0
0.46813558,0
0.48659080900000001,0
0.49406939799999999,0
0.51067508299999997,0
0.53061798900000001,0
0.54899280299999997,5.9436279905254192e-05
0.56583973300000001,0.0059296861470908352
0.57597201600000003,0.058695527750138636
0.59599533599999999,0.15452955817564368
0.61557637399999998,0.27234767435375851
0.61959712099999997,0.41772844811139365
0.61754653999999998,0.52931089136809184
0.60717301300000004,0.54130564629983446
0.58144023199999995,0.57516671509622808
0.54915363299999997,0.57455033886017381
0.519239275,0.49249195041986932
0.49390856799999999,0.35627463670491172
0.47368421100000002,0.23132086492261492
0.45744039199999997,0.070072071992744386
0.45128864899999999,0.0056706613717012804
0.448072052,0
0.45185155399999999,0
0.46487877399999999,0
0.48647018600000003,0
0.51445458600000005,0
0.53878010499999995,0
0.55811989900000003,0
0.57930923599999995,0
0.60142334399999997,0
0.61453097999999995,0.0002216019324862564
0.62840255700000003,0.014695803651882482
0.64287724700000004,0.15092449097595817
0.66326243399999996,0.37149399326682347
0.68240118999999999,0.57382719745466049
0.68573841000000002,0.71217981455880686
0.67858147999999996,0.8153501897558264
0.66410679100000003,0.82292904922497945
0.63383056599999998,0.77923531190105022
0.59619637299999995,0.74283279180278217
0.55321458700000004,0.67456031828494856
0.51815367300000004,0.50603901955086672
0.490611556,0.28553262244607469
0.46869848400000003,0.072164082289162559
0.45217321399999999,0.010155532270231114
0.44795142900000001,0
0.45269591100000001,0
0.45977242600000001,0
0.466165414,0
0.47585541399999998,0
0.48474126499999998,0
0.48876201200000002,0
0.49603956399999999,0
0.51031321600000001,0
0.52764263600000005,0.0002278390729701411
0.54018736700000003,0.017304029045996358
0.56061276199999999,0.17975622319863993
0.58767239000000004,0.48344846360885274
0.61646093800000001,0.74372947246999677
0.61903421700000005,0.90697048144854353
0.60938442400000004,0.97036844623291463
0.58662699500000004,0.98197393022034085
0.54400707699999995,0.97226050114323104
0.49386836099999998,0.93409250339740724
0.44718748699999999,0.81937681427409814
0.418720598,0.59959906193407275
0.394676531,0.31688672765856263
0.383257609,0.073911582296500342
0.37758835600000001,0.0096866460620896669
0.38494632299999998,0
0.41739375200000001,0
0.45740018500000001,0
0.47935346400000001,0
0.47400587,0
0.462908608,0
0.452374251,0
0.45374130499999998,0
0.45756101500000002,0
0.47058823500000002,0.00021463101076897351
0.483293796,0.014702407682983053
0.51308753200000001,0.16529596332267851
0.54935467000000004,0.45823317219497484
0.58521973400000005,0.71021218018145105
0.59800570900000005,0.86644337703734353
0.59342205800000003,0.9382768908808613
0.57146877900000004,0.95561394008236078
0.53057778099999997,0.94246201214554526
0.48450001999999998,0.88795160566009501
0.44252342099999997,0.75733194208411581
0.41546379300000003,0.54899457295399867
0.39733022400000001,0.27924301660400114
0.38723814899999998,0.06461714230366214
0.38321740199999998,0.007736989324950632
0.39117848100000002,0
0.41884122099999999,0
0.46459732199999998,0
0.487756825,0
0.48671143100000003,0
0.48064010299999999,0
0.47826786199999999,0
0.48051948100000003,0
0.489887821,0
0.50532748999999999,0.00024618360380509606
0.52699931600000005,0.014820546461560152
0.55631056300000004,0.15622679416849342
0.592135419,0.44121311648630296
0.62643239100000003,0.69507867602384588
0.63330786900000002,0.86307238605111181
0.62599010899999996,0.94170254856898228
0.60283060600000005,0.96180485234854118
0.55759720199999996,0.95300351334454669
0.50854408699999998,0.90840392308798712
0.46516022699999998,0.77902434979644974
0.43464275699999999,0.57827574618213617
0.41317196699999997,0.297789704168758
0.40131076399999999,0.066033340084120651
0.39527964300000001,0.0077828506520380139
0.40219532800000002,0
0.42977765299999998,0
0.47452856700000001,0
0.49913553900000002,0
0.50018093399999997,0
0.49338587099999998,0
0.48992802899999999,0
0.48852076700000002,0
0.49137549800000002,0
0.50733786299999994,0.00011887255981050838
0.52390334100000002,0.0062998787793402426
0.55618993999999999,0.063107020525328517
0.58429496199999997,0.15835586041719832
0.61368662299999999,0.26102322857872451
0.61839089700000005,0.37263649064722387
0.61276185100000002,0.50657101094508139
0.59310039800000003,0.5865483958074672
0.552490853,0.63516690587934821
0.50641309199999995,0.62993871459138739
0.46013429300000003,0.57273423030751347
0.43432109699999999,0.45285492264478144
0.41449881399999999,0.243774966906466
0.40275823199999999,0.059378311187815822
0.39913956,0.0059597711776601756
0.40681918700000003,0
0.43697479,0
0.48554541400000001,0
0.51549997999999997,0
0.52969321700000005,0
0.53580475299999997,0
0.53733263600000003,0
0.53560371500000004,0
0.53363354900000004,0
0.54159462800000002,0.0001485906997631355
0.54782678600000001,0.012366782017076599
0.56600056300000001,0.10341802636329202
0.58521973400000005,0.28243313051619995
0.60596678900000001,0.52515805647767466
0.60701218300000004,0.68001781620834667
0.60379558499999997,0.68018842034511229
0.58405371699999997,0.58718641858990683
0.54830927600000001,0.46240618606930955
0.50962968900000005,0.38035073275393932
0.47983595400000001,0.29223571401316745
0.45173093199999997,0.20350395214572276
0.430059105,0.11424019888406531
0.41598648999999999,0.029248153072635608
0.40597483000000001,0.0048367189999442327
0.406095453,0
0.42491254899999997,0
0.42897350299999998,0
0.44288528799999999,0
0.45981263300000003,0
0.46564271600000001,0
0.47066865000000002,0
0.48691246799999999,0
0.50649350599999998,0
0.51996300900000003,0.0002182999169359645
0.53210566500000001,0.011379112476922601
0.54135338300000002,0.16904081584732625
0.55490330099999996,0.48345066495255412
0.56869446300000004,0.71567334701101748
0.56833259599999997,0.85112716135262245
0.56451288600000005,0.8948957443623583
0.54613807199999997,0.89873782290043081
0.51421334100000005,0.87798061937006455
0.46737163799999998,0.85390378953980217
0.44622250800000002,0.75431756877731537
0.419283503,0.54913142315402586
0.39893852299999999,0.27201233633009542
0.38434321100000002,0.053724893675099396
0.37573881199999998,0.0084751732457492117
0.37288408200000001,0
0.37670379199999998,0
0.38683607399999997,0
0.39777250600000003,0
0.39994371000000001,0
0.40050661399999998,0
0.39548067999999997,0
0.39604358499999998,0
0.40368300400000001,0
0.42221864799999997,0.00022123504186955732
0.419444333,0.011609886674826344
0.44244300600000003,0.1661544873657545
0.47903180400000001,0.47858606226573969
0.52153110000000003,0.73631901579390757
0.53664910899999996,0.89377892932512559
0.53990591499999996,0.9377610426737818
0.52305898399999995,0.91406394463180374
0.48220819399999998,0.87140593951881462
0.44264404299999999,0.77044718095925846
0.41144304599999998,0.61875772304748178
0.38820312800000001,0.43762639381745344
0.37304491200000001,0.21749862782909316
0.366048812,0.045552405188127025
0.36436009800000002,0.0060206750200322281
0.375336738,0
0.40529130299999999,0
0.45635479099999998,0
0.47782558000000003,0
0.47123155500000002,0
0.461179687,0
0.45358047499999998,0
0.45269591100000001,0
0.459249729,0
0.47127176199999998,0.000212796557685478
0.492260062,0.0097853396379816975
0.521209441,0.14781949568683353
0.54798761600000001,0.44332383820417243
0.57689678700000002,0.68449534929454336
0.58618471299999997,0.78242359136016537
0.587632182,0.80387788706226282
0.56547786600000005,0.85432204484283758
0.519400105,0.89693638997243896
0.48043906600000003,0.88799416497163142
0.44614209300000002,0.7844051675809578
0.41779582599999998,0.5604797168191471
0.40106951899999999,0.26671847162174439
0.39230429,0.05188420345112002
0.38848458000000002,0.0083298845615363722
0.399059145,0
0.43818101399999998,0
0.46994491599999999,0
0.49664267600000001,0
0.49443126500000001,0
0.48490209499999998,0
0.47979574600000002,0
0.47814723999999997,0
0.48441960499999998,0
0.49105383800000002,0.0002050918547347969
0.50239234399999999,0.01094067818996718
0.52848699300000002,0.15174449150428068
0.56342728500000006,0.44108360409860847
0.59768405000000002,0.69237028949137358
0.60689156,0.85554122236212871
0.60327288800000001,0.933877505496022
0.57737927700000002,0.95028412009357277
0.51453500100000005,0.9271696443509142
0.48192674200000002,0.84988120081831342
0.44787101400000001,0.71213798902850334
0.416509187,0.49517392082793965
0.39580233999999997,0.23896576470277447
0.384222589,0.04629572557755935
0.37963893700000001,0.0070222864036207731
0.38643399899999997,0
0.41594628300000003,0
0.463310683,0
0.48301234399999998,0
0.48064010299999999,0
0.469824293,0
0.46230549599999998,0
0.46270757099999998,0
0.46906035099999999,0
0.48168549700000002,0.0003364386955130747
0.49724578800000002,0.013828841124622489
0.52482811299999998,0.15292991508683534
0.56109525100000002,0.36870855970484329
0.59293956800000003,0.59922116459887154
0.60069961000000005,0.78658303028168364
0.60029753500000005,0.88081741761838028
0.57540911100000003,0.91972983642548811
0.533915001,0.89898070448868672
0.48671143100000003,0.83046498249198042
0.44678541300000002,0.68167652868644324
0.418720598,0.46441234396142067
0.3988179,0.21047377319115559
0.38872582500000002,0.046272611468707307
0.38402155100000002,0.0085243365883868882
0.39942101200000002,0
0.43078283899999997,0
0.46841703200000001,0
0.492340477,0
0.49507458500000001,0
0.48638977100000003,0
0.485907282,0
0.48675163799999999,0
0.500583008,0
0.51385147399999997,0.00027957064992471418
0.53134172300000004,0.0068637896572067546
0.56483454600000005,0.097590702698260132
0.59671907000000002,0.31314334269638161
0.625145752,0.58763329136104814
0.62800048200000003,0.7807791876161192
0.624663262,0.8839763458281612
0.59752322000000002,0.91766754426902108
0.54119255399999999,0.90318233583112351
0.50597080900000002,0.83491022920390523
0.46640665799999997,0.69916180169708997
0.43617064100000003,0.48184074892647843
0.41622773499999999,0.21437969069653445
0.40283864699999999,0.038403541521744945
0.39761167600000002,0.0050304372455613582
0.40432632400000001,0
0.43239113800000001,0
0.47979574600000002,0
0.50806159799999995,0
0.51043383899999994,0
0.50842346500000002,0
0.50854408699999998,0
0.51747014599999996,0
0.53089944099999997,0
0.55309396499999997,0.0001948189174672221
0.57862570899999999,0.0084139025127604669
0.60954525400000004,0.12177539836983112
0.64006272399999997,0.38528944734532566
0.65791484099999997,0.6378518114123537
0.65264766200000002,0.80662663156257319
0.643078284,0.88138719874611582
0.61670218300000001,0.87803014960331816
0.57508745100000003,0.85085346095256575
0.536689317,0.80118234170137381
0.483052551,0.68606270600908059
0.45796309000000002,0.47658944352966415
0.43757790200000002,0.21786882046134343
0.42161553600000001,0.033413095353403796
0.41116159400000002,0.0045949380835395275
0.40878935300000002,0
0.41578545300000003,0
0.43206947899999998,0
0.45024325500000001,0
0.46849744700000001,0
0.47509147200000001,0
0.482730891,0
0.49712516600000001,0
0.52169193000000003,0
0.55035985700000001,0.00033497113304627825
0.56608097800000001,0.0070420984969225241
0.58891882100000004,0.10984998576464391
0.61710425800000002,0.36554669637013065
0.63756986000000004,0.6628201854411937
0.63254392699999995,0.84810324888979083
0.62072293000000001,0.92520090930170573
0.59358288800000003,0.94026213600782116
0.55566724300000003,0.91681855938197976
0.50930802900000005,0.85013178710951798
0.48144425200000002,0.71501697969774058
0.454264002,0.4979355064998342
0.43303445800000001,0.21942150155121337
0.41695146999999999,0.031935626839956585
0.40665835700000003,0
0.40279843999999998,0
0.40706043200000003,0
0.41795665599999998,0
0.43174781899999998,0
0.44654416800000002,0
0.45100719700000003,0
0.45112782000000001,0
0.46005387800000003,0
0.48072051799999999,0
0.50444292499999999,0.0002065594172015933
0.52486832100000003,0.0070501700904899087
0.55450122599999996,0.12585668958999213
0.59104981700000003,0.40205781609094071
0.62257247400000004,0.66177418029298429
0.62345703799999996,0.83149337689058744
0.61501346999999995,0.90958934667054103
0.58570222299999997,0.93160645257865504
0.538820313,0.91519763663740361
0.490370311,0.85426774503156611
0.45185155399999999,0.72118367718321941
0.42262072299999998,0.49826203914869527
0.40408507900000001,0.21517327510045497
0.39210325299999998,0.028874291534219255
0.38743918599999999,0
0.39471673800000001,0
0.436251055,0
0.47042740500000002,0
0.496401431,0
0.49804993800000003,0
0.492420892,0
0.49145591300000002,0
0.496562261,0
0.50371919099999996,0
0.52510956499999994,0
0.55112379899999997,0.0070391633719889216
0.574444132,0.10922773927872242
0.61219894699999999,0.34320232403192202
0.641188533,0.62264309467832435
0.63917815899999997,0.81176346708697678
0.63507699699999998,0.86589634312784614
0.60134293000000005,0.85285815128220777
0.54710305199999998,0.79550250806425682
0.50186964700000003,0.70738822310471561
0.465039604,0.56239085004153144
0.43661292299999999,0.39371582413905493
0.416509187,0.17825490679510783
0.40412528599999997,0.028992430312796372
0.39974267200000002,0
0.41136263099999998,0
0.44903703099999998,0
0.48333400300000001,0
0.50946885900000005,0
0.51103695100000002,0
0.50283462700000003,0
0.501306743,0
0.51147923299999998,0
0.53218608000000001,0
0.55542599800000003,0
0.57725865499999995,0.0061920129380306924
0.59981504600000002,0.10449521721392059
0.62200956900000004,0.29133022797115332
0.641188533,0.45014506854984332
0.64126894800000001,0.60804488393048428
0.63861525500000005,0.62583614371545626
0.60709259800000004,0.61511743434859201
0.55293313499999996,0.61911140560197964
0.51642475200000004,0.53852791744080486
0.47718226000000002,0.38758728327771208
0.44658437499999998,0.24172771726528489
0.42551566099999999,0.10236688474644899
0.412448233,0.018430383239262566
0.40681918700000003,0
0.41727312900000002,0
0.456153753,0
0.48799807000000001,0
0.514253548,0
0.52080736599999999,0
0.52157130799999996,0
0.521209441,0
0.53556350799999997,0
0.54855052100000001,0
0.55779823900000003,0
0.57464516899999996,0.0024904535061534899
0.58735073000000004,0.069151910326063062
0.60254915399999998,0.25678967775263356
0.61939608400000001,0.47052694297932868
0.62599010899999996,0.60093087487268904
0.62695508799999999,0.68345117859941595
0.604840979,0.6582421243260228
0.55293313499999996,0.62368029445173434
0.51895782199999996,0.56216594609349602
0.483132966,0.44582749977252739
0.455068152,0.2771865946974032
0.43653250799999999,0.12581743229400527
0.42434964400000003,0.021476309139098499
0.418640183,0
0.42716416699999998,0
0.454826907,0
0.50383981300000003,0
0.52965300999999998,0
0.534317076,0
0.53311085199999997,0
0.53592537500000004,0
0.54131317599999995,0
0.55759720199999996,0
0.56853363400000001,0
0.57971130999999998,0.00067324428164284569
0.60086044000000005,0.024361903839436913
0.622853926,0.088825318974702069
0.643641189,0.16875170604136702
0.64420409300000003,0.24050193571489339
0.643319529,0.26802056642040933
0.622532266,0.29755929686147076
0.57762052200000003,0.27152583937235275
0.53886051999999995,0.23473037942359987
0.49555707500000001,0.18557914417627117
0.46676852600000002,0.13514672689542997
0.445538981,0.058020815906029075
0.43291383500000002,0.0085485513690890663
0.42664147000000002,0
0.43194885599999999,0
0.45965180300000003,0
0.50838325799999995,0
0.53825740799999999,0
0.553978529,0
0.56105504399999995,0
0.56354790700000001,0
0.56378915200000002,0
0.55844155799999995,0
0.55803948400000003,0
0.55888384099999999,0.0017067751488842099
0.56025089500000003,0.037405232153706766
0.56785010700000005,0.12410148487970363
0.57496682899999996,0.24189722073019965
0.574604962,0.30002663625877229
0.57432350899999995,0.33252874221091172
0.54971653700000001,0.34322947393755743
0.51763097599999996,0.30795037290762223
0.483615456,0.254705372159166
0.45076595200000003,0.19647542860161776
0.42640022500000002,0.14674193794558837
0.40866873100000001,0.071319866980138119
0.39576213300000002,0.012933628019876676
0.38916810699999999,0
0.38981142699999999,0
0.39837561799999999,0
0.41783603400000002,0
0.44023159499999998,0
0.46121989499999999,0
0.47316151299999998,0
0.47605645099999999,0
0.47649873300000001,0
0.47790599499999997,0
0.481725705,0
0.48679184599999997,0.0018502293800135533
0.49326524900000002,0.045022248246996778
0.50070363100000004,0.14454939962019467
0.516867034,0.29687761409564406
0.52804471100000006,0.42614051617107124
0.52494873500000006,0.5072534274921412
0.50653371400000002,0.57908914267935807
0.48244943899999998,0.59099731142556067
0.45422379499999999,0.55055862765298624
0.42467130400000003,0.44886425340694591
0.40187366800000002,0.30217441392892797
0.38526798299999998,0.13648917966193208
0.37521611500000002,0.01543435446329776
0.36922520199999997,0
0.372723252,0
0.38957018199999999,0
0.38965059699999999,0
0.40746250699999997,0
0.427526034,0
0.43793976899999998,0
0.43701499700000002,0
0.43508503900000001,0
0.43725624200000002,0
0.43588918799999998,0
0.43814080700000002,0.0044856046797631787
0.45856620199999998,0.097216841159843817
0.48916408700000003,0.26387176732677564
0.52209400500000003,0.36253158928209739
0.53934300999999996,0.39997607873179175
0.54264002300000003,0.41818596071041819
0.52016404599999999,0.39481833044223497
0.47014595300000001,0.40698075438581083
0.44465441700000002,0.37624302540937637
0.41397611699999998,0.31240332432249951
0.39049495400000001,0.1833106594932212
0.376904829,0.085443688160586423
0.36886333500000001,0.016493200783091352
0.36669213099999998,0
0.38116682099999999,0
0.42672188500000002,0
0.46025491499999999,0
0.48309275899999998,0
0.49290338099999997,0
0.49595914899999999,0
0.50323670099999995,0
0.50472437800000003,0
0.50866471000000002,0
0.50862450199999998,0
0.51348960600000004,0.0025854781758785582
0.51437417100000005,0.093911890484618246
0.53158296800000004,0.33199491636361428
0.55027944200000001,0.5268527242362071
0.56499537600000005,0.59403479884121269
0.56579952600000005,0.52890034076800418
0.53958425499999996,0.49984663972221915
0.48566603699999999,0.47549354125758353
0.45788267500000002,0.43353629722249115
0.42374653200000001,0.3937525132007243
0.40006433200000002,0.28111819454595088
0.383981344,0.10969625859624706
0.37569860500000002,0.01116778348170395
0.37324594900000002,0
0.38623296200000001,0
0.42652084800000001,0
0.46604479100000001,0
0.49157653499999998,0
0.48534437699999999,0
0.475051265,0
0.47698122300000001,0
0.483856701,0
0.48739495799999999,0
0.48900325700000002,0
0.489807406,0.0013523588131528728
0.49977885900000002,0.050233195675973979
0.518113465,0.15453249330057656
0.54396686900000002,0.25007191056087241
0.56286438000000005,0.25668401325502421
0.56563869600000005,0.25411064246949644
0.53793574799999999,0.27842595120061275
0.487756825,0.26089334930041247
0.46025491499999999,0.21085423876067233
0.42330424999999999,0.16617429945905621
0.39970246500000001,0.1110930111740204
0.38458445600000002,0.045673479091637673
0.37497487000000002,0.005180495507791285
0.372401592,0
0.38667524399999997,0
0.42704354500000002,0
0.46797474999999999,0
0.49945719900000002,0
0.51043383899999994,0
0.514092718,0
0.521370271,0
0.52583329999999995,0
0.52551163999999995,0
0.52997466900000001,0
0.52816533300000001,9.5024669725066912e-05
0.53146234599999997,0.011636669689845378
0.54075027099999995,0.044956207935990887
0.55735595699999996,0.093817966486743246
0.56913674599999997,0.13455236409637764
0.56587993999999997,0.1700182124502127
0.54087089399999999,0.16256299511888708
0.50737807099999999,0.15323003161129525
0.465602509,0.12743431924179824
0.42905391799999998,0.09221538827300152
0.40637690500000001,0.05418901030522371
0.39150014100000002,0.026398513652733664
0.38245346000000002,0.0022222564653464442
0.38092557599999999,0
0.38944955999999997,0
0.421173254,0
0.47673997800000001,0
0.516867034,0
0.536528487,0
0.54734429699999998,0
0.55723533400000003,0
0.56037151699999999,0
0.56346749200000001,0
0.56676450499999997,0
0.56728720200000005,0.0012096383632569279
0.56752844700000005,0.046574929336867452
0.57770093700000003,0.18477858885063417
0.59092919499999996,0.45437348290729956
0.59728197500000002,0.69331393215752246
0.59185396599999995,0.77146236729566564
0.56592014800000001,0.77881962483233169
0.53210566500000001,0.75744237615974075
0.490209481,0.61086150319488364
0.45072574500000001,0.45002069263078232
0.42370632499999999,0.24369681920510919
0.40730167699999997,0.104086134176301
0.39692814900000001,0.011531738973469466
0.39246512,0
0.400707651,0
0.43259217599999999,0
0.47995657600000002,0
0.51180089299999998,0
0.51972176400000003,0
0.50761931599999999,0
0.492179647,0
0.49137549800000002,0
0.494632303,0
0.50536769699999995,0
0.52173213799999996,0.0013875803123559864
0.538981143,0.056685700951861012
0.56053234699999999,0.19736440456587992
0.57625346799999999,0.38193973601486431
0.58304853000000001,0.55268659322984059
0.57717823999999995,0.69400442029814979
0.55321458700000004,0.74619607808606458
0.52313939899999995,0.67726320145817032
0.48675163799999999,0.59318287882923715
0.446262716,0.43033921238857575
0.420932009,0.25301290574433294
0.40251698800000002,0.09314435531448384
0.38948976699999999,0.0086762293037003085
0.38213180000000002,0
0.38108640599999999,0
0.39314864700000002,0
0.41232761000000001,0
0.43371798499999997,0
0.45128864899999999,0
0.45478669900000002,0
0.447830807,0
0.437537695,0
0.44131719699999999,0
0.44955972799999999,0
0.46041574499999999,0.0013842782968056903
0.47665956300000001,0.045892145899190342
0.49977885900000002,0.15377082838031009
0.52410437899999995,0.27582689807191613
0.536126412,0.39496875559508238
0.53403562400000004,0.46218201590250618
0.51348960600000004,0.4932092215755155
0.48936512399999998,0.49369975433004371
0.45965180300000003,0.432198614034007
0.428491014,0.3363462390776657
0.40513047299999999,0.20481191719425473
0.38687628200000002,0.07755517301093913
0.37593985000000002,0.0074816334557280531
0.36930561699999997,0
0.368581883,0
0.375015078,0
0.38961038999999997,0
0.40822644800000002,0
0.42889308799999998,0
0.44167906400000001,0
0.44686582800000002,0
0.44943910599999998,0
0.44863495599999997,0
0.45084636700000003,0
0.45784246699999998,0.0018285828336283066
0.472518194,0.088236092644283129
0.49772827800000002,0.31434234123175453
0.52591371499999995,0.57997885242485248
0.54573599800000006,0.74974244278707702
0.54601745000000002,0.83162986019999996
0.52012383900000003,0.79943740992835444
0.48711350599999997,0.75298722340116442
0.44787101400000001,0.67984647829034828
0.41224719599999998,0.56670254856898028
0.38952997499999997,0.37660221132312521
0.37433155099999998,0.12936122876070177
0.365807567,0.0091843728078285745
0.36464154999999998,0
0.37433155099999998,0
0.40525109599999998,0
0.45876723899999999,0
0.48968678399999999,0
0.489807406,0
0.48349483300000001,0
0.47380483299999998,0
0.46801495700000001,0
0.47304089100000002,0
0.483454626,0
0.49768806999999998,0.0010529760699264116
0.517027864,0.058028887499596511
0.54304209699999995,0.21732362100492764
0.57335853000000003,0.35709830613940075
0.58783321899999996,0.46745093204892185
0.58341039800000005,0.55805970631139945
0.55305375700000003,0.61558301854118291
0.51437417100000005,0.57964498196365732
0.46934180399999997,0.49975601773989387
0.42861163600000002,0.37740790311739586
0.40026536899999998,0.23733236767722998
0.383820514,0.088292593799254845
0.375336738,0.010307424985544556
0.372321177,0
0.38249366699999998,0
0.41550400100000001,0
0.46483856699999998,0
0.494551888,0
0.49821076800000003,0
0.49129508300000002,0
0.48703309099999997,0
0.48389690800000001,0
0.47818744699999999,0
0.48425877499999997,0
0.49286317400000001,0.00073855081141528634
0.50456354800000003,0.052475264234622163
0.52253628699999999,0.20722642434275174
0.54710305199999998,0.39542663508472259
0.56250251299999998,0.49450617990554813
0.55952716000000002,0.52270502581442446
0.538820313,0.55389403024939854
0.501306743,0.56794227196280633
0.459249729,0.54949537864579179
0.42197740299999997,0.44483506065435691
0.39917976799999999,0.29403751383177562
0.383177194,0.097269673408648727
0.37344698599999998,0.0093762566003622247
0.37159744300000003,0
0.38016163400000003,0
0.41035744400000002,0
0.46419524699999998,0
0.49547666000000001,0
0.49712516600000001,0
0.48787744799999999,0
0.48228860899999998,0
0.47987616100000002,0
0.47629769599999999,0
0.47959470900000001,0
0.48433918999999998,0.00054336500333136424
0.49467251000000001,0.051288739980217282
0.51956093400000003,0.22898120345992523
0.54553496000000001,0.45403484286808693
0.56061276199999999,0.60520992013524988
0.55888384099999999,0.70082528375320363
0.53475935799999996,0.69537732498583849
0.500422178,0.65855728336576624
0.45872703100000001,0.63556461530785069
0.42169595100000001,0.52433768905873535
0.39978288000000001,0.34272169732404667
0.38237304500000002,0.11100055473861242
0.37308511900000002,0.011481474958981703
0.37095412300000002,0
0.38052350099999999,0
0.41224719599999998,0
0.46262715599999998,0
0.49467251000000001,0
0.49776848499999998,0
0.487435165,0
0.47943387900000001,0
0.47428732299999998,0
0.471874874,0
0.48027823600000003,0
0.48610831900000001,0.00073634946771508841
0.50102528999999996,0.066414172544254246
0.53138193099999997,0.2468447406963869
0.55385790700000004,0.4477536755101984
0.569458405,0.60913528284331409
0.567327409,0.71490984763766507
0.53998632899999999,0.73797332558460382
0.50987093400000005,0.69761865976325266
0.46918097399999997,0.59574927869304839
0.42885288100000002,0.45183790185529188
0.403884042,0.25231177777582037
0.38675565899999997,0.086663599461110713
0.37622130199999998,0.012038048024514195
0.372240762,0
0.38032246400000003,0
0.40673877200000003,0
0.45836516399999999,0
0.48739495799999999,0
0.491938402,0
0.48530416999999998,0
0.47842869199999999,0
0.47308109799999998,0
0.47573479200000002,0
0.48554541400000001,0
0.49748703300000002,0.00034414339846375579
0.51087612100000002,0.029483696848556503
0.53222628800000005,0.13427572857138598
0.54814844600000001,0.34695598193137062
0.55916529299999995,0.62251871875926357
0.55088255399999997,0.79388525422584655
0.53001487700000005,0.81911081857699264
0.501547988,0.78620036336846588
0.46761288200000001,0.74094183756431531
0.43202927099999999,0.584315132623621
0.407864581,0.35334868403673586
0.38928873000000003,0.10590921365067864
0.37819146799999998,0.010321366828979118
0.372079932,0
0.37441196599999998,0
0.38265449699999998,0
0.40444694599999997,0
0.428491014,0
0.44879578599999997,0
0.44501628399999998,0
0.42378674,0
0.41256885500000001,0
0.41172449799999999,0
0.41602669799999997,0
0.42716416699999998,0.0013145690796328689
0.44855454099999997,0.065051173903217019
0.47963491600000002,0.3103641462748859
0.51268545700000001,0.55078316471040578
0.52382292600000002,0.69398093929868176
0.516464959,0.7444375713602257
0.49499417000000001,0.75765884162359576
0.46857786200000001,0.74883035271396381
0.43938723800000001,0.69528670300351325
0.40750271399999999,0.55501744931773034
0.38245346000000002,0.32934156342364684
0.36882312699999997,0.09415110316670601
0.35844959999999998,0.008825186894080168
0.35342366600000003,0
0.354388645,0
0.363435326,0
0.38068433099999999,0
0.39978288000000001,0
0.40758312899999999,0
0.40376341900000001,0
0.39544047300000001,0
0.38936914500000003,0
0.38892686300000001,0
0.39334968399999998,0
0.40750271399999999,6.787476408933352e-05
0.43271279800000001,0.012248643238499496
0.47360379600000002,0.035344774450324579
0.51574122499999997,0.038183774042342258
0.536930562,0.082675498457591631
0.53222628800000005,0.14048425158716843
0.50830284299999995,0.20621527380312898
0.474729605,0.27364463268378869
0.43629126299999998,0.32589425918914228
0.40279843999999998,0.28634528516206237
0.38140806599999999,0.16514590506044843
0.36733545099999998,0.04705115335734289
0.36086204799999999,0.0053753144252585107
0.36102287799999999,0
0.37212013999999999,0
0.40496964299999999,0
0.46222508099999998,0
0.50392022800000003,0
0.52744159899999998,0
0.54428852900000002,0
0.55011861200000001,0
0.54123276099999995,0
0.534799566,0
0.53238711800000005,0
0.52720035399999998,0.0017210838829354827
0.53110047800000004,0.063966278349637778
0.54456998099999998,0.35266883572399305
0.56495516899999998,0.66296437345355541
0.57388122699999999,0.83834652671990917
0.56218085299999998,0.89005242133131313
0.53672952399999996,0.90575167081986752
0.50038197100000004,0.87710852037416842
0.45824454199999998,0.7777391319661513
0.41980620000000002,0.61192438531146054
0.394435286,0.35788345205913646
0.37762856299999997,0.094359863927607715
0.368421053,0.010327237078846278
0.36624984900000002,0
0.37630171699999998,0
0.40806561899999999,0
0.46491898199999998,0
0.49620039399999999,0
0.48474126499999998,0
0.45880744600000001,0
0.43906557800000001,0
0.42889308799999998,0
0.427606449,0
0.43532628400000001,0
0.44895661599999998,0.00040688169391930119
0.46817578700000001,0.053287926950610638
0.49961802900000002,0.30952323298141193
0.53560371500000004,0.59536734556106385
0.55639097699999995,0.75068168276582692
0.55212898600000004,0.73501912233894184
0.52957259499999998,0.76112045459215039
0.494712718,0.73595139139597521
0.45309798600000001,0.64022596059301373
0.41739375200000001,0.47353141023947648
0.39154034799999998,0.2623799900792777
0.376663584,0.074073747949081226
0.368421053,0.0093355317419086207
0.36765711099999998,0
0.37799043100000002,0
0.41160387599999998,0
0.47223674199999999,0
0.50468416999999999,0
0.49748703300000002,0
0.473000684,0
0.45776205199999997,0
0.44835350400000001,0
0.445699811,0
0.45253508100000001,0
0.46491898199999998,0.00059583036151933497
0.48252985399999998,0.066939559907367413
0.50890595500000002,0.32904254757103707
0.53986570700000003,0.58124499194308155
0.56125608100000002,0.70647356479728551
0.55655180699999995,0.74727216826484189
0.534960396,0.76643009559701858
0.49760765600000001,0.72816744007208667
0.45538981099999998,0.63083759660229966
0.41755458200000001,0.50557343535827659
0.39411362599999999,0.28932003428225894
0.37911623999999999,0.074712137622137562
0.37228096999999999,0.0095773126583133215
0.37139640499999999,0
0.381528688,0
0.41514213300000002,0
0.47625748899999998,0
0.50810180500000002,0
0.50002010399999997,0
0.47714205300000001,0
0.46335089099999999,0
0.45301757100000001,0
0.447509147,0
0.45076595200000003,0
0.45832495699999998,0.00065820176635818261
0.477021431,0.059676593259192091
0.50355836099999995,0.313473177360794
0.53552330000000004,0.58905719384445621
0.55972819699999998,0.77105915450791185
0.554461019,0.86259212623385229
0.53186442,0.92972210237128772
0.50363877599999995,0.92515541486523312
0.46242611900000002,0.84431070058497115
0.42491254899999997,0.6559142033630655
0.40030557700000002,0.35091546546678709
0.38494632299999998,0.079578207871417825
0.376824414,0.010919398534198621
0.376663584,0
0.386031925,0
0.41839893900000003,0
0.47641831899999998,0
0.51083591299999997,0
0.50327690899999999,0
0.47987616100000002,0
0.456636243,0
0.438944956,0
0.42716416699999998,0
0.42740541199999998,0
0.43685416799999999,0.000587391877335257
0.45828474899999999,0.046860737127275856
0.49354670099999998,0.31791989163518669
0.52454666100000003,0.62944634738377614
0.54095130899999999,0.83628350078220892
0.53266857000000001,0.92223129665014247
0.51151944000000005,0.93661194126228076
0.485826867,0.93164460920279057
0.451972176,0.86318465457982152
0.41948454000000002,0.67448070302112439
0.394596116,0.38173354348827837
0.377306904,0.083746452167736282
0.36789835599999998,0.0086465111637476916
0.36363636399999999,0
0.36616943400000002,0
0.37859354299999998,0
0.40211491300000002,0
0.42487234099999999,0
0.43130553700000002,0
0.41799686400000002,0
0.39829520299999999,0
0.38229263000000002,0
0.37589964199999998,0
0.37670379199999998,0
0.38643399899999997,9.3190216641571416e-05
0.410558482,0.010188552425734057
0.44883599400000002,0.038877931089136876
0.48671143100000003,0.12048064138350018
0.50512645199999995,0.22855891236010409
0.498934502,0.32477084012080887
0.48084114,0.35930918899562897
0.45961159600000001,0.27416231534395247
0.43198906399999998,0.17867866545739478
0.40384383400000001,0.096283104540344402
0.38470507799999998,0.035967754717479664
0.37043142600000001,0.0079446494140023357
0.36238993200000003,0.0021954734503274141
0.359615617,0
0.36275179899999999,0
0.37268304499999999,0
0.39246512,0
0.419605163,0
0.44976076599999998,0
0.46906035099999999,0
0.47320172100000002,0
0.46801495700000001,0
0.47062844300000001,0
0.483213381,0
0.49089300800000002,0.00027480107190762593
0.49929636900000002,0.0067871095183166591
0.51823408800000004,0.031569836895107603
0.53837803100000003,0.058897684479939948
0.54601745000000002,0.082975614982051416
0.53158296800000004,0.10273744426931503
0.50958948199999998,0.13112597262702474
0.47858952199999999,0.16430168975142398
0.445860641,0.17889586470248031
0.41385549399999999,0.26040795301451924
0.39322906200000002,0.16521561427762108
0.38056370899999997,0.0382307360412798
0.37296449700000001,0.0043135329805313186
0.37163764999999999,0
0.38072453899999997,0
0.40581400000000001,0
0.445538981,0
0.48216798700000002,0
0.51433396300000001,0
0.536287242,0
0.55084234700000001,0
0.55522496099999996,0
0.54947529299999998,0
0.54195649599999995,0
0.534558321,0.00069122192186110265
0.53134172300000004,0.057390130935923385
0.54392666199999995,0.3446922668263373
0.56636242999999997,0.62447020994948621
0.57882674599999995,0.69706869072882205
0.56696554200000004,0.64937217677670445
0.54392666199999995,0.72304858218790014
0.50918740699999998,0.7398209867303005
0.46954284099999999,0.67089948371152552
0.43371798499999997,0.50067654629719238
0.410880142,0.28168834256430098
0.39729001600000002,0.061061972227847719
0.39089702900000001,0.0093678181161781227
0.39129910299999998,0
0.40505005799999999,0
0.44103574400000001,0
0.50295524899999999,0
0.53878010499999995,0
0.52687869399999998,0
0.50078404600000004,0
0.48787744799999999,0
0.47919263400000001,0
0.47038719800000001,0
0.46817578700000001,0
0.47509147200000001,0.00059509658028593902
0.48864139000000001,0.043954596552402345
0.517027864,0.27755238464225213
0.55606931800000003,0.53589180835982253
0.57975151800000002,0.66083053762683464
0.57577097799999999,0.66546693435005977
0.554139359,0.69060444495320061
0.52000321699999996,0.7345546388182016
0.47967512400000001,0.77714330160463285
0.44236259100000003,0.65488250694890959
0.41940412500000002,0.35403550327119654
0.40533151099999998,0.065528131704925982
0.39777250600000003,0.0095685072835125333
0.39805395799999999,0
0.41534317100000001,0
0.44746893999999998,0
0.50854408699999998,0
0.54424832099999998,0
0.53359334199999997,0
0.50914720000000002,0
0.49386836099999998,0
0.48397732300000001,0
0.472759439,0
0.46415504000000002,0
0.45784246699999998,0.00050264014487776554
0.4741667,0.051918691169089592
0.51115757299999998,0.33254525228866355
0.54995778200000001,0.6327124076536319
0.572634796,0.7841186260093177
0.57050380000000001,0.82211345138405789
0.55369707700000004,0.77158747699595864
0.52269711699999999,0.71280132726349565
0.483132966,0.62083652528169919
0.447348317,0.45824051000730831
0.42511358599999999,0.2358053689305285
0.412206988,0.053329018699680958
0.40665835700000003,0.0078088998858236456
0.408025411,0
0.42153512100000001,0
0.46025491499999999,0
0.52189296799999996,0
0.55695388199999996,0
0.54119255399999999,0
0.50396043599999996,0
0.47444815200000001,0
0.46001367100000001,0
0.45510835900000002,0
0.45756101500000002,0
0.46455711500000002,0.0013303453761509345
0.48429898300000002,0.047044549326242184
0.51288649399999997,0.32419078605580798
0.55088255399999997,0.64147082045547255
0.57500703600000003,0.83769823100020424
0.56957902800000004,0.92823876360797419
0.552651683,0.9443166442129608
0.52245587199999999,0.91876051141616788
0.48265047599999999,0.82219783622589848
0.44787101400000001,0.61870379012682686
0.42599815000000002,0.31160056765316169
0.40955329499999998,0.053996759622073467
0.40428611599999997,0.0070442998406227211
0.40734188399999999,0
0.41626794299999997,0
0.45012263299999999,0
0.50818222000000002,0
0.54115234599999995,0
0.52796429600000006,0
0.49386836099999998,0
0.462828193,0
0.44405130500000001,0
0.43243134599999999,0
0.43158698899999998,0
0.43858308899999998,0.001011884320856116
0.45965180300000003,0.044003393004423359
0.49708495800000002,0.29853999547990767
0.53065819599999997,0.61528730470412463
0.54782678600000001,0.81017813273221884
0.54042861200000003,0.90120442851649984
0.519239275,0.92217112658900458
0.49768806999999998,0.895387744679352
0.46483856699999998,0.79747050933222874
0.43468296400000001,0.60654136618325238
0.41035744400000002,0.30438529678515774
0.39648586699999999,0.049381642554615419
0.38768043099999999,0.0080649895362796178
0.38297615699999998,0
0.390334124,0
0.40774395899999999,0
0.436251055,0
0.463069438,0
0.46564271600000001,0
0.44127698900000001,0
0.41610711299999997,0
0.39869727799999999,0
0.38711752599999999,0
0.38965059699999999,0
0.39773229900000001,0.0016363321504779867
0.42169595100000001,0.040615891940440553
0.460938442,0.3107005849703986
0.49684371399999999,0.63472627024869199
0.51485665999999997,0.82929460142470979
0.50556873499999999,0.90905515393262959
0.48848056000000001,0.9097368366984544
0.46624582799999997,0.86721641556672802
0.43938723800000001,0.77254983108355912
0.41224719599999998,0.6020994214868759
0.39318885399999998,0.30266568046468884
0.37815126100000002,0.048280970704518152
0.37163764999999999,0
0.37043142600000001,0
0.37308511900000002,0
0.38446383299999998,0
0.40641711200000002,0
0.42909412600000002,0
0.43520566100000002,0
0.41839893900000003,0
0.40235615800000002,0
0.39290740200000002,0
0.38904748500000003,0
0.39073619900000001,0
0.40444694599999997,0.00032212996146180979
0.43138595200000002,0.034054053260777144
0.47501105700000001,0.23194604653347015
0.51831450300000004,0.47912869348783865
0.539222388,0.6918621459872456
0.52820554099999995,0.79508975612046895
0.50432230300000003,0.83709469593573138
0.46986450099999999,0.82446191822154979
0.43564794299999998,0.73968413653027187
0.40312009999999998,0.55394025846710171
0.381287443,0.26225964995699985
0.37047163399999999,0.04063386958065885
0.36496320999999998,0
0.365244662,0
0.37927706999999999,0
0.41482047399999999,0
0.47501105700000001,0
0.50741827799999994,0
0.503518154,0
0.487756825,0
0.46918097399999997,0
0.45888786100000001,0
0.456153753,0
0.46375296500000002,0
0.47826786199999999,0.00041862219365367307
0.50705641099999998,0.032873766146856137
0.53813678600000003,0.26029825272012669
0.56318604000000005,0.54770495243630024
0.57621325999999995,0.73638285476121257
0.56218085299999998,0.82874463239027707
0.53733263600000003,0.86410775137143703
0.499256162,0.8344343720740478
0.45699811000000001,0.73169252511733174
0.42000723699999998,0.53960474140081682
0.39447549399999998,0.25214484254522229
0.37883478799999998,0.038344839023073174
0.36930561699999997,0
0.36874271199999997,0
0.37758835600000001,0
0.40870893800000002,0
0.46628603600000001,0
0.500422178,0
0.49700454300000002,0
0.47927304900000001,0
0.46769329700000001,0
0.461099272,0
0.461099272,0
0.47066865000000002,0
0.48441960499999998,0.0015680904957719535
0.50822242799999995,0.019338070624976177
0.538900728,0.17674184989184019
0.56386956700000002,0.42914571721245381
0.57661533499999995,0.66402432044520054
0.56069317699999999,0.80414901922800319
0.53733263600000003,0.86712946249056921
0.50170881700000003,0.84062748568392753
0.46045595299999997,0.68243195646622579
0.42201761100000001,0.45302149098476413
0.39680752699999999,0.20213911905160223
0.38016163400000003,0.032252253442167901
0.37131599100000001,0
0.37087370800000002,0
0.37831208999999999,0
0.41112138599999998,0
0.46918097399999997,0
0.50006031100000004,0
0.50062321600000004,0
0.48482167999999998,0
0.47058823500000002,0
0.45892806899999999,0
0.45852599399999999,0
0.47175425199999999,0
0.487435165,0.00019225068315032839
0.51228338200000001,0.010496006762527885
0.54340396400000002,0.1343193885547736
0.56740782400000001,0.35387884097786643
0.58164126900000002,0.61008516264994728
0.569297575,0.80610674755870926
0.54356479400000002,0.80845191238065017
0.50910699199999998,0.65783744397580357
0.46781391999999999,0.51226331886316678
0.42945599299999998,0.41396121525912738
0.40452736099999997,0.22435067698656561
0.38788146800000001,0.034149077930502182
0.37795022299999997,0
0.374371758,0
0.38305657199999998,0
0.41381528699999998,0
0.47034699000000002,0
0.50971010400000005,0
0.51610309200000004,0
0.50508624499999999,0
0.48470105699999999,0
0.46753246799999998,0
0.46294881599999999,0
0.47460898200000001,0
0.48064010299999999,0.00028544089979189982
0.48952595399999999,0.028066031505631184
0.51324836200000001,0.27708166398102713
0.54127296899999999,0.61003416485422723
0.55787865400000003,0.81814149356767474
0.54529371599999998,0.90770279511947261
0.52334043699999999,0.92415967373151231
0.49065176300000002,0.89611382120980099
0.45144947899999999,0.79726394991502769
0.41574524499999999,0.58801852650858044
0.3918218,0.26025165761180513
0.37734711100000001,0.030325710813880854
0.36966748399999999,0
0.36986852199999998,0
0.38072453899999997,0
0.41272968500000001,0
0.46926138899999997,0
0.50995134900000005,0
0.50158819499999996,0
0.47135217699999998,0
0.44682561999999998,0
0.429737445,0
0.421253669,0
0.42543524599999999,0
0.43243134599999999,0.0021162250771204088
0.45691769500000001,0.01712535331566388
0.492742552,0.1400069268948427
0.52816533300000001,0.37746550494421788
0.54328334199999995,0.63653504098901992
0.53037674400000001,0.73637771829257948
0.50962968900000005,0.77118132908327242
0.48651039400000001,0.78158781453532689
0.45563105599999998,0.68017301093921212
0.42189698799999997,0.53116809166982226
0.39841582599999997,0.24394630482446422
0.38245346000000002,0.031387125367991403
0.37316553400000002,0
0.36970769199999998,0
0.37332636400000002,0
0.385871095,0
0.412126573,0
0.43866350399999998,0
0.45337943800000002,0
0.44465441700000002,0
0.42410839900000002,0
0.40915121999999998,0
0.40263760999999998,0
0.39632503699999999,0
0.40320051499999998,0.00028287266547500614
0.42627960300000001,0.026327703763710786
0.46254674099999998,0.27094174951056771
0.49809014499999998,0.61688658090231785
0.51457520800000001,0.83050093777241574
0.50323670099999995,0.91647625043659886
0.48642997900000001,0.91112735213574381
0.466084999,0.86686016477791394
0.44131719699999999,0.74043406095080366
0.410880142,0.50628300181097252
0.39664669699999999,0.22700953328578374
0.38269470500000002,0.025610799498680697
0.37553777500000002,0
0.37405009900000002,0
0.37742752600000001,0
0.38944955999999997,0
0.41289051500000001,0
0.44071408499999998,0
0.44855454099999997,0
0.42921474799999998,0
0.40846769300000002,0
0.39893852299999999,0
0.39893852299999999,0
0.40219532800000002,0
0.41739375200000001,0.0001074989506928363
0.44360902299999999,0.020113310498061372
0.48711350599999997,0.17616069515498917
0.53335209699999997,0.3868450635601301
0.56165815600000002,0.57602633981115492
0.54493184800000005,0.75367367574500943
0.52426520799999998,0.81685774329984318
0.491616742,0.81238351222920024
0.45993325600000001,0.72477516943008724
0.425314623,0.52898912829724576
0.40613566000000001,0.21995936319529377
0.394998191,0.025758656417210393
0.390414539,0
0.39141972600000002,0
0.40649752700000003,0
0.44473483200000002,0
0.50689558099999998,0
0.54814844600000001,0
0.54798761600000001,0
0.534477906,0
0.50818222000000002,0
0.47545333899999997,0
0.457279563,0
0.45378151300000003,0
0.45912910600000001,0.00023554377592082217
0.48043906600000003,0.015695580582387503
0.52816533300000001,0.13334859598298768
0.56829238900000001,0.267629461023008
0.59398496199999995,0.35516809460494664
0.57782155899999998,0.33297965077883507
0.56009006500000003,0.28325533238822281
0.52937155700000005,0.27023842019835581
0.48916408700000003,0.22427106172274219
0.45567126400000002,0.13129290785762268
0.43271279800000001,0.062521463101076855
0.41892163599999999,0.01240237040689641
0.412930723,0
0.41345342000000002,0
0.42358570200000001,0
0.46021470799999997,0
0.52068674400000003,0
0.55836114400000003,0
0.55795906900000003,0
0.54617828000000002,0
0.536769732,0
0.53640786500000004,0
0.53737284399999996,0
0.53467894299999996,0
0.53347271900000004,0.00085962471492599115
0.54018736700000003,0.0039095864115455924
0.56089421399999995,0.054598827124076592
0.58296811500000001,0.17658665516097649
0.589602348,0.35611247105233002
0.57701740999999995,0.48585636672624982
0.55088255399999997,0.50723765119562203
0.51674641099999996,0.47486285628747793
0.47444815200000001,0.42316650083210794
0.43785935399999998,0.2897709428501824
0.41369466399999999,0.12677758503790681
0.39829520299999999,0.018351501756672297
0.38969080499999997,0
0.38860520300000001,0
0.39909935299999999,0
0.43347674000000003,0
0.49016927300000002,0
0.53303043699999997,0
0.534558321,0
0.53009529200000005,0
0.51899803,0
0.50729765599999999,0
0.498371597,0
0.49676329899999999,0
0.50094487600000004,0.00028654157164199705
0.51344939899999997,0.01593736149879222
0.53954404700000003,0.16006006733176567
0.56519641300000001,0.42953241992245411
0.57938965099999995,0.65749183301487235
0.56431184899999998,0.74347668483508977
0.54058944200000003,0.74778618201883718
0.50794097500000002,0.63675921115582257
0.46700976999999999,0.51330602199582653
0.43094366899999997,0.3042447776789613
0.40645732000000001,0.12542302488105367
0.38792167599999999,0.014951159521105003
0.37907603200000001,0
0.37742752600000001,0
0.38583088700000001,0
0.41988661500000002,0
0.47830806999999997,0
0.51292670200000001,0
0.51091632799999998,0
0.49543645200000003,0
0.47830806999999997,0
0.47070885800000001,0
0.47155321500000003,0
0.48293192899999998,0
0.49708495800000002,8.2183498140598401e-05
0.52032487599999999,0.007992345194173224
0.54107193099999995,0.077965723611025342
0.55313417200000004,0.13956445681110369
0.54686180699999998,0.24589376021790355
0.53270877699999997,0.43177889116850215
0.52072695099999999,0.59303318745762346
0.498612842,0.70913205420588754
0.46487877399999999,0.63564533124352451
0.42941578499999999,0.43384118332496868
0.40673877200000003,0.18370433312493958
0.39145993299999998,0.018814150824329814
0.38249366699999998,0
0.37975955900000002,0
0.38812271300000001,0
0.416509187,0
0.46885931400000003,0
0.50725744800000006,0
0.52257649500000003,0
0.52724056100000005,0
0.52233525000000003,0
0.50838325799999995,0
0.49085279999999998,0
0.48904346399999998,0
0.49370753099999998,6.4939639155740713e-05
0.51071529100000002,0.0091597911365097675
0.534719151,0.1458474586220756
0.55337541700000004,0.38246549026859278
0.55578786499999999,0.51036832882791661
0.53262836199999997,0.49809657148056452
0.50741827799999994,0.42658005112987607
0.47895138900000001,0.37529754829014256
0.445941056,0.33645043601280855
0.41168429099999998,0.26062185024405526
0.38498652999999999,0.12045532593094797
0.37175827299999997,0.014883284757015645
0.36287242199999997,0
0.35933416400000001,0
0.36251055399999998,0
0.37606047199999998,0
0.40014474700000002,0
0.428651844,0
0.44642354499999998,0
0.44397089000000001,0
0.44256362799999999,0
0.44131719699999999,0
0.43970889800000001,0
0.44027180300000002,0
0.44445337899999998,0.00023957957270451228
0.45510835900000002,0.014320841441616029
0.483132966,0.20781931957933727
0.51582163999999997,0.54820649190932724
0.53166338300000004,0.77950424272309349
0.51835471,0.8744944247301889
0.50086446100000004,0.89301873196732828
0.47991636799999998,0.87073746481519032
0.454826907,0.76354486778729758
0.43319528800000001,0.51939163665501453
0.40979453999999998,0.20083665736232023
0.392867195,0.020240254651439245
0.38719794099999999,0
0.38844437300000001,0
0.39664669699999999,0
0.41566483100000001,0
0.44360902299999999,0
0.45607333799999999,0
0.445458566,0
0.427686864,0
0.41200595099999998,0
0.40529130299999999,0
0.407703751,0
0.42153512100000001,0
0.45140927199999997,0
0.49354670099999998,0.012852912084202918
0.54280085199999994,0.11061715404416166
0.58489807400000005,0.18889106577321432
0.57179043900000004,0.23572208476053785
0.55578786499999999,0.26152109914558447
0.53270877699999997,0.28516903384492509
0.503598569,0.32806661853061708
0.47066865000000002,0.32700006750787242
0.43858308899999998,0.22652597145297426
0.42676209199999998,0.074179779337307322
0.41884122099999999,0.0067959148931174326
0.41662980999999999,0
0.42048972699999998,0
0.43838205099999999,0
0.48096176299999999,0
0.54243898499999998,0
0.567327409,0
0.57114711900000004,0
0.56523662100000005,0
0.56600056300000001,0
0.55237022999999996,0
0.54159462800000002,0
0.53664910899999996,0
0.54151421300000002,0.00019261757376702748
0.55944674500000002,0.0036549643235564279
0.59555305400000003,0.072783393650150657
0.62104459000000001,0.27643446893316992
0.60733384300000004,0.48572648744793678
0.58308873800000005,0.64626828215943
0.55245064499999996,0.69866099600529497
0.51537935700000004,0.66703465795521577
0.4741667,0.58618994367495203
0.439186201,0.41290823918920072
0.41542358600000001,0.15334963795233891
0.40090868899999998,0.015182300609625476
0.39306823200000002,0
0.39218366799999999,0
0.40525109599999998,0
0.43914599300000001,0
0.49085279999999998,0
0.516304129,0
0.51300711700000001,0
0.49708495800000002,0
0.48148446,0
0.473925455,0
0.474568775,0
0.48779703299999999,0
0.50954927400000005,0.00028250577485830703
0.53508101799999996,0.0082396294698283933
0.56338707700000001,0.13075321176045843
0.59145189200000003,0.37894260656704781
0.57930923599999995,0.60284897901679191
0.55795906900000003,0.71804052526995887
0.52981383900000001,0.72747658504084245
0.49732620300000002,0.61778546291322867
0.46113947999999999,0.47449339743646213
0.42897350299999998,0.29494556810810602
0.40673877200000003,0.098905271777893003
0.39150014100000002,0.010416758389320888
0.38281532699999998,0
0.38056370899999997,0
0.39121868799999998,0
0.42507337899999997,0
0.47782558000000003,0
0.49905512400000002,0
0.491938402,0
0.48486188699999999,0
0.48433918999999998,0
0.49141570499999998,0
0.50999155600000001,0
0.53065819599999997,0
0.54754533400000005,0.0001074989506928363
0.56258292799999998,0.0051867326482751535
0.585018696,0.091338886589707499
0.60829882199999996,0.29261324445775017
0.59418599999999999,0.48023009911917042
0.57171002400000004,0.52823149917376166
0.54477101800000005,0.59000890810417361
0.50938844400000005,0.64409702348980502
0.46817578700000001,0.6438137839337138
0.43291383500000002,0.44487101593479322
0.40702022399999999,0.16199724978793678
0.390012464,0.011292893181998364
0.38008121900000003,0
0.376904829,0
0.385549435,0
0.41594628300000003,0
0.47070885800000001,0
0.49728599600000001,0
0.49704475100000001,0
0.49173736499999998,0
0.49133528999999998,0
0.482891721,0
0.47517188700000002,0
0.47742350500000003,0
0.49326524900000002,0
0.52056612099999999,0.0063868318554979172
0.55148566600000004,0.14819592545956656
0.57524828100000003,0.43872302987076589
0.56419122700000002,0.69558204994995543
0.54461018900000002,0.81087082221654805
0.51956093400000003,0.78063206447882427
0.48936512399999998,0.71323682642551611
0.452374251,0.58856996310547927
0.42044952000000002,0.39058514650676096
0.39781271400000001,0.12824478061408681
0.38478549299999998,0.01023184551850455
0.37811105299999997,0
0.37915644700000001,0
0.39282698700000002,0
0.42796831699999999,0
0.48381649300000001,0
0.50363877599999995,0
0.48695267599999997,0
0.463632343,0
0.45169072399999999,0
0.45269591100000001,0
0.45715894000000001,0
0.47513167899999997,0
0.492662137,0
0.51602267700000004,0.0073510203961831885
0.54883197299999997,0.1638001502783962
0.56829238900000001,0.50512546191528629
0.55369707700000004,0.74851996325223513
0.53512122600000001,0.87283828048640888
0.51437417100000005,0.90272005365408414
0.48807848500000001,0.87833760394011273
0.45772184500000002,0.75919868154188008
0.42652084800000001,0.50504694732331279
0.40468819099999997,0.16584116277909328
0.39471673800000001,0.010804561771171846
0.38840416500000002,0
0.38663503700000001,0
0.39230429,0
0.410478067,0
0.43725624200000002,0
0.45177113899999999,0
0.44381006000000001,0
0.42788790199999999,0
0.412850308,0
0.40685939399999999,0
0.40742229899999999,0
0.41956495500000002,0
0.44541835899999999,0
0.48642997900000001,0.008190833017807448
0.53065819599999997,0.15508503056932596
0.55940653799999995,0.4136423873132154
0.55100317600000004,0.60584647535522318
0.53721201399999996,0.67407308754597184
0.51976197199999996,0.70876883249535527
0.50026134899999997,0.63369604139700242
0.474086285,0.47533651207363531
0.450444293,0.29230285499602243
0.43283342000000002,0.08007497776642851
0.42121346100000001,0.0053210146139870242
0.416670017,0
0.41486068100000001,0
0.419605163,0
0.43407985199999999,0
0.45257528800000002,0
0.46580354600000001,0
0.46178279900000002,0
0.44606167800000002,0
0.43584898100000002,0
0.43219010099999999,0
0.44284508099999997,0
0.45800329699999998,0
0.478790559,0
0.50649350599999998,0.00081559784092209687
0.54734429699999998,0.031565067317090433
0.56845321900000001,0.1779096627247935
0.55345583200000004,0.37197278552161545
0.53343251199999997,0.57879232817044901
0.50745848599999999,0.63914913663299933
0.47629769599999999,0.58130406133237167
0.44469462399999998,0.46400436159565217
0.41510192600000001,0.28409991458786454
0.39531984999999997,0.093248919140243011
0.38185034800000001,0.0058548404612842157
0.374613003,0
0.37400989099999998,0
0.38466487100000002,0
0.412287403,0
0.45651562099999998,0
0.48835993700000002,0
0.49447147299999999,0
0.48634956400000001,0
0.47304089100000002,0
0.47070885800000001,0
0.47726267500000003,0
0.49205902499999998,0
0.50765952299999995,0
0.52744159899999998,0.0043538909483681956
0.55920550000000002,0.11002315813572568
0.58542077100000001,0.30122967059092898
0.57126774199999997,0.46894417685888756
0.54826906799999997,0.56004935412575729
0.52092798799999995,0.59597491642231748
0.48695267599999997,0.61549569857440933
0.44887620099999997,0.58076436523520658
0.41490088899999999,0.38131565507585863
0.394435286,0.11985105708524464
0.38108640599999999,0.0082095444392590745
0.37441196599999998,0
0.37553777500000002,0
0.39101765100000002,0
0.42648064000000002,0
0.48735475099999997,0
0.51055446100000001,0
0.50054280100000004,0
0.48437939800000002,0
0.48212777899999998,0
0.47963491600000002,0
0.47400587,0
0.483052551,0
0.50267379700000003,0
0.53624703500000004,0.0036850493541257562
0.58192272099999998,0.12876833352411626
0.61513409200000002,0.43746789707103878
0.60841944400000003,0.68544339464809345
0.59277873800000003,0.81366616182517837
0.569297575,0.84730856381401898
0.538900728,0.83093423559073742
0.50094487600000004,0.71999825360066516
0.46335089099999999,0.46643464504066534
0.44646375300000002,0.14290279453244883
0.43576856600000002,0.008919844673188548
0.43009931200000001,0
0.43412005999999997,0
0.45000201000000001,0
0.49334566400000002,0
0.54991757500000005,0
0.56949861300000004,0
0.54316271999999999,0
0.50822242799999995,0
0.48751558,0
0.47436773799999998,0
0.47167383699999998,0
0.48502271699999999,0
0.51268545700000001,0
0.55345583200000004,0.0039015148179782212
0.59913151899999995,0.13402330782709743
0.63222226699999995,0.45906821523858127
0.625145752,0.71885612311088187
0.61191749399999995,0.83884476417738696
0.59217562599999995,0.86351448924423435
0.55964778299999995,0.827697159679602
0.52048570599999999,0.68713512728169335
0.48723412799999999,0.41048052397850254
0.46588396100000001,0.11356805527427262
0.45345985300000002,0.007206832383820418
0.44895661599999998,0
0.45024325500000001,0
0.465602509,0
0.50440271800000003,0
0.56459330100000005,0
0.58236500300000005,0
0.55112379899999997,0
0.51722890099999996,0
0.49523541500000001,0
0.48325358899999998,0
0.480760725,0
0.49515500000000001,0
0.52402396399999995,0
0.56157774100000002,0.0035925929187175789
0.60596678900000001,0.11111392393917217
0.63105624999999999,0.38899137366782022
0.62627156100000003,0.64403978855360122
0.61336496299999999,0.78451523476596763
0.59318081300000003,0.80816170190284353
0.56189940100000002,0.759283433274338
0.52442603799999998,0.62190857966369328
0.490531141,0.3876650640884528
0.465039604,0.11757009812122625
0.45148968699999997,0.0088171153005127886
0.44630292300000002,0
0.45024325500000001,0
0.46499939699999998,0
0.501145913,0
0.55743637199999996,0
0.57810301200000003,0
0.55220940100000004,0
0.51517831999999997,0
0.49049093300000002,0
0.47657914800000001,0
0.472679024,0
0.481886535,0
0.50227172200000003,0
0.534638736,0.0028177199362490924
0.572152306,0.10141443670549811
0.59478911199999995,0.34494872336741034
0.58232479599999998,0.55790671292423577
0.56274375799999998,0.67232045107000027
0.54292147499999999,0.73319200706778109
0.51755056099999996,0.70936026016947584
0.48630935600000003,0.58551449804960909
0.45225362899999999,0.36086920789783389
0.43432109699999999,0.10916169896771602
0.41956495500000002,0.0065497312893123133
0.410719312,0
0.407623336,0
0.41289051500000001,0
0.42909412600000002,0
0.45325881499999998,0
0.46861806900000003,0
0.46447670000000002,0
0.45028346299999999,0
0.43713562,0
0.428169354,0
0.42680230000000002,0
0.43697479,0
0.45941055800000002,0
0.49157653499999998,0.0022732542610676238
0.52864782300000002,0.11242409033140457
0.55144545899999997,0.4209926739281642
0.54143379800000002,0.6865620441384096
0.52418479399999995,0.80786305294084881
0.50693578900000003,0.8458090818635694
0.48518354699999999,0.80868782304718922
0.45912910600000001,0.67083454407236709
0.43383860699999999,0.39948591286788082
0.41389570199999998,0.096432795911957747
0.400948896,0.0043876448851045222
0.39330947700000002,0
0.39210325299999998,0
0.39777250600000003,0
0.410638897,0
0.43231072300000001,0
0.445056491,0
0.43713562,0
0.42016806699999998,0
0.40907080499999998,0
0.40758312899999999,0
0.41397611699999998,0
0.43090346200000001,0
0.46049615999999999,0
0.49716537300000002,0.00083320859052365081
0.54404728400000002,0.027346192115667481
0.572313136,0.16577915826487105
0.56109525100000002,0.46380293864708289
0.54191628800000002,0.63785548031852146
0.51863616300000004,0.7037354601248621
0.48771661799999999,0.71451874224026302
0.45273611800000002,0.5920209362461506
0.42322383499999999,0.36130030437245569
0.40529130299999999,0.10542198291170228
0.39391258899999998,0.0062734626549378917
0.38928873000000003,0
0.39097744400000001,0
0.40782437399999999,0
0.44710707199999999,0
0.50733786299999994,0
0.54207711800000002,0
0.538820313,0
0.50733786299999994,0
0.48558562199999999,0
0.47324192799999998,0
0.47239757100000002,0
0.485907282,0
0.50761931599999999,0
0.53427686900000004,0.0022442699023483984
0.57138836400000004,0.097855230832900139
0.60041815799999998,0.38688542152796745
0.589924008,0.63965214366849499
0.56973985800000004,0.76574951350304321
0.54296168199999995,0.79548819933020543
0.50862450199999998,0.75787127129066256
0.46893972900000003,0.61248939686117831
0.43528607600000002,0.36933777711248311
0.412930723,0.099227768629971388
0.40054682200000002,0.0055202362188546397
0.39487756800000001,0
0.39640545199999999,0
0.41075951900000002,0
0.44972055799999999,0
0.50966989699999998,0
0.53435728400000004,0
0.51445458600000005,0
0.48671143100000003,0
0.469824293,0
0.46049615999999999,0
0.459169314,0
0.47428732299999998,0
0.50086446100000004,0
0.53258815500000001,0.0012246808785415857
0.57657512799999999,0.074045497371595659
0.60476056499999997,0.27331333045691025
0.59764384199999998,0.47519489229559059
0.58039483700000005,0.61895731154296652
0.55522496099999996,0.6869278340832573
0.52378271899999995,0.64309981479361744
0.48462064300000002,0.50554261654647448
0.44835350400000001,0.29774310906043683
0.42692292199999998,0.081779551571612499
0.41449881399999999,0.0037455863058811108
0.407944996,0
0.409673917,0
0.42471151099999999,0
0.46343130599999999,0
0.52402396399999995,0
0.54863093600000001,0
0.535885167,0
0.50810180500000002,0
0.48904346399999998,0
0.47625748899999998,0
0.47525230200000002,0
0.48864139000000001,0
0.51027300900000006,0
0.53757388100000003,0.00025242074428898092
0.57625346799999999,0.01502673898814509
0.60347392499999997,0.045872700696505272
0.59595512799999995,0.082343462449478877
0.57878653899999999,0.12068866836316854
0.55409915200000004,0.12503558838981949
0.51996300900000003,0.089067833672340127
0.47806682499999997,0.064067540159846934
0.44188010100000003,0.042328537339192007
0.419283503,0.014725521791835096
0.40368300400000001,0.00080275666933762846
0.39652607499999998,0
0.39580233999999997,0
0.40822644800000002,0
0.44417192700000002,0
0.503437739,0
0.54103172399999999,0
0.55602910999999999,0
0.56676450499999997,0
0.57432350899999995,0
0.57561014799999999,0
0.57798238899999999,0
0.58131960900000001,0
0.57959068800000002,0
0.58550118600000001,0.00037202708533288728
0.60600699599999996,0.031974517245326704
0.61686301300000002,0.14034299869973926
0.605645129,0.26130463368173212
0.58843633100000003,0.3432052591568564
0.56539745100000005,0.42083674541606736
0.53274898500000001,0.38130795037290732
0.49221985400000001,0.2923057901209562
0.45675686500000001,0.16887608196042861
0.43323549500000003,0.042381736478613437
0.41735354400000002,0.0029934605416479581
0.40971412499999998,0
0.40878935300000002,0
0.42040931199999998,0
0.454826907,0
0.51228338200000001,0
0.54609786500000002,0
0.54830927600000001,0
0.53745325899999996,0
0.52852719999999997,0
0.52543122499999995,0
0.52623537499999995,0
0.53483977299999996,0
0.54400707699999995,0
0.55964778299999995,0.00013941843434565798
0.59068794999999996,0.0079820722569056233
0.60254915399999998,0.034212550007191124
0.58903944399999997,0.068565986011194374
0.57014193199999996,0.096716402358666104
0.54883197299999997,0.11949150428087946
0.52209400500000003,0.15992688603790356
0.489726991,0.17527795633121071
0.45748060000000002,0.11474320591955946
0.43307466500000003,0.049938582510764752
0.41695146999999999,0.0022112497468454759
0.40742229899999999,0
0.40384383400000001,0
0.40842748600000001,0
0.42406819200000001,0
0.45104740500000001,0
0.481564875,0
0.51256483500000005,0
0.53427686900000004,0
0.54637931699999998,0
0.55035985700000001,0
0.54308230499999999,0
0.53608620500000004,0
0.536045997,0
0.54649994000000002,0.00067911453151002932
0.57645450499999995,0.055839651189752898
0.59177355200000004,0.23541609798621066
0.57890716099999995,0.41758315942718066
0.55960757500000002,0.56927628624512461
0.54159462800000002,0.63217711424386802
0.51738973099999996,0.57307287034672727
0.48807848500000001,0.3902149538745121
0.45816412699999998,0.18999467274824516
0.436572715,0.067930898353688332
0.42105263199999998,0.0024743103190187302
0.41264927000000001,0
0.40899038999999998,0
0.41096055599999998,0
0.42298258999999999,0
0.44372964500000001,0
0.46210445900000002,0
0.47167383699999998,0
0.472196534,0
0.47026657599999999,0
0.471714044,0
0.48128342200000002,0
0.49760765600000001,0
0.51887740699999996,0
0.54103172399999999,0.00073634946771508809
0.58357122800000005,0.070019239743939629
0.60866068900000003,0.32456978406285808
0.59965421600000002,0.5983912580238967
0.58324956800000005,0.73172774661653672
0.56141691100000002,0.76525457806111385
0.53073861099999997,0.73440311299350491
0.49567769699999997,0.61417966193230999
0.46335089099999999,0.35754407823869011
0.44332757,0.08197253603599626
0.432672591,0.0032943108473412184
0.42933537100000002,0
0.43231072300000001,0
0.44911744599999998,0
0.489566161,0
0.54983716000000005,0
0.57902778300000002,0
0.55868280299999995,0
0.52631578899999998,0
0.50508624499999999,0
0.492501307,0
0.49008885899999999,0
0.50207068499999996,0
0.52631578899999998,0
0.55908487799999995,0.00030415232124355403
0.59937276299999998,0.048309588172620675
0.62542720399999996,0.1092563567468248
0.62225081400000004,0.10349654095526549
0.60962566799999995,0.098413271460899482
0.58835591700000001,0.060043116985274578
0.55747657900000003,0.043483142109943973
0.516947449,0.033186356952283766
0.483776286,0.035176738547876403
0.46017449999999999,0.029729880452361628
0.44722769499999998,0.0018098714121766539
0.44212134600000003,0
0.44220176100000003,0
0.45575167900000002,0
0.489887821,0
0.54678139199999998,0
0.57705761700000002,0
0.58280728599999998,0
0.59494994199999995,0
0.60785654,0
0.61601865600000005,0
0.61465160200000002,0
0.60898234900000003,0
0.59852840699999998,0
0.59957380100000002,0.0015236967311513562
0.62044147800000005,0.054590755530509148
0.63676571100000001,0.2348320081244254
0.62908608399999999,0.42006260621483393
0.61505367700000002,0.51681496385393577
0.59406537699999995,0.55254937613919641
0.56342728500000006,0.64180579158851914
0.52535080999999995,0.57490365452405345
0.48900325700000002,0.33881101024065091
0.46294881599999999,0.087075250733047144
0.447991637,0.0066785098957737243
0.44208113900000001,0
0.44284508099999997,0
0.456153753,0
0.489887821,0
0.54304209699999995,0
0.57384102000000003,0
0.56620159999999997,0
0.54380603900000002,0
0.52977363200000005,0
0.519400105,0
0.50810180500000002,0
0.51292670200000001,0
0.53315105900000004,0
0.56242209799999998,3.1919483652821701e-05
0.60399662300000001,0.011152740966419262
0.62028064800000005,0.039598871150950704
0.61215873899999995,0.053327918027830878
0.60178521200000001,0.051147120202171513
0.58546097900000005,0.042507579960141116
0.55884363299999995,0.036200730259083595
0.52213421299999996,0.021927584597638435
0.48618873400000001,0.011577600300556847
0.45804350399999999,0.003889407427627133
0.44051304699999999,0.00022600461988664565
0.42837039100000002,0
0.42225885600000002,0
0.425716698,0
0.44039242499999998,0
0.46676852600000002,0
0.49961802900000002,0
0.53994612200000003,0
0.57902778300000002,0
0.60994732799999996,0
0.62667363600000003,0
0.62116521199999997,0
0.59631699599999999,0
0.56937799,0
0.54742471199999998,0.0012646719557617933
0.54296168199999995,0.049337615680611568
0.534719151,0.24285517213040128
0.52297856899999995,0.44461786140927051
0.51698765599999996,0.50357241393479979
0.51043383899999994,0.53152617691172033
0.49660246899999999,0.54429727238839809
0.47183466699999999,0.43146336523814094
0.44762976999999998,0.21198316118825553
0.42937557799999998,0.048244648533464912
0.41783603400000002,0.0021595181698908974
0.41281010000000001,0
0.41397611699999998,0
0.42451047400000003,0
0.44674520499999998,0
0.47726267500000003,0
0.49684371399999999,0
0.49829118300000003,0
0.49419002099999998,0
0.489646576,0
0.482811306,0
0.48844035200000002,0
0.50271400399999999,0
0.52269711699999999,0
0.54931446299999998,0.00031589282097792515
0.58453620699999997,0.050539182450301069
0.60122230700000001,0.27061741820540619
0.59301998300000003,0.53707869950484532
0.58103815700000006,0.69224114399429482
0.56519641300000001,0.7295392440879237
0.54324313499999999,0.6489253040055637
0.51135861000000005,0.47450843995174669
0.48293192899999998,0.23040363838086719
0.46121989499999999,0.049479235458657345
0.447750392,0.0025161358493224232
0.44103574400000001,0
0.441558442,0
0.448072052,0
0.46435607699999998,0
0.490450726,0
0.51172047799999998,0
0.51204213700000001,0
0.49945719900000002,0
0.48892284200000002,0
0.48421856800000002,0
0.49049093300000002,0
0.50745848599999999,0
0.53411603900000004,0
0.56390977399999997,0.0011861573637881866
0.60226770100000004,0.053340025418182009
0.62092396800000005,0.24308668010953832
0.61372682999999995,0.4392491510151133
0.60210687100000004,0.56753979295628798
0.58767239000000004,0.66905695903446238
0.56616139300000001,0.63584675419209158
0.536930562,0.50646057686945445
0.50802139000000002,0.28526002271786699
0.48466084999999998,0.067121170762633436
0.46962325599999999,0.0029288877931089204
0.462989023,0
0.46162196900000002,0
0.465924169,0
0.47991636799999998,0
0.50295524899999999,0
0.52229504199999999,0
0.53029632900000001,0
0.534960396,0
0.52237545699999999,0
0.51107715799999998,0
0.51348960600000004,0
0.52643641200000002,0
0.55321458700000004,0
0.58751156000000004,0.00071470292132984402
0.63921836700000001,0.053855139844027532
0.66571508999999995,0.27846704294968322
0.660126251,0.55694362505540052
0.64601342900000003,0.70719267040601641
0.62357766100000001,0.74718374762621775
0.59217562599999995,0.67943005744039353
0.55212898600000004,0.52997753161863437
0.51927948199999996,0.28489056386685035
0.49776848499999998,0.07256509373321457
0.48602790400000001,0.00634207120026064
0.48277109899999998,0
0.48566603699999999,0
0.50267379700000003,0
0.54440915099999998,0
0.609665876,0
0.64223392700000004,0
0.62442201799999997,0
0.59149209899999999,0
0.56821197400000001,0
0.55643118499999999,0
0.55715491900000003,0
0.57070483699999996,0
0.592296249,0
0.623416831,0.00034561096093055224
0.67110289099999998,0.034945230568739293
0.69780065099999999,0.16729515029307176
0.69253347300000001,0.36420827940041184
0.67946604499999996,0.50115350409890269
0.65582405200000005,0.6094889653978125
0.62020023300000005,0.61221276133618785
0.57556994100000003,0.49422807681809033
0.53849865299999999,0.26896971244580981
0.51373085100000004,0.065266905585836199
0.500502593,0.0045765935527045665
0.49579831899999999,0
0.49809014499999998,0
0.51047404600000001,0
0.553737284,0
0.61742591800000002,0
0.64914961199999999,0
0.643319529,0
0.61995898800000004,0
0.58662699500000004,0
0.56837280400000001,0
0.56704595700000004,0
0.57657512799999999,0
0.59438703699999995,0
0.62377869799999996,4.6228217704086616e-05
0.66981625199999995,0.042128581953090952
0.69603152300000004,0.25587061675780143
0.69341803700000004,0.53036350054740078
0.67990832700000003,0.69926343039791539
0.65526114800000002,0.75137070334398692
0.61859193400000001,0.65356463585372515
0.57339873699999999,0.38343371460606251
0.53512122600000001,0.17189118904846148
0.51003176400000005,0.037376247794987487
0.49636122399999999,0.004077622313993794
0.49049093300000002,0
0.491938402,0
0.50830284299999995,0
0.55011861200000001,0
0.61501346999999995,0
0.64814442500000002,0
0.63069438300000003,0
0.59169313700000004,0
0.56483454600000005,0
0.55064130899999997,0
0.55635076999999999,0
0.58513931900000005,0
0.61115355199999999,0
0.63568010900000005,1.2841171584468499e-05
0.67271119000000001,0.0017933613344251937
0.69016123200000001,0.012788706226280548
0.68187849300000003,0.040130128763930982
0.66748421899999999,0.08034757749463603
0.640947288,0.10595140607159942
0.60383579300000001,0.15244928837895957
0.55663222199999995,0.09802179917288173
0.51594226200000004,0.051485760241384827
0.489887821,0.015382989776959857
0.472839854,0.0004512754585398928
0.46709018499999999,0
0.46696956299999998,0
0.48031844299999998,0
0.51481645300000001,0
0.56937799,0
0.60938442400000004,0
0.62960878099999995,0
0.63656467400000005,0
0.63009127099999995,0
0.62494471500000004,0
0.61730529499999998,0
0.61634031600000005,0
0.62313537900000004,0
0.63648425900000005,1.90783120683532e-05
0.66840898999999998,0.022426922726965892
0.68803023600000002,0.14596816563497014
0.67966708200000003,0.30968980132139307
0.66539342999999995,0.42901400348105728
0.64476699800000004,0.50112782175573334
0.61159583500000003,0.51344617421140504
0.56861404800000004,0.42640320985262775
0.52981383900000001,0.24069455328866049
0.50303566399999999,0.059680995946592569
0.48920429399999998,0.0042933539966128658
0.482891721,0
0.48502271699999999,0
0.50102528999999996,0
0.53825740799999999,0
0.59973463100000002,0
0.63692654100000001,0
0.63495637500000002,0
0.61754653999999998,0
0.60021712000000005,0
0.58521973400000005,0
0.57951027300000002,0
0.590245668,0
0.61344537799999999,0
0.64637529699999996,0.00033753936736317204
0.68811065100000002,0.025931461897675735
0.70286679299999999,0.1456405323142575
0.69233243499999997,0.33434301631048868
0.679023763,0.4890985791060195
0.66129226799999996,0.55279996243040019
0.63572031699999998,0.53226619528560282
0.59840778400000005,0.41477204352203212
0.56334687000000006,0.22678976580638188
0.534879981,0.052148731585760118
0.51803305099999997,0.0031853443341815875
0.50826263500000002,0
0.50572956499999999,0
0.51067508299999997,0
0.52659724200000002,0
0.553898114,0
0.58039483700000005,0
0.59615616599999999,0
0.58670741000000004,0
0.56567890300000001,0
0.54746491900000005,0
0.54223794800000003,0
0.54959591500000005,0
0.56973985800000004,0
0.59840778400000005,0.00050410770734456319
0.63958023399999997,0.0048154393441756796
0.65779421800000004,0.019402276482898537
0.64943106399999995,0.076188872354351567
0.63451409299999995,0.26968184713282295
0.61714446499999998,0.41258023897787127
0.59225604099999996,0.33932098819786177
0.55912508500000002,0.21249277225485066
0.52691890200000002,0.10697980047020669
0.50315628599999995,0.036739692575014568
0.48735475099999997,0.0015651553708383584
0.47742350500000003,0
0.47352338100000002,0
0.47444815200000001,0
0.48257006200000002,0
0.50166860999999996,0
0.52599412999999995,0
0.55409915200000004,0
0.56652325999999997,0
0.55385790700000004,0
0.536930562,0
0.54066985599999995,0
0.55695388199999996,0
0.57022234699999996,0
0.58570222299999997,0.000352214992031136
0.62365807600000001,0.017072521066859258
0.64597322199999996,0.091940587201093965
0.63387077300000005,0.27650417815034301
0.61533512899999998,0.42093030252332614
0.59068794999999996,0.43056521700846179
0.55747657900000003,0.2593740552566618
0.51570101700000004,0.12643527609252661
0.48120300799999999,0.047353471225502833
0.46041574499999999,0.0089059028297539897
0.44859474900000001,0.0028092814520650103
0.445458566,0
0.44947931299999999,0
0.46749225999999999,0
0.50926782199999998,0
0.571669816,0
0.60918338599999999,0
0.61195770199999999,0
0.592457079,0
0.57653491999999995,0
0.57146877900000004,0
0.58071649700000005,0
0.60033774299999998,0
0.61010815799999996,0
0.625386997,8.8053748007783984e-06
0.65944272400000004,0.002954937026894549
0.67890313999999996,0.029627517970302501
0.66961521499999999,0.056398425598985717
0.64939085699999999,0.078379576226661959
0.62056210000000001,0.092345267551313073
0.58300832300000005,0.091826484219300522
0.534397491,0.070256984863560565
0.494632303,0.036360327677347717
0.46889952200000001,0.0077656067930531574
0.454183587,0.0006754456253430421
0.44686582800000002,0
0.447830807,0
0.463712758,0
0.50279441899999999,0
0.56427164200000002,0
0.60588637400000001,0
0.62011981800000004,0
0.62916649899999999,0
0.63443367799999995,0
0.63547907199999998,0
0.63294600099999998,0
0.63383056599999998,0
0.63491616699999998,0
0.644968035,9.245643540817319e-05
0.67741546399999997,0.00068278343767701948
0.694101564,0.005835395258599157
0.68437135599999999,0.019726240897443827
0.66619757999999996,0.034310142911233153
0.63962044100000004,0.038123237090586938
0.60126251500000005,0.04593250386702729
0.55204857100000004,0.028974452672578047
0.51007197100000001,0.014154639992251307
0.48080093299999999,0.0028481718574351104
0.46270757099999998,0.00029387938397597914
0.45446503999999999,0
0.45305777800000002,0
0.46367255000000002,0
0.49744682600000001,0
0.55598890300000003,0
0.59675927799999995,0
0.61642073100000006,0
0.62643239100000003,0
0.63033251599999995,0
0.63101604300000003,0
0.625226167,0
0.62385911299999997,0
0.61891359400000001,0
0.62237143699999997,0.00018051018341595719
0.64424430099999996,0.026116374768492101
0.65449720600000005,0.20257058241684017
0.63933898899999997,0.45881542760367522
0.61493305499999995,0.54203906064261653
0.585018696,0.49751101405631271
0.54830927600000001,0.49759503200753763
0.50311607899999999,0.47994319065690944
0.46467773699999998,0.29012976187331413
0.43922640800000001,0.083302147630913745
0.42599815000000002,0.0071551008068658538
0.42193719600000001,0
0.42595794300000001,0
0.44372964500000001,0
0.48293192899999998,0
0.54714325900000005,0
0.58509911100000001,0
0.57697720200000002,0
0.55522496099999996,0
0.55188774100000004,0
0.55096296899999997,0
0.54802782400000005,0
0.55313417200000004,0
0.57315749299999996,0
0.60685135300000004,0.00025719032230606912
0.65650757900000001,0.030702140586614166
0.68782919899999995,0.24125479526035987
0.68630131500000002,0.53116442276365583
0.67753608600000004,0.71799356327101926
0.65843753800000004,0.77273951353239367
0.62880463200000003,0.74275647855451066
0.587310522,0.58017146999862046
0.54919384000000004,0.33341845195640718
0.52438583100000002,0.088080531022802958
0.50870491699999998,0.0076360944053583965
0.50255317399999999,0
0.501387158,0
0.51449479300000001,0
0.54999799000000005,0
0.609826706,0
0.64850629199999998,0
0.63656467400000005,0
0.60291102100000005,0
0.57737927700000002,0
0.56451288600000005,0
0.56330666200000001,0
0.57858550099999995,0
0.60323268100000005,0
0.640866873,7.337812333981998e-05
0.68786940600000002,0.031924620121455589
0.70584214499999998,0.24591100407688823
0.69776044400000004,0.53822816780696214
0.68686421900000005,0.73080281537183489
0.67198745500000001,0.79787152077628187
0.64818463299999995,0.77079536015450578
0.61505367700000002,0.6316836463644061
0.57967110300000002,0.36381717400301139
0.55313417200000004,0.094156239635340075
0.536769732,0.0051786610547077793
0.52917051999999998,0
0.52635599700000002,0
0.53182421300000005,0
0.55023923399999997,0
0.58015359300000002,0
0.60962566799999995,0
0.61087210000000003,0
0.58598367600000001,0
0.56197981600000002,0
0.54557516800000005,0
0.54042861200000003,0
0.54802782400000005,0
0.57327811500000003,0
0.61227936199999999,0.00091172318249726299
0.65924168699999997,0.034570268358472787
0.68300430199999995,0.23814869929938517
0.67729484100000004,0.48921855233768069
0.66559446700000002,0.59455358217322485
0.65341160399999998,0.57247006906348996
0.63391098099999998,0.51066367577435923
0.60480077200000004,0.36316704383022053
0.57504724399999996,0.20050131933865717
0.55317437999999997,0.057703822413201093
0.53793574799999999,0.0038864723026935575
0.53065819599999997,0
0.52900968999999998,0
0.533995416,0
0.54822886100000001,0
0.571991476,0
0.59607575099999999,0
0.59764384199999998,0
0.58369185000000001,0
0.57484620600000003,0
0.56925736800000004,0
0.569458405,0
0.58357122800000005,0
0.60552450599999996,0
0.63415222500000001,8.0715935673802001e-06
0.67982791200000003,0.0076027073592387405
0.70125849399999995,0.057542023651236687
0.69382011200000004,0.10662171522830863
0.67942583700000003,0.15023216838224696
0.65662820200000005,0.18073178534844295
0.62096417500000001,0.21276353752997479
0.57524828100000003,0.19351498821547336
0.53467894299999996,0.098594148534932258
0.50790076799999995,0.01964332361806986
0.492340477,0.0019804755489417417
0.48466084999999998,0
0.48526396199999999,0
0.50014072600000004,0
0.53809657799999999,0
0.59494994199999995,0
0.63379035800000005,0
0.64653612599999999,0
0.64738048299999995,0
0.63994210100000004,0
0.63366973599999998,0
0.62940774399999999,0
0.62603031600000003,0
0.62900566899999999,0
0.64223392700000004,2.3114108852043298e-05
0.67444011100000001,0.0047989292664242051
0.69172932300000001,0.059627063025937711
0.68103413599999996,0.19745502654820452
0.660447911,0.40652287489616878
0.63270475699999995,0.56667136286656072
0.591894174,0.60363485871776168
0.54251939999999998,0.51945620940355364
0.49821076800000003,0.29744702833276093
0.46680873299999998,0.080254387277994221
0.448393712,0.0060874491122714621
0.43773873200000002,0
0.43480358699999999,0
0.44489566200000003,0
0.47842869199999999,0
0.53339230400000004,0
0.57054400699999996,0
0.57267500299999996,0
0.556913675,0
0.53238711800000005,0
0.51063487600000002,0
0.50182943999999996,0
0.51031321600000001,0
0.53041695099999997,0
0.55647139199999995,0.0013039292517486012
0.59901089600000001,0.028804215426429691
0.62944795099999995,0.185664996580579
0.625467412,0.41973203776918688
0.61075147799999996,0.58170874168259057
0.59129106200000003,0.63524285223700538
0.55924570799999995,0.62673355816390319
0.51706807099999996,0.48770659610626355
0.478790559,0.2635639460993654
0.45486711400000002,0.070535454841635176
0.44175947900000001,0.0076544389361933472
0.43613043299999998,0
0.438703711,0
0.45583209400000002,0
0.49688392100000001,0
0.56061276199999999,0
0.59808612400000005,0
0.58903944399999997,0
0.56101483699999999,0
0.53564392299999997,0
0.52237545699999999,0
0.517108279,0
0.52981383900000001,0
0.54939487799999998,0
0.57790197399999998,0.00057711894006768423
0.62418077299999997,0.015755383752909458
0.64882795199999999,0.18547714858482903
0.640625628,0.45062055878908563
0.62582927899999996,0.59844262271023552
0.60624824099999997,0.61921230052157117
0.57335853000000003,0.57761937886886028
0.52949217999999998,0.45028852278097303
0.48831973000000001,0.20649484445305386
0.46142093200000001,0.052377304439963475
0.44437296399999998,0.0047508665956366375
0.43588918799999998,0
0.43613043299999998,0
0.45020304799999999,0
0.48803827799999999,0
0.54859072799999997,0
0.587873427,0
0.58047525200000005,0
0.55337541700000004,0
0.53672952399999996,0
0.53379437900000004,0
0.53508101799999996,0
0.552330023,0
0.57685657999999995,0
0.60303164300000001,0.00036138725744861344
0.64693820099999999,0.0089825829686440792
0.67154517300000005,0.060543555786452111
0.66780587800000002,0.11214928925949726
0.65727152099999997,0.1234054933798255
0.64134936300000001,0.10349213826786517
0.610148366,0.080454342664095402
0.56869446300000004,0.061720540884822865
0.53025612200000005,0.025224463679296517
0.50283462700000003,0.0050718958852483476
0.48675163799999999,0.001403356608874057
0.47931325600000002,0
0.478710144,0
0.49189819499999998,0
0.52756222100000005,0
0.58562180900000005,0
0.625789072,0
0.64006272399999997,0
0.64661654099999999,0
0.65357243399999998,0
0.65851795300000004,0
0.66153351299999996,0
0.66286035899999995,0
0.66519239299999999,0
0.67488239299999997,0.00040431345960240816
0.70021310000000003,0.003892342552560752
0.713843432,0.027925512399435332
0.70166056899999996,0.070607732293125031
0.68465280799999995,0.1251955526987007
0.66458928100000003,0.13572384583549787
0.63596156199999998,0.13407834141960243
0.59728197500000002,0.11596678612625128
0.55984882000000002,0.074655636467166234
0.53250774000000001,0.022774368140979932
0.51328856899999997,0.00088163815192793509
0.50295524899999999,0
0.49973865099999998,0
0.50424188800000003,0
0.52108881799999995,0
0.54887218000000004,0
0.58079691200000005,0
0.61304330299999998,0
0.63350890599999998,0
0.63865546200000001,0
0.63467492299999995,0
0.63041293099999995,0
0.63061396800000002,0
0.63664508900000005,0
0.65566322200000005,9.282332602487229e-05
0.693619074,0.010531595152347683
0.71701982200000003,0.10793738497979165
0.71320011299999997,0.24651160401642469
0.70202243600000003,0.34159827825571298
0.68883438500000005,0.39282061103430832
0.66820795300000002,0.40396417973531018
0.63769048299999997,0.35683414489537674
0.60596678900000001,0.21999275024141335
0.58582284600000001,0.059823349505871863
0.57066462900000003,0.002807813889598213
0.56322624700000001,0
0.56169836399999995,0
0.56640263800000001,0
0.58272687099999998,0
0.60845965199999996,0
0.63881629200000001,0
0.661171646,0
0.66668006899999999,0
0.66217683199999999,0
0.65534156200000004,0
0.65071770299999998,0
0.65148164500000005,0
0.66551405299999999,0
0.69414177200000005,0.00013097995016157871
0.73712355799999996,0.013536796193729994
0.76514816500000005,0.11450692836240559
0.76366048799999997,0.24070959580394494
0.75582003099999995,0.35789776079318697
0.74034015500000006,0.43174183521621501
0.71239596299999997,0.39411316667693863
0.67468135600000001,0.30487509575845045
0.63909774399999997,0.21460789666012073
0.61445056499999995,0.068290084267436796
0.59993566799999998,0.0056270013883140931
0.59426641499999999,0
0.59438703699999995,0
0.607293635,0
0.63869567000000005,0
0.68437135599999999,0
0.72325198000000002,0
0.734148205,0
0.72872019600000004,0
0.71215471799999996,0
0.69719753900000003,0
0.69104579600000005,0
0.69084475899999997,0
0.694181979,0
0.71066704199999997,0
0.74504442900000001,0.0015523141992538876
0.76546982399999997,0.0079186001802166762
0.75706646300000002,0.017077290644876321
0.74391861999999997,0.027475337612745544
0.72401592199999998,0.043559088467600933
0.69221181300000001,0.10612861423946514
0.64806401000000002,0.18995101276485798
0.60451931999999997,0.17249619167539781
0.57062442199999996,0.053987954247272603
0.549555707,0.0021327351548718668
0.53640786500000004,0
0.53073861099999997,0
0.53656869399999996,0
0.55904467000000002,0
0.59402516999999999,0
0.62968919599999995,0
0.66318201899999996,0
0.68537654299999995,0
0.69554903300000004,0
0.69305616999999997,0
0.67142455099999998,0
0.64677737099999999,0
0.63813276500000005,0
0.64669695599999999,0
0.67190704000000001,0.0098792636358566738
0.679023763,0.1051259021840264
0.65558280700000005,0.2683038059765005
0.63415222500000001,0.42337049201499133
0.62068272300000005,0.51386626396752511
0.605001809,0.52622901018781632
0.58369185000000001,0.45585902301431364
0.55687346699999996,0.27823259984561111
0.53278919199999997,0.0828684829219756
0.516143299,0.0057271625266729388
0.50782035299999995,0
0.50468416999999999,0
0.50987093400000005,0
0.52527039499999995,0
0.549636122,0
0.57842467099999995,0
0.59346226499999999,0
0.58887861399999997,0
0.57307707799999996,0
0.56141691100000002,0
0.55401873700000004,0
0.55040006399999997,0
0.55972819699999998,0
0.58099794900000001,0.00039991077220201897
0.61505367700000002,0.010591765213486343
0.63330786900000002,0.11055661709240644
0.62739736999999995,0.32332969377841481
0.62192915400000004,0.51019955914423398
0.61372682999999995,0.59976783161775238
0.59700052299999995,0.61152740966419139
0.56969965,0.53593069876519273
0.54272043700000006,0.33594155872744663
0.52374251100000002,0.10060874491122697
0.51115757299999998,0.0078547612129110499
0.50548831999999999,0
0.50733786299999994,0
0.51944031199999996,0
0.54738450400000005,0
0.58538056400000005,0
0.61983836599999997,0
0.63744923799999997,0
0.62944795099999995,0
0.61191749399999995,0
0.59499014900000002,0
0.58357122800000005,0
0.58445579199999997,0
0.59909131100000002,0
0.62723654100000004,0.00091502519804755522
0.67162558800000005,0.019131878098391265
0.70218326600000003,0.19290228088558573
0.69651401199999996,0.45587920199823267
0.68312492499999999,0.6308988673352881
0.66587591999999995,0.68835357101975114
0.63962044100000004,0.65496065465026487
0.60283060600000005,0.52426174270107762
0.56998110199999996,0.30001452886842056
0.54919384000000004,0.095907408548844636
0.53576454500000004,0.010846387301475533
0.53021591400000001,0
0.531784005,0
0.54481122599999998,0
0.57396164199999999,0
0.61441035700000002,0
0.64910940500000003,0
0.65389409399999998,0
0.63069438300000003,0
0.60845965199999996,0
0.59068794999999996,0
0.58055566700000005,0
0.58300832300000005,0
0.59772425699999998,0
0.62241164400000004,1.90783120683532e-05
0.66237787000000004,0.0032455143953202328
0.68726629400000006,0.038212758401061413
0.676329862,0.084172412173724079
0.65932210199999997,0.13438286063146274
0.64130915499999996,0.15682482587371308
0.61400828299999999,0.18185997399479259
0.57914840599999995,0.16548527888089523
0.54452977400000002,0.091671656379053626
0.51747014599999996,0.022871961045021851
0.499577822,0.00053786164408087939
0.489646576,0
0.48454022800000002,0
0.48687226099999997,0
0.49800972999999998,0
0.51903823699999996,0
0.54308230499999999,0
0.56941819800000004,0
0.58972297100000004,0
0.59784488000000002,0
0.59889027399999994,0
0.592457079,0
0.58594346799999997,0
0.58718990000000004,0
0.59398496199999995,6.9709217172829e-06
0.61895380200000005,0.0095802477832469014
0.63274496400000002,0.080178807810954392
0.62052189300000005,0.15677786387477571
0.60162438200000001,0.18688527477172043
0.58256604099999998,0.17355100219840855
0.554058944,0.14053708383597302
0.52044549900000003,0.13849753889774266
0.48787744799999999,0.085498721753091186
0.46270757099999998,0.028200313471342942
0.44509669899999998,0.0012375220501260583
0.43512524600000002,0
0.43114470700000002,0
0.43351694699999999,0
0.44465441700000002,0
0.463793173,0
0.485907282,0
0.50685537400000003,0
0.52402396399999995,0
0.53572433799999997,0
0.54762574900000005,0
0.55627035499999999,0
0.55647139199999995,0
0.55751678699999996,0
0.56680471200000004,0.00017684127724896623
0.59744280500000002,0.00096638988438542601
0.61545575200000002,0.01038227067135117
0.60375537800000001,0.042668644940872004
0.58337019000000001,0.090207029037190786
0.56021068699999998,0.17295627250873905
0.53073861099999997,0.301788811890778
0.49660246899999999,0.30245178323515348
0.46166217700000001,0.21543083231337654
0.43613043299999998,0.079941062691333484
0.41859997599999998,0.0047255511430843947
0.40963370999999998,0
0.407784166,0
0.41747416700000001,0
0.44445337899999998,0
0.482730891,0
0.518917615,0
0.54565558300000006,0
0.56093442199999999,0
0.56688512700000004,0
0.55924570799999995,0
0.54087089399999999,0
0.53134172300000004,0
0.53721201399999996,0
0.554461019,0.00081706540338889559
0.58735073000000004,0.020067816061590697
0.61501346999999995,0.20320603696496317
0.60616782599999997,0.45513514782756731
0.587712597,0.6223312376541309
0.56941819800000004,0.71793412699111725
0.54071006399999999,0.71216734027784045
0.50500582999999999,0.58018541184205574
0.47103051699999998,0.30626340985203976
"""


if __name__ == "__main__":
    sys.exit(main())
