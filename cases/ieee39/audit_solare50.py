"""Reconcile dispatched solar energy, consumption, DC power flows, storage and costs."""
from pathlib import Path
import sys, json
import numpy as np
import pandas as pd
root=Path(sys.argv[1]) if len(sys.argv)>1 else Path('plan')
d=json.loads((root/'system.json').read_text())
case=root/'SolarE50'
r=json.loads((case/'result.json').read_text())
assert r['scenario']==dict(name='SolarE50',load_factor=1,basis='energy',relation='exact',solar=.5,wind=None,renewable=None,storage_min_mw=600,storage_max_mw=None,trip=None)
assert not any(x['max_new_mw'] is not None for x in d['Storage'])
s=r['summary']
assert s['hours']==8760 and s['hour_weight']==1 and r['primary']['failed_outages']==0
assert r['solver']['relative_cost_gap']<=r['solver']['requested_gap']
def frame(n):
 a=pd.read_csv(case/(n+'.csv'),index_col=0)
 if n not in ('assets','lines'):
  assert np.array_equal(a.index,np.arange(1,8761))
 return a
assets,lines,dispatch,charging,discharging,soc,hourly,flows,loads=[frame(n) for n in ('assets','lines','dispatch','charge','discharge','soc','hourly','flows','loads')]
sg=assets.query("kind=='sync'").index
pv=assets.query("carrier=='solar'").index
bess=assets.query("carrier=='battery'").index
sites=[v for v in d['Generators'] if v['technology']=='solar']
assert {str(v['bus_id']) for v in sites}=={'30','32','34','37'}
assert all(v['max_new_mw'] is None and v['min_new_mw']==100 for v in sites)
assert s['solar_sites_without_max']==4
assert (assets.loc[pv,'new_mw']>=100-1e-6).all()
assert abs(assets.loc[pv,'capacity_mw'].sum()-s['solar_mw'])<1e-5
assert (assets.loc[bess,'energy_mwh']-4*assets.loc[bess,'capacity_mw']).abs().max()<1e-5
prof=pd.DataFrame(d['Profiles']).set_index('hour')
reserve=frame('reserve')
available=np.outer(prof.pv,assets.loc[pv,'capacity_mw'])
combined=(dispatch[pv]+reserve[pv]).to_numpy()
assert (combined-available).max()<1e-5
assert np.abs(combined[prof.pv.to_numpy()==0]).max()<1e-5
assert reserve.min().min()>-1e-5
assert (dispatch[bess]+reserve[bess]-assets.loc[bess,'capacity_mw']).max().max()<1e-5
assert (soc-.2*assets.loc[bess,'energy_mwh']).min().min()>-1e-5
assert (soc-assets.loc[bess,'energy_mwh']).max().max()<1e-5
bus=pd.DataFrame(d['Buses']).set_index('bus_id')
demand=prof.load*bus.load_mw.sum()
assert np.max(np.abs(loads.sum(axis=1)-demand))<1e-5
gen=dispatch.loc[:,pv].sum(axis=1)
potential=prof.pv*assets.loc[pv,'capacity_mw'].sum()
spill=potential-gen
assert spill.min()>-1e-5
sgout=dispatch.loc[:,sg].sum(axis=1)
net=discharging-charging
assert (net-dispatch[bess]).abs().max().max()<1e-5
change=soc.diff()
change.iloc[0]=soc.iloc[0]-pd.Series({b['unit_id']:b['start_mwh'] for b in d['Storage']})
assert (change+net).abs().max().max()<1e-5
assert abs(gen.sum()-.5*demand.sum())<.001
balance=gen+sgout+net.sum(axis=1)-demand
assert balance.abs().max()<1e-5
busbal=-loads.copy()
for g in assets.index: busbal[str(assets.loc[g,'bus'])]+=dispatch[g]
for i,v in lines.iterrows():
 busbal[str(int(v.from_bus))]-=flows[i]
 busbal[str(int(v.to_bus))]+=flows[i]
assert busbal.abs().max().max()<1e-5
assert (flows.abs().max()-lines.capacity_mw).max()<1e-5
assert abs(s['total_usd_year']-assets.annual_investment_usd.sum()-assets.annual_operation_usd.sum()-lines.annual_investment_usd.sum())<.1
monthly=pd.DataFrame(dict(load_mwh=demand,solar_mwh=gen,solar_available_mwh=potential,curtailed_mwh=spill,synchronous_mwh=sgout,battery_charge_mwh=charging.sum(axis=1),battery_discharge_mwh=discharging.sum(axis=1)))
monthly=monthly.groupby(pd.date_range('2030-01-01',freq='h',periods=8760).month).sum()
monthly.index.name='month'
monthly['solar_share_pct']=100*monthly.solar_mwh/monthly.load_mwh
monthly['curtailment_pct']=100*monthly.curtailed_mwh/monthly.solar_available_mwh
monthly.to_csv(case/'monthly_energy.csv',float_format='%.12g')
metrics=dict(demand_mwh=demand.sum(),solar_mwh=gen.sum(),solar_share_pct=gen.sum()*100/demand.sum(),solar_potential_mwh=potential.sum(),curtailed_mwh=spill.sum(),
 curtailment_pct=100*spill.sum()/potential.sum(),synchronous_mwh=sgout.sum(),net_storage_increase_mwh=soc.iloc[-1].sum()-1200,charge_mwh=charging.sum().sum(),discharge_mwh=discharging.sum().sum(),
 max_nodal_mismatch_mw=busbal.abs().max().max(),max_system_mismatch_mw=balance.abs().max(),hours_solar_above_load=int((gen>demand+1e-3).sum()),hours_no_sync_over_1kw=int((dispatch[sg].max(axis=1)<=.001).sum()),
 peak_solar_mw=gen.max(),peak_solar_hour=int(gen.idxmax()),solar_full_load_hours=prof.pv.sum(),peak_demand_hour=int(demand.idxmax()),max_surplus_mw=(gen-demand).max())
(case/'energy_audit.json').write_text(json.dumps(metrics,indent=2)+'\n')
print(json.dumps(metrics,indent=2))

# Check every reported outage against the actual dispatch and surviving resources.
events=pd.read_csv(case/'outages.csv').set_index(['hour','trip']).sort_index()
losses=dispatch.rename_axis(columns='trip').stack()
losses=losses[losses>0.001].sort_index()
assert events.index.equals(losses.index)
np.testing.assert_allclose(events.loss_mw,losses,atol=1e-6)
for trip in dispatch:
 group=events.xs(trip,level='trip') if trip in events.index.levels[1] else None
 if group is None: continue
 for col,table,units,factor in [('surviving_sg_mw',reserve,sg,1),
         ('ibr_reserve_mw',reserve,pv.union(bess),1),('sg_mass_mw_s_hz',dispatch,sg,8/60)]:
  expected=table.loc[group.index,units.drop(trip,errors='ignore')].sum(axis=1)*factor
  np.testing.assert_allclose(group[col],expected,atol=1e-5)
assert events.passed.all()
print('Verified all individual losses and surviving support',len(events))
