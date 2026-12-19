"""Guard the editable IEEE 39-bus case against drift from the benchmark inputs."""
from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
import unittest

import numpy as np

from frequency import Controls
from model import Scenario, assets, read_case
from network_lp import optimize_system
from study import optimize
from system_input import FIELDS, read_file, validate

ROOT = Path(__file__).resolve().parents[1]
BOOK = ROOT / 'assets' / 'CapExp_IEEE39_Template.xlsx'


def benchmark_tables():
    case = read_case()
    defaults = Scenario()
    controls = asdict(Controls())
    annual = json.loads((ROOT / 'references' / 'annual.json').read_text())
    rows = {
        'Study': [['IEEE39', 100, 8760, controls['nominal_hz']]],
        'Buses': [[str(i), mw, 'load'] for i, mw in enumerate(case.demand.tolist(), 1)],
        'Lines': [[f'line_{i}', str(int(a)), str(int(b)), x, 0, 2000, defaults.line_annual_cost]
                  for i, (a, b, x) in enumerate(case.branches.tolist())],
        'Generators': [], 'Storage': [],
        'Profiles': [[i, load, pv] for i, (load, pv) in enumerate(zip(case.load.tolist(), case.pv.tolist()), 1)],
        'Scenarios': [[s['name'], defaults.load_multiplier, defaults.basis, defaults.relation,
                       None, s['target_pct']/100, None, defaults.storage_min_mw, defaults.storage_max_mw,
                       s['screen'].get('trip')] for s in annual],
        'Frequency': [[controls[k] for k in FIELDS['Frequency']]],
    }
    for r in assets(defaults).itertuples():
        site = [r.Index, str(r.bus)]
        bounds = [0, r.lower, r.upper]
        if r.carrier == 'battery':
            rows['Storage'].append(site + bounds[:2] + [None] + [defaults.storage_hours, r.annual, 1, 1,
                                                    defaults.min_soc_pct/100, None, 400, defaults.terminal])
        else:
            solar = r.carrier == 'solar'
            rows['Generators'].append(site + [r.carrier, 'ibr' if solar else 'sync', 'yes' if solar else 'no']
                                      + bounds + [r.annual, r.variable, 'pv' if solar else None])
    headers = dict(FIELDS, Profiles=['hour', 'load', 'pv'],
                   Storage=FIELDS['Storage'] + ['start_mwh', 'terminal'],
                   Scenarios=FIELDS['Scenarios'] + ['trip'])
    grid={k: [dict(zip(headers[k], row, strict=True)) for row in table] for k, table in rows.items()}
    for row in grid['Generators']+grid['Storage']:
        row.update(ibr_m_max_s=None,ibr_inverse_droop_max=None)
    return grid


class Workbook(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.grid = validate(read_file(BOOK)[0])

    def test_inputs(self):
        expected = validate(benchmark_tables())
        for name in expected:
            if name == 'Profiles':
                for field in ('hour', 'load', 'pv'):
                    np.testing.assert_allclose([v[field] for v in self.grid[name]],
                                               [v[field] for v in expected[name]], atol=1e-14, rtol=0)
            else:
                self.assertEqual(self.grid[name], expected[name], name)

    def test_solar_energy_workbook(self):
        actual=validate(read_file(BOOK.with_name('IEEE39_SolarE50_Open.xlsx'))[0])
        expected=deepcopy(self.grid)
        target=expected['Scenarios'][0]
        target.update(name='SolarE50',basis='energy',relation='exact',solar=.5)
        expected['Scenarios']=[target]
        for row in expected['Generators']:
            if row['technology']=='solar':
                self.assertEqual(row['max_new_mw'],2500)
                row['max_new_mw']=None
        for table in expected:
            self.assertTrue(expected[table]==actual[table],table)

    def test_sample_costs(self):
        case = read_case()
        grid = dict(self.grid, Profiles=self.grid['Profiles'][:24])
        for target in grid['Scenarios']:
            with self.subTest(scenario=target['name']):
                ref = optimize(case, Scenario(hours=24, target_pct=100*target['solar']))
                summary, frames, checks, *_ = optimize_system(grid, target)
                self.assertAlmostEqual(summary['total_usd_year'], ref.summary['gross_cost_usd_year'], delta=0.1)
                np.testing.assert_allclose(frames['soc'].iloc[0] + frames['discharge'].iloc[0]
                                           - frames['charge'].iloc[0], 400, atol=1e-6)
                self.assertLess(max(checks.values()), 1e-4)

    def test_figure_spacing(self):
        from itertools import combinations
        from topology import figure, layout, payload
        grid = dict(self.grid, Profiles=self.grid['Profiles'][:24])
        target = grid['Scenarios'][-1]
        summary, frames, _, solver, _ = optimize_system(grid, target)
        item = payload(grid, target, frames, dict(summary=summary, solver=solver), layout(grid))
        fig = figure(item)
        try:
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            graph, table = fig.axes
            markers = [t.get_bbox_patch().get_window_extent(renderer)
                       for t in graph.texts if t.get_text().isdigit()]
            self.assertEqual(len(markers), 39)
            self.assertEqual(len(graph.patches), 46)
            self.assertFalse(any(a.padded(3).overlaps(b) for a, b in combinations(markers, 2)))
            bounds = table.tables[0].get_window_extent(renderer)
            self.assertGreaterEqual(bounds.y0, table.bbox.y0-1)
            self.assertLessEqual(bounds.y1, table.bbox.y1+1)
        finally:
            fig.clear()

    def test_reject_conflicts(self):
        for table, changes in [('Storage', dict(start_soc=.3)), ('Storage', dict(terminal='frre')),
                               ('Storage', dict(start_mwh=5000,max_new_mw=1000)), ('Scenarios', dict(trip='missing')),
                               ('Lines', dict(max_new_mw=0))]:
            with self.subTest(changes=changes):
                grid = deepcopy(self.grid)
                grid[table][0].update(changes)
                with self.assertRaises(ValueError):
                    validate(grid)


if __name__ == '__main__':
    unittest.main()
