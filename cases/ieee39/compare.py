"""Build compact, reviewable tables from the annual plans and the raw ANDES traces."""
from simulate import HERE, EVENT, GAINS
from pathlib import Path
import argparse
import json
import numpy as np
import pandas as pd


def signed_window(frame, columns):
    """All extrema of half-second secants on piecewise-linear frequency traces."""
    t = frame.seconds.to_numpy()
    t0 = np.r_[EVENT, t[t > EVENT]]
    end = np.unique(np.r_[t0[t0 >= EVENT+.5], t0[t0 <= t[-1]-.5]+.5])
    slopes = np.array([(np.interp(end, t, frame[k])-np.interp(end-.5, t, frame[k]))/.5
                       for k in columns])
    low, high = np.unravel_index(slopes.argmin(), slopes.shape), np.unravel_index(slopes.argmax(), slopes.shape)
    return dict(min_hz_s=slopes[low], min_channel=columns[low[0]], min_end_s=end[low[1]],
                max_hz_s=slopes[high], max_channel=columns[high[0]], max_end_s=end[high[1]])


def csv(frame, path):
    frame.to_csv(path, index=False, float_format='%.10g')


def compare(annual, runs, out, variants):
    paper = pd.read_csv(HERE/'paper.csv').set_index('pv_pct')
    bars = pd.read_csv(HERE/'fig2.csv')
    costs, allocation, frequency, channels, devices, checks, lines = [], [], [], [], [], [], []
    selected, converters = [], []
    for pv, (m, k) in GAINS.items():
        ref = paper.loc[pv]
        np.testing.assert_allclose([m, k], [ref.machine_m_s, ref.machine_k])
        name = f'PV{pv}'
        plan = json.loads((annual/name/'result.json').read_text())
        summary = plan['summary']
        if summary['hours'] != 8760 or abs(summary['solar_capacity_pct']-pv) > 1e-5:
            raise ValueError('Incorrect annual case')
        gross = summary['gross_cost_usd_year']/1e6
        line = summary['line_capex_usd_year']/1e6
        printed_sum = ref.table2_gen_musd + ref.table2_line_musd
        costs.append(dict(pv_pct=pv, solar_mw=summary['solar_mw'], battery_mw=summary['battery_mw'],
                          battery_mwh=summary['battery_mwh'], pv_energy_pct=summary['solar_energy_pct'],
                          paper_gen_musd=ref.table2_gen_musd, paper_line_musd=ref.table2_line_musd,
                          paper_total_musd=ref.table2_total_musd, paper_sum_musd=printed_sum,
                          nonline_musd=gross-line, line_musd=line, gross_musd=gross,
                          delta_total_musd=gross-ref.table2_total_musd, delta_sum_musd=gross-printed_sum,
                          notebook_musd=summary['notebook_style_objective_usd_year']/1e6,
                          usd_mwh=summary['average_usd_per_mwh'], peak_mw=summary['peak_mw'],
                          peak_time=summary['peak_time'], gap_usd=plan['solver'].get('absolute_gap_usd'),
                          max_mismatch_mw=plan['checks']['max_nodal_mismatch_mw']))
        lines.append(pd.read_csv(annual/name/'lines.csv').assign(pv_pct=pv))
        for variant in variants:
            path = runs/variant/name
            info = json.loads((path/'summary.json').read_text())
            if info['variant'] != variant or info['pv_pct'] != pv:
                raise ValueError('Mismatched output folder')
            checks.append(info)
            if variant != 'regf2':
                continue
            if not info['completed'] or abs(info['trip_mw']-1200) > .01:
                raise ValueError('Missing primary contingency')
            lim = pd.read_csv(path/'limits.csv').assign(pv_pct=pv)
            lim = lim.merge(bars[bars.pv_pct == pv], on=['pv_pct', 'unit'], validate='one_to_one')
            if len(lim) != 12:
                raise ValueError('Expected 12 sites/devices')
            lim['delta_fig2_mw'] = lim.capacity_mw - lim.approx_fig2_mw
            beta = lim.capacity_mw.where(lim.carrier.isin(['solar', 'battery']), 0)/info['base_mw']
            lim['virtual_m_s'], lim['virtual_k'] = beta*m, beta*k
            np.testing.assert_allclose([lim.virtual_m_s.sum(), lim.virtual_k.sum()],
                                       [info['virtual_m_s'], info['virtual_k']])
            deck = json.loads((path/'andes_case.json').read_text())
            gfm = pd.DataFrame(deck['REGF2']).rename(columns={'idx': 'unit'})
            if len(gfm) != 7 or set(gfm.unit) != set(lim.unit[lim.carrier.isin(['solar', 'battery'])]):
                raise ValueError('Missing grid-forming converter')
            converters.append(gfm.assign(pv_pct=pv))
            lim['model'] = np.where(lim.unit.isin(gfm.unit), 'REGF2', 'GENROU')
            lim = lim.merge(gfm[['unit', 'mf', 'wdrp']], on='unit', how='left', validate='one_to_one')
            devices.append(lim)
            allocation.append(dict(pv_pct=pv, base_mw=info['base_mw'], machine_m_s=m, machine_k=k,
                                   paper_virtual_m_s=ref.table3_virtual_m_s, virtual_m_s=info['virtual_m_s'],
                                   paper_virtual_k=ref.table3_virtual_k, virtual_k=info['virtual_k'],
                                   paper_total_m_s=ref.table3_m_s, total_m_s=info['total_m_s'],
                                   paper_total_k=ref.table3_k, total_k=info['total_k']))
            ch = pd.read_csv(path/'channels.csv').assign(pv_pct=pv)
            channels.append(ch)
            trace = pd.read_csv(path/'frequency.csv')
            # Keep every sample around the local dip. Thin the rest only for distribution.
            sec = trace.seconds
            ix = np.arange(len(sec))
            stride = np.select([sec < EVENT-.1, sec < EVENT+.55, sec < EVENT+4],
                               [100, 1, 5], default=50)
            keep = (ix % stride == 0) | (sec == EVENT) | (sec == sec.iloc[-1])
            selected.append(trace.loc[keep, ['seconds', 'bus_35', 'bus_36', 'gen_6', 'sg_coi']]
                            .assign(pv_pct=pv))
            for group, kinds in [('bus', ['bus']), ('machine', ['sg', 'ibr']), ('coi', ['coi'])]:
                rows = ch[ch.kind.isin(kinds)]
                window = signed_window(trace, list(rows.channel))
                np.testing.assert_allclose(max(abs(window['min_hz_s']), abs(window['max_hz_s'])),
                                           rows.window_hz_s.abs().max(), atol=1e-7)
                frequency.append(dict(pv_pct=pv, group=group, channels=len(rows),
                                      paper_figure=int(ref.figure), approx_paper_nadir_hz=ref.approx_nadir_hz,
                                      nadir_hz=rows.nadir_hz.min(), approx_paper_endpoint_hz=ref.approx_endpoint_hz,
                                      lowest_final_mean_hz=rows.final_hz.min(), settled=rows.settled.all(),
                                      approx_paper_abs_hz_s=ref.approx_rocof_magnitude_hz_s,
                                      max_abs_500ms_hz_s=rows.window_hz_s.abs().max(), **window))
    out.mkdir(parents=True, exist_ok=True)
    for name, data in [('costs', costs), ('allocation', allocation), ('frequency', frequency),
                       ('sensitivity', checks)]:
        csv(pd.DataFrame(data), out/f'{name}.csv')
    for name, frames in [('units', devices), ('channels', channels), ('lines', lines), ('traces', selected),
                         ('regf2', converters)]:
        df = pd.concat(frames, ignore_index=True)
        df.insert(0, 'pv_pct', df.pop('pv_pct'))
        csv(df, out/f'{name}.csv')


if __name__ == '__main__':
    from run import VARIANTS
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('runs', type=Path)
    p.add_argument('--annual', type=Path)
    p.add_argument('--primary-only', action='store_true')
    args = p.parse_args()
    compare(args.annual or args.runs/'annual', args.runs, args.runs/'results',
            ['regf2'] if args.primary_only else VARIANTS)
