"""Build a peak-load ANDES case from an audited CapExp dispatch and IEEE39 full data."""
import os
for key in ('OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'OMP_NUM_THREADS'):
    os.environ[key] = '1'
from pathlib import Path
import sys
import hashlib
import json
import numpy as np
import pandas as pd
from scipy.optimize import root

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'skills' / 'capexp' / 'scripts'))
from dynamics import load_andes, require
from model import read_case
from rescreen import reload_result

SHA = '9c2048dc94201ee48ffe816de65d53831fa1f4b0e7fdf32f24c50f1017edcfe5'
GAINS = {30: (91.156, 93.10), 40: (58., 67.33), 50: (36.86, 49.1)}
SB, FN, EVENT, END = 100., 60., 5., 60.
RATIO = 1.15
TRIP = 'gen_5'


def workbook(path=None):
    andes = load_andes()
    path = Path(path or andes.get_case('ieee39/ieee39_full.xlsx', check=False))
    require(path.is_file(), 'Supply the ANDES v2.0.0 ieee39_full.xlsx via --case.')
    require(hashlib.sha256(path.read_bytes()).hexdigest() == SHA, 'Wrong workbook version')
    w = pd.read_excel(path, sheet_name=None)
    case = read_case()
    def branches(rows):
        return sorted((min(i, j), max(i, j), x) for i, j, x in rows)
    require(np.allclose(branches(w['Line'][['bus1', 'bus2', 'x']].values),
                        branches(case.branches), rtol=0, atol=1e-6), 'Branch mismatch')
    demand = w['PQ'].groupby('bus').p0.sum().reindex(range(1, 40), fill_value=0) * SB
    require(np.allclose(demand, case.demand, atol=1e-6), 'Bus load mismatch')
    w['static'] = pd.concat([w['PV'], w['Slack']]).set_index('bus')
    return w


def peak(r):
    j = int(r.load.argmax())
    require(j > 0 and abs(r.load[j] - 5856.4) < 1e-4, 'Unexpected operating point')
    a = r.units[['bus', 'carrier', 'capacity_mw']].copy()
    a['scheduled_mw'] = r.generation[j]
    batt = a.carrier == 'battery'
    a['soc_start_mwh'] = np.nan
    a.loc[batt, 'soc_start_mwh'] = r.soc[j-1]
    a['available_mw'] = a.capacity_mw
    a.loc[~batt, 'available_mw'] = r.available[j]
    a.loc[batt, 'available_mw'] = np.minimum(a.capacity_mw[batt],
        60 * (a.soc_start_mwh[batt] - .2 * 4 * a.capacity_mw[batt]))
    a['headroom_mw'] = (a.available_mw - a.scheduled_mw).clip(lower=0)
    a['sn_mva'] = a.capacity_mw * RATIO
    require(a.loc[TRIP, 'bus'] == 35 and abs(a.loc[TRIP, 'scheduled_mw'] - 1200) < .01,
            'Expected a 1200 MW trip at bus 35')
    return a


