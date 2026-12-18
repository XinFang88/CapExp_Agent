"""Score a measured or simulated frequency trace. All inputs in seconds and Hz."""
import argparse
import hashlib
import json
from pathlib import Path
import numpy as np
import pandas as pd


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


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('trace',type=Path)
    p.add_argument('--event',type=float,required=True)
    for name,val in dict(nominal=60.,window=.5,tail=5.,rocof=.5,nadir=59.5,steady=.2,settle=.02).items():
        p.add_argument('--'+name,type=float,default=val)
    args=vars(p.parse_args())
    path=args.pop('trace')
    print(json.dumps(dict(sha256=hashlib.sha256(path.read_bytes()).hexdigest(),settings=args,
                          traces=score(pd.read_csv(path),**args)),indent=2,allow_nan=False))
