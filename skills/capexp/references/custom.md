# Planning with your own grid

Every solved custom scenario automatically produces topology PNG, SVG and PDF figures in added and installed capacity views, plus `topology.json` for the underlying bus/resource/line values. At the study root, open `CapExp_Topology.html` for an offline scenario selector and resource tables, or `CapExp_Topologies.pdf` for all figures. Bus positions are identical across scenarios and derived from the user's network. Generation totals exclude batteries; line additions and ratings are MW. Rendering needs Matplotlib 3.8+ and runs independently of ANDES. Validation alone creates no output. Regenerate a saved study with `python scripts/topology.py RUN_FOLDER` without changing the plan. Plot errors are recorded explicitly without discarding economics. See the repository's TOPOLOGY.md for output details and limits.

The three-bus files `CapExp_System_Template.xlsx` and `CapExp_System_Example.json` in assets describe the same synthetic day. The companion `CapExp_IEEE39_Template.xlsx` uses the same nine worksheets for the IEEE 39-bus network with 8,760 hourly records, nine generators and three batteries. Run either workbook through `--system` for automatic topology figures. For the IEEE case keep the optional Storage and Scenarios columns when copying data. The packaged three-bus ANDES parameters apply only to that example. There is no fixed number of buses, sites, technologies or hourly rows. Problem size is limited by available memory and solve time. Use one connected system per file and one or more scenarios. A single bus is valid.

## IEEE 39-bus workbook

The 2030 profiles start at hour 1 in Excel, equivalent to offset 0 in the research workflow. Each scenario targets an exact fraction of generator MW from solar, excluding storage. PV30 specifies gen_5. The other two events use the largest injecting generator or discharging battery. The workbook applies the notebook's coal cost coefficients to gen_slack at bus 39. All resources are sized from zero with mandatory site minimums, and lines are sized up to 2,000 MW at fixed reactance. Compare the resulting cost with gross annual cost. The notebook's 900 MVA offset does not impose a rating floor.

The four-hour batteries start at 400 MWh per site with a free terminal. If that initial energy is below 20% of the chosen energy capacity, the battery must charge to the floor during the first hour. For repeated short samples, consider a fractional starting SOC and restore. Changing either assumption changes the problem.

## SolarE50

Use `assets/IEEE39_SolarE50_Open.xlsx` for 50% annual solar energy with unrestricted PV and battery expansion. The single scenario has `basis=energy`, `relation=exact` and `solar=0.5`. Its numerator counts hourly solar dispatch after curtailment, including output sent to storage. Battery discharge receives no additional solar credit. The denominator is total demand.

```sh
python3 "$ROOT/scripts/plan.py" --system "$ROOT/assets/IEEE39_SolarE50_Open.xlsx" --primary-response --validate
python3 "$ROOT/scripts/plan.py" --system "$ROOT/assets/IEEE39_SolarE50_Open.xlsx" --primary-response --out solare50
```

In the stock case, Generators!I8:I11 are blank. Each solar site at buses 30, 32, 34 and 37 retains a 100 MW minimum. To compare with the capped energy case set all four maxima to 2500 in a copy and leave Scenarios unchanged. Use the [hourly reserve model](primary.md) for both runs. The PV50 scenario in the other workbook has a different target.

Report `solar_energy_pct` and `solar_capacity_pct` separately. Curtailment equals unused available solar MWh divided by the sum of dispatched and unused solar MWh. Check minimum gains and the number of hours without a reportable individual injection loss. The supplied profiles retain the benchmark ordering. Verify timestamps before interpreting evening production as local solar output.

## Preparing the data

Read START.HERE. Use the original Excel sheet names and row 7 headers beginning in B7. Edit values starting at B8. Append contiguous data rows as needed and remove unused sample rows. The Study sheet accepts only one input row at row 8. Other material there is a map. Paste calculated input values, as formulas and errors in input rows are rejected. Profiles can change its columns after hour. Empty optional tables may keep their headers. A JSON object uses the same table names, each with an array of records keyed by its headers. Use null for optional blanks. A diagnostic referring to Excel row 8 corresponds to the first JSON record.

IDs use up to 80 ASCII letters, digits, dots, hyphens and underscores. Start with a letter, digit or underscore. Match case. Integral numeric IDs become strings. Keep leading zeros by entering text. Use unique IDs within each table, unique unit IDs across both generator and storage tables, and scenario names distinct even ignoring case. Use no file paths. The Frequency keyword largest selects a dispatch-based event.