def balance(w, a, limit_q=False):
    """Allocate AC losses to batteries, keeping every synchronous MW setpoint fixed."""
    y = np.zeros((39, 39), complex)
    for line in w['Line'].itertuples():
        i, j = line.bus1 - 1, line.bus2 - 1
        z = 1 / complex(line.r, line.x)
        y[i, i] += (z + .5j * line.b) / line.tap**2
        y[j, j] += z + .5j * line.b
        y[i, j] -= z / line.tap
        y[j, i] -= z / line.tap
    for sh in w['Shunt'].itertuples():
        y[sh.bus-1, sh.bus-1] += 1j * sh.b
    injection = np.zeros(39, complex)
    for load in w['PQ'].itertuples():
        injection[load.bus-1] -= complex(load.p0, load.q0)
    reserve = a.headroom_mw.where(a.carrier == 'battery', 0)
    weight = reserve / reserve.sum()
    share = np.zeros(39)
    for k, row in a.iterrows():
        injection[row.bus-1] += row.scheduled_mw / SB
        share[row.bus-1] += weight[k]
    fixed = w['static'].sort_index()

    # In the Q-limited sensitivity, convert any over-rated voltage-controlled
    # site to fixed Q. Keep 1% MVA margin for numerical and loss adjustments.
    clipped = {}

    def mismatch(x):
        theta = np.r_[x[:38], fixed.loc[39, 'a0']]
        voltage = x[38:-1] if limit_q else np.r_[x[38:-1], fixed.v0]
        v = voltage * np.exp(1j * theta)
        res = v * np.conj(y @ v) - injection - share * x[-1]
        if not limit_q:
            return np.r_[res.real, res.imag[:29]]
        eq = res.imag.copy()
        for b in fixed.index:
            if b in clipped:
                eq[b-1] -= clipped[b]
            else:
                eq[b-1] = abs(v[b-1]) - fixed.at[b, 'v0']
        return np.r_[res.real, eq]

    v0 = w['Bus'].v0
    x = np.r_[w['Bus'].a0[:38], v0 if limit_q else v0[:29], 0.]
    for _ in range(11):
        sol = root(mismatch, x, tol=1e-10)
        require(sol.success and np.max(abs(sol.fun)) < 1e-7, 'AC loss calculation failed')
        x = sol.x
        losses = x[-1] * SB
        require(0 <= losses <= reserve.sum(), 'Inadequate battery headroom for losses')
        a['ac_mw'] = a.scheduled_mw + weight * losses
        if not limit_q:
            a['voltage_pu'] = a.bus.map(fixed.v0)
            break
        a['voltage_pu'] = x[38:-1][a.bus.to_numpy()-1]
        v = x[38:-1] * np.exp(1j * np.r_[x[:38], fixed.loc[39, 'a0']])
        q = (v * np.conj(y @ v) - injection).imag
        n = len(clipped)
        for b, site in a.groupby('bus'):
            # Q is shared in proportion to rating at co-located sites.
            max_frac = np.sqrt(.99**2 - (site.ac_mw/site.sn_mva)**2).min()
            bound = max_frac * site.sn_mva.sum()/SB
            if b not in clipped and abs(q[b-1]) > bound:
                clipped[b] = np.copysign(bound, q[b-1])
        if len(clipped) == n:
            break
    else:
        raise ValueError('Reactive limit iteration failed')
    return losses


