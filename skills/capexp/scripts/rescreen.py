"""Recheck saved schedules and apply new frequency assumptions, without reoptimizing."""
import argparse
from pathlib import Path
import json
import numpy as np
import pandas as pd
from model import Scenario,read_case,matrices
from study import audit
from frequency import Controls,evaluate
from plan import encode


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


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('run',type=Path)
    p.add_argument('--controls',default='{}',help='JSON object with control assumptions')
    p.add_argument('--wind')
    p.add_argument('--out',type=Path,required=True)
    args=p.parse_args()
    result=reload_result(args.run,args.wind)
    summary,trace,frame=evaluate(result,Controls(**json.loads(args.controls)))
    args.out.mkdir(parents=True,exist_ok=False)
    trace.to_csv(args.out/'frequency.csv',index=False)
    frame.to_csv(args.out/'response.csv')
    (args.out/'screen.json').write_text(encode(dict(scenario=result.settings.name,
                schedule_checks=result.checks,screen=summary)))
    print(encode(summary))
