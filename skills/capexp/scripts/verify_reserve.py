"""Regression tests for the IEEE 39-bus diagnostic and optional reserve design."""
import os
for name in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS'):
    os.environ[name]='1'

from dataclasses import replace
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from model import read_case,Scenario,matrices
from study import optimize
from response_limits import scan,battery_envelope
from frequency import evaluate,Controls
from investigate import investigate
from plan import run


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case=read_case()
        cls.s=Scenario(hours=48)
        cls.baseline=optimize(cls.case,cls.s)
        cls.alt=replace(cls.s,peak_reserve='battery')
        cls.design=optimize(cls.case,cls.alt)

    def test_portfolio(self):
        a=self.design
        b=optimize(self.case,self.alt,'structured')
        self.assertAlmostEqual(a.summary['gross_cost_usd_year'],b.summary['gross_cost_usd_year'],delta=4.)
        self.assertGreaterEqual(a.summary['gross_cost_usd_year'],self.baseline.summary['gross_cost_usd_year']-.01)
        self.assertLess(a.checks['peak_reserve_gap_mw'],1e-5)
        j=int(a.load.argmax())
        self.assertGreaterEqual(battery_envelope(a)[j].sum()+1e-5,max(a.generation[j,4:9]))
        self.assertTrue(scan(self.baseline).failed_events.max()>0)

    def test_each_trip(self):
        r=self.baseline
        table=scan(r)
        b=battery_envelope(r)
        for j,row in enumerate(table.itertuples()):
            online=[i for i in range(4,9) if r.generation[j,i]>1e-3]
            self.assertEqual(row.events_tested,len(online))
            margins=[]
            for trip in online:
                other=sum(r.available[j,i]-r.generation[j,i] for i in online if i!=trip)
                pv=sum(r.available[j,:4]-r.generation[j,:4])
                margins.append(other+pv+sum(b[j])-r.generation[j,trip])
            if margins:
                self.assertAlmostEqual(min(margins),row.margin_mw,delta=1e-5)
                self.assertEqual(sum(m < -1e-4 for m in margins),row.failed_events)

    def test_energy_and_offline(self):
        r=self.baseline
        gen=r.generation.copy()
        soc=r.soc.copy()
        gen[1,4:9]=0.
        floor=r.units.capacity_mw.values[-3:]*.8
        soc[1]=floor+.25
        soc[0]=floor+30.25
        gen[1,-3:]=30.
        fake=replace(r,generation=gen,soc=soc)
        np.testing.assert_allclose(battery_envelope(fake)[1],15.,atol=1e-6)
        line=scan(fake).iloc[1]
        self.assertEqual(line.events_tested,0)
        self.assertTrue(np.isnan(line.margin_mw))
        self.assertEqual(line.failed_events,0)

    def test_gains(self):
        c=Controls(sg_inverse_droop=0.,allocation='battery_reserve')
        s,tr,f=evaluate(self.design,c)
        self.assertTrue(all(s['limited_checks'].values()))
        self.assertAlmostEqual(s['required_virtual_m_s'],f.virtual_m_system_s.sum())
        self.assertAlmostEqual(s['required_virtual_inverse_droop'],f.virtual_inverse_droop_system.sum())
        self.assertAlmostEqual(s['required_virtual_m_s'],(f.machine_m_s*f.capacity_mw).sum()/s['base_mw'])
        self.assertLess(f.shortfall_mw.max(),1e-5)
        for c2 in [replace(c,ibr_m_s=5),replace(c,allocation='unknown')]:
            with self.assertRaises(ValueError): evaluate(self.design,c2)

    def test_first_hour_and_options(self):
        with self.assertRaises(ValueError): matrices(self.case,replace(self.s,peak_reserve='yes'))
        for minimums in ('notebook','flexible'):
            one=optimize(self.case,replace(self.alt,hours=1,minimums=minimums))
            self.assertLess(one.checks['peak_reserve_gap_mw'],1e-6)

    def test_action(self):
        with TemporaryDirectory() as root:
            path=Path(root)
            run(self.case,self.s,{},path)
            decision=investigate(path/'baseline',path/'review',replan=True,battery_test=True)
            self.assertFalse(decision['peak_limited_pass'])
            self.assertIn('variant',decision)
            self.assertTrue((path/'review'/'recheck'/'battery_only_response.csv').is_file())
            self.assertAlmostEqual(decision['change_from_original']['gross_cost_usd_year'],
                self.design.summary['gross_cost_usd_year']-self.baseline.summary['gross_cost_usd_year'],delta=.05)
            with self.assertRaises(FileExistsError): investigate(path/'baseline',path/'review')

if __name__=='__main__': unittest.main(verbosity=2)
