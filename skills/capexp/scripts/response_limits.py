"""One-minute battery reserve and schedule-wide loss-of-generation screening."""
import numpy as np
import pandas as pd


def battery_envelope(result):
    """Maximum additional constant net injection for one minute in each hour.
    Preserves the SOC floor through the event and at this hour's end.
    No provision for subsequent recovery or power delivery across the grid.
    """
    s=result.settings
    cap=result.units.capacity_mw.to_numpy()[-3:]
    floor=cap*s.storage_hours*s.min_soc_pct/100
    initial=np.full(3,400.) if s.minimums=='notebook' and s.storage_hours==4 else floor
    start=np.vstack([initial,result.soc[:-1]])
    p=result.generation[:,-3:]
    sustainable=np.minimum.reduce([cap-p,60*(start-floor)-p,60*(result.soc-floor)])
    return np.where(start>=floor-1e-6,np.maximum(0.,sustainable),0.)


def scan(result):
    """Scan all online SG trips and retain each hour's most negative MW margin."""
    if hasattr(result,'upward_ceiling'):
        raise ValueError('This diagnostic is specific to the 39-bus planning model.')
    units=result.units.iloc[:-3]
    sync=~units.carrier.isin(['wind','solar']).to_numpy()
    ids=units.index[sync].to_numpy()
    gen=result.generation[:,:-3]
    sg=gen[:,sync]
    online=sg>1e-3
    available=np.maximum(0.,result.available-gen)
    spare=np.where(online,available[:,sync],0.)
    renewable=available[:,~sync].sum(axis=1)
    battery=battery_envelope(result).sum(axis=1)
    total=renewable+battery+spare.sum(axis=1)
    # The unavailable headroom of the tripped machine must be removed.
    margins=np.where(online,total[:,None]-spare-sg,np.inf)
    tr=np.argmin(np.round(margins,5),axis=1)
    rows=np.arange(len(tr))
    valid=online.any(axis=1)
    def pick(a):
        return np.where(valid,a[rows,tr],np.nan)
    margin=pick(margins)
    return pd.DataFrame(dict(hour=rows+result.settings.start,load_mw=result.load,
        online_sg=online.sum(axis=1),events_tested=online.sum(axis=1),
        worst_trip=np.where(valid,ids[tr],''),loss_mw=pick(sg),battery_reserve_mw=battery,
        renewable_spare_mw=renewable,other_sg_spare_mw=spare.sum(axis=1)-pick(spare),
        surviving_headroom_mw=total-pick(spare),margin_mw=margin,
        shortfall_mw=np.maximum(0.,-margin),
        failed_events=(margins < -1e-4).sum(axis=1)),index=result.hourly.index)
