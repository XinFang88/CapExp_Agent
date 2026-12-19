# IEEE 39-bus planning inputs

[Download CapExp_IEEE39_Template.xlsx](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/cases/ieee39/input_data/CapExp_IEEE39_Template.xlsx) for a complete planning case. The workbook is self-contained. Save a copy, edit the yellow cells, and keep the row 7 headers and contiguous records starting at B8. The [three-bus example](../../threebus/) uses the same nine sheets and column order. Optional fields include initial MWh, terminal policy, trip override and per-inverter limits on virtual inertia and inverse droop.

**For 50% annual solar energy**, download [IEEE39_SolarE50_Open.xlsx](IEEE39_SolarE50_Open.xlsx). It shares the network, prices, profiles and operating assumptions of the template. Scenarios has one row named SolarE50 with `energy`, `exact` and a solar share of 0.50. The table below describes the original three-scenario template.

Clear `Generators!I8:I11` to remove the solar ceilings at buses 30, 32, 34 and 37. The supplied SolarE50 workbook already has these blanks. Its four minimum additions remain 100 MW. Enter 2500 at each site in a copy for the [capped energy comparison](../#solare50). A zero maximum prohibits new MW and conflicts with a positive minimum. Line and non-solar generator maxima still apply.

**Battery sizing.** Leave `Storage!F8:F10` (maximum new MW by site) and `Scenarios!J8:J10` (maximum installed battery MW by scenario) blank for unrestricted expansion. A zero is a binding limit. The optimizer pays $140,297.03 per MW-year, chooses at least 200 MW at each site, and assigns four MWh per MW. For comparison, [CapExp_IEEE39_Capped.xlsx](CapExp_IEEE39_Capped.xlsx) retains the original 1,000, 800 and 800 MW site limits and the 2,600 MW system limit.

| Sheet | Editable case data |
| --- | --- |
| Study | IEEE39, 100 MVA base, 60 Hz and 8,760 hours |
| Buses | 39 one-based bus IDs and demand in MW at the unit load multiplier |
| Lines | 46 branches with per-unit reactance and continuously sized ratings from 0 to 2,000 MW |
| Generators | Four solar and five synchronous sites, build limits, annual investment and dispatch costs |
| Storage | Three batteries at buses 38, 32 and 34, each with four hours of energy, unit efficiencies and a 20% floor |
| Profiles | 8,760 consecutive 2030 load multipliers and solar availability factors |
| Scenarios | PV50, PV40 and PV30 with exact solar shares of 50%, 40% and 30% of generator capacity, excluding storage |
| Frequency | Optional aggregate peak-demand trip screen, frequency limits and illustrative response parameters |
| START.HERE | Editing guide and operating assumptions |

## How to run

[Run SolarE50 with hourly reserve](../#solare50) using its separate workbook. For the PV50, PV40 and PV30 capacity targets use the commands below.

From the repository root, use a fresh output folder.

```sh
python CapExp.py grid cases/ieee39/input_data/CapExp_IEEE39_Template.xlsx --validate
python CapExp.py grid cases/ieee39/input_data/CapExp_IEEE39_Template.xlsx --primary-response --out runs/ieee39_excel
```

Validation reads all sheets without solving. The second command solves the three full-year scenarios with hourly upward reserve. Omit `--primary-response` for energy-only planning with the selected event screened afterwards. In primary mode, the `trip` field picks the reported trajectory. Constraints cover all individual injection losses. Leave gain limits blank only for an exploratory study. Each portfolio has its own topology, dispatch, line ratings and costs. Compare scenarios in `CapExp_Topology.html`, `CapExp_Topologies.pdf` and `comparison.csv`. The Excel route uses the general DC network solver. A full year can require substantial memory and time. To run a short test, copy the workbook and keep the desired consecutive rows starting at hour 1. Label the result as a weighted sample.

## How to interpret the case

- All generation and battery site minimums are mandatory investments. Existing MW is zero because the benchmark charges the full installed amount. Each branch remains connected at fixed reactance. Its full rating is priced at 568 USD per MW-year in the DC model. Compare gross annual costs. The notebook subtracts a constant 900 MVA reference per line from its objective.
- The nuclear unit at bus 39 uses the notebook's coal cost coefficients. Change both cost cells to test a different assumption.
- In Storage, `start_mwh` gives 400 MWh per site. Leave `start_soc` blank when using it. The first hour must end at or above the floor even when initial energy is lower. A `terminal` value of `free` allows any feasible ending charge. To model repeated days use a fractional `start_soc`, clear `start_mwh` and select `restore`.
- In Scenarios, `trip` overrides the Frequency setting for that row. PV30 trips gen_5 at bus 35. PV40 and PV50 use the largest injecting generator or discharging battery. Clear the Frequency input row to disable all screening.
- The [native ANDES decks](../decks/) and [published-study comparison](../) stay separate. The three-bus ANDES companion is specific to that grid.

## Sources and checks

[case.json](case.json) contains the bus and branch arrays. [profiles.csv](profiles.csv) contains the matched hourly series. [annual.json](annual.json) contains the three benchmark targets in percent. These files reproduce the original benchmark with battery ceilings. The Excel route reads the workbook directly. The [resource definitions](../../../skills/capexp/scripts/model.py) and [screen settings](../../../skills/capexp/scripts/frequency.py) supply the other defaults.

Run `python skills/capexp/scripts/verify_ieee39.py` to check each workbook input and compare a 24-hour solve of each scenario against the benchmark. Packaging checks for differences between case inputs and bundled copies.

Source data from [Basnet and Fang's research repository](https://github.com/XinFang88/Capacity_Expansion/tree/3d5898ad38aee178875012140325bded0cf0abe1) are distributed under the [BSD 3-Clause License](LICENSE.txt). See the [paper citation](../../../CITATION.cff).
