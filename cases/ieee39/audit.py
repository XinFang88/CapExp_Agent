"""Evaluate the outage on all buses and on the surviving physical and virtual rotors."""
from simulate import EVENT, END, FN, SB, TRIP
from check_trace import score
from system_input import require
import numpy as np
import pandas as pd


def summarize(group):
    slow = group.loc[group.nadir_hz.idxmin()]
    fast = group.loc[group.window_hz_s.abs().idxmax()]
    last = group.loc[(group.final_hz - FN).abs().idxmax()]
    status = ('FAIL' if slow.nadir_hz < 59.5 or abs(fast.window_hz_s) > .5
              or ((abs(group.final_hz - FN) > .2) & group.settled).any()
              else 'INCONCLUSIVE' if not group.settled.all() else 'PASS')
    return dict(nadir_hz=slow.nadir_hz, nadir_at=slow.channel, nadir_s=slow.nadir_s,
                max_abs_500ms_hz_s=abs(fast.window_hz_s), rocof_at=fast.channel,
                max_abs_sampled_hz_s=group.sampled_hz_s.abs().max(), final_hz=last.final_hz,
                max_tail_range_hz=group.tail_range_hz.max(), frequency_status=status)


def audit(ss, sync, inv, a, target):
    ts = ss.dae.ts
    t = np.asarray(ts.t).ravel()
    dt = np.diff(t)
    pre = t <= EVENT + 1e-9
    post = ~pre
    require((dt > 0).all() and np.isfinite(ts.x).all() and np.isfinite(ts.y).all()
            and abs(t[pre][-1]-EVENT) < 1e-6 and abs(t[-1]-END) < 1e-6, 'Invalid trace')
    keep = [i for i, k in enumerate(sync) if k != TRIP]
    angle = ts.x[:, ss.GENROU.delta.a]
    spread = np.rad2deg(max(np.ptp(angle[pre], axis=1).max(),
                            np.ptp(angle[post][:, keep], axis=1).max()))
    v = ts.y[:, ss.Bus.v.a]
    require(v.min() > 0, 'Nonpositive voltage')
    buses = [f'bus_{b}' for b in ss.BusFreq.bus.v]
    require(len(buses) == 39 and len(set(buses)) == 39, 'Missing monitors')
    hz = pd.DataFrame(ts.y[:, ss.BusFreq.f.a]*FN, columns=buses)
    sg = ts.x[:, ss.GENROU.omega.a]*FN
    hz[[sync[i] for i in keep]] = sg[:, keep]
    inverter = ss.REGF2 if ss.REGF2.n else ss.GENCLS
    if ss.REGF2.n:
        # GainLimiter output is an ANDES observable (b), not a y algebraic.
        dw = ts.b[:, inverter.dw_y.a]
        raw = (ts.x[:, inverter.INTw_y.a]-1)*2*np.pi*FN
        require(np.allclose(dw, np.clip(raw, inverter.dwmin.v, inverter.dwmax.v),
                            rtol=1e-5, atol=1e-5), 'REGF2 virtual speed channel mismatch')
        hz[inv] = FN + dw/(2*np.pi)
    else:
        hz[inv] = ts.x[:, inverter.omega.a]*FN
    hz['sg_coi'] = np.average(sg[:, keep], axis=1, weights=ss.GENROU.M.v[keep])
    drift = np.max(abs(hz[pre].values - FN))
    require(drift < .01, 'Nonstationary initial state')
    hz.insert(0, 'seconds', t)
    hz.to_csv(target/'frequency.csv', index=False, float_format='%.13g')
    checks = []
    for k, row in score(hz, EVENT, nominal=FN, window=.5, tail=5., rocof=.5,
                        nadir=59.5, steady=.2, settle=.02).items():
        rates = (np.diff(hz[k])/dt)[post[1:]]
        checks.append(dict(channel=k, kind='bus' if k in buses else 'sg' if k in sync
                           else 'ibr' if k in inv else 'coi', nadir_hz=row['nadir_hz'],
                           nadir_s=row['nadir_time_s'], sampled_hz_s=rates[abs(rates).argmax()],
                           window_hz_s=row['worst_signed_rocof_hz_s'],
                           window_end_s=row['window_end_s'], final_hz=row['final_mean_hz'],
                           tail_range_hz=row['tail_range_hz'], settled=row['settled'],
                           **row['passes']))
    metrics = pd.DataFrame(checks)
    bounds = {}
    traces = {'seconds': t}
    for model, names in [(ss.GENROU, sync), (inverter, inv)]:
        for i, k in enumerate(names):
            p = traces[k+'_mw'] = ts.y[:, model.Pe.a[i]]*SB
            q = traces[k+'_mvar'] = ts.y[:, model.Qe.a[i]]*SB
            row = a.loc[k]
            require(np.max(abs(p[pre]-row.ac_mw)) < .01, 'Initial dispatch mismatch '+k)
            if k == TRIP:
                require(abs(p[pre][-1]-1200) < .01 and abs(p[post]).max() < .001, 'Trip failed')
            s = np.hypot(p, q)
            b = bounds[k] = dict(peak_mw=p[post].max(), min_mw=p[post].min(),
                                 start_mva=s[0], peak_mva=s.max(),
                                 mw_violation=bool(p.max() > row.available_mw+.01 or
                                                   p.min() < (-row.capacity_mw if row.carrier == 'battery' else 0)-.01),
                                 mva_violation=bool(s.max() > row.sn_mva+.01), energy_violation=False)
            if row.carrier == 'battery':
                e = row.soc_start_mwh - np.r_[0., np.cumsum(dt*(p[1:]+p[:-1])/7200)]
                traces[k+'_mwh'] = e
                b.update(min_mwh=e.min(), max_mwh=e.max(),
                         energy_violation=bool(e.min() < .8*row.capacity_mw-1e-6 or
                                               e.max() > 4*row.capacity_mw+1e-6))
    pd.DataFrame(traces).to_csv(target/'response.csv', index=False, float_format='%.13g')
    limits = a.drop(columns='voltage_pu', errors='ignore').join(pd.DataFrame.from_dict(bounds, orient='index'))
    freq = summarize(metrics[metrics.kind == 'bus'])
    violations = limits[['mw_violation', 'mva_violation', 'energy_violation']].any(axis=1)
    summary = dict(**freq, samples=len(t), step_max_s=dt.max(), drift_hz=drift,
                   trip_mw=traces[TRIP+'_mw'][pre][-1], min_v_pu=v.min(), max_v_pu=v.max(),
                   spread_deg=spread, ibr_violations=int(violations[inv].sum()),
                   sg_violations=int(violations[sync].sum()), end_s=t[-1],
                   overall='FAIL' if violations.any() or spread >= 180 else freq['frequency_status'])
    return summary, metrics, limits
