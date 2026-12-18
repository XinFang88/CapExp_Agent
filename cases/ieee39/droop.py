"""Summarize the storage droop experiments from complete IEEE 39-bus replays."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent


def summarize(folder, pv, variant):
    path = folder/variant/f'PV{pv}'
    summary = json.loads((path/'summary.json').read_text())
    if summary['end_s'] < 59.99999 or abs(summary['trip_mw']-1200) > .01:
        raise ValueError('Incomplete simulation or incorrect outage')
    metrics = pd.read_csv(path/'channels.csv').set_index('channel')
    buses = metrics.loc[[f'bus_{b}' for b in range(1, 40)]]
    coi = metrics.loc['sg_coi']
    measured = metrics.loc[[*buses.index, 'sg_coi']]
    if not np.isfinite(measured[['final_hz', 'tail_range_hz']]).all().all():
        raise ValueError('Missing tail metrics')
    settled = (measured.tail_range_hz <= .02 + 1e-9).all()
    steady = (abs(measured.final_hz - 60) <= .2 + 1e-9).all()
    limits = pd.read_csv(path/'limits.csv').set_index('unit')
    bat = limits[limits.carrier == 'battery'].copy()
    case = json.loads((path/'case.json').read_text())
    base = json.loads((HERE/'decks'/f'PV{pv}.json').read_text())
    original = {u['idx']: u for u in base['REGF2']}
    for unit in case['REGF2']:
        name = unit['idx']
        ref = original[name]
        if ref['mf'] != unit['mf'] or (name not in bat.index and ref['wdrp'] != unit['wdrp']):
            raise ValueError('Unexpected inertia or PV gain change')
        if name in bat.index:
            bat.loc[name, 'gain_multiplier'] = ref['wdrp']/unit['wdrp']
            bat.loc[name, 'K'] = 100/(unit['wdrp']*bat.loc[name, 'capacity_mw'])
    if bat.gain_multiplier.isna().any() or len(bat) != 3:
        raise ValueError('Missing storage gains')
    tr = pd.read_csv(path/'response.csv', usecols=[name+'_mw' for name in bat.index])
    bat['final_mw'] = [tr[name+'_mw'].iloc[-1] for name in bat.index]
    bat.insert(0, 'pv_pct', pv)
    bat.insert(1, 'variant', variant)
    ref = pd.read_csv(HERE/'results'/'channels.csv').query("pv_pct==@pv and kind=='coi'").iloc[0]
    row = dict(pv_pct=pv, variant=variant, battery_mw=bat.capacity_mw.sum(),
               upward_margin_mw=(bat.capacity_mw-bat.ac_mw).sum(),
               battery_increment_at_60s_mw=(bat.final_mw-bat.ac_mw).sum(),
               coi_before_hz=ref.final_hz, coi_after_hz=coi.final_hz,
               coi_signed_rocof_hz_s=coi.window_hz_s, coi_nadir_hz=coi.nadir_hz,
               min_bus_final_hz=buses.final_hz.min(), max_bus_final_hz=buses.final_hz.max(),
               max_tail_range_hz=measured.tail_range_hz.max(),
               steady_state=('PASS' if steady else 'FAIL') if settled else 'INCONCLUSIVE',
               worst_bus_nadir_hz=summary['nadir_hz'],
               peak_bus_rocof_hz_s=summary['max_abs_500ms_hz_s'],
               battery_mw_violations=bat.mw_violation.sum(), battery_mva_violations=bat.mva_violation.sum(),
               battery_energy_violations=bat.energy_violation.sum(),
               solar_mw_violations=limits.query("carrier=='solar'").mw_violation.sum(),
               sg_violations=summary['sg_violations'], overall=summary['overall'])
    return row, bat


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    folder = parser.parse_args().folder
    rows, units = zip(*(summarize(folder, pv, variant) for pv, variant in
                        [(30,'k28'), (30,'up'), (40,'k28'), (40,'site'), (50,'k28')]))
    pd.DataFrame(rows).to_csv(folder/'droop.csv', index=False, float_format='%.10g')
    pd.concat(units).to_csv(folder/'droop_units.csv', index_label='unit', float_format='%.10g')