| Table | Values and units |
|---|---|
| Study | A system_id, a positive base_mva for line reactances, annual_hours and nominal_hz. A 50 Hz system is supported. Set annual_hours to the number of hours represented in the year, commonly 8760 or 8784. |
| Buses | bus_id, nonnegative load_mw, optional load_profile key. Demand is load_mw times that column times the scenario load_factor. A blank key means flat demand. For absolute hourly MW set load_mw to 1. A transit bus can have zero load. |
| Lines | Each line_id joins from_bus and to_bus. Enter positive x_pu, nonnegative existing_mw, max_new_mw and annual_usd_mw. The sum of existing_mw and max_new_mw must be positive. Zero existing MW allows full rating sizing on a fixed connection. The upgrade changes the symmetric transfer rating at fixed reactance. Parallel branches are allowed. Omit only on a one-bus system. |
| Generators | Enter unit_id, bus_id, technology, kind, renewable, existing_mw, min_new_mw, max_new_mw, annual_usd_mw, variable_usd_mwh and optional availability profile key. Use solar and wind for those groups, both with renewable set to yes and a required availability key. Other technology labels may also count as renewable with yes. Use no for nonrenewables. The kind is sync, ibr or other. It controls eligibility for frequency response. Blank availability gives unity. |
| Storage | Optional batteries use unit_id, bus_id, existing_mw, min_new_mw, max_new_mw, duration_h, annual_usd_mw including energy cost, charge_eff, discharge_eff, soc_floor and start_soc. Efficiencies must be positive and at most one. For a fractional start use 0 ≤ floor ≤ start ≤ 1. For an absolute start leave start_soc blank and supply start_mwh. Choose one starting value. The battery must fit its initial energy and meet the SOC floor at every hour end. Optional terminal defaults to restore for a cyclic schedule. Use free for an unrestricted final energy within the usual bounds. Discharge is positive in dispatch.csv. |
| Profiles | Use consecutive integers in hour starting at 1, one row per chronological hour. Add a column for each referenced load multiplier or plant availability. Shared profiles are allowed. Each column must be linked. No gaps or unused columns. Loads may exceed 1. Availability must be between 0 and 1. |
| Scenarios | One row per study. Specify name, positive load_factor, basis of capacity or energy, and relation of exact or at_least. Apply this relation to each nonblank renewable, solar and wind target. Optional storage_min_mw and storage_max_mw constrain total fleet power including existing batteries. Set them equal to fix the fleet total. Blank is unconstrained and zero is explicit. An optional trip field overrides Frequency.trip for this scenario when screening is enabled. |
| Frequency | Optional single row. Clear all its values or omit the table to disable the contingency screen. Supply calibrated parameters when available. See below. |

Enter percentages such as 68% in formatted Excel share cells or 0.68 in JSON. Profile availability is a fraction. All costs, power bounds and time series must be finite and nonnegative. For a fixed asset use zero new MW bounds. To represent alternative battery durations use distinct IDs with distinct all-in annual prices. Both can be built unless otherwise constrained. Reactances must be on the Study MVA base.

## Translating a conversation

For chat changes, generate complete replacement arrays for only the changed Scenarios and/or Frequency tables. Start from the user's existing rows, preserve settings they did not change, and show material overrides. Use the same JSON patch in both validation and optimization. This example requests two independent studies and turns off the optional frequency test.

```json
{
  "Scenarios": [
    {"name":"Base","load_factor":1,"basis":"energy","relation":"at_least"},
    {"name":"Clean","load_factor":1,"basis":"energy","relation":"at_least","renewable":0.68,"solar":0.2,"wind":0.15,"storage_min_mw":15}
  ],
  "Frequency": []
}
```

```bash
python3 "$ROOT/scripts/plan.py" --system "$FILE" --config "$PATCH" --validate
python3 "$ROOT/scripts/plan.py" --system "$FILE" --config "$PATCH" --out study
```

For changes to assets or profiles, make a separate system JSON using the same schema, preserve the source and document changes. Use system.json for exact normalized inputs from a previous solve. Never import paper defaults into a custom study. Flag remnants of the demo when the user intends a real network. If the user supplies another format, map only fields with unambiguous units and meanings, then validate. Request missing data together. Do not infer costs, branch ratings or dynamics.

## Interpretation and quality checks

