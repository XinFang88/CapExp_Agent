"""Replay IEEE 39-bus primary results. Pass the run folder, then optional scenario IDs."""
from pathlib import Path
import subprocess as sp, io, json, sys, tempfile
import numpy as np
import pandas as pd
from scipy.integrate import solve_ivp

def radau_event(L,A,D,U,Q):
 # Implicit integration for small surviving inertia or very low dispatch.
 K=D+.6*U
 def rhs(t,y):
  z,u=y
  delta=L-K*z-u
  v=(delta-Q*z/.2)/(A+Q/.5)
  gain=v/.5+z/.2
  if A>1e-10:
   if gain>1: v=(delta-Q)/A
   elif gain<0: v=delta/A
  return v,(1.4*U*z-u)/5
 def stationary(t,y):return rhs(t,y)[0]
 sol=solve_ivp(rhs,(0.,60.),[0.,0.],method='Radau',rtol=1e-9,atol=[1e-12,1e-10],
               max_step=1.,events=stationary)
 if not sol.success:raise RuntimeError(sol.message)
 slopes=[abs(rhs(t,y)[0]) for t,y in zip(sol.t,sol.y.T)]
 drops=np.r_[sol.y[0],[y[0] for y in sol.y_events[0]]]
 return max(slopes),60-max(drops),60-sol.y[0,-1],60-min(drops)

if len(sys.argv)<2:
 raise SystemExit('Usage: python audit_primary.py RUN_FOLDER [SolarE50 or PV30 PV40 PV50]')
root=Path(sys.argv[1])
source=Path(__file__).with_name('primary_replay.c')
with tempfile.TemporaryDirectory() as tmp:
 exe=Path(tmp)/'replay'
 sp.run(['cc','-O3',str(source),'-o',str(exe),'-lm'],check=True)
 for name in (sys.argv[2:] or (['SolarE50'] if (root/'SolarE50').is_dir() else ['PV30','PV40','PV50'])):
  folder=root/name
  m=json.loads((folder/'result.json').read_text())
  params=m['primary']['settings']
  assert [params[k] for k in ('R','N','S','phi','tau','hz')]==[.5,.5,.2,.3,5,60]
  events=pd.read_csv(folder/'outages.csv')
  ip=events[['loss_mw','sg_mass_mw_s_hz','surviving_sg_mw','ibr_reserve_mw']].copy()
  ip.insert(2,'damping',params['d']*m['screen']['base_mw'])
  stiff=((ip.damping+.6*ip.surviving_sg_mw)>50*ip.sg_mass_mw_s_hz).to_numpy()
  # With L <= Q and R*A/S <= K the upper limiter cannot bind:
  # its unsaturated input is (L-u+(R*A/S-K)*z)/(R*A+Q).
  # Use the full virtual mass for this smooth regime only.
  K=ip.damping+.6*ip.surviving_sg_mw
  smooth=(ip.loss_mw<=ip.ibr_reserve_mw)&(2.5*ip.sg_mass_mw_s_hz<=K)
  stiff &= ~(smooth & ((K+5*ip.ibr_reserve_mw)<30*(ip.sg_mass_mw_s_hz+2*ip.ibr_reserve_mw))).to_numpy()
  print('RK4',sum(~stiff),'Radau',sum(stiff),flush=True)
  arr=np.zeros((len(events),4))
  if (~stiff).any():
   results=sp.run([str(exe)],input=ip[~stiff].to_csv(index=False,header=False,sep=' '),text=True,capture_output=True,check=True)
   arr[~stiff]=np.loadtxt(io.StringIO(results.stdout),ndmin=2)
  for i in np.flatnonzero(stiff):arr[i]=radau_event(*ip.iloc[i])
  events['replay_method']=np.where(stiff,'Radau','RK4_20ms')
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
