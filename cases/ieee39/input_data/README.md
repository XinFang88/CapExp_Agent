# IEEE 39-bus planning inputs

[Download CapExp_IEEE39_Template.xlsx](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/cases/ieee39/input_data/CapExp_IEEE39_Template.xlsx) for a complete planning case. The workbook is self-contained. Save a copy, edit the yellow cells, and keep the row 7 headers and contiguous records starting at B8. The [three-bus example](../../threebus/) uses the same nine sheets and column order. Three optional columns follow the standard columns.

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

From the repository root, use a fresh output folder.

```sh
python CapExp.py grid cases/ieee39/input_data/CapExp_IEEE39_Template.xlsx --validate
python CapExp.py grid cases/ieee39/input_data/CapExp_IEEE39_Template.xlsx --out runs/ieee39_excel
```

Validation reads all sheets without solving. The second command solves the three full-year scenarios. Each portfolio has its own topology, dispatch, line ratings and costs. Compare scenarios in `CapExp_Topology.html`, `CapExp_Topologies.pdf` and `comparison.csv`. The Excel route uses the general DC network solver. A full year can require substantial memory and time. To run a short test, copy the workbook and keep the desired consecutive rows starting at hour 1. Label the result as a weighted sample.

## How to interpret the case

- All generation and battery site minimums are mandatory investments. Existing MW is zero because the benchmark charges the full installed amount. Each branch remains connected at fixed reactance. Its full rating is priced at 568 USD per MW-year in the DC model. Compare gross annual costs. The notebook subtracts a constant 900 MVA reference per line from its objective.
- The nuclear unit at bus 39 uses the notebook's coal cost coefficients. Change both cost cells to test a different assumption.
- In Storage, `start_mwh` gives 400 MWh per site. Leave `start_soc` blank when using it. The first hour must end at or above the floor even when initial energy is lower. A `terminal` value of `free` allows any feasible ending charge. To model repeated days use a fractional `start_soc`, clear `start_mwh` and select `restore`.
- In Scenarios, `trip` overrides the Frequency setting for that row. PV30 trips gen_5 at bus 35. PV40 and PV50 use the largest dispatched synchronous generator. Clear the Frequency input row to disable all screening.
- The [native ANDES decks](../decks/) and [published-study comparison](../) stay separate. The three-bus ANDES companion is specific to that grid.

## Sources and checks

[case.json](case.json) contains the bus and branch arrays. [profiles.csv](profiles.csv) contains the matched hourly series. [annual.json](annual.json) contains the three benchmark targets in percent. These files are reference copies for the benchmark runner. The Excel route reads the workbook directly. The [resource definitions](../../../skills/capexp/scripts/model.py) and [screen settings](../../../skills/capexp/scripts/frequency.py) supply the other defaults.

Run `python skills/capexp/scripts/verify_ieee39.py` to check each workbook input and compare a 24-hour solve of each scenario against the benchmark. Packaging checks for differences between case inputs and bundled copies.

Source data from [Basnet and Fang's research repository](https://github.com/XinFang88/Capacity_Expansion/tree/3d5898ad38aee178875012140325bded0cf0abe1) are distributed under the [BSD 3-Clause License](LICENSE.txt). See the [paper citation](../../../CITATION.cff).
