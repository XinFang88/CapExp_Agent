"""Validate and execute user-supplied systems with no benchmark defaults."""
import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import scipy
from frequency import Controls,evaluate
from system_input import read_file,validate,require
from network_lp import optimize_system
from primary import primary_controls,check_primary,inverter_limits
from tds_report import write_dynamic_report
from topology import layout,write_topology_scenario,write_topology_report
from dynamics import dynamics_template,dynamics_config,event_controls,run_dynamics


def encode(o):
    return json.dumps(o,default=lambda v:v.item(),allow_nan=False,indent=2)


def execute(path,out,validate_only=False,override=None,timeout=1800,gap=1e-4,andes_path=None,template=None,primary=False):
    raw,sha=read_file(path)
    require(isinstance(raw,dict),'Supply a system object with named tables')
    if override:
        # Explicit, whole-table replacement for a chat request, never a hidden merge.
        patch,_=read_file(override)
        require(isinstance(patch,dict) and set(patch)<=set(['Scenarios','Frequency']),
                'Custom --config must hold Scenarios and/or Frequency replacements')
        raw.update(patch)
    data=validate(raw)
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
