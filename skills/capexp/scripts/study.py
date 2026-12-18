"""Run, independently audit and summarize a planning case."""
import time
from dataclasses import asdict, dataclass
import numpy as np
import pandas as pd
from scipy.optimize import linprog
from model import matrices, Scenario
import structured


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
            x,report=structured.solve(s,arrays,timeout)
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
