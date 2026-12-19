"""CapExp custom network adapter for ANDES 2.0.0. No executable user model files."""
import hashlib
import json
import math
import sys
from pathlib import Path
from dataclasses import replace
import numpy as np
import pandas as pd
from check_trace import score
from system_input import read_file, require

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
