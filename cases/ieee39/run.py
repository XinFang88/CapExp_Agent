"""Reproduce the annual and dynamic IEEE 39-bus comparisons."""
from simulate import HERE, GAINS, TRIP, SB, peak, simulate, workbook, balance, reload_result
from audit import audit, summarize
from plan import encode, experiment
from model import Scenario
from pathlib import Path
import argparse
import json
import numpy as np

CONFIG = json.loads((HERE/'notebook.json').read_text())
VARIANTS = {'regf2': ('regf2', .005), 'coarse': ('regf2', .01), 'fine': ('regf2', .0025),
            'available': ('available', .005),
            'default_loops': ('default_loops', .005), 'ideal': ('vsm', .005)}


def run_one(w, annual, out, pv, name):
    variant, step = VARIANTS[name]
    target = out/name/f'PV{pv}'
    target.mkdir(parents=True, exist_ok=False)
    print(f'PV{pv}, {name}, step={step} s', flush=True)
    r = reload_result(annual/f'PV{pv}')
    cfg = next(c for c in CONFIG if c['target_pct'] == pv)
    if r.settings != Scenario(**cfg):
        raise ValueError('Mismatched annual study')
    a = peak(r)
    loss = balance(w, a, limit_q=True)
    row = dict(pv_pct=pv, variant=name, step_s=step, network_losses_mw=loss,
               dc_margin_mw=a.headroom_mw.sum(), ac_margin_mw=a.headroom_mw.sum()-loss)
    try:
        ss, sync, inv = simulate(w, a, pv, step, target, variant)
    except RuntimeError as exc:
        if name == 'regf2' or not str(exc).startswith('TDS incomplete'):
            raise
        row.update(completed=False, overall='INCONCLUSIVE', reason=str(exc))
    else:
        result, metrics, limits = audit(ss, sync, inv, a, target)
        row.update(completed=True, **result)
        rotors = summarize(metrics[metrics.kind.isin(['sg', 'ibr'])])
        row.update({'machine_'+k: v for k, v in rotors.items()})
        base = a.capacity_mw.sum()
        survive = np.array([k != TRIP for k in sync])
        ib_m, ib_k = GAINS[pv]
        frac = a.loc[inv, 'capacity_mw'].sum()/base
        if list(ss.TGOV1N.syn.v) != list(ss.GENROU.idx.v):
            raise ValueError('Governor linkage mismatch')
        row.update(base_mw=base, virtual_m_s=ib_m*frac, virtual_k=ib_k*frac,
                   total_m_s=ib_m*frac + ss.GENROU.M.v[survive].sum()*SB/base,
                   total_k=ib_k*frac + (1/ss.TGOV1N.R.v[survive]).sum()*SB/base)
        metrics.to_csv(target/'channels.csv', index=False, float_format='%.10g')
        limits.to_csv(target/'limits.csv', index_label='unit', float_format='%.10g')
    row.update(json.loads((target/'linearization.json').read_text()))
    if row['real_per_s'] > 1e-6 and row['overall'] == 'PASS':
        row['overall'] = 'INCONCLUSIVE'
    (target/'summary.json').write_text(encode(row)+'\n')
    print(encode(row), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', type=Path, required=True, help='New results directory')
    p.add_argument('--annual', type=Path, help='Reuse and audit an existing plan.py output')
    p.add_argument('--case', type=Path, help='Path to ANDES v2.0.0 ieee39_full.xlsx')
    p.add_argument('--pv', type=int, choices=GAINS, nargs='+', default=list(GAINS))
    p.add_argument('--variants', choices=VARIANTS, nargs='+', default=list(VARIANTS))
    args = p.parse_args()
    w = workbook(args.case)
    annual = args.annual or args.out/'annual'
    if args.annual is None and experiment(CONFIG, annual):
        raise RuntimeError('Annual planning failed')
    for pv in args.pv:
        for name in args.variants:
            run_one(w, annual, args.out, pv, name)
    if set(args.pv) == set(GAINS) and 'regf2' in args.variants:
        from compare import compare
        compare(annual, args.out, args.out/'results', args.variants)


if __name__ == '__main__':
    main()