- The economic problem minimizes annualized incremental generation, storage and line investment plus annualized generation dispatch cost. Existing capital is sunk. New capacity is continuous. Each supplied hour has weight annual_hours divided by row count for operating cost. A 24-hour study weighted by 365 represents a repeated day. Do not call it a chronological 8,760-hour run. Check for likely incomplete or truncated inputs when a year was requested.
- A capacity share uses installed generator MW excluding batteries. An energy share uses eligible generator dispatch divided by total demand MWh. Discharge is excluded to avoid double counting. Gross renewable generation may cover battery losses and can exceed served demand. No source tracking after charging is modeled. Solar and wind count within renewable. All demands must be served. There is no shedding penalty or relaxation.
- The network is lossless DC with a reference angle at the first listed bus. Operating limits include per-site availability, nodal balance, line ratings, charge and discharge power, and storage energy with separate efficiencies and a cyclic default. If the continuous solution charges and discharges the same site simultaneously, the solver enforces exclusive battery modes. It first tries a fixed feasible schedule of modes against the relaxed cost bound, then uses a mixed-integer program if necessary. The default planning model excludes reserves. Both modes omit new corridors, AC voltage, reactive power, unit commitment, ramping and network dynamic security.
- For exclusive storage modes and the structured primary-response LP the default relative cost tolerance is 0.0001 (0.01%). A feasible_bounded result is a feasible plan with a certified cost interval. Report its lower bound and gap to the feasible cost. Do not present that plan as an exact optimum or use an unresolved cost difference to rank competing options. Use `--gap 0` for the tightest solver test, subject to numerical tolerances and resource limits. The gap applies only to cost. Never relax physical operating limits or policy targets to close it.
- Read source.json, system.json, comparison.csv and each result.json. Check solver status, constraint and cost residuals, window size and weight. Distinguish investment and operation in USD/year, normalized cost per MWh of demand, total versus added MW and battery MWh. Use assets.csv and lines.csv for location results. Use hourly.csv, dispatch.csv, loads.csv, flows.csv and the optional charge.csv, discharge.csv and soc.csv for operating questions. An hour index is one-based. Line flow is positive from the listed origin. A structurally valid input can be infeasible. Read errors.json or stderr and preserve successful scenarios.

## Storage investment limits

Leave the **Storage** row's `max_new_mw` blank or null to omit a site addition ceiling. A numeric zero prohibits new power at that site. Leave **Scenarios** `storage_max_mw` blank or null to omit the total installed MW ceiling. These limits are independent. For least-cost sizing without power ceilings, clear both for every relevant site and scenario. Existing capacity, minimum additions, duration, initial energy, end-of-hour floors and terminal conditions still apply. For solar generators, a blank or null `max_new_mw` also leaves site MW open. Other generators and lines require finite maxima. With unbounded battery investment and conflicting modes, the solver can branch directly on hourly charge or discharge.

## Hourly upward primary reserve

Use [primary response](primary.md) and pass `--primary-response` during validation and planning to enforce aggregate RoCoF, nadir and steady frequency for every individual injection loss. Frequency is required. The optional IBR gains cap scheduled settings in this mode. For additional device limits append `ibr_m_max_s` and `ibr_inverse_droop_max` to the Generators and Storage headers. Only IBR rows and batteries accept values. The tighter of the common and device ceilings applies independently to each coefficient. Inspect inverter_limits.csv and controller_check.csv. It generates reserve, controller and outage tables and skips automatic ANDES. The following section describes the default workflow.

## Optional frequency screen and ANDES validation

For an automatic time-domain study with a matching parameter file, follow [the ANDES workflow](andes.md). The economic model remains separate.

Use trip equal to largest for dispatch, largest_capacity for installed MW among online machines or a specific online synchronous unit ID. A blank hour selects peak demand. The screen needs another synchronous unit online after the loss. Enter positive rocof_limit_hz_s, nadir_drop_limit_hz and steady_limit_hz as magnitudes. The nadir allowance must exceed the steady deviation. Use positive damping_pu and governor_s, turbine_fraction in [0,1], positive sg_m_s (M = 2H in seconds) and nonnegative sg_inverse_droop. Optional ibr_m_s and ibr_inverse_droop prescribe common controls or, if blank, request sizing. A 5% droop corresponds to inverse droop of 20. Example settings are illustrative.

The aggregate frequency base is the installed generator plus battery MW before the event, distinct from the network reactance base. Synchronous response uses positively dispatched, surviving sync units. The IBR allocation uses installed ibr and battery capacity, with upward response limited by available power and 60 seconds of usable stored energy at the start of the hour. Inspect response.csv, the 60-second frequency.csv and ideal versus headroom-limited checks. Limited RoCoF uses the maximum absolute derivative sampled every 0.05 s. The limiting steady estimate assumes sustained headroom. Large disturbances may be outside the small-signal model's range. These are separate post-dispatch screens. For a supplied dynamic simulation or measured trace, use the time-series procedure in inputs.md with the user's actual nominal frequency and thresholds. Never report a missing screen as a pass.

Run `python3 "$ROOT/scripts/verify_system.py"` for custom regression tests and `python3 "$ROOT/scripts/verify.py"` for the benchmark.
