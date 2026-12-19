"""Small reproducibility and safety checks. Run with python3 verify.py."""
import os
for var in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS'):
    os.environ[var]='1'
import unittest
import numpy as np
import pandas as pd
from dataclasses import replace
from model import Scenario,read_case,validate,assets,matrices
from study import optimize,audit
from frequency import evaluate,Controls,peak_drop
from check_trace import score


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.grid=read_case()
        cls.s=Scenario(hours=48,storage_max_mw=2600,storage_site_limits='notebook')
        cls.base=optimize(cls.grid,cls.s)

    def test_dual_search_window(self):
        from scipy import sparse
        from structured import certificate
        # A nearly tight lower bound is essential to certify this solution.
        args=(-sparse.eye(2,format='csr'),np.zeros(2),np.empty((0,2)),
              np.empty(0),np.array([.0005,0.]),0.)
        cost=np.array([.0001,1.])
        self.assertIsNone(certificate(cost,*args))
        result=certificate(cost,*args,window=1e-3)
        self.assertAlmostEqual(result['absolute_gap_usd'],.05)
        self.assertIsNone(certificate(np.ones(2),*args,window=1e-3))

    def test_storage_optimization(self):
        s=Scenario(hours=24,storage_min_mw=2800)
        tech=assets(s)
        self.assertTrue(np.isposinf(tech.upper.to_numpy()[-3:]).all())
        self.assertGreaterEqual(optimize(self.grid,s).summary['battery_mw'],2799.9999)
        with self.assertRaisesRegex(ValueError,'Battery limits'):
            validate(replace(s,storage_site_limits='notebook'),self.grid)
        validate(replace(s,storage_max_mw=4000),self.grid)

    def test_source(self):
        self.assertEqual(self.grid.incidence.shape,(46,39))
        self.assertAlmostEqual(self.grid.demand.sum(),5856.4)
        self.assertAlmostEqual(self.grid.load.sum()*5856.4,27434756.609268222,places=5)
        self.assertEqual(assets(self.s).bus.tolist()[-3:],[38,32,34])
        self.assertEqual(assets(replace(self.s,layout='table1')).bus.tolist()[-3:],[38,30,32])

    def test_reconcile(self):
        ss=self.base.summary
        self.assertAlmostEqual(ss['solar_capacity_pct'],50)
        self.assertLess(ss['solar_energy_pct'],25)
        self.assertAlmostEqual(ss['gross_cost_usd_year']-ss['notebook_style_objective_usd_year'],23515200.)
        self.assertAlmostEqual(ss['gross_cost_usd_year'],2863458442.74,delta=.05)
        self.assertLess(max(self.base.checks.values()),.0001)

    def test_cross_solve(self):
        for obj in [{},dict(basis='energy',target_pct=20,relation='at_least'),
                    dict(minimums='flexible',storage_max_mw=0,storage_min_mw=0),
                    dict(layout='table1',terminal='restore',minimums='flexible',target_pct=30)]:
            setting=replace(self.s,**obj)
            x=optimize(self.grid,setting,'highs')
            y=optimize(self.grid,setting,'structured')
            self.assertLess(abs(x.summary['gross_cost_usd_year']-y.summary['gross_cost_usd_year']),4.)

    def test_wind_component_targets(self):
        tmp=replace(self.grid,wind=np.full(8760,.4))
        sc=replace(self.s,wind_max_mw=2000,wind_annual_cost=150000,wind_pct=15,
                   solar_pct=30,target_pct=None,resource='renewable')
        x=optimize(tmp,sc)
        self.assertAlmostEqual(x.summary['wind_capacity_pct'],15)
        self.assertAlmostEqual(x.summary['solar_capacity_pct'],30)
        self.assertAlmostEqual(x.summary['renewable_capacity_pct'],45)

    def test_guardrails(self):
        for obj in [dict(target_pct=99),dict(wind_max_mw=100),dict(hours=0),dict(storage_hours=6),
                    dict(load_multiplier=4),dict(name='../a'),dict(basis='other')]:
            with self.assertRaises(ValueError): validate(replace(self.s,**obj),self.grid)
        arr=matrices(self.grid,self.s)
        with self.assertRaises(RuntimeError):
            audit(self.grid,self.s,arr,np.zeros_like(arr[0]),dict(objective_usd=0))

    def test_analytic_response(self):
        from scipy.signal import step
        for m,r,d,fast,T in [(5,20,1,3,5),(20,6,1,5,1),(3,5,2,5,4),(5,10,1,2,10)]:
            _,y=step(([T,1],[m*T,m+T*(d+fast),d+r]),T=np.linspace(0,100,20001))
            self.assertAlmostEqual(peak_drop(m,r,fast,d,T,1),y.max(),delta=.00001)

    def test_contingency(self):
        res,trace,alloc=evaluate(self.base,Controls(nadir_drop_limit_hz=.205))
        self.assertAlmostEqual(alloc.virtual_m_system_s.sum(),res['required_virtual_m_s'])
        self.assertAlmostEqual(alloc.virtual_inverse_droop_system.sum(),res['required_virtual_inverse_droop'])
        self.assertAlmostEqual(res['ideal_nadir_hz'],59.795,places=5)
        self.assertTrue(all(res['ideal_checks'].values()))
        self.assertTrue(len(res['units_short_of_headroom'])>0)
        self.assertLessEqual(trace.limited_hz.min(),trace.ideal_hz.min())

    def test_trace(self):
        t=np.arange(0,15,.05)
        sample=pd.DataFrame(dict(seconds=t,hz=60-np.clip(t-3,0,1)*.15,drift=60-.03*t))
        check=score(sample,3)
        self.assertAlmostEqual(check['hz']['worst_signed_rocof_hz_s'],-.15)
        self.assertTrue(check['hz']['passes']['qss'])
        self.assertIsNone(check['drift']['passes']['qss'])
        with self.assertRaises(ValueError): score(sample.iloc[::-1],3)

if __name__=='__main__': unittest.main(verbosity=2)
