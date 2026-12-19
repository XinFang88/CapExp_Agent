"""Command-line adapter for a list of verified planning runs and operating screens."""
import os
for var in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS','VECLIB_MAXIMUM_THREADS'):
    os.environ[var]='1'
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import scipy
from model import Scenario, read_case, validate
from study import optimize
from frequency import evaluate, Controls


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


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',help='Path to JSON list, or provide the list via stdin')
    parser.add_argument('--out',help='New output directory')
    parser.add_argument('--system',help='Custom .xlsx or .json system. Omitting this uses the IEEE 39-bus benchmark.')
    parser.add_argument('--primary-response',action='store_true',
                        help='Co-optimize upward reserve and aggregate frequency limits in every hour of a --system study')
    parser.add_argument('--validate',action='store_true',help='Check a user system without solving')
    parser.add_argument('--wind',help='CSV with one wind_cf value per hour, 8760 rows')
    parser.add_argument('--engine',choices=['auto','highs','structured'],default='auto')
    parser.add_argument('--timeout',type=int,default=1800)
    parser.add_argument('--gap',type=float,help='Maximum relative cost gap for exclusive storage modes or the structured primary-response LP. Default 0.0001.')
    parser.add_argument('--andes',help='ANDES parameters JSON. Auto-detects <system stem>.andes.json. Use off to skip.')
    parser.add_argument('--andes-template',help='Write a new editable ANDES parameter JSON for --system, then exit.')
    args=parser.parse_args()
    try:
        if args.timeout<=0: raise ValueError('Timeout must be positive')
        if args.primary_response and not args.system:
            raise ValueError('Use --primary-response with --system and an Excel or JSON grid.')
        if (args.andes or args.andes_template) and not args.system:
            raise ValueError('ANDES requires a custom --system')
        if not args.out and not args.validate and not args.andes_template: raise ValueError('Supply --out with a new folder')
        if args.system:
            if args.wind or args.engine=='structured':
                raise ValueError('Use the system Profiles table for wind and the auto or highs engine.')
            from custom import execute
            gap=1e-4 if args.gap is None else args.gap
            if not 0<=gap<1: raise ValueError('Cost gap must be a fraction from 0 to below 1')
            return execute(args.system,args.out,args.validate,args.config,args.timeout,gap,args.andes,args.andes_template,args.primary_response)
        if args.gap is not None: raise ValueError('Use --gap with --system')
        if args.validate: raise ValueError('Use --validate with --system')
        cfg=json.loads(Path(args.config).read_text() if args.config else sys.stdin.read())
        return experiment(cfg,args.out,args.wind,args.engine,args.timeout)
    except (OSError,ValueError,TypeError,KeyError) as exc:
        print(f'Request failed. {exc}',file=sys.stderr)
        return 2

if __name__=='__main__': sys.exit(main())
