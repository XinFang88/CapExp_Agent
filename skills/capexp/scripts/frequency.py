"""Illustrative aggregate contingency screen. No bus-level dynamic certification."""
from dataclasses import dataclass, asdict
import numpy as np
import pandas as pd
from scipy.integrate import solve_ivp
from scipy.optimize import brentq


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
        from response_limits import battery_envelope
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
