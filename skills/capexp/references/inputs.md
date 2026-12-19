# Scenario fields

For the uncapped 50% annual solar energy case, use [SolarE50](custom.md#solare50) and `assets/IEEE39_SolarE50_Open.xlsx` with primary response. The PV30, PV40 and PV50 scenarios below target installed generator capacity.

For the editable annual inputs, use `assets/CapExp_IEEE39_Template.xlsx` with the [custom workflow](custom.md). Its scenario shares are fractions, displayed as percentages in Excel. The benchmark JSON below instead takes percentages from 0 to 100.

Use a JSON list. Values below are examples of the defaults unless indicated. Each run is independent. The objective is minimum annualized investment plus dispatch cost. Portfolio targets are constraints. There is no emissions, reserve market, reliability or dynamic-security objective.

| Key | Accepted value and interpretation |
|---|---|
| name | Unique short ASCII letters, digits, hyphen or underscore. Default baseline |
| hours, start | 168 and 0. One-hour intervals, zero-based offset from 2030-01-01. Use 8760 and 0 for an annual case |
| target_pct | 50. Use null to remove the main share condition. Percentages range from 0 to 100 |
| resource | solar, wind or renewable. Default solar. Renewable combines both |
| basis | capacity for generator MW excluding storage, or energy for dispatched MWh divided by demand MWh, excluding battery discharge |
| relation | exact or at_least. Applies to all shares. Default exact |
| solar_pct, wind_pct | Optional component targets. Avoid redundant equalities. Use target_pct null to specify just the components |
| load_multiplier | 1. Multiplicative, so 1.1 gives a 10% demand increase |
| solar_min_mw, solar_max_mw | 400 and 10000 across four sites, each capped at 2500 |
| storage_min_mw, storage_max_mw | 600 MW minimum by default. A blank or null maximum leaves the fleet open. Set equal for a fixed fleet. |
| storage_site_limits | open by default. Use notebook with storage_max_mw=2600 for the 1,000 / 800 / 800 MW benchmark ceilings |
| minimums | notebook retains original site floors. flexible removes PV and battery site floors. Also reduce the fleet minimum explicitly. For zero batteries set both storage bounds to zero and use flexible |
| storage_hours, min_soc_pct | 4 and 20. Supply an all-in annualized battery power cost for any other duration. Unity efficiencies |
| terminal | free for original noncyclic end or restore for ending at initial SOC |
| layout | notebook for battery buses 38, 32, 34 or table1 for 38, 30, 32 |
| slack_cost | coal for original cost coefficients or nuclear to use the notebook's unused nuclear cost pair |
| wind_bus, wind_min_mw, wind_max_mw | One optional site, default bus 37, 0 and 0 MW. Supply its site and bounds. Attach a CSV using --wind with 8760 rows of wind_cf, fractions from 0 to 1 in model order |
| wind_annual_cost, solar_annual_cost, storage_annual_cost | Dollars per MW-year. Wind cost is required when enabled. Solar and storage default to notebook values |
| solar_cost_factor, wind_cost_factor, storage_cost_factor, fuel_cost_factor | Multipliers default to 1. The last one applies to all thermal marginal costs |
| line_floor_mva, line_annual_cost | 0 MVA and 568 dollars per MVA-year. Set floor to 900 to forbid downsizing |
| peak_reserve | off by default. battery reserves one minute of incremental battery response at peak for the largest scheduled synchronous loss. See reserve.md |
| screen | Omit or use null to skip. An empty object requests the explicitly illustrative defaults below |

## Example with wind

Assume a user supplied bus 25, a 2,000 MW limit, an annualized 150,000 dollars per MW-year and a compatible file. The following is a one-week example with minimum energy targets and a fixed 900 MW battery fleet.

```json
[{"name":"mixed","hours":168,"resource":"renewable","basis":"energy","relation":"at_least","target_pct":30,"wind_pct":10,"wind_bus":25,"wind_max_mw":2000,"wind_annual_cost":150000,"storage_min_mw":900,"storage_max_mw":900}]
```

## Frequency fields inside screen

The paper specifies nominal_hz 60, rocof_limit_hz_s 0.5 and steady_limit_hz 0.2. The following other defaults are **illustrative**. Use nadir_drop_limit_hz 0.5, damping_pu 1, governor_s 5, turbine_fraction 0.3, sg_m_s 8 and sg_inverse_droop 20. The drop limit must exceed the steady deviation. Use hour as an integer in the planning window, default peak demand. The event trip is largest dispatched synchronous generator, with ties resolved in asset order, or a named generating unit. Specify gen_5 for the contingency named in the paper's 30% case. Supply ibr_m_s and ibr_inverse_droop for fixed machine settings, otherwise the aggregate calculation proposes them.

Inspect frequency.csv for 0.05 s samples over 60 s and response.csv for allocations, headroom and indicative shortfalls. Values in response.csv apply only to the surviving fleet at the selected operating point.

## Time-series validation

Supply an event time in seconds and a CSV with strictly increasing seconds and one or more frequency columns in Hz. Remove unrelated columns. Convert angular speed or per-unit speed explicitly before use. Columns ending in _rocof_hz_s are ignored. Specify an agreed RoCoF window, tail length, absolute nadir threshold, steady deviation and settling range. The example uses illustrative settings.

```bash
python3 "$ROOT/scripts/check_trace.py" measurements.csv --event 5 --nominal 60 --window 0.5 --tail 5 --rocof 0.5 --nadir 59.5 --steady 0.2 --settle 0.02
```

The most extreme signed secant slope is calculated over sliding windows on piecewise-linear data. It differs from an instantaneous derivative. Samples must cover at least two intervals per window. The final time-weighted mean is checked only if the peak-to-peak variation in the tail is within the settling range. A null QSS flag is inconclusive.
