"""Check battery gain conversion and recorded steady-state verdicts."""
import copy
import json
import unittest

from replay import HERE, GAINS, scale_storage
import pandas as pd


class DroopStudy(unittest.TestCase):
    def test_inverse_droop(self):
        batteries = {'Storage_1', 'Storage_2', 'Storage_3'}
        for pv in GAINS:
            original = json.loads((HERE/'decks'/f'PV{pv}.json').read_text())
            deck = copy.deepcopy(original)
            scale_storage(deck, batteries, 1., droop_factor=2.)
            for unit in deck['REGF2']:
                if unit['idx'] in batteries:
                    unit['wdrp'] *= 2.
            self.assertEqual(deck, original)
            for invalid in (0., float('inf'), float('nan')):
                with self.assertRaises(ValueError):
                    scale_storage(deck, batteries, 1., droop_factor=invalid)

    def test_results(self):
        results = HERE/'results'
        cases = pd.read_csv(results/'droop.csv')
        units = pd.read_csv(results/'droop_units.csv')
        self.assertEqual(len(cases), 5)
        for r in cases.itertuples():
            bat = units[(units.pv_pct == r.pv_pct) & (units.variant == r.variant)]
            self.assertEqual(set(bat.bus), {38, 32, 34})
            self.assertAlmostEqual(bat.capacity_mw.sum(), r.battery_mw, places=5)
            self.assertAlmostEqual((bat.final_mw-bat.ac_mw).sum(), r.battery_increment_at_60s_mw, places=5)
            for u in bat.itertuples():
                ratio = 1.4 if r.variant == 'up' else 1.
                self.assertAlmostEqual(u.K, GAINS[r.pv_pct][1]*u.gain_multiplier/ratio, places=5)
            self.assertLessEqual(r.max_tail_range_hz, .02)
            passed = 59.8 <= min(r.min_bus_final_hz, r.coi_after_hz) and max(r.max_bus_final_hz, r.coi_after_hz) <= 60.2
            self.assertEqual(r.steady_state, 'PASS' if passed else 'FAIL')
            self.assertEqual(r.overall, 'FAIL')


if __name__ == '__main__':
    unittest.main()
