# CapExp Agent

Use **ChatGPT desktop or Claude Desktop** to plan generation, storage and transmission investments, compare annual costs and check the frequency response after a generator outage. Bring your own grid in an Excel or JSON file, or start with the included examples.

[Topology figures](TOPOLOGY.md) · [Workflow](#workflow) · [Planning model](#mathematical-model) · [Virtual inertia and droop](#virtual-inertia-and-droop-allocation) · [ANDES validation](#frequency-stability-validation) · [Test systems](cases/) · [IEEE 39-bus results](cases/ieee39/) · [Research citation](#cite-the-research)

Every custom-system solve automatically generates topology figures for each scenario, with generation and battery capacity at each bus. Open `CapExp_Topology.html` to compare added and installed capacity, or use the PNG, SVG and combined PDF exports. See [topology output](TOPOLOGY.md).

## Editable planning inputs

| System | Excel template | Other inputs |
| --- | --- | --- |
| [IEEE 39-bus](cases/ieee39/) | [CapExp_IEEE39_Template.xlsx](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/cases/ieee39/input_data/CapExp_IEEE39_Template.xlsx) · 8,760 hours, PV50, PV40 and PV30 | [Network, hourly data and benchmark targets](cases/ieee39/input_data/) |
| [IEEE 39-bus SolarE50](cases/ieee39/#solare50) | [IEEE39_SolarE50_Open.xlsx](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/cases/ieee39/input_data/IEEE39_SolarE50_Open.xlsx) · 50% annual solar energy, 8,760 hours | [Uncapped PV and battery results](cases/ieee39/results/SolarE50/) |
| [Three-bus example](cases/threebus/) | [CapExp_System_Template.xlsx](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/cases/threebus/input_data/CapExp_System_Template.xlsx) · 24 hours, Reference, Clean68 and Growth | [JSON example and illustrative ANDES parameters](cases/threebus/input_data/) |

**Battery sizing is open in the current IEEE template.** Blank `Storage.max_new_mw` and `Scenarios.storage_max_mw` leave site and fleet MW to the optimizer. The three 200 MW site minimums and four-hour duration remain. Set explicit limits to study constrained sites. Use the [capped reference workbook](cases/ieee39/input_data/CapExp_IEEE39_Capped.xlsx) to reproduce the original limits. The [updated hourly reserve study](cases/ieee39/#expansion-with-hourly-upward-primary-reserve) reports costs, battery MW at each bus and frequency checks for all three annual scenarios.

All three workbooks use the same nine sheets and standard headers. Edit the yellow inputs starting at B8 and see START.HERE. The IEEE workbook adds optional battery starting energy, terminal conditions, scenario trip overrides and inverter gain limits. Desktop installs these workbooks in `~/CapExp/Inputs`. The [ChatGPT kit](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/downloads/CapExp-ChatGPT-0.1.6.zip) and Python kit include all three workbooks.

> Validate CapExp_IEEE39_Template.xlsx. Run PV50, PV40 and PV30 with my edits. Compare annual costs and show the capacity additions on each bus.

### SolarE50

> Run the uncapped IEEE 39-bus SolarE50 case with hourly primary response. Show solar and battery MW by bus, curtailment, annual cost and the network topology.

The [SolarE50 case study](cases/ieee39/#solare50) supplies exactly half of annual demand from dispatched solar. PV50 sets a 50% share of generator nameplate MW. Each solar site in SolarE50 retains its 100 MW minimum. Blank `Generators.max_new_mw` entries let the solver choose solar additions without a site ceiling. With --primary-response, every generator and net-exporting battery is tested individually without its own support. See the case study for hourly security results. The historical synchronous-only run selected 12,275.16 MW of solar and 3,678.09 MW of four-hour storage. Removing the four 2,500 MW ceilings reduced annual cost by $240.87 million and raised curtailment from 18.24% to 33.39%.

From a source checkout, run

```sh
python CapExp.py grid cases/ieee39/input_data/IEEE39_SolarE50_Open.xlsx --primary-response --validate
python CapExp.py grid cases/ieee39/input_data/IEEE39_SolarE50_Open.xlsx --primary-response --out runs/solare50
```

In the standalone Python kit use `IEEE39_SolarE50_Open.xlsx` directly in the kit folder. On desktop select this workbook and set `primary_response=True` and `andes='off'`. The [annual report](cases/ieee39/results/SolarE50/IEEE39_SolarE50_Open_Study.pdf) includes frequency limits, inverter assumptions and the network diagram.

## Install CapExp Desktop 0.2.7

**[Download for macOS](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/downloads/CapExp-macOS.zip)** · **[Download for Windows](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/downloads/CapExp-Windows.zip)** · [Checksums](downloads/SHA256SUMS.txt)

| Computer | Run after extracting the ZIP |
| --- | --- |
| Mac with Apple silicon or Intel | Double-click **Install CapExp.command** in Finder. |
| Windows 10 or 11, x64 | Double-click **Install CapExp.cmd** in File Explorer. |

1. Open your preferred desktop app once, sign in, then fully quit both desktop apps before installation. Either app is sufficient.
2. Download the ZIP for your computer using the links above, extract it and run the installer. Leave the window open while it downloads the software and performs a generator-trip test. The first run can take several minutes.
3. Open the **Start here** instructions shown when setup finishes. Restart the app and approve local tools if prompted.

These launchers are unsigned research previews. Your operating system or institution may restrict downloaded scripts. Review the [source](desktop/) and follow your organization's software policy. The installation needs internet access to GitHub, GitHub release assets and the Python package index. It uses your own account and requires no manual Python installation or shell commands.

## Workflow

ChatGPT or Claude translates your planning objectives into scenario inputs. CapExp solves each scenario locally. With a matching dynamic parameter file, it then runs ANDES on your grid for the selected generator outage.

<p align="center">
  <a href="docs/CapExp_Workflow.webp">
    <img src="docs/CapExp_Workflow.webp" width="520" alt="User-defined planning objectives → LLM interprets objectives → capacity expansion optimization → optimal capacity and dispatch → select operating point and contingency → calculate virtual inertia and droop requirements → ANDES time-domain simulation → check RoCoF, nadir and steady-state frequency → economic and stability report">
  </a>
</p>

[Open the full-size workflow figure](docs/CapExp_Workflow.webp) · [Prepare your grid](#use-your-own-system) · [Configure ANDES](skills/capexp/references/andes.md)

**For hourly primary reserve**, use [frequency-constrained expansion](skills/capexp/references/primary.md). CapExp schedules synchronous and inverter-based upward reserve with capacity and dispatch. It enforces sufficient aggregate RoCoF, nadir and steady frequency limits for the loss of each injecting generator or discharging battery in every hour. Virtual inertia and droop share inverter headroom. Storage must sustain response for 60 seconds.

```bash
python CapExp.py grid cases/ieee39/input_data/CapExp_IEEE39_Template.xlsx --primary-response --validate
python CapExp.py grid cases/ieee39/input_data/CapExp_IEEE39_Template.xlsx --primary-response --out annual_primary
```

In the Python download, use the workbook filename directly. Desktop users can request hourly primary response with `primary_response=True`. The Frequency sheet sets the limits. In this mode entered IBR gains are ceilings. Blank gains request design values that require equipment review. Inspect `reserve.csv`, `outages.csv`, the hourly gain files and `frequency.csv`. This mode skips automatic ANDES. Check the resulting operating point with matching dynamic controls separately.

**By default, frequency validation follows planning.** CapExp checks the rate of change of frequency (RoCoF), frequency nadir, quasi-steady-state frequency and device limits. A failed check leaves the investment plan unchanged. The built-in IEEE 39-bus command offers an [aggregate frequency model](skills/capexp/references/study.md#frequency-screen). The [IEEE 39-bus case study](cases/ieee39/) adds a separate ANDES simulation using the full network workbook.

## Mathematical model

The [custom-grid solver](skills/capexp/scripts/network_lp.py) chooses generation capacity $G_g$, battery power $P_s$, line ratings $F_\ell$ and hourly dispatch $p_{gt}$ together. For each asset $a$, installed capacity equals existing capacity plus the investment decision.

$$
X_a=X_a^0+\Delta X_a,\qquad \Delta X_a^{\min}\leq\Delta X_a\leq\Delta X_a^{\max}.
$$

### Annual cost

CapExp minimizes annualized investment in new capacity plus generation operating costs. The coefficients $k$ are annual costs per MW and $c_g$ is cost per MWh. Each row represents $\Delta t=1$ hour. The weight $w$ scales dispatch costs to the study year.

$$
\min C_{\mathrm{ann}} =
\sum_g k_g^G\Delta G_g+
\sum_s k_s^P\Delta P_s+
\sum_\ell k_\ell^F\Delta F_\ell+
w\Delta t\sum_{t,g}c_g p_{gt}.
$$

### Hourly power balance and transmission

At bus $i$, generation plus battery discharge $v_{st}$ minus charge $u_{st}$ supplies demand $D_{it}$ and net exports. The incidence matrix $A$ assigns positive flow to the sending bus.

$$
\sum_{g\in\mathcal{G}_i}p_{gt}+\sum_{s\in\mathcal{S}_i}(v_{st}-u_{st})-D_{it}
=\sum_\ell A_{i\ell}f_{\ell t}.
$$

Generator output is limited by availability $a_{gt}$. A line from $i$ to $j$ carries lossless DC flow at fixed reactance $x_\ell$.

$$
0\leq p_{gt}\leq a_{gt}G_g,\qquad
f_{\ell t}=\frac{S_{\mathrm{base}}}{x_\ell}(\theta_{it}-\theta_{jt}),\qquad
|f_{\ell t}|\leq F_\ell.
$$

### Battery operation

Each battery has fixed duration $\tau_s$ and energy capacity $E_s=\tau_sP_s$. Charging and discharging are mutually exclusive. By default the stored energy returns to its initial level at the end of the study. The IEEE workbook uses a fixed 400 MWh per battery and a free terminal. The following equations show the cyclic default.

$$
e_{st}=e_{s,t-1}+\Delta t\left(\eta_s^c u_{st}-\frac{v_{st}}{\eta_s^d}\right).
$$

$$
\rho_s E_s\leq e_{st}\leq E_s,\qquad e_{sT}=e_{s0}=\sigma_s E_s,\qquad u_{st}+v_{st}\leq P_s.
$$

### Renewable penetration

For renewables, wind or solar, choose a generator group $\mathcal{K}$ and target share $\alpha_K$. A **capacity target** measures the share of installed generator MW, excluding batteries. A **dispatched energy target** measures generation relative to demand in MWh, excluding battery discharge.

$$
\text{Capacity}\qquad
\sum_{g\in\mathcal{K}}G_g\geq\alpha_K\sum_{g\in\mathcal{G}}G_g.
$$

$$
\text{Energy}\qquad
\sum_t\sum_{g\in\mathcal{K}}p_{gt}\Delta t\geq\alpha_K\sum_t\sum_i D_{it}\Delta t.
$$

Use equality for an exact target. For example, the [annual IEEE 39-bus study](skills/capexp/references/study.md#verified-8760-hour-notebook-cases) with **50% solar capacity** supplied **26.19% of demand** from solar generation.

[Full equations, variable definitions and benchmark differences](MODEL.md) · [Planning model PDF](docs/CapExp_Mathematical_Model.pdf) · [Template fields and units](skills/capexp/references/custom.md)

### Hourly primary reserve

In primary mode the optimizer chooses one hourly reserve schedule covering each individual injection loss. It excludes the tripped unit, limits renewable response to available power and checks battery energy for 60 seconds. See [the six planning inequalities](MODEL.md#4-hourly-primary-reserve-and-frequency-constraints). Common and per-device ceilings jointly limit virtual inertia and droop. Inspect `inverter_limits.csv` and `controller_check.csv` for the applied limits and minimum common controller requirements at fixed dispatch.

## Virtual inertia and droop allocation

In the default post-planning screen, following [Sections III–IV of the paper](https://doi.org/10.1109/TD48022.2026.11562562), CapExp selects a generator outage after solving the expansion plan. At peak load or a specified hour, the lost dispatch divided by total installed generation and battery MW gives the per-unit deficit $\Delta p$. The tripped generator remains in the capacity base and contributes no post-trip response.

### System requirements

Let $M_S$ and $R_S$ denote the surviving synchronous machines' contributions. The paper uses $R_T$ for the capacity-weighted gain $K/R$, so a higher value means stronger response. The aggregate inertia and gain include virtual contributions from inverter-based resources (IBRs).

$$
M_T=M_S+M_V,\qquad R_T=R_S+R_V.
$$

For nominal frequency $f_n$ and aggregate damping $D_T$, the RoCoF limit $L_R$ and steady deviation limit $L_S$ give the lower bounds in Eqs. (4b)–(4c).

$$
M_{\mathrm{floor}}=\frac{f_n\Delta p}{L_R},\qquad
R_V^\star=\max\left(0,\frac{f_n\Delta p}{L_S}-D_T-R_S\right).
$$

At that droop setting, the screen checks the nadir drop against $L_N$ using Eq. (4a). Here $T$ is the turbine time constant and $F=\phi R_S+R_V$ includes the fast turbine fraction $\phi$ and instantaneous inverter droop. For a finite nadir at time $t_m$, the damping ratio $\zeta$ and natural frequency $\omega_n$ determine the decay of the transient.

$$
\frac{f_n\Delta p}{D_T+R_T}
\left(1+\sqrt{\frac{T(R_T-F)}{M_T}}e^{-\zeta\omega_n t_m}\right)\leq L_N.
$$

If the RoCoF lower bound already satisfies the nadir limit, it sets the required inertia $M_{\mathrm{req}}$. Otherwise, CapExp uses Brent's method to find the inertia that meets the nadir limit. Only the shortfall requires virtual inertia.

$$
M_V^\star=\max(0,M_{\mathrm{req}}-M_S).
$$

### Allocation to individual inverters

Let $\beta$ be participating IBR capacity divided by the system capacity base. With automatic sizing and $\beta>0$, each participating inverter receives the same settings on its own MW base. Its system contribution therefore scales with its installed capacity $S_j$.

$$
M_j^\star=\frac{M_V^\star}{\beta},\qquad
\left(\frac{K_j}{R_j}\right)^\star=\frac{R_V^\star}{\beta},\qquad
w_j=\frac{S_j}{\sum_{i\in\mathcal{I}}S_i}.
$$

Inverter $j$ contributes $w_jM_V^\star$ and $w_jR_V^\star$ on the system base. The [full derivation](FREQUENCY.md) covers the transfer function, Eqs. (3)–(6), the nadir calculation and the limits imposed by available power and battery energy.

## Frequency stability validation

For a custom grid with dynamic data, ANDES initializes the AC operating point and trips the selected generator. At every bus $b$, CapExp checks the measured frequency $f_b$, the selected RoCoF magnitude $r_b$ and the mean frequency $\bar f_b$ over the settled final interval.

$$
\min_{t_e\leq t\leq t_f} f_b(t)\geq f_n-L_N,\qquad
r_b\leq L_R,\qquad |\bar f_b-f_n|\leq L_S.
$$

The paper uses 60 Hz, a RoCoF limit of 0.5 Hz/s and a steady deviation limit of 0.2 Hz. Set the nadir allowance, measurement window and settling tolerance for your study. CapExp checks inverter MW and MVA, battery energy and rotor angle separation separately.

In the [three-bus example](FREQUENCY.md#6-worked-example), the ideal calculation meets all three limits. The simulated nadir also passes, but the local RoCoF, steady deviation and device checks fail. The figure shows how much the measured RoCoF changes when the same trace is evaluated over a longer interval.

![Three-bus example. The North bus reaches 59.7203 Hz. Its peak absolute RoCoF is 6.448 Hz/s between adjacent samples and 0.233 Hz/s over a sliding half-second window.](docs/CapExp_Frequency_Example.png)

[Frequency equations and worked example](FREQUENCY.md) · [Frequency model PDF](docs/CapExp_Frequency_Model.pdf) · [ANDES inputs and checks](skills/capexp/references/andes.md)

## IEEE 39-bus results

The [case folder](cases/ieee39/) compares three fresh 8,760-hour optimizations against the [paper](https://doi.org/10.1109/TD48022.2026.11562562). PV share is installed PV divided by generator MW, excluding storage. Costs are in million USD per year. The ANDES columns report the worst of 39 filtered bus measurements. RoCoF uses a sliding 0.5-second window. Final frequency is the mean over the last five seconds.

| PV share | PV MW | Battery MW | Table II total | Run total | Bus nadir (Hz) | Peak absolute RoCoF (Hz/s) | Final mean (Hz) |
|---|---:|---:|---:|---:|---:|---:|---:|
| 30% | 2,086.56 | 1,031.61 | 2,863.07 | 2,863.07 | 58.771 | 2.344 | 59.742 |
| 40% | 3,061.10 | 1,414.21 | 2,877.98 | 2,877.98 | 58.772 | 2.373 | 59.743 |
| 50% | 4,330.31 | 1,833.38 | 2,907.35 | 2,920.42 | 58.739 | 2.407 | 59.746 |

**Planning agrees with Figure 2.** All 36 capacities agree within 0.02 MW of the digitized bars. At 50%, the run matches the sum of the two printed components. Table II repeats the generation cost in the total column.

**The ANDES reconstruction does not reproduce the paper’s frequency pass.** Four solar plants and three batteries use **REGF2 grid-forming inverters**. After a 1,200 MW trip, all three final frequencies fall below 59.8 Hz, the local rebound exceeds 0.5 Hz/s and the simulated PV output exceeds the power available at the modeled irradiance. The original calibrated deck and measurement definitions are unavailable. The local dip at bus 35 differs from the surviving machines’ speed response.

[Storage droop results](cases/ieee39/#storage-droop-and-steady-state-frequency) show how stronger primary response brings the final mean above 59.8 Hz at 40% and 50% PV. At 30% PV, only the separate battery expansion scenario meets this target. Local frequency and generation limits still fail.

[Storage inertia sensitivity](cases/ieee39/#storage-inertia-sensitivity) covers 42 increases across the three scenarios. Raising battery inertia by 25% slightly increases the bus 35 rebound in every case.

![ANDES bus and rotor frequencies for the three PV shares, with nadirs estimated from the paper](cases/ieee39/results/frequency.png)

[Compare with Tables II–III and Figures 2, 4, 5 and 8](cases/ieee39/) · [Open the three native ANDES decks](cases/ieee39/decks/) · [Run the cases](cases/ieee39/#run-the-study) · [Browse test systems](cases/)

## Desktop examples and setup

### Ask for a first study

> Use CapExp to validate QuickCheck.json, run ANDES and check the finished job. Show the lost MW, frequency nadir, peak absolute RoCoF and whether the case passes.

The small 50 Hz test loses 0.5 MW and should pass near 49.987 Hz with a peak absolute RoCoF near 0.130 Hz/s. Open **CapExp → Checks** in your home folder to see the installation receipt and first HTML report.

> Use CapExp_System_Template.xlsx with its companion parameter file. Compare all three scenarios, their annualized costs, energy shares and storage needs. Run ANDES, explain the failed limits and give me the report path.

The larger example deliberately exercises the reporting of violations. A completed simulation may fail an engineering criterion. A case where the outage leaves no online synchronous generator is inconclusive in this version.

### Connect the desktop app

| App | What to check after restarting |
| --- | --- |
| ChatGPT desktop | In a local conversation, choose **CapExp Desktop** in the @ menu. If needed, open **Plugins**, choose the local source shown by setup and select **Install**. The installer uses the Codex plugin command when available. |
| Claude Desktop | Look for **capexp-desktop** among local tools. If Claude was missing at setup, open it once, quit fully and run the installer again. |
| Either | Ask the assistant to call `capexp_systems`. Check that it reports the Inputs folder and the two test systems. Local tool availability depends on the app version and administrator settings. |

For more detail see [OpenAI's local plugin guide](https://developers.openai.com/plugins/build/plugins) and [Claude Desktop local server setup](https://modelcontextprotocol.io/docs/develop/connect-local-servers). Each app uses its own account. CapExp makes no external LLM API calls. The numerical simulation runs locally. Your chat provider can process prompts and tool responses. Use only data approved for that service.

### What the installer sets up

- A private Python 3.12 installation under `~/.capexp` using [uv](https://docs.astral.sh/uv/), along with NumPy, pandas, SciPy, openpyxl, ANDES 2.0.0 and the MCP Python SDK. The installer checks the uv and CapExp downloads against embedded SHA-256 values.
- **Planning uses SciPy and HiGHS. PyPSA is not required.** ANDES provides the AC initialization, generator trip and time-domain checks.
- A local tool server shared by both clients. The server communicates over standard input and output. It starts on demand and accepts grid filenames inside the Inputs folder.
- A personal ChatGPT plugin catalog entry and, when Claude is detected, a Claude Desktop configuration entry. Setup backs up changed settings alongside the originals. Existing templates, unrelated settings and study folders are preserved.

### Bring your own grid

Place an Excel workbook or system JSON in **CapExp → Inputs** under your home folder. Ask the assistant to validate it and generate an ANDES parameter template. Review the parameters and keep `my_grid.xlsx` and `my_grid.andes.json` together. Ask for a planning-only study when you have no dynamic data. Results are stored by job ID in **CapExp → Runs**. Keep the job ID for follow-up questions.

> For my_grid.xlsx, compare minimum renewable energy shares of 60% and 75% with at least 15 MW of storage. Keep demand unchanged. Report solver gaps and total annual cost. Trip the largest dispatched synchronous unit at peak demand and check frequency limits with ANDES.

### Troubleshooting and removal

If setup stops, check the error in its window. It tests a full ANDES run before connecting the apps. If a client configuration needs review, check the message in **Start here**. Existing files with invalid JSON or conflicting CapExp entries are left unchanged. A repeat installation checks the existing release and keeps completed studies. If a launcher reports a checksum mismatch, download a fresh ZIP from this page.

To remove the desktop integration, uninstall CapExp Desktop in the ChatGPT plugin list, quit both apps, and remove only the `capexp-desktop` entries in `~/.agents/plugins/marketplace.json` and Claude's `claude_desktop_config.json` if present. Remove `~/.capexp` once you no longer need the runtime. The separate `~/CapExp` folder holds your data and results. On Windows, `~` means your user profile.

## Optional command-line workflow

Skip this section if you use the desktop installers. The [standalone Python kit](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/downloads/CapExp-Python-0.1.6.zip) contains the numerical program, templates and requirements, including automatic topology figures. Extract it, open a terminal there and use an activated Python 3.12 environment.

```sh
python -m pip install -r requirements.txt
python CapExp.py grid CapExp_System_Template.xlsx --validate
python CapExp.py grid CapExp_System_Template.xlsx --out demo
```

The validation command checks the data. The final command optimizes the portfolios and runs ANDES because the companion JSON file is present. Initial model preparation can take several minutes. Choose a fresh output directory for each run.

| Check | Expected result |
| --- | --- |
| Input validation | Demo_3bus with 24 hourly profiles and three scenarios |
| Planning | Reference, Clean68 and Growth in `demo/comparison.csv` |
| Dynamic simulation | Each scenario's `andes_result.json` reports `completed: true` and `trip_verified: true` |
| Engineering limits | The illustrative example produces violations. A completed simulation can report FAIL. |
| Report | Open `demo/CapExp_ANDES_Validation.html` in a browser |

A nonzero program exit or incomplete simulation requires investigation. Review solver status, optimality gap, resource violations and frequency limits separately.

For the editable IEEE 39-bus case in the Python kit, run the following commands. The second command solves three annual cases and creates a topology viewer, PDF and scenario files. The workbook includes an aggregate screening model. For the research time-domain workflow, see the [IEEE 39-bus study](https://github.com/XinFang88/CapExp_Agent/tree/main/cases/ieee39).

```sh
python CapExp.py grid CapExp_IEEE39_Template.xlsx --validate
python CapExp.py grid CapExp_IEEE39_Template.xlsx --out ieee39_excel
```

## Use your own system

Start from the [Excel workbook](https://github.com/XinFang88/CapExp_Agent/blob/main/cases/threebus/input_data/CapExp_System_Template.xlsx) or [JSON example](https://github.com/XinFang88/CapExp_Agent/blob/main/cases/threebus/input_data/CapExp_System_Example.json). See the [data dictionary](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/references/custom.md) for required fields, units and constraints. These files and the [illustrative ANDES parameters](https://github.com/XinFang88/CapExp_Agent/blob/main/cases/threebus/input_data/CapExp_System_Template.andes.json) are included in the Python kit.

1. Save your workbook as `my_grid.xlsx`. Replace the example network, generators, storage, profiles, scenarios and frequency event. Retain worksheet names, headings and consistent IDs. Specify whether each percentage means an energy share or a capacity share.
2. Validate the data and generate an editable file with your grid's IDs.

```sh
python CapExp.py grid my_grid.xlsx --andes off --validate
python CapExp.py grid my_grid.xlsx --andes-template my_grid.andes.json
```

3. Review and replace the illustrative parameters with network, machine and controller data for your system. Check the event, timing and limits using the [ANDES guide](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/references/andes.md).
4. Keep both files in one folder. Run the combined study.

```sh
python CapExp.py grid my_grid.xlsx --validate
python CapExp.py grid my_grid.xlsx --out study_01
```

Add `--andes off` for planning alone. For a separate dynamic parameter file, specify `--andes PATH`. The companion uses CapExp's parameter schema. A generic ANDES case requires mapping to that schema.

### Questions to try in ChatGPT or Claude

- “Compare a 60% and a 75% minimum renewable energy share. Hold demand fixed and report new wind, solar, storage MW and MWh, and annual costs.”
- “Which lines need expansion in the higher-renewables case? Show the congested hours.”
- “Simulate loss of the largest injecting generator or discharging battery. Check the frequency limits and whether the proposed inverter response exceeds power or energy limits.”

## Install the command-line tool directly from GitHub

In an activated Python 3.12 environment, the following installs the `capexp` command. This route supports users who only need the numerical tools. These commands create an illustrative grid in the current directory. Use an empty folder to keep existing files safe.

```sh
python -m pip install https://github.com/XinFang88/CapExp_Agent/archive/refs/heads/main.zip
capexp example > grid.json
capexp grid grid.json --validate
capexp grid grid.json --andes-template grid.andes.json
capexp grid grid.json --out demo_cli
```

## Interpretation and reproducibility

The [research notebook](https://github.com/XinFang88/Capacity_Expansion/blob/3d5898ad38aee178875012140325bded0cf0abe1/Capacity39_final.ipynb) builds the planning problem with PyPSA and calls Gurobi. CapExp Agent has its own [explicit mathematical formulation](MODEL.md) in Python. Its custom-grid solver uses SciPy and HiGHS. Its IEEE 39-bus mode also has a structured solver for longer horizons. Neither PyPSA nor a Gurobi license is needed to run the agent. ANDES runs after planning for custom grids and the [standalone 39-bus study](cases/ieee39/).

The planning model uses DC network constraints, annualized investment and operating cost. The synthetic day represents 8,760 hours through weighting. It cannot establish chronological full-year performance. For custom systems the ANDES step constructs a dynamic AC operating point for the selected contingency. Review headroom, power, energy and MVA limits alongside nadir, RoCoF and post-event frequency. One simulated contingency cannot establish system-wide security.

The default [IEEE 39-bus workflow](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/references/study.md) uses a separate aggregate frequency calculation. See [benchmark input options](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/references/inputs.md) and [reserve checks](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/references/reserve.md). The example controls are illustrative. Exact reproduction of published dynamic traces requires the original calibrated dynamic data.

### Development

The numerical source lives in `skills/capexp/`. The desktop bridge and installers live in `desktop/`. Use `python tools/check.py` to run the model regression suite. To build the installers, run `python desktop/build.py`. In a development environment with the numerical requirements and `mcp>=1.25,<2`, run `python desktop/check.py` to test the packaged workflow, protocol, settings merges and ANDES response. See [the installer design and tests](desktop/README.md).

## Cite the research

P. Basnet and X. Fang, “[Frequency Stability Constrained Capacity Expansion Planning through Virtual Inertia and Droop Capacities Allocation of IBRs](https://ieeexplore.ieee.org/abstract/document/11562562),” *2026 IEEE/PES Transmission and Distribution Conference and Exposition (T&D)*, Chicago, IL, USA, May 2026. [DOI 10.1109/TD48022.2026.11562562](https://doi.org/10.1109/TD48022.2026.11562562).

[IEEE Xplore](https://ieeexplore.ieee.org/abstract/document/11562562) · [BibTeX](citation.bib) · [GitHub citation metadata](CITATION.cff)

The capacity expansion model and benchmark data are adapted from [Capacity_Expansion](https://github.com/XinFang88/Capacity_Expansion/tree/3d5898ad38aee178875012140325bded0cf0abe1). The original [BSD 3-Clause notice](LICENSE) is retained. Dynamic simulation uses [ANDES](https://docs.andes.app/).
