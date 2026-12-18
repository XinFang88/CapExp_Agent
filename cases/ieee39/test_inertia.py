"""Regression checks for the published inertia screen."""
import copy
import json
import unittest

from replay import HERE, GAINS, scale_storage
import pandas as pd


class InertiaStudy(unittest.TestCase):
    def test_only_selected_coefficients_change(self):
        batteries = {'Storage_1', 'Storage_2', 'Storage_3'}
        for pv in GAINS:
            original = json.loads((HERE/'decks'/f'PV{pv}.json').read_text())
            for site in [None, *sorted(batteries)]:
                deck = copy.deepcopy(original)
                scale_storage(deck, batteries, 2., site)
                for unit in deck['REGF2']:
                    if unit['idx'] in (batteries if site is None else {site}):
                        unit['mf'] /= 2.
                self.assertEqual(deck, original)
            with self.assertRaises(ValueError):
                scale_storage(original, batteries, 2., 'gen_2')

    def test_screen(self):
        results = HERE/'results'
        data = pd.read_csv(results/'inertia.csv')
        baseline = pd.read_csv(results/'channels.csv').query("channel == 'bus_35'").set_index('pv_pct')
        self.assertEqual(len(data), 45)
        self.assertFalse(data.duplicated(['pv_pct', 'site', 'factor']).any())
        for r in data.itertuples():
            self.assertAlmostEqual(r.selected_M_s, GAINS[r.pv_pct][0]*r.factor)
            if r.max_real_eigenvalue_per_s >= 1e-6:
                self.assertEqual(r.status, 'unstable_initial_mode')
                self.assertTrue(pd.isna(r.bus35_window_hz_s))
                continue
            slope = (r.bus35_end_hz - r.bus35_start_hz)/.5
            self.assertAlmostEqual(slope, r.bus35_window_hz_s, places=6)
            self.assertEqual(r.status, 'fails_window' if abs(slope) > .5 else 'needs_full_replay')
            if r.factor == 1:
                self.assertAlmostEqual(slope, baseline.loc[r.pv_pct, 'window_hz_s'], places=5)


if __name__ == '__main__':
    unittest.main()
