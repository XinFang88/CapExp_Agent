# Evidence and modeling boundaries

P. Basnet and X. Fang, [“Frequency Stability Constrained Capacity Expansion Planning through Virtual Inertia and Droop Capacities Allocation of IBRs,”](https://ieeexplore.ieee.org/abstract/document/11562562) *2026 IEEE/PES Transmission and Distribution Conference and Exposition (T&D)*, Chicago, IL, USA, May 2026. [DOI 10.1109/TD48022.2026.11562562](https://doi.org/10.1109/TD48022.2026.11562562). The code and numerical inputs come from [Capacity_Expansion, revision 3d5898a](https://github.com/XinFang88/Capacity_Expansion/tree/3d5898ad38aee178875012140325bded0cf0abe1). The BSD license is retained in assets/LICENSE.txt.

The implementation transcribes the continuous network optimization into a sparse linear program. Inputs are the nominal bus demand, endpoints and reactances of all 46 in-service branches of case39.mat, plus the first 8,760 load_timeseries and PV_timeseries entries from system_hourly_load_fixed.csv and hourly_solar_gen.xlsx. Original SHA-256 digests are in assets/case.json. The series are aligned by row as in the notebook. Original data describe 2024 and have different total row counts. The 2030 labels are model timestamps. A weather-calendar alignment study would require separate data preparation.

## Economic model

Each hour balances generation plus net battery injection against demand. Lossless DC transfer factors map nodal injections to branch flows for the 39-bus network. Installed ratings bound the absolute flows at fixed reactance. The default economic solve omits AC voltage, reactive power, discrete commitment, contingencies and frequency constraints. The optional battery reserve case adds a peak-hour power and energy requirement. The generator and battery sizes are optimized totals. They are not incremental builds relative to the original MATPOWER generator ratings.

- Eq. (2) imposes an installed PV share among generators, excluding batteries. This agrees with the code and takes priority over language about annual energy in the introduction. Energy-share targets and one wind candidate are extensions.
- General studies now optimize storage power with no site or fleet maximum by default. Use the supplied annual.json or the paper command for historical limits. Explicit user limits remain in force.
- Original site bounds are 100 to 2,500 MW for four PV plants, 300 to 1,200 MW for four thermal units, 200 to 1,199 MW for the nuclear-labeled slack, and 200 MW to 1,000/800/800 MW for three battery sites. The spreadsheet's Solar_limits row is printed by the notebook but the model uses 2,500 MW per site. Battery sites in the notebook differ from Table I. The slack has coal coefficients in the notebook.
- Four-hour batteries have 100% charge and discharge efficiency, 400 MWh initial energy per unit, free terminal energy and a 20% minimum at each modeled hour. The initial state can be below the optimized floor, requiring first-hour charging. Flexible site minimums or changed duration use an initial state at the chosen floor. Signed power exactly represents the notebook's net charge/discharge under unity efficiency and zero throughput cost. Short windows multiply operating cost by 8760/hours while preserving chronological SOC. Free starting energy can materially bias short samples.
- The optimization charges total generation, storage and line annualized costs plus weighted marginal cost. The notebook reference offset is 46 × 900 × 568 = $23,515,200. Its solver objective subtracts this constant. The gross figure retains all line costs. The line investment variables can fall below 900 MVA by default. Total optimized ratings and increases above 900 MVA are reported separately. Mean system cost per MWh of demand is neither a market price nor technology LCOE.
- Auto uses SciPy HiGHS through 336 hours. For longer windows it eliminates the hourly balance and storage equations, applies a primal-dual interior point algorithm with banded temporal solves, and verifies a dual solution independently with HiGHS on nearly binding rows. Omitted dual multipliers are zero. A solution needs a primal-dual difference of at most the greater of $1 or one part per billion of objective, with scaled dual residual below 1e-7. Both methods check the original LP, all nodal balances, flows, SOC and cost accounting. A failed numerical solve does not prove infeasibility. Select --engine highs for a direct full LP solve when resources permit. Run scripts/verify.py for the small regression suite.

## Verified 8,760-hour notebook cases

Independent reconstruction using the included data. These are prior results, useful for comparison or a benchmark request. The notebook directly saves aggregate outputs for 50%. For changed assumptions run the tool.

| PV nameplate | PV MW | Battery MW | PV MWh / demand | Gross million USD/year | USD/MWh |
|---|---:|---:|---:|---:|---:|
| 30% | 2086.56 | 1031.61 | 12.76% | 2863.073 | 104.36 |
| 40% | 3061.10 | 1414.21 | 18.72% | 2877.979 | 104.90 |
| 50% | 4330.31 | 1833.38 | 26.19% | 2920.417 | 106.45 |

The saved 50% objective is $2,896,901,898.84. Total generator capacity is 8,660.624498 MW. Table II prints $2,907.35 million in both the generation and total columns at 50%. Adding the reported line amount gives about $2,920.42 million. At 40%, the printed components also do not add to the total. Do not silently rewrite the paper's numbers or call the gross amount investment alone.

## Frequency screen

The software implements a reduced-order interpretation of Eqs. (4) to (6). The system base is installed generation plus storage power. At peak load or a selected hour, trip one synchronous generator's actual dispatch. Include surviving synchronous units with positive dispatch above 0.001 MW as an approximation to online status. Ties for the largest dispatch are possible. Use explicit gen_5 if reproducing the paper's stated 30% trip.

Let y be frequency drop divided by nominal frequency. The ideal model obeys

    (M_sg + M_ibr) dy/dt = loss_pu - (D + F + K_ibr) y - u
    T du/dt = (K_sg - F) y - u

Here K means aggregate inverse droop and F is turbine_fraction times K_sg. IBR response is instantaneous. The steady-state condition sets required inverse droop. RoCoF gives an inertia lower bound. A Brent search raises inertia if needed to satisfy the analytical nadir at that droop. Machine settings use the same M and inverse droop for each IBR and system contributions scale with installed capacity. Fixed settings override the applied controls. The proposed pair still reflects joint sizing at the calculated droop.

Two 60-second simulations compare ideal and upward-limited response. The latter clips each response at available incremental power, including renewable curtailment and a battery limit based on start-of-hour energy above the floor sustained for 60 seconds. It allows canceling charge and caps turbine output increments. Steady frequency assumes persistent limits. The peak sampled absolute derivative uses 0.05 s spacing. Ignore extreme numerical excursions as physical predictions once the small-signal approximation fails. No protection, locational dynamics, detailed inverter controls, multi-hour energy recovery, AC contingency dispatch or network validation is included. Alternative economic dispatch optima can change headroom.

The full ANDES case, generator-specific parameters and all response criteria are absent. The supplied paper's Table III reports total M and inverse droop, then virtual portions, on system base. They are reference values only.

| PV | Total M | Total inverse droop | Virtual M | Virtual inverse droop |
|---|---:|---:|---:|---:|
| 30% | 39.79 | 44.87 | 35.22 | 35.62 |
| 40% | 31.79 | 39.51 | 28.39 | 31.98 |
| 50% | 24.25 | 34.11 | 21.51 | 28.09 |

Use controls calibrated to a specified model for new studies. Inspect user-supplied simulation traces separately and report provenance. No trace by itself validates every planning scenario.
