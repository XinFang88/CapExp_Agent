"""Audit an IEEE 39-bus schedule, choose critical events and optionally test a reserve remedy."""
import argparse
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path

from plan import encode,run
import numpy as np
from model import read_case
from rescreen import reload_result
from response_limits import scan
from frequency import Controls,evaluate


def examine(result,out,controls,battery_test=False):
    out.mkdir()
    table=scan(result)
    table.to_csv(out/'hourly_risk.csv',float_format='%.12g')
    peak=int(result.load.argmax())
    worst=None if table.margin_mw.isna().all() else int(np.nanargmin(table.margin_mw))
    stats=dict(hours_tested=len(table),hours_without_online_sg=int((table.online_sg==0).sum()),
               sg_outages_tested=int(table.events_tested.sum()),
               outage_pairs_short=int(table.failed_events.sum()),
               hours_short=int((table.failed_events>0).sum()),
               peak_time=str(table.index[peak]),peak_reserve_mw=table.battery_reserve_mw.iloc[peak],
               worst_time=str(table.index[worst]) if worst is not None else None,
               worst_shortfall_mw=table.shortfall_mw.iloc[worst] if worst is not None else None)
    events={}
    def screen(name,settings):
        try:
            details,trace,allocation=evaluate(result,settings)
        except (ValueError,ArithmeticError,RuntimeError) as exc:
            events[name]=dict(error=str(exc),controls=asdict(settings))
            return
        events[name]=details
        trace.to_csv(out/(name+'_frequency.csv'),index=False,float_format='%.12g')
        allocation.to_csv(out/(name+'_response.csv'),float_format='%.12g')
    screen('peak',controls)
    if worst is not None:
        w=table.iloc[worst]
        screen('weakest',replace(controls,hour=int(w.hour),trip=w.worst_trip))
    if battery_test:
        # A separate assumed counterfactual, never override baseline inputs.
        screen('battery_only',replace(controls,allocation='battery_reserve',
               sg_inverse_droop=0.,ibr_m_s=None,ibr_inverse_droop=None))
    answer=dict(scenario=asdict(result.settings),economics=result.summary,checks=result.checks,
                solver=result.solver,scan=stats,events=events)
    (out/'diagnostic.json').write_text(encode(answer))
    return answer


def investigate(source,out,wind=None,replan=False,battery_test=False,timeout=1800,controls=None):
    source,out=Path(source),Path(out)
    if timeout<=0: raise ValueError('Timeout must be positive')
    data=json.loads((source/'result.json').read_text())
    if 'system' in data: raise ValueError('Use only an IEEE benchmark folder with this tool.')
    if controls is None:
        controls=data.get('screen',{}).get('controls',{})
        if data.get('screen_error'):
            raise ValueError('Previous screen unavailable. Supply explicit --controls for this diagnostic.')
    c=Controls(**controls)
    if c.hour is not None:
        raise ValueError('Use a peak-hour screen here. Use rescreen.py for an arbitrary hour.')
    result=reload_result(source,wind)
    out.mkdir(parents=True,exist_ok=False)
    baseline=examine(result,out/'original',c,battery_test)
    event=baseline['events']['peak']
    failed='error' not in event and not all(event['limited_checks'].values())
    note=dict(inputs_sha256=data['inputs_sha256'],baseline=baseline['scan'],
              peak_limited_pass=None if 'error' in event else not failed,
              action='No new investment case requested.',
              scope='Hourly MW screen only. Frequency integration covers selected events. No network dynamic certification.')
    (out/'decision.json').write_text(encode(note))
    if replan:
        if 'error' in event:
            note['action']='Skipped investment change. The peak screen is unavailable.'
        elif result.settings.peak_reserve!='off':
            note['action']='Peak battery reserve is already imposed.'
        elif not failed:
            note['action']='Skipped investment change. The peak event passed the aggregate screen.'
        else:
            s=replace(result.settings,name='reserve_variant',peak_reserve='battery')
            note['action']='Peak event failed. Reoptimizing with one minute of battery reserve.'
            (out/'decision.json').write_text(encode(note))
            try:
                run(read_case(wind=wind),s,None,out,timeout=timeout)
                new=reload_result(out/s.name,wind)
                tested=examine(new,out/'recheck',c,battery_test)
                new_peak=tested['events']['peak']
                diff={k:new.summary[k]-result.summary[k] for k in
                      ('gross_cost_usd_year','battery_mw','solar_mw','thermal_mw','battery_mwh','line_ratings_mva')}
                note.update(action='Reoptimized with the peak reserve constraint and screened again.',
                            variant=tested['scan'],change_from_original=diff,
                            variant_peak_limited_pass=(None if 'error' in new_peak else all(new_peak['limited_checks'].values())))
            except (ValueError,RuntimeError,ArithmeticError,np.linalg.LinAlgError) as exc:
                note.update(action='Reserve variant incomplete. Retained original diagnostics.',error=str(exc))
                (out/'decision.json').write_text(encode(note))
                raise
    missing={k:v['error'] for k,v in baseline['events'].items() if 'error' in v}
    if 'variant' in note:
        missing.update({'variant_'+k:v['error'] for k,v in tested['events'].items() if 'error' in v})
    if missing: note['unavailable_events']=missing
    (out/'decision.json').write_text(encode(note))
    return note


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source',type=Path)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--controls',type=json.loads,help='Full peak control object. Default reuses the saved screen, or illustrative defaults.')
    p.add_argument('--timeout',type=int,default=1800)
    p.add_argument('--wind')
    p.add_argument('--replan',action='store_true',help='If the peak screen fails, optimize one peak battery reserve sensitivity.')
    p.add_argument('--battery-test',action='store_true',help='Also test an illustrative gain allocation using only battery headroom and no SG droop.')
    try:
        note=investigate(**vars(p.parse_args()))
        print(encode(note))
        return int(bool(note.get('unavailable_events')))
    except (OSError,TypeError,KeyError,ValueError,RuntimeError,ArithmeticError,np.linalg.LinAlgError) as exc:
        print('Investigation incomplete. '+str(exc),file=sys.stderr)
        return 2

if __name__=='__main__': sys.exit(main())
