# IEEE 39-bus case study

[SolarE50](#solare50) · [Editable Excel inputs](input_data/) · [Annual planning](#annual-planning) · [Virtual inertia and droop](#virtual-inertia-and-droop) · [Frequency comparison](#frequency-comparison) · [Run the study](#run-the-study) · [Data files](#data-files)

**What was reproduced.** Three new 8,760-hour optimizations recover the 36 installed capacities plotted in Figure 2 of [Basnet and Fang, IEEE PES T&D 2026](https://doi.org/10.1109/TD48022.2026.11562562) to within 0.02 MW of the vector readings. The gross annual costs agree with the printed totals at 30% and 40% PV. At 50%, the cost agrees with the component sum.

**What was reconstructed.** The [research repository](https://github.com/XinFang88/Capacity_Expansion/tree/3d5898ad38aee178875012140325bded0cf0abe1) provides planning data and code. The original modified ANDES input, controller settings beyond the published gains, frequency measurement definitions and raw traces were unavailable. This study starts with the [full ANDES 39-bus workbook](https://github.com/CURENT/andes/blob/v2.0.0/andes/cases/ieee39/ieee39_full.xlsx). It models each PV plant and each battery as a separate **REGF2 grid-forming inverter**. The results below describe that reconstruction.

**[Replay PV30, PV40 and PV50 directly in ANDES](#replay-the-three-native-andes-cases)** or [rebuild the annual plans and dynamic cases](#rebuild-from-the-planning-inputs).

## Edit the planning inputs

Download [CapExp_IEEE39_Template.xlsx](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/cases/ieee39/input_data/CapExp_IEEE39_Template.xlsx) to edit the network, generation, batteries, 8,760 hourly profiles, solar targets and frequency screen together. The [input folder](input_data/) includes the benchmark source tables, conventions and validation commands. The Excel workflow generates topology figures for every solved scenario. The research workflow below uses the original benchmark files and separate ANDES decks.

## SolarE50

### Individual injection security

[Annual results](results/SolarE50_AllInjections/comparison.csv) · [Capacities](results/SolarE50_AllInjections/assets.csv) · [February 3 largest hourly trips](results/SolarE50_AllInjections/feb03.csv) · [Energy audit](results/SolarE50_AllInjections/energy_audit.json)

The uncapped 8,760-hour solve supplies 13,717,378 MWh from solar, exactly half of annual load. It selects 12,285.74 MW of solar and 3,676.62 MW of four-hour storage at $3,866.65 million per year (relative solver gap 0.0000734%). Curtailment is 33.45%. The cost increase over the synchronous-only benchmark is $0.988 million per year.

All 54,077 individual exports above 1 kW passed the aggregate 60-second replay across all hours, including 20,136 solar, 16,337 battery and 17,604 synchronous trips. Maximum absolute RoCoF was 0.49999991 Hz/s, minimum replay nadir 59.74573 Hz and minimum steady frequency 59.80000043 Hz. The conservative nadir lower bound was 59.53514 Hz. At hour 801 the bus 34 PV trip falls to 873.40 MW with 830.92 MW of surviving inverter reserve and 82.14 MW of governor reserve. The replay nadir is 59.80956 Hz.

Each device is independent even at a shared bus. Charging-load loss and simultaneous outages are outside this upward-response study. The workbook has no hardware gain ceilings. Required common virtual inertia and inverse droop coefficients approach 120 s and 300, respectively. Verify these capabilities before treating the schedule as implementable. The replay uses aggregate dynamics.

![Annual plan with individual injection security](results/SolarE50_AllInjections/topology.png)

### Historical comparison with synchronous trips only

[Editable workbook](input_data/IEEE39_SolarE50_Open.xlsx) · [Study and topology](results/SolarE50/IEEE39_SolarE50_Open_Study.pdf) · [Annual comparison](results/SolarE50/annual_comparison.csv) · [Capacity by bus](results/SolarE50/capacity_by_bus.csv) · [Monthly energy](results/SolarE50/monthly_energy.csv)

SolarE50 requires exactly 50% of annual load from solar dispatch after curtailment. Charging from PV counts once. Discharge adds no solar credit. The solver selects solar additions at buses 30, 32, 34 and 37 without a site maximum and co-optimizes four-hour batteries, line ratings, generation and hourly upward reserve. The reference comparison keeps both energy targets at 50% and changes only the four solar maxima. The separate PV50 scenario targets generator nameplate share.

| Annual outcome | 2,500 MW per PV site | Uncapped PV |
|---|---:|---:|
| Dispatched solar / load | 50.00% | 50.00% |
| Solar MW | 10,000.00 | 12,275.16 |
| Synchronous MW | 5,480.17 | 4,566.46 |
| Battery MW | 4,820.22 | 3,678.09 |
| Battery MWh | 19,280.89 | 14,712.34 |
| Solar curtailment | 18.24% | 33.39% |
| Annual cost, million USD | 4,106.53 | 3,865.66 |

At buses 30, 32, 34 and 37 the selected solar capacities are 2,348.39, 2,894.75, 4,786.72 and 2,245.31 MW. Annualized investment falls by $270.90 million while operating cost rises by $30.03 million. The [solver record](results/SolarE50/result.json) reports a relative cost gap of 0.000098%. The benchmark profiles retain their original row order. Verify timestamp alignment before interpreting evening solar output as local time.

![Uncapped SolarE50 generation and battery MW by bus](results/SolarE50/topology.png)

### Reproduce the annual energy plan

Run from the repository root with the project dependencies. The final command also requires a C compiler named `cc`.

```sh
python CapExp.py grid cases/ieee39/input_data/IEEE39_SolarE50_Open.xlsx --primary-response --validate
python CapExp.py grid cases/ieee39/input_data/IEEE39_SolarE50_Open.xlsx --primary-response --out runs/solare50
python cases/ieee39/audit_solare50.py runs/solare50
python cases/ieee39/audit_primary.py runs/solare50 SolarE50
```

The agent uses `python skills/capexp/scripts/plan.py --system skills/capexp/assets/IEEE39_SolarE50_Open.xlsx` with the same switches. Open `runs/solare50/CapExp_Topology.html` to explore the allocation. The [energy audit](results/SolarE50_AllInjections/energy_audit.json) checks hourly nodal balances, flows, solar headroom, battery accounting and the target. For the capped comparison set Generators!I8:I11 to 2500 in a copy and run the first two commands with that file and a fresh output folder. The energy audit expects the supplied uncapped inputs.

In the historical synchronous-only run, all 17,576 synchronous trips above 0.001 MW passed the aggregate replay across 6,467 hours. Maximum absolute RoCoF was 0.4999999 Hz/s, minimum nadir 59.7456 Hz and minimum steady frequency 59.8000003 Hz. Of those trips, 243 used adaptive Radau integration for low surviving inertia. The remaining 17,333 used 20 ms RK4 steps. This leaves 2,293 hours without a reportable synchronous loss. These hours require separate inverter contingency and stability analysis. Device gain limits are unspecified. The scheduled maximum virtual inertia coefficient reaches 119.99 s and inverse droop reaches 299.98. The results depend on these capabilities and the aggregate model. The ANDES reconstructions below concern the original capacity cases.

## Expansion with hourly upward primary reserve

Use [the hourly frequency formulation](../../skills/capexp/references/primary.md) to plan primary response alongside investment and energy dispatch. From the repository root run

```bash
python CapExp.py grid cases/ieee39/input_data/CapExp_IEEE39_Template.xlsx --primary-response --validate
python CapExp.py grid cases/ieee39/input_data/CapExp_IEEE39_Template.xlsx --primary-response --out secured
python cases/ieee39/audit_primary.py secured
```

The optional last command uses a C compiler named cc to replay every active synchronous outage for 60 seconds, using a 0.02 s step or adaptive Radau integration when surviving inertia is low. It uses the original workbook limits and turbine model and writes replay.csv. The planning command already checks the continuous bounds, reserve envelopes and selected event.

### Optimized four-hour battery capacity

The editable workbook leaves both the system ceiling and each battery site's maximum blank. Each site retains its 200 MW minimum and 400 MWh starting energy. The same annual price, 20% energy floor, hourly data and frequency limits apply to both runs. Savings are measured against the **capped primary-response** case.

| PV | Bus 38 MW | Bus 32 MW | Bus 34 MW | Fleet MW | Energy MWh | Cost $M/yr | Saved $M/yr |
|---|---:|---:|---:|---:|---:|---:|---:|
| 30% | 675.42 | 1,141.41 | 791.62 | 2,608.45 | 10,433.82 | 2,970.059 | 0.167 |
| 40% | 500.04 | 1,203.49 | 1,061.86 | 2,765.39 | 11,061.56 | 2,972.953 | 3.939 |
| 50% | 486.98 | 1,192.66 | 1,207.93 | 2,887.58 | 11,550.31 | 2,983.769 | 19.822 |

[Annual comparison and frequency checks](results/optimized_storage.csv) cover 8,760 hours per scenario. The largest relative cost gap is 0.000415%. All 89,471 aggregate loss replays pass the 0.5 Hz/s, 59.5 Hz nadir and 59.8 Hz steady limits. Minimum replay frequencies are 59.6448, 59.6849 and 59.7114 Hz. PV50 has 40 hours with no synchronous loss above the 0.001 MW reporting threshold.

The highest virtual inertia coefficient and inverse droop still approach 120 s and 300 when reallocating inverter reserve at fixed dispatch. Enter actual gain limits in the Generators and Storage sheets and rerun before evaluating device feasibility. These results omit inverter outages and local AC dynamics.

### Original capped comparison

Repeat the commands above with [CapExp_IEEE39_Capped.xlsx](input_data/CapExp_IEEE39_Capped.xlsx) to restore the published study's site limits and 2,600 MW total. This table compares energy-only plans with hourly reserve under those limits.

| PV | Baseline $M/yr | With reserve $M/yr | Change | Events | Min replay Hz | Min steady Hz |
|---|---:|---:|---:|---:|---:|---:|
| 30% | 2,863.07 | 2,970.23 | +3.74% | 29,882 | 59.6445 | 59.8000 |
| 40% | 2,877.98 | 2,976.89 | +3.44% | 28,797 | 59.6516 | 59.8000 |
| 50% | 2,920.42 | 3,003.59 | +2.85% | 27,307 | 59.7057 | 59.8000 |

[Annual comparison and worst events](results/primary_response.csv) use the same workbook and gross cost basis in both plans. All three reserve plans reach the battery ceiling of 2,600 MW and 10,400 MWh. The largest cost gap to the lower bound is $5,326 per year. Maximum aggregate absolute RoCoF reaches 0.5000 Hz/s in all three cases. At 50% PV there are 91 hours without a dispatched synchronous unit above 0.001 MW. No synchronous loss is replayed in those hours. The selected peak trip falls from 1,200 to 1,199 MW in PV50 after redispatch.

All 85,986 events pass the aggregate limits under scheduled controls. The maximum machine settings approach M = 120 s and inverse droop = 300. The workbook leaves these limits blank. Supply equipment limits before interpreting the settings as feasible. Reserve has no explicit bid cost, so allocations, tiny dispatches and event counts may vary between equivalent solutions. This test excludes inverter outages and local network dynamics. The ANDES results below use the original economic plans.

## Annual planning

The scenarios in [notebook.json](notebook.json) impose an exact share of installed generator MW, excluding storage. Solar energy share uses demand as the denominator. The [planning model](../../MODEL.md) minimizes annualized capital costs and variable operating costs with hourly dispatch, DC transfers and four-hour batteries. It uses CapExp's structured LP solver with a separate HiGHS dual check. Peak demand is 5,856.4 MW at model time July 17, 2030, 17:00 in each run.

| Installed PV | PV (MW) | Battery (MW) | Battery (MWh) | PV energy | Cost (USD/MWh) |
|---|---:|---:|---:|---:|---:|
| 30% | 2,086.56 | 1,031.61 | 4,126.43 | 12.76% | 104.36 |
| 40% | 3,061.10 | 1,414.21 | 5,656.84 | 18.72% | 104.90 |
| 50% | 4,330.31 | 1,833.38 | 7,333.50 | 26.19% | 106.45 |

![CapExp capacities and Figure 2 estimates at all twelve sites](results/capacity.png)

The white diamonds are approximate readings of the bar heights in Figure 2. The largest absolute difference is 0.019 MW. This measures agreement with a graphic, with limited plotting precision. The [unit comparison](results/units.csv) preserves the estimate for every bar.

### Table II and annual cost

Amounts are in million USD per year. The last column subtracts the printed total from the run using unrounded results. The sum column adds the two printed components independently.

| PV | Printed generation | Printed lines | Component sum | Printed total | Run gross | Difference |
|---|---:|---:|---:|---:|---:|---:|
| 30% | 2,850.56 | 12.50 | 2,863.06 | 2,863.07 | 2,863.073 | +0.003 |
| 40% | 2,865.73 | 12.60 | 2,878.33 | 2,877.98 | 2,877.979 | −0.001 |
| 50% | 2,907.35 | 13.07 | 2,920.42 | 2,907.35 | 2,920.417 | +13.067 |

At 40% the components exceed the printed total by USD 0.35 million. At 50% the printed total repeats the generation entry. Both values are retained. Table II labels these amounts investment. The reconstructed gross objective includes operations, batteries and the full cost of optimized line ratings. The notebook subtracts a fixed USD 23.5152 million line reference. At 50%, subtracting that constant gives USD 2,896,901,898.90, within USD 0.06 of the saved notebook objective.

The [notebook layout](../../skills/capexp/references/study.md) places storage at 38, 32 and 34. Table I shows 38, 30 and 32. The study follows the code, including coal costs for the nuclear-labelled slack. The three primal–dual gaps are USD 2.21, 0.02 and 0.06, rounded. The maximum hourly nodal residual is below $10^{-8}$ MW.

## Virtual inertia and droop

The paper's Section IV settings are inputs to the replay. The comparison tests their capacity weighting and dynamic effect. It does not independently identify the original gains. Let $K=1/R$ and $B$ be total optimized generator plus battery MW, including the unit lost in the contingency. For each inverter of capacity $C_i$, its contributions under Eqs. (5) and (6) are $M_i C_i/B$ and $K_i C_i/B$. Every PV plant and battery in one scenario receives the same pair on its own MW base.

| PV | Base (MW) | Machine M (s) | Machine K | Table III virtual M | Run virtual M | Table III virtual K | Run virtual K |
|---|---:|---:|---:|---:|---:|---:|---:|
| 30% | 7,986.81 | 91.156 | 93.10 | 35.22 | 35.59 | 35.62 | 36.35 |
| 40% | 9,066.96 | 58.00 | 67.33 | 28.39 | 28.63 | 31.98 | 33.23 |
| 50% | 10,494.00 | 36.86 | 49.10 | 21.51 | 21.65 | 28.09 | 28.84 |

| PV | Table III required M | Run aggregate M | Table III required K | Run aggregate K |
|---|---:|---:|---:|---:|
| 30% | 39.79 | 54.84 | 44.87 | 46.91 |
| 40% | 31.79 | 45.40 | 39.51 | 41.84 |
| 50% | 24.25 | 35.99 | 34.11 | 35.70 |

The run aggregates are the implemented settings plus the contributions of four surviving synchronous machines. The table compares these with the paper's minimum requirements. Reweighting the rounded machine settings with the reconstructed capacities does not recover all the printed virtual contributions. The full workbook also assigns $M=100$ s to the equivalent at bus 39. Keeping that value materially increases total inertia. No gain or machine inertia was fitted to the figures.

### ANDES implementation

The plain `ieee39.xlsx` contains static data. The full workbook supplies ten machine sets, governors, exciters and stabilizers. [simulate.py](simulate.py) checks the workbook SHA-256 digest, all 46 branch pairs and reactances, and active demand at every bus. It retains the AC resistances, charging, taps, shunts and reactive loads. The planning constraint uses the optimized line ratings with the original reactances. The dynamic study checks frequency and devices without certifying AC branch security.

| Equipment | Buses | Model |
|---|---|---|
| Synchronous units | 31, 33, 35, 36, 39 | GENROU, TGOV1N, IEEEX1 and IEEEST from the workbook, resized |
| PV 1–4 | 30, 32, 34, 37 | Four REGF2 grid-forming converters |
| Storage 1–3 | 38, 32, 34 | Three separate REGF2 grid-forming converters |
| Frequency monitors | 1–39 | BusFreq with 20 ms filter and washout |

The `PV` sheet in ANDES denotes voltage-regulated power-flow injections. At buses 32 and 34 one voltage setpoint serves two separate converters. Active power is split by dispatch and reactive power by rating. Each unit is rated at 1.15 MVA per MW of optimized capacity, an assumption. At any initially overloaded site the AC calculation limits reactive power using a 99% MVA target and updates the voltage setpoint. Batteries cover AC losses in proportion to their one-minute upward margin. The annual schedule and costs stay unchanged.

[ANDES REGF2](https://github.com/CURENT/andes/blob/v2.0.0/andes/models/renewable/regf2.py) uses virtual synchronous machine control. With network base $S_b=100$ MVA, the case sets `mf` to $M_i C_i/S_b$, `wdrp` to $S_b/(K_i C_i)$ and `dd` to zero. This preserves the gain and inertia in the REGF2 frequency equation, which uses network-base active power. The resulting integration time constant is $M_i/K_i$. The code checks the converted coefficients on every unit. The actual converter speed channel is $60 + \Delta\omega_i/(2\pi)$ Hz, using the limited angular speed deviation `dw_y`.

The AC filter, voltage regulator and current regulator are reconstruction assumptions. On each converter base, filter resistance and reactance are 0.02 and 0.20 pu, the voltage PI gains are 3 and 2, current PI gains are 0.5 and 20, and reactive droop is 0.045. The transducer and output time constants are 5 ms. The [21 converter records](results/regf2.csv) give the exact ANDES inputs after conversion. The workbook triggers a GENROU warning for leakage reactance above subtransient reactance at 31, 33, 36 and 39. Those source values are preserved for review.

## Frequency comparison

All three primary REGF2 simulations initialized, disconnected the scheduled 1,200 MW at bus 35 and reached 60 s. **None reproduced the paper's passing frequency result.** Even the final frequencies fall outside the allowed 59.8–60.2 Hz band. The exact numerical differences depend on the dynamic data, available power and measurement definitions.

### What the figures show

The paper reports compliance. These are **approximate** readings of the most negative plotted RoCoF, lowest frequency and mean right endpoint across the curves. The plots do not identify each channel or the RoCoF window. Their endpoint readings are too close to 59.8 Hz to infer a new pass or fail from digitization.

| PV | Paper figure | Minimum RoCoF (Hz/s) | Nadir (Hz) | Endpoint (Hz) |
|---|---:|---:|---:|---:|
| 30% | 4 | ≈−0.461 | ≈59.767 | ≈59.801 |
| 40% | 5 | ≈−0.477 | ≈59.771 | ≈59.798 |
| 50% | 8 | ≈−0.494 | ≈59.790 | ≈59.799 |

### What ANDES measures

The 60 Hz simulation trips `gen_5` at 5 s. The paper names this unit for 30%. The replay uses the same trip for 40% and 50%, where `gen_3` and `gen_5` also tie at 1,200 MW. All three studies compare the paper's 0.5 Hz/s and 0.2 Hz steady-deviation limits. A 59.5 Hz nadir floor, a 0.5 s sliding RoCoF window, a 5 s final mean and a 0.02 Hz final peak-to-peak settling tolerance are explicit analysis choices.

| PV | Lowest bus Hz | Most negative bus Hz/s | Most positive bus Hz/s | Lowest machine Hz | Peak absolute machine Hz/s | Lowest final bus mean Hz |
|---|---:|---:|---:|---:|---:|---:|
| 30% | 58.771 | −0.299 | +2.344 | 59.742 | 0.504 | 59.742 |
| 40% | 58.772 | −0.307 | +2.373 | 59.690 | 0.582 | 59.743 |
| 50% | 58.739 | −0.260 | +2.407 | 59.631 | 0.507 | 59.746 |

**Why the signs matter.** The largest absolute local rate is a positive recovery at bus 35, measured from 5.0201 to 5.5201 s. The most negative 0.5 s bus slopes stay within 0.5 Hz/s in magnitude. The filtered voltage-angle signal dips sharply at the tripped bus. This response is sensitive to the filter, instantaneous angle change and time step. It cannot be interpreted as the system-wide rotor frequency. The switch-adjacent sample slopes are saved separately in [channels.csv](results/channels.csv).

Machine extrema span four surviving synchronous rotors and seven REGF2 speed channels. The synchronous center of inertia (COI) uses just the four surviving physical rotors. Its peak absolute 0.5 s rates are 0.163, 0.175 and 0.182 Hz/s. The [channel comparison](results/frequency.csv) keeps each group separate because no unique mapping to the paper’s ten curves is available.

![Bus 35 frequency, bus 36 rotor speed and surviving synchronous center of inertia with estimated paper nadirs](results/frequency.png)

### Storage droop and steady-state frequency

The 60 s replays increase the storage inverse-droop gain $K=1/R$ while keeping the original PV controls, dispatch, generator outage and network-base virtual inertia. For each battery, a gain multiplier $g$ divides the original REGF2 `wdrp` by $g$. It also divides the REGF2 time constant `mf × wdrp` by $g$. The multipliers below are ordered by **bus 38, 32, 34**.

| PV | Battery size | Gain multipliers | Baseline COI (Hz) | New COI (Hz) | Steady state | Battery ratings |
|---|---:|---|---:|---:|---|---|
| 30% | Original | 2.8 / 2.8 / 2.8 | 59.742 | 59.736 | FAIL | MW and MVA exceeded |
| 30% | +40% | 2.8 / 2.8 / 2.8 | 59.742 | 59.813 | PASS | Within limits |
| 40% | Original | 2.8 / 2.8 / 2.8 | 59.743 | 59.809 | PASS | MW and MVA exceeded |
| 40% | Original | 1.68 / 2.48 / 2.83 | 59.743 | 59.805 | PASS | Within limits |
| 50% | Original | 2.8 / 2.8 / 2.8 | 59.746 | 59.814 | PASS | Within limits |

Steady state requires the four surviving synchronous machines’ center of inertia (COI) and each of the 39 bus frequencies to average 59.8–60.2 Hz over the last five seconds, with a peak-to-peak range no greater than 0.02 Hz per channel. Battery checks cover MW, MVA and stored energy over the entire run. [Frequency and limit results](results/droop.csv) · [Individual battery settings and outputs](results/droop_units.csv)

**30% PV.** The AC operating point leaves 222.25 MW of battery headroom. With 2.8 times the gain, all three batteries exceed both MW and MVA ratings during the transient. Their combined extra output at 60 s is only 176.01 MW. The separate expansion sensitivity increases the original 1,031.61 MW by 412.64 MW and adds 1,650.57 MWh. It scales battery MW, MVA and four-hour energy ratings together, holding initial stored MWh fixed. It also recalculates reactive sharing and converter gains on the new ratings. On the larger battery bases the effective $K$ is 186.2, twice the original 93.1. The 40% expansion is illustrative. Its size and cost have not been optimized.

**40% PV.** Uniform gain increases overload the inverter at bus 38 and briefly exceed the active power rating at bus 32. Redistributing the response toward bus 34 removes both violations. The remaining margin is small at bus 38, where peak apparent power is 252.33 MVA against 252.79 MVA rated.

**All five runs fail the overall validation.** PV output exceeds available irradiance, synchronous output exceeds scheduled capacity limits, and local nadir and RoCoF at bus 35 violate the study criteria. A steady-state pass is conditional on this modeled response. The annual plans and original decks remain unchanged.

Run from the repository root with a fresh output directory. Each modified JSON deck, full trace and device audit is saved alongside its summary.

```sh
python cases/ieee39/replay.py --droop-factor 2.8 --out runs/droop/k28
python cases/ieee39/replay.py --pv 40 --site-gains 1.68 2.48 2.83 --out runs/droop/site
python cases/ieee39/replay.py --pv 30 --droop-factor 2.8 --size-factor 1.4 --out runs/droop/up
python cases/ieee39/droop.py runs/droop
```

### Storage inertia sensitivity

**No tested increase met the 0.5 Hz/s limit.** The table shows the signed bus 35 rebound in the same 500 ms window for each setting. A single violating window rules out a pass across all buses. The baseline decks retain the original gains.

| PV | Battery M before → after (s) | Baseline (Hz/s) | All batteries +25% (Hz/s) | All batteries +100% (Hz/s) |
|---|---:|---:|---:|---:|
| 30% | 91.156 → 113.945 | +2.344 | +2.349 | Unstable before trip |
| 40% | 58.000 → 72.500 | +2.373 | +2.381 | Unstable before trip |
| 50% | 36.860 → 46.075 | +2.407 | +2.414 | +2.432 |

The M column describes the 25% increase. Each trial scales only the selected battery REGF2 `mf` coefficients. PV controls, droop, dispatch, frequency filters and outage size stay fixed. [All 45 trials](results/inertia.csv) include three baselines, eight uniform increases per scenario and two increases per individual site (buses 38, 32 and 34). Factors of 10 and 100 are numerical stress tests. A maximum real eigenvalue of at least $10^{-6}$ per second disqualifies a case before the trip.

[The screening script](inertia.py) moves the trip from 5 s to 0.1 s after stationary initialization and stops at 0.65 s. It evaluates bus 35 from 20.1 to 520.1 ms after the trip. All three baseline slopes agree with the full 60 s runs within 0.00001 Hz/s. These short tests cannot certify a pass, settling or energy feasibility. Battery MW and MVA ratios are maxima over units and time in that short run. At 30% PV the 25% increase raises peak battery MW utilization from 102.9% to 104.2%.

The early dip changes by less than 0.00002 Hz with 25% more inertia. Frequency is slightly higher at the end of the window, increasing the positive slope. Before changing gains further, inspect the local voltage angle change and confirm how the paper measured frequency. Keep the bus limit separate from the synchronous center-of-inertia metric.

Run the screen or request a full replay with a chosen multiplier. To change one site, append e.g. `--site Storage_2` to the replay command. Modified JSON files go under the output directory.

```sh
python cases/ieee39/inertia.py --out inertia.csv
python cases/ieee39/replay.py --storage-factor 1.25 --out runs/storage125
```

### Can the resources deliver the response?

In the primary case the REGF2 power loop uses the optimized MW nameplate. The [device audit](results/units.csv) then compares output with the actual hourly solar resource and battery MW, MVA and energy limits. Solar is already at available output at peak. All four PV plants exceed resource availability during the event in every case. The extra simulated MW would require a separate energy source or pre-event curtailment. A grid-forming control law alone cannot provide that energy.

| PV | Battery margin before AC losses (MW) | Losses (MW) | Remaining margin (MW) | PV increase at 60 s (MW) | Battery increase at 60 s (MW) |
|---|---:|---:|---:|---:|---:|
| 30% | 344.42 | 122.16 | 222.25 | 477.8 | 201.4 |
| 40% | 590.41 | 101.84 | 488.57 | 504.1 | 232.9 |
| 50% | 931.07 | 91.22 | 839.85 | 513.8 | 217.5 |

Battery margin uses the smaller of nameplate discharge and the power sustainable for one minute from beginning-of-hour SOC above the 20% floor, less scheduled discharge. Each margin is below the 1,200 MW loss. The 30% case also exceeds the active limits of Storage 1 and 3. All batteries stay within their energy bounds. The synchronous machines also exhibit transient MW and MVA exceedances. Transient ratings and protection settings were unavailable.

![REGF2 solar and battery power increases after the outage](results/power.png)

### Numerical checks and sensitivities

[The sensitivity table](results/sensitivity.csv) preserves the solver status and assumptions separately from frequency and device verdicts. The 5 ms primary step is a maximum. ANDES shortens steps around events and during difficult iterations. All runs use the full workbook's constant-impedance conversion for the loads in time-domain simulation.

| Run | What changed | Result |
|---|---|---|
| `regf2` | Seven grid-forming converters with the published inertia and inverse droop | All three finish and fail the frequency and resource checks. |
| `coarse`, `fine` | 10 ms and 2.5 ms maximum steps | The verdicts persist. Halving the primary step changes the lowest bus frequency by at most 0.006 Hz and peak absolute window RoCoF by at most 0.011 Hz/s. |
| `default_loops` | Zero filter resistance and voltage integral gain 10, retaining base conversion | The pre-trip linearization has growing modes. The three integrations stop at 5.76, 5.88 and 6.05 s. All are inconclusive. |
| `ideal` | Classical voltage sources behind reactance with the same virtual swing and instantaneous droop, for comparison only | The runs end around 59.83 Hz, but have a positive pre-event mode and fail the bus and equipment checks. |
| `available` | Set each PV active-power controller's upper limit to irradiance-limited output and use ANDES QNDF for the stiff equations | Integration stops at 7.61, 8.10 and 6.47 s. These runs are inconclusive and have no final-frequency verdict. |

The two converter settings changed from `default_loops` to `regf2` were selected after examining unstable pre-event eigenvalues. The largest real part, excluding modes of magnitude below $10^{-5}$, changes from about +34 s⁻¹ to −0.137, −0.238 and −0.238 s⁻¹. The paper's inertia and inverse droop inputs stay fixed throughout. Pre-event linearization checks the local operating point. A nonconverged simulation cannot establish physical instability.

A direct comparison would need the original adjusted network, inverter and governor parameters, pre-trip reserves, channel labels, RoCoF estimator and raw time series. The reconstructed trajectories alone cannot resolve the difference from the paper.

## Run the study

Use a source checkout with Python 3.12. These commands run from the repository root. The desktop benchmark command continues to provide the fast aggregate screen. This separate case runner executes the full AC and dynamic study.

### Replay the three native ANDES cases

[PV30.json](decks/PV30.json) · [PV40.json](decks/PV40.json) · [PV50.json](decks/PV50.json) · [Source and license](decks/)

```sh
python -m pip install -r requirements.txt
python cases/ieee39/replay.py --out runs/ieee39-replay
```

The replay reads all seven REGF2 models and the event from each JSON file and uses [units.csv](results/units.csv) to audit deliverability. It skips Excel and annual planning. All three JSON replays reproduced the reported nadir, peak absolute window RoCoF and final frequency to three decimal places. Both runners set a Newton tolerance of $10^{-6}$ and a tiny-update cutoff of $10^{-10}$ to keep initialization consistent. Append `--pv 40` to replay a single penetration level.

### Rebuild from the planning inputs

```sh
python cases/ieee39/run.py --out runs/ieee39 --variants regf2
python cases/ieee39/verify.py runs/ieee39/results
```

The first invocation may generate ANDES symbolic code. The runner looks up `ieee39/ieee39_full.xlsx` in ANDES 2.0.0. If a distribution omits cases, [download the pinned workbook](https://github.com/CURENT/andes/raw/eda5163c9ee8d19945a1dd5d1771fec5da608c27/andes/cases/ieee39/ieee39_full.xlsx) and append `--case path/to/ieee39_full.xlsx` to the run command. The expected SHA-256 is `9c2048dc94201ee48ffe816de65d53831fa1f4b0e7fdf32f24c50f1017edcfe5`.

To repeat the full sensitivity study with the same audited schedules and generate the plots, run

```sh
python cases/ieee39/run.py --annual runs/ieee39/annual --out runs/ieee39-all
python cases/ieee39/verify.py runs/ieee39-all/results
python -m pip install matplotlib
python cases/ieee39/plot.py runs/ieee39-all
```

Use a new output directory for each study. The annual run writes full dispatch, SOC, transmission flows, solver checks and input hashes. Each completed dynamic run, for example `runs/ieee39/regf2/PV30/`, contains the generated ANDES JSON, initial linearization, raw frequency and device traces, channel metrics, resource checks and a summary. Both runners check the trip and use the same measurement definitions. The JSON decks let ANDES create the auxiliary PLLs on setup, matching the in-memory build. A successful process exit means the calculation finished. Check `overall` for the engineering verdict.

To check only the tables committed here, run `python cases/ieee39/verify.py`. The published runs used Python 3.12, ANDES 2.0.0, NumPy 2.3.5, SciPy 1.17.0 and pandas 2.2.3. Alternative optimal dispatches and numerical tolerances can affect the dynamic comparisons.

## Data files

| File | Contents |
|---|---|
| [Editable workbook](input_data/CapExp_IEEE39_Template.xlsx) and [source inputs](input_data/) | Planning system, hourly profiles, PV scenarios and aggregate screening assumptions |
| [paper.csv](paper.csv) and [fig2.csv](fig2.csv) | Tables II and III, machine settings, figure readings |
| [costs.csv](results/costs.csv) and [lines.csv](results/lines.csv) | Cost reconciliation, solver gaps and line ratings |
| [units.csv](results/units.csv) | Capacity, peak MW, initial battery energy, AC injections, converter settings and equipment limits |
| [allocation.csv](results/allocation.csv) and [regf2.csv](results/regf2.csv) | System-base contributions and ANDES inputs for all 21 converter instances |
| [frequency.csv](results/frequency.csv) and [channels.csv](results/channels.csv) | Signed extremes and measurements for all 153 channels across the three runs |
| [traces.csv](results/traces.csv) | Selected frequencies in Hz, with dense sampling near the event and fewer points elsewhere |
| [sensitivity.csv](results/sensitivity.csv) | Completion, limits, verdicts, pre-event modes and numerical sensitivities |

[read_figures.py](read_figures.py) reads the vector coordinates from the supplied manuscript. It calibrates Figure 2 from the 0 and 1,600 MW ticks and reads the lower extrema and mean endpoints across ten paths per frequency panel. Recheck with PyMuPDF 1.26.6 and `python cases/ieee39/read_figures.py Capacity_expansion.pdf runs/fig2.csv`. The PDF digest guard protects against using these path positions with a different layout. Neither paper access nor PyMuPDF is required for simulations.

### Reference

P. Basnet and X. Fang, [“Frequency Stability Constrained Capacity Expansion Planning through Virtual Inertia and Droop Capacities Allocation of IBRs,”](https://ieeexplore.ieee.org/abstract/document/11562562) *2026 IEEE/PES Transmission and Distribution Conference and Exposition (T&D)*, Chicago, IL, USA, 2026. [DOI 10.1109/TD48022.2026.11562562](https://doi.org/10.1109/TD48022.2026.11562562).
