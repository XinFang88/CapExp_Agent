"""Replay IEEE 39-bus primary results. Pass the run folder, then optional scenario IDs."""
from pathlib import Path
import subprocess as sp, io, json, sys, tempfile
import numpy as np
import pandas as pd
if len(sys.argv)<2:
 raise SystemExit('Usage: python audit_primary.py RUN_FOLDER [PV30 PV40 PV50]')
root=Path(sys.argv[1])
source=Path(__file__).with_name('primary_replay.c')
with tempfile.TemporaryDirectory() as tmp:
 exe=Path(tmp)/'replay'
 sp.run(['cc','-O3',str(source),'-o',str(exe),'-lm'],check=True)
 for name in (sys.argv[2:] or ['PV30','PV40','PV50']):
  folder=root/name
  m=json.loads((folder/'result.json').read_text())
  params=m['primary']['settings']
  assert [params[k] for k in ('R','N','S','phi','tau','hz')]==[.5,.5,.2,.3,5,60]
  events=pd.read_csv(folder/'outages.csv')
  ip=events[['loss_mw','sg_mass_mw_s_hz','surviving_sg_mw','ibr_reserve_mw']].copy()
  ip.insert(2,'damping',params['d']*m['screen']['base_mw'])
  results=sp.run([str(exe)],input=ip.to_csv(index=False,header=False,sep=' '),text=True,capture_output=True,check=True)
  arr=np.loadtxt(io.StringIO(results.stdout))
  assert arr.shape==(len(events),4) and np.isfinite(arr).all()
  for col,a in zip(['rk_max_abs_rocof_hz_s','rk_nadir_hz','rk_60s_hz','rk_max_hz'],arr.T):
   events[col]=a
  tol=1e-5
  events['replay_pass']=(events.rk_max_abs_rocof_hz_s<=.5+tol)&(events.rk_nadir_hz>=59.5-tol)&(events.rk_max_hz<=60+tol)&(events.steady_hz>=59.8-tol)
  print(name,len(events),events.replay_pass.sum(),events.rk_max_abs_rocof_hz_s.max(),events.rk_nadir_hz.min(),events.steady_hz.min(),flush=True)
  events.to_csv(folder/'replay.csv',index=False,float_format='%.12g')
  assert events.replay_pass.all()
  assert (events.rk_nadir_hz>=events.nadir_lower_hz-tol).all()
  assert (events.rk_max_abs_rocof_hz_s<=events.rocof_bound_hz_s+tol).all()
  screen=m['screen']
  selected=events[(events.hour==screen['hour']) & (events.trip==screen['trip'])].iloc[0]
  assert abs(selected.rk_nadir_hz-screen['limited_nadir_60s_hz'])<tol
  assert abs(selected.rk_max_abs_rocof_hz_s-screen['max_sampled_limited_rocof_hz_s'])<tol
