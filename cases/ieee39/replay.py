"""Run the native REGF2 decks without solving the planning model or loading Excel."""
from simulate import HERE, GAINS, END, load_andes, require
from audit import audit
from plan import encode
from pathlib import Path
import argparse
import pandas as pd
import numpy as np


def replay(pv, out):
    andes = load_andes()
    target = out/f'PV{pv}'
    target.mkdir(parents=True, exist_ok=False)
    print(f'Loading PV{pv} from the published ANDES JSON', flush=True)
    ss = andes.load(str(HERE/'decks'/f'PV{pv}.json'), no_output=True, default_config=True)
    a = pd.read_csv(HERE/'results'/'units.csv').query('pv_pct == @pv').set_index('unit')
    a = a[['bus', 'carrier', 'capacity_mw', 'scheduled_mw', 'soc_start_mwh', 'available_mw',
           'headroom_mw', 'sn_mva', 'ac_mw']]
    buses = a.reset_index().set_index('bus').unit
    sync = [buses[b] for b in ss.GENROU.bus.v]
    inv = list(ss.REGF2.idx.v)
    require(len(inv) == 7 and set(inv) == set(a.index[a.carrier.isin(['solar', 'battery'])]),
            'Expected four PV and three battery converters')
    require(ss.Bus.n == 39 and ss.Line.n == 46 and ss.TDS.config.tf == END, 'Deck mismatch')
    require(ss.PFlow.run() and ss.PFlow.converged and not ss.exit_code, 'Power flow failed')
    # ANDES 2.0.0 derives the tiny-update cutoff at object creation. Loading
    # the saved tolerance before construction otherwise changes this cutoff.
    ss.TDS.tol_zero = 1e-10
    ss.TDS.init()
    require(ss.TDS.test_ok and ss.TDS.initialized, 'Invalid initial state')
    ss.dae.store()
    eig = np.linalg.eigvals(np.asarray(ss.EIG.calc_As()))
    require(eig.real.max() < 1e-6, 'Unstable initial mode')
    def report(t, system):
        if len(system.dae.ts._ys) % 2500 == 0:
            print(f'PV{pv} at {float(t):.4f} s', flush=True)
    ss.TDS.callpert = report
    ok = ss.TDS.run()
    require(ok and ss.TDS.test_ok and ss.TDS.initialized and not ss.exit_code,
            'Dynamic initialization or integration failed')
    require(np.array_equal(ss.GENROU.ue.v, [k != 'gen_5' for k in sync]), 'Trip mismatch')
    row, metrics, limits = audit(ss, sync, inv, a, target)
    metrics.to_csv(target/'channels.csv', index=False)
    limits.to_csv(target/'limits.csv', index_label='unit')
    (target/'summary.json').write_text(encode(row)+'\n')
    print(encode(row), flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--pv', type=int, nargs='+', choices=GAINS, default=list(GAINS))
    args = p.parse_args()
    for level in args.pv:
        replay(level, args.out)
