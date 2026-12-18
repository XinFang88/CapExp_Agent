"""Check the published comparison without solving the annual LP or rerunning ANDES."""
import argparse
import json
from pathlib import Path
import unittest
import pandas as pd
import numpy as np

HERE = Path(__file__).resolve().parent
RESULTS = HERE/'results'
LEVELS = [30, 40, 50]


class Benchmark(unittest.TestCase):
    def table(self, name):
        df = pd.read_csv(RESULTS/(name+'.csv'))
        self.assertEqual(sorted(df.pv_pct.unique()), LEVELS)
        return df

    def test_plans(self):
        costs = self.table('costs').set_index('pv_pct')
        self.assertLess(costs.max_mismatch_mw.max(), 1e-5)
        for pv, u in self.table('units').groupby('pv_pct'):
            self.assertEqual(len(u), 12)
            self.assertLess(u.delta_fig2_mw.abs().max(), .1)
            c = costs.loc[pv]
            self.assertAlmostEqual(c.gross_musd, c.nonline_musd+c.line_musd, places=4)
            self.assertAlmostEqual(c.gross_musd-c.notebook_musd, 23.5152, places=4)
            self.assertAlmostEqual(c.solar_mw/u.capacity_mw[u.carrier != 'battery'].sum()*100, pv, places=5)
            self.assertAlmostEqual(u.scheduled_mw.sum(), c.peak_mw, places=4)
            self.assertEqual(len(u[u.carrier == 'solar']), 4)
            self.assertEqual(len(u[u.carrier == 'battery']), 3)
        np.testing.assert_allclose(costs.loc[[30, 40], 'gross_musd'],
                                   costs.loc[[30, 40], 'paper_total_musd'], atol=.005, rtol=0)
        self.assertAlmostEqual(costs.loc[50, 'gross_musd'], costs.loc[50, 'paper_sum_musd'], places=2)

    def test_controls(self):
        alloc = self.table('allocation').set_index('pv_pct')
        for pv, units in self.table('units').groupby('pv_pct'):
            a = alloc.loc[pv]
            self.assertAlmostEqual(units.capacity_mw.sum(), a.base_mw, places=4)
            self.assertAlmostEqual(units.virtual_m_s.sum(), a.virtual_m_s, places=5)
            self.assertAlmostEqual(units.virtual_k.sum(), a.virtual_k, places=5)
            inv = units[units.carrier.isin(['solar', 'battery'])]
            self.assertTrue((inv.model == 'REGF2').all())
            np.testing.assert_allclose(inv.mf*100/inv.capacity_mw, a.machine_m_s)
            np.testing.assert_allclose(100/(inv.wdrp*inv.capacity_mw), a.machine_k)
            self.assertTrue((units.start_mva <= units.sn_mva + .01).all())

    def test_native_cases(self):
        for pv, group in self.table('regf2').groupby('pv_pct'):
            deck = json.loads((HERE/'decks'/f'PV{pv}.json').read_text())
            self.assertEqual(len(deck['Bus']), 39)
            self.assertEqual(len(deck['Line']), 46)
            self.assertEqual(len(deck['GENROU']), 5)
            self.assertEqual(len(deck['REGF2']), 7)
            self.assertEqual(len(deck['BusFreq']), 39)
            self.assertEqual(len(deck['Toggle']), 1)
            event = deck['Toggle'][0]
            self.assertEqual((event['model'], event['dev'], event['t']), ('GENROU', 'GENROU_6', 5))
            devices = pd.DataFrame(deck['REGF2']).set_index('idx')
            check = group.set_index('unit').loc[devices.index]
            for field in ['bus', 'Sn', 'mf', 'wdrp', 'gammap', 'gammaq', 'rf', 'KIv']:
                np.testing.assert_allclose(devices[field], check[field], rtol=1e-5)
            for field in ['gammap', 'gammaq']:
                np.testing.assert_allclose(devices.groupby('bus')[field].sum(), 1.)

    def test_traces(self):
        key = self.table('sensitivity').query("variant == 'regf2'").set_index('pv_pct')
        for pv, f in self.table('channels').groupby('pv_pct'):
            self.assertEqual(f.kind.value_counts().to_dict(), dict(bus=39, sg=4, ibr=7, coi=1))
            b = f[f.kind == 'bus']
            s = key.loc[pv]
            self.assertTrue(s.completed)
            self.assertAlmostEqual(s.end_s, 60.)
            self.assertAlmostEqual(s.trip_mw, 1200., places=2)
            self.assertAlmostEqual(b.nadir_hz.min(), s.nadir_hz, places=5)
            self.assertAlmostEqual(b.window_hz_s.abs().max(), s.max_abs_500ms_hz_s, places=5)
            self.assertTrue((b.rocof == (b.window_hz_s.abs() <= .5)).all())
            self.assertTrue((b.nadir == (b.nadir_hz >= 59.5)).all())
            if not b.rocof.all() or not b.nadir.all() or s.ibr_violations:
                self.assertEqual(s.overall, 'FAIL')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', nargs='?', type=Path, default=RESULTS)
    RESULTS = parser.parse_args().folder
    unittest.main(argv=['verify.py'])
