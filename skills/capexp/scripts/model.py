"""Continuous expansion LP for the supplied IEEE 39-bus case. MW, MWh, dollars."""
from dataclasses import dataclass, asdict, replace
from pathlib import Path
import hashlib, time
import numpy as np
import pandas as pd
import json, re
from scipy import sparse as sp
from scipy.optimize import linprog

ROOT = Path(__file__).resolve().parent.parent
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

def read_case(folder=ROOT/'assets', wind=None):
    folder = Path(folder)
    network = json.loads((folder/'case.json').read_text())
    lines = np.array(network['lines'],float)
    demand = np.array(network['demand'],float)
    u,v=lines[:,:2].astype(int).T-1
    a=np.eye(39)[u]-np.eye(39)[v]
    b=a/lines[:,2,None]
    ptdf=np.zeros_like(a)
    ptdf[:,:-1]=np.linalg.solve((a.T@b)[:-1,:-1],b[:,:-1].T).T
    profiles=np.loadtxt(folder/'profiles.csv',delimiter=',',skiprows=1)
    if (profiles.shape!=(8760,2) or not np.isfinite(profiles).all()
            or profiles.min()<0 or profiles.max()>1):
        raise ValueError("Invalid hourly profiles")
    hashes=network['sha256']
    for name in ('case.json','profiles.csv'):
        hashes[name]=hashlib.sha256((folder/name).read_bytes()).hexdigest()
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