def simulate(w, a, pv, step, target, variant='regf2'):
    andes = load_andes()
    from andes.io.json import write
    ss = andes.System(no_output=True, default_config=True)
    ss.config.mva, ss.config.freq = SB, FN
    ss.PFlow.config.tol = 1e-8
    ss.PQ.config.pq2z = 0
    require(variant in ('vsm', 'regf2', 'available', 'default_loops'), 'Unknown variant')

    def add(model, row, **changes):
        attrs = {k: v for k, v in row.items() if k in ss.models[model].params and pd.notna(v)}
        ss.add(model, **{**attrs, **changes})

    for model in ('Area', 'Bus', 'Line', 'PQ', 'Shunt', 'BusFreq'):
        for row in w[model].to_dict('records'):
            add(model, row)
    for b in range(1, 30):
        ss.add('BusFreq', idx=f'freq_{b}', bus=b, fn=FN, Tf=.02, Tw=.02)
    inv = list(a.index[a.carrier.isin(['solar', 'battery'])])
    sync = list(a.drop(index=inv).sort_values('bus').index)
    for b, site in a.groupby('bus'):
        st = w['static'].loc[b]
        ss.add('Slack' if b == 39 else 'PV', idx=int(st.idx), bus=b, Sn=site.sn_mva.sum(),
               Vn=st.Vn, v0=site.voltage_pu.iloc[0], p0=site.ac_mw.sum()/SB, pmax=site.capacity_mw.sum()/SB,
               **({'a0': st.a0} if b == 39 else {}))
    machines = {}
    for k in sync:
        g = w['GENROU'].set_index('bus').loc[a.at[k, 'bus']]
        machines[k] = g.idx
        add('GENROU', g, bus=a.at[k, 'bus'], Sn=a.at[k, 'sn_mva'])
    avrs = set()
    for model in ('TGOV1N', 'IEEEX1'):
        for row in w[model].to_dict('records'):
            if row['syn'] in machines.values():
                add(model, row)
                if model == 'IEEEX1':
                    avrs.add(row['idx'])
    for row in w['IEEEST'].to_dict('records'):
        if row['avr'] in avrs:
            add('IEEEST', row)
    m, gain = GAINS[pv]
    for k in inv:
        unit = a.loc[k]
        site = a[a.bus == unit.bus]
        # One voltage setpoint per bus. Split P by dispatch, Q by rating.
        common = dict(idx=k, bus=unit.bus, gen=int(w['static'].at[unit.bus, 'idx']),
                      Sn=unit.sn_mva, fn=FN, gammap=unit.ac_mw/site.ac_mw.sum(),
                      gammaq=unit.sn_mva/site.sn_mva.sum())
        if variant != 'vsm':
            # REGF2 mf, wdrp and loop gains operate on network-base powers.
            # Per-device voltage/current gains are converted explicitly.
            rf, kiv = (0., 10.) if variant == 'default_loops' else (.02, 2.)
            ratio = unit.sn_mva/SB
            upper = unit.available_mw if variant == 'available' else unit.capacity_mw
            ss.add('REGF2', **common, mf=m*unit.capacity_mw/SB, dd=0., rf=rf,
                   wdrp=SB/(gain*unit.capacity_mw), Qdrp=.045/ratio,
                   KPv=3*ratio, KIv=kiv*ratio, KPi=.5/ratio, KIi=20/ratio,
                   Pmax=upper/unit.sn_mva, Pmin=-1/RATIO if unit.carrier == 'battery' else 0.)
        else:
            # Ideal voltage source behind reactance. The swing equation's D term
            # implements instantaneous inverse droop with zero additional damping.
            ss.add('GENCLS', **common, M=m/RATIO, D=gain/RATIO, xd1=.2, ra=0.,
                   Vn=w['static'].at[unit.bus, 'Vn'])
    ss.add('Toggle', model='GENROU', dev=machines[TRIP], t=EVENT)
    td = ss.TDS
    if variant == 'available':
        td.config.method = 'qndf'
        td.config.dtmax = step
    td.config.tf, td.config.tstep, td.config.tol = END, step, 1e-6
    td.tol_zero = 1e-10  # Match the ANDES 2.0.0 default tiny-update cutoff on replay.
    td.config.no_tqdm, td.config.criteria = 1, 0  # Audit online rotors separately.
    require(ss.setup() and not ss.exit_code, 'Setup failed')
    model = ss.GENCLS if variant == 'vsm' else ss.REGF2
    inertia = model.M.v if variant == 'vsm' else model.mf.v
    droop = model.D.v if variant == 'vsm' else 1/model.wdrp.v
    require(list(model.idx.v) == inv and list(ss.GENROU.idx.v) == list(machines.values()),
            'Unexpected device order')
    require(np.allclose(inertia, m*a.loc[inv, 'capacity_mw']/SB) and
            np.allclose(droop, gain*a.loc[inv, 'capacity_mw']/SB),
            'Unexpected control conversion')
    target.mkdir(parents=True, exist_ok=True)
    deck = target/'andes_case.json'
    write(ss, str(deck), overwrite=True)
    # Leave auto-linked PLLs to REGF2's DeviceFinder, as in the in-memory case.
    native = json.loads(deck.read_text())
    native.pop('PLL2', None)
    deck.write_text(json.dumps(native, indent=2, allow_nan=False)+'\n')
    require(ss.PFlow.run() and ss.PFlow.converged and not ss.exit_code, 'Power flow failed')
    require(abs(ss.Slack.p.v[0]*SB - a.loc['gen_slack', 'ac_mw']) < .01, "AC slack mismatch")
    td.init()
    ss.dae.store()  # Record the t = 0 sample before TDS resumes.
    require(td.initialized and td.test_ok, 'Dynamic initialization failed')
    # Screen the pre-event operating point. Exclude numerical zero modes.
    eig = np.linalg.eigvals(np.asarray(ss.EIG.calc_As()))
    dynamic = eig[np.abs(eig) > 1e-5]
    lead = dynamic[dynamic.real.argmax()]
    mode = dict(real_per_s=float(lead.real), imag_abs_rad_s=float(abs(lead.imag)))
    (target/'linearization.json').write_text(json.dumps(mode, indent=2)+'\n')
    if variant not in ('default_loops', 'vsm'):
        require(lead.real <= 1e-6, 'Unstable pre-event mode')
    def progress(time, system):
        if len(system.dae.ts._ys) % 5000 == 0:
            print(f'ANDES t={float(time):.4f} s, step={td.h:.6f} s', flush=True)
    td.callpert = progress
    ok = td.run()
    require(td.initialized and td.test_ok, 'Dynamic initialization failed')
    if not ok or ss.exit_code or abs(ss.dae.ts.t[-1]-END) >= 1e-6:
        raise RuntimeError(f'TDS incomplete at {float(ss.dae.t):.6f} s')
    require(np.array_equal(ss.GENROU.ue.v, [k != TRIP for k in sync]), 'Trip status mismatch')
    return ss, sync, inv
