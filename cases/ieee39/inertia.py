"""Screen battery inertia changes for a decisive early RoCoF violation."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from simulate import HERE, GAINS, FN, SB, load_andes, require
from replay import scale_storage
import numpy as np
import pandas as pd


def screen(andes, pv, factor, path, site=None):
    deck = json.loads((HERE/'decks'/f'PV{pv}.json').read_text())
    units = pd.read_csv(HERE/'results'/'units.csv').query("pv_pct == @pv and carrier == 'battery'").set_index('unit')
    scale_storage(deck, units.index, factor, site)
    # Shift the sole event closer to the stationary initial point for screening.
    event = .1
    require(len(deck['Toggle']) == 1 and deck['Toggle'][0]['t'] == 5., 'Event mismatch')
    deck['Toggle'][0]['t'] = event
    path.write_text(json.dumps(deck))
    ss = andes.load(str(path), no_output=True, default_config=True)
    require(ss.PFlow.run() and ss.PFlow.converged and not ss.exit_code, 'Power flow failed')
    td = ss.TDS
    td.config.tf = .65
    td.tol_zero = 1e-10
    td.init()
    require(td.test_ok and td.initialized, 'Initialization failed')
    ss.dae.store()
    alpha = np.linalg.eigvals(np.asarray(ss.EIG.calc_As())).real.max()
    row = dict(pv_pct=pv, site=site or "all", factor=factor, selected_M_s=GAINS[pv][0]*factor,
               max_real_eigenvalue_per_s=alpha)
    if alpha >= 1e-6:
        return dict(**row, status='unstable_initial_mode')
    require(td.run() and td.test_ok and not ss.exit_code, 'Short simulation failed')
    ts = ss.dae.ts
    t = np.asarray(ts.t).ravel()
    f = ts.y[:, ss.BusFreq.f.a[list(ss.BusFreq.bus.v).index(35)]] * FN
    require(abs(t[-1]-.65)<1e-7 and np.all(np.diff(t)>0) and np.isfinite(f).all()
            and max(abs(f[t<=event]-FN)) < .01, 'Invalid short trace')
    lo, hi = np.interp(event + np.array([.0201, .5201]), t, f)
    rate = (hi-lo)/.5
    ids = [list(ss.REGF2.idx.v).index(k) for k in units.index]
    p = ts.y[:, ss.REGF2.Pe.a[ids]]*SB
    q = ts.y[:, ss.REGF2.Qe.a[ids]]*SB
    return dict(**row, status='fails_window' if abs(rate) > .5 else 'needs_full_replay',
                bus35_start_hz=lo, bus35_end_hz=hi, bus35_window_hz_s=rate,
                peak_battery_mw_ratio=np.max(abs(p)/units.capacity_mw.to_numpy()),
                peak_battery_mva_ratio=np.max(np.hypot(p,q)/units.sn_mva.to_numpy()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    andes = load_andes()
    rows = []
    with TemporaryDirectory() as tmp:
        trials = [(None, x) for x in (1., 1.05, 1.1, 1.25, 1.5, 2., 4., 10., 100.)]
        trials.extend((f'Storage_{i}', x) for i in (1, 2, 3) for x in (1.25, 2.))
        for site, factor in trials:
            for pv in GAINS:
                row = screen(andes, pv, factor, Path(tmp)/'case.json', site)
                print(row, flush=True)
                rows.append(row)
                pd.DataFrame(rows).to_csv(args.out, index=False, float_format='%.10g')
