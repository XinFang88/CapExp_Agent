"""Regression tests for the hourly frequency-constrained planning option."""
import os
for key in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS'):
    os.environ[key]='1'
from copy import deepcopy
from pathlib import Path
import unittest
import numpy as np
from system_input import validate,read_file
from network_lp import optimize_system
from primary import check_primary,primary_controls,primary_trace
from verify_system import single

ASSETS=Path(__file__).resolve().parents[1]/'assets'


class TestPrimary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.grid=validate(read_file(ASSETS/'CapExp_IEEE39_Template.xlsx')[0])
        cls.grid['Profiles']=cls.grid['Profiles'][:24]

    def solve(self,d):
        s=d['Scenarios'][0]
        summary,frames,*_=optimize_system(d,s,primary=True)
        audit,event=check_primary(d,s,frames,summary)
        return summary,frames,audit,event

    def test_hourly(self):
        d=self.grid
        summary,frames,audit,event=self.solve(d)
        base=optimize_system(d,d['Scenarios'][0])[0]
        self.assertGreater(summary['total_usd_year'],base['total_usd_year'])
        self.assertGreater(audit['outages_tested'],24)
        self.assertTrue(all(event['limited_checks'].values()))
        self.assertAlmostEqual(summary['solar_capacity_pct'],50)
        sg=[r['unit_id'] for r in d['Generators'] if r['kind']=='sync']
        events=frames['outages']
        dispatch=frames['dispatch']
        self.assertEqual(len(events),int((dispatch>1e-3).sum().sum()))
        for h,row in events.iterrows():
            self.assertAlmostEqual(row.loss_mw,dispatch.at[h,row.trip])
            survivors=frames['reserve'].loc[h].drop(row.trip)
            self.assertAlmostEqual(row.ibr_reserve_mw,survivors.drop(sg,errors='ignore').sum(),places=5)
            surv=frames['reserve'].loc[h,sg].drop(row.trip,errors='ignore').sum()
            self.assertAlmostEqual(surv,row.surviving_sg_mw,places=5)
            self.assertGreaterEqual(surv+row.ibr_reserve_mw+1e-5,row.loss_mw)
            self.assertLessEqual(row.rocof_bound_hz_s,.500001)
            self.assertGreaterEqual(row.nadir_lower_hz,59.499999)
            self.assertGreaterEqual(row.steady_hz,59.799999)
        self.assertAlmostEqual(frames['reserve'].loc[1,'gen_0'],0.,places=6)
        self.assertTrue((frames['soc']-frames['reserve'][frames['soc'].columns]/60
            >= .2*frames['assets'].loc[frames['soc'].columns,'energy_mwh']-1e-6).all().all())
        bad=frames['reserve']
        bad.iloc[0,0]=1.
        with self.assertRaisesRegex(RuntimeError,'envelope'):
            check_primary(d,d['Scenarios'][0],frames,summary)

    def test_machine_caps(self):
        d=single(2)
        d['Study'][0]['nominal_hz']=60
        d['Generators'][0].update(existing_mw=10,max_new_mw=0)
        d['Frequency']=deepcopy(self.grid['Frequency'])
        d['Generators']+=[dict(d['Generators'][0],unit_id='b',kind='ibr',existing_mw=0,
                              max_new_mw=100,annual_usd_mw=1,variable_usd_mwh=1000)]
        d['Frequency'][0].update(ibr_m_s=60,ibr_inverse_droop=150)
        d=validate(d)
        sm,fr,_,ev=self.solve(d)
        self.assertAlmostEqual(sm['new_generation_mw'],20.)
        self.assertAlmostEqual(ev['limited_steady_hz'],60-10/(30/60+10/.2),places=5)
        self.assertAlmostEqual(fr['virtual_m_s'].at[1,'b'],60)
        d['Frequency'][0]['rocof_limit_hz_s']=.25
        self.assertAlmostEqual(self.solve(d)[0]['new_generation_mw'],40)
        d['Frequency'][0].update(rocof_limit_hz_s=.5,steady_limit_hz=.10)
        self.assertAlmostEqual(self.solve(d)[0]['new_generation_mw'],40)
        d['Frequency'][0]['ibr_inverse_droop']=0.
        with self.assertRaisesRegex(RuntimeError,'infeasible'):
            self.solve(d)

    def test_unit_limits_and_reallocation(self):
        d=single()
        d['Study'][0]['nominal_hz']=60
        d['Generators'][0].update(existing_mw=10,max_new_mw=0)
        d['Frequency']=deepcopy(self.grid['Frequency'])
        d['Frequency'][0].update(ibr_m_s=60,ibr_inverse_droop=150)
        for name in ['b','c']:
            d['Generators'].append(dict(d['Generators'][0],unit_id=name,kind='ibr',
                existing_mw=20,annual_usd_mw=1,variable_usd_mwh=1000))
        d['Generators'][1].update(ibr_m_max_s=12,ibr_inverse_droop_max=600)
        d=validate(d)
        sm,fr,audit,_=self.solve(d)
        self.assertEqual(sm['ibr_limits_incomplete'],0)
        self.assertEqual(fr['inverter_limits'].at['b','ibr_inverse_droop_max'],150)
        self.assertAlmostEqual(fr['controller_check'].at[1,'minimum_surviving_ibr_mw'],10)
        np.testing.assert_allclose(fr['minimum_ibr_reserve'].loc[1], [2,8],atol=1e-6)
        self.assertAlmostEqual(audit['controller_sensitivity']['max_m_s'],48,places=5)
        d['Generators'][1]['ibr_m_max_s']=0.
        self.assertAlmostEqual(self.solve(d)[1]['reserve'].at[1,'b'],0.)
        d['Generators'][0]['ibr_m_max_s']=4.
        with self.assertRaisesRegex(ValueError,'requires an inverter'): validate(d)

    def test_storage_bounds(self):
        d=deepcopy(self.grid)
        self.assertIsNone(d['Scenarios'][0]['storage_max_mw'])
        self.assertTrue(all(r['max_new_mw'] is None for r in d['Storage']))
        d['Scenarios'][0]['storage_min_mw']=2900
        sm,_,_,_=self.solve(d)
        self.assertGreaterEqual(sm['storage_mw'],2899.9999)
        d['Storage'][0]['max_new_mw']=300.
        d['Storage'][1]['ibr_inverse_droop_max']=0.
        sm,fr,_,_=self.solve(d)
        self.assertLessEqual(fr['assets'].at['Storage_1','capacity_mw'],300.00001)
        np.testing.assert_allclose(fr['reserve']['Storage_2'],0.,atol=1e-6)
        d['Scenarios'][0].update(storage_min_mw=600.,storage_max_mw=2600.)
        self.assertLessEqual(self.solve(d)[0]['storage_mw'],2600.00001)

    def test_nadir_changes_build(self):
        d=single()
        d['Study'][0]['nominal_hz']=60
        d['Buses'][0]['load_mw']=16
        g=d['Generators'][0]
        g.update(existing_mw=10,max_new_mw=0)
        d['Generators']+=[dict(g,unit_id='b'),dict(g,unit_id='c',kind='ibr',existing_mw=0,
                            max_new_mw=20,annual_usd_mw=1,variable_usd_mwh=1000)]
        d['Frequency']=deepcopy(self.grid['Frequency'])
        d['Frequency'][0].update(sg_m_s=30,sg_inverse_droop=40,turbine_fraction=.2)
        d=validate(d)
        a,_,audit,_=self.solve(d)
        self.assertGreaterEqual(audit['lowest_nadir_bound_hz'],59.5-1e-6)
        d['Frequency'][0]['nadir_drop_limit_hz']=.35
        b,_,audit,_=self.solve(d)
        self.assertGreaterEqual(audit['lowest_nadir_bound_hz'],59.65-1e-6)
        self.assertGreater(b['new_generation_mw'],a['new_generation_mw'])

    def test_lossy_and_cyclic(self):
        d=validate(read_file(ASSETS/'CapExp_System_Example.json')[0])
        _,fr,audit,_=self.solve(d)
        self.assertEqual(audit['failed_outages'],0)
        for row in d['Storage']:
            unit=row['unit_id']
            self.assertAlmostEqual(fr['soc'].iloc[-1][unit],row['start_soc']*fr['assets'].loc[unit,'energy_mwh'])
            self.assertLess((fr['reserve'][unit]/(60*row['discharge_eff'])-
                (fr['soc'][unit]-row['soc_floor']*fr['assets'].loc[unit,'energy_mwh'])).max(),1e-5)

    def test_limits_and_inertia_cannot_be_double_counted(self):
        c=primary_controls(self.grid)
        trace,low=primary_trace(c,1200.,400.,150.,300.,1040.)
        self.assertLessEqual(trace.ibr_response_mw.max(),1040.000001)
        self.assertLessEqual(trace.governor_response_mw.max(),300.000001)
        self.assertGreater(low,59.5)
        total=trace[['ibr_response_mw','governor_response_mw','load_relief_mw','sg_inertial_mw']].sum(axis=1)
        np.testing.assert_allclose(total,1200,atol=1e-5)
        with self.assertRaisesRegex(ValueError,'Frequency'):
            primary_controls(dict(self.grid,Frequency=[]))

    def test_solar_energy_structured(self):
        d=validate(read_file(ASSETS/'IEEE39_SolarE50_Open.xlsx')[0])
        # A sunny 337-hour window exercises the reduced solver above its 336-hour cutoff.
        d['Profiles']=[dict(r,hour=h) for h,r in enumerate(d['Profiles'][3394:3731],1)]
        target=validate(d)['Scenarios'][0]
        with np.errstate(invalid='raise'):
            a,fr,checks,solver,_=optimize_system(d,target,primary=True)
        b=optimize_system(d,target,primary=True,direct=True)[0]
        self.assertIn('certificate',solver)
        self.assertEqual(a['solar_sites_without_max'],4)
        self.assertAlmostEqual(a['solar_energy_pct'],50)
        self.assertLessEqual(solver['lower_bound_usd_year'],b['total_usd_year']+.1)
        self.assertGreaterEqual(a['total_usd_year']+.1,b['total_usd_year'])
        self.assertLessEqual(solver['relative_cost_gap'],solver['requested_gap'])
        self.assertLess(max(checks.values()),1e-4)
        self.assertEqual(check_primary(d,target,fr,a)[0]['failed_outages'],0)
        solar=[r['unit_id'] for r in d['Generators'] if r['technology']=='solar']
        night=[r['hour'] for r in d['Profiles'] if not r['pv']]
        self.assertTrue(night)
        for table in ('dispatch','reserve'):
            np.testing.assert_allclose(fr[table].loc[night,solar],0,atol=1e-6)

    def test_structured(self):
        d=dict(self.grid,Profiles=validate(read_file(ASSETS/'CapExp_IEEE39_Template.xlsx')[0])['Profiles'][:337])
        target=d['Scenarios'][2]
        a,fr,checks,solver,_=optimize_system(d,target,primary=True)
        b=optimize_system(d,target,primary=True,direct=True)[0]
        self.assertLessEqual(solver['lower_bound_usd_year'],b['total_usd_year']+.1)
        self.assertGreaterEqual(a['total_usd_year']+.1,b['total_usd_year'])
        self.assertLess(solver['relative_cost_gap'],1e-6)
        self.assertLess(max(checks.values()),1e-4)
        self.assertEqual(check_primary(d,target,fr,a)[0]['failed_outages'],0)


if __name__=='__main__':
    unittest.main(verbosity=2)
