# The capacity expansion model in CapExp

With primary response enabled, enforce all six frequency inequalities for every single generator and battery in each hour. Use dispatched MW for a generator and discharge minus charge for a battery. A negative injection creates no upward deficit. Omit the lost unit from all reserves, inertia and droop. The recovery envelope also applies to inactive candidates as a conservative restriction. Report positive injections above 0.001 MW in outages.csv. Treat each site as one unit, with colocated devices independent. Check scheduled gains against equipment capabilities. The intact-grid aggregate model does not certify AC stability or cover the overfrequency caused by losing a charging load.


[Workflow](README.md#workflow) · [Planning PDF](docs/CapExp_Mathematical_Model.pdf) · [Virtual inertia, droop and frequency validation](FREQUENCY.md) · [Frequency PDF](docs/CapExp_Frequency_Model.pdf) · [Input fields and units](skills/capexp/references/custom.md)

CapExp constructs a deterministic optimization problem for each scenario. The language model translates the user's objectives into data and explains results. The numerical code builds and solves the constraints. Different scenarios have independent investments. There is no shared first-stage plan or probability weighting across scenarios.

The [original notebook](https://github.com/XinFang88/Capacity_Expansion/blob/3d5898ad38aee178875012140325bded0cf0abe1/Capacity39_final.ipynb) uses PyPSA and Gurobi. The agent separately implements the planning problem. [User grids](skills/capexp/scripts/network_lp.py) use a sparse expansion program and a structured solver or HiGHS. The [IEEE benchmark](skills/capexp/scripts/model.py) uses a separate linear program. With `--primary-response`, the grid program schedules upward reserve and enforces aggregate frequency limits while choosing investments and dispatch. The default workflow evaluates the selected trip after planning.

## 1. Investment and operating cost

The following model applies to an Excel or JSON grid. Let $i,g,s,\ell,t$ index buses, generators, storage units, transmission lines and hours. Each row represents $\Delta t=1$ hour. The number of rows is $T$, and the annual horizon is $H$ hours. The uniform weight $w=H/(T\Delta t)$ converts modeled variable costs to annual costs. For 24 rows and 8,760 annual hours, $w=365$. State-of-charge dynamics advance by one hour per row.

### Decision variables

| Decision variable | Meaning | Unit |
| --- | --- | --- |
| $\Delta G_g$, $\Delta P_s$, $\Delta F_\ell$ | Added generator capacity, battery power and line rating | MW |
| $G_g$, $P_s$, $F_\ell$ | Installed generator capacity, battery power and line rating | MW |
| $p_{gt}$ | Generator dispatch | MW |
| $q_{it}$ | Upward primary reserve per participating resource in hourly primary mode | MW |
| $u_{st}$, $v_{st}$ | Battery charging and discharging power | MW |
| $e_{st}$ | Stored energy at the end of the hour | MWh |
| $f_{\ell t}$ | Signed line flow | MW |
| $\theta_{it}$ | Bus voltage angle | rad |
| $z_{st}$ | Battery mode when binary variables are needed | 0 or 1 |

Installed capacities in MW are $G_g$ for generation, $P_s$ for storage power and $F_\ell$ for a line rating. Superscript 0 denotes existing capacity. For any asset $a$, let $X_a$ represent its corresponding installed capacity.

$$
X_a=X_a^0+\Delta X_a,\qquad \Delta X_a^{\min}\leq\Delta X_a\leq\Delta X_a^{\max} .
$$

The upper inequality applies only when a maximum is specified. A blank or null `max_new_mw` omits the site ceiling for a battery or solar generator. Other generators and lines require finite maxima. Zero permits no new MW there. The lower addition bound for lines is zero. Generation and storage may have mandatory additions. Retirements are excluded. If duration $\tau_s$ is fixed in hours, storage energy capacity is $E_s=\tau_s P_s$ MWh. Power and energy capacity cannot be sized independently.

### Annual objective

For annualized investment prices $k$ in USD per MW-year, marginal costs $c_g$ in USD per MWh and generator dispatch $p_{gt}$ in MW, minimize

$$
\min\ C_{\mathrm{ann}}=\sum_g k_g^G\Delta G_g+\sum_s k_s^P\Delta P_s+\sum_\ell k_\ell^F\Delta F_\ell+w\Delta t\sum_{t,g}c_g p_{gt}.
$$

The internal LP can price total capacities and subtract the fixed existing-capacity cost afterward. This constant does not affect the optimizer. The reported cost per MWh is $C_{\mathrm{ann}}/(w\Delta t\sum_{i,t}D_{it})$.

[Equation (1) in the paper](https://ieeexplore.ieee.org/abstract/document/11562562) allows separate storage MW, MWh and discharge costs. The custom-grid implementation uses a single annualized MW price and no storage throughput cost. For fixed duration, prices $k_s^{\mathrm{power}}$ and $k_s^{\mathrm{energy}}$ can be combined as $k_s^P=k_s^{\mathrm{power}}+\tau_s k_s^{\mathrm{energy}}$.

## 2. Hourly dispatch and network constraints

### Demand, availability and curtailment

At bus $i$, $D_i^0$ is the base demand, $L_{it}$ is the normalized profile and $\lambda$ is the scenario load multiplier. The available fraction of generator $g$ is $a_{gt}$. Constant profiles default to one where the input schema permits.

$$
D_{it}=\lambda D_i^0 L_{it},\qquad 0\leq p_{gt}\leq a_{gt}G_g .
$$

Available renewable output may be curtailed. The difference $a_{gt}G_g-p_{gt}$ is unused availability. Every unit of modeled demand must be served. There is no load-shedding variable.

### Nodal power balance

Let $u_{st}$ and $v_{st}$ denote nonnegative charge and discharge power. A positive flow $f_{\ell t}$ goes from the sending bus to the receiving bus. The incidence coefficient $A_{i\ell}$ is +1 at the sending bus, −1 at the receiving bus and zero elsewhere. At every bus and hour,

$$
\sum_{g\in\mathcal{G}_i}p_{gt}+\sum_{s\in\mathcal{S}_i}(v_{st}-u_{st})-D_{it}=\sum_\ell A_{i\ell}f_{\ell t}.
$$

### Lossless DC power flow

For line $\ell=(i,j)$ with fixed per-unit reactance $x_\ell$, network base $S_{\mathrm{base}}$ and voltage angles $\theta$ in radians,

$$
f_{\ell t}=\frac{S_{\mathrm{base}}}{x_\ell}(\theta_{it}-\theta_{jt}),\qquad -F_\ell\leq f_{\ell t}\leq F_\ell,\qquad \theta_{1t}=0.
$$

The reference angle is fixed at the first listed bus. Upgrading a line increases its rating while keeping reactance unchanged. The model uses the supplied connected topology. It does not optimize candidate circuit routes, AC voltage, reactive power or network losses.

### What the solver certifies

The [custom-grid solver](skills/capexp/scripts/network_lp.py) starts with a continuous relaxation. If the schedule already respects exclusive storage operation, it can accept the LP solution. Otherwise it tests a fixed-mode solution against the LP lower bound. If this cannot certify the requested gap, it introduces binary modes and solves a MILP. The default relative tolerance is 0.0001, or 0.01%. A feasible_bounded result has a cost bound and should be reported with its gap.

## 3. Batteries and portfolio targets

### Storage operation

The stored energy $e_{st}$ is measured at the end of hour $t$. Let $\eta_s^c,\eta_s^d$ denote charge and discharge efficiencies, $\rho_s$ the minimum state-of-charge fraction and $\sigma_s$ the initial fraction.

$$
e_{st}=e_{s,t-1}+\Delta t\left(\eta_s^c u_{st}-v_{st}/\eta_s^d\right).
$$

$$
\rho_s E_s\leq e_{st}\leq E_s,\qquad e_{s0}=e_{sT}=\sigma_s E_s,\qquad u_{st}+v_{st}\leq P_s.
$$

The equality above describes the cyclic default. For fixed initial energy, replace $\sigma_s E_s$ by the supplied `start_mwh` and require it to fit in the installed battery. For `terminal=free` omit the equality between ending and starting energy. The end-of-hour bounds remain in force. The [IEEE workbook](cases/ieee39/input_data/) uses both options.

The following inequalities check energy and empty space at the start of each interval. For a fixed starting energy, hour one instead bounds discharge by that initial energy before conversion losses. Exclusive operation and the end-of-hour floor require charging if the initial value falls below the floor.

$$
\eta_s^c u_{st}\Delta t\leq E_s-e_{s,t-1},\qquad v_{st}\Delta t/\eta_s^d\leq e_{s,t-1}-\rho_s E_s.
$$

Charge and discharge are mutually exclusive. For a finite installed power ceiling $\overline{P}_s$, the binary formulation is

$$
0\leq u_{st}\leq\overline{P}_s z_{st},\qquad 0\leq v_{st}\leq\overline{P}_s(1-z_{st}),\qquad z_{st}\in\{0,1\}.
$$

When a battery has no upper bound, conflicting charge and discharge can be resolved by branching directly on one or the other being zero. Lossless sites can cancel simultaneous flows without changing energy or net injection.

### Renewable, solar, wind and storage targets

Let $\mathcal{K}$ be the requested generator group and $\alpha_K$ its target fraction. Use equality for an exact share or a lower bound for a minimum. All active share constraints in one scenario use the selected basis and relation.

**Installed capacity basis.** Batteries are excluded from both sides.

$$
\sum_{g\in\mathcal{K}}G_g\ \geq\ \alpha_K\sum_{g\in\mathcal{G}}G_g .
$$

**Dispatched energy basis.** The denominator is demand. The numerator excludes battery discharge. Uniform time weights cancel.

$$
\sum_t\sum_{g\in\mathcal{K}}p_{gt}\Delta t\ \geq\ \alpha_K\sum_t\sum_i D_{it}\Delta t .
$$

**Storage fleet.** The optional bounds apply to installed power, including existing batteries.

$$
P^{\mathrm{fleet}}_{\min}\leq \sum_s P_s\leq P^{\mathrm{fleet}}_{\max}.
$$

For example, Clean68 requires at least 68% renewable energy, 20% solar energy, 15% wind energy and 15 MW of storage. The solar and wind shares count toward the renewable total.

### Uncapped solar and exact energy shares

In [SolarE50](cases/ieee39/#solare50) the four solar sites have zero existing MW and a minimum of 100 MW each. No upper investment row is added for a blank solar maximum. With PV availability $a_{gt}$ and scheduled upward reserve $q_{gt}$, require

$$
G_g \ge 100,\qquad 0\le p_{gt}+q_{gt}\le a_{gt}G_g,\qquad
\sum_t\sum_{g\in\mathrm{PV}}p_{gt}=0.5\sum_t\sum_i D_{it}.
$$

Dispatch and reserve are individually nonnegative. Both vanish at zero availability. The equality counts PV energy sent to storage once and excludes curtailment and battery discharge. The reduced primary-response LP keeps the exact annual equality after eliminating hourly balances and lossless storage dynamics. It checks the recovered schedule against the original constraints.

### Battery sizing without power ceilings

Both current IEEE 39-bus workbooks leave the site and fleet maxima blank. The optimizer chooses installed MW at buses 38, 32 and 34. Each site retains its minimum of 200 MW and duration of four hours.

$$
P_s\ge 200,\qquad E_s=4P_s,\qquad \sum_s P_s\ge 600.
$$

Storage investment costs 140,297.03 USD/MW-year. Each battery starts at 400 MWh and must reach at least 20% of installed energy by the end of hour one. The last hour has a free terminal condition. Stored energy, network limits and operating costs influence sizing.

For solar and battery sites in the annual primary-response LP, the lower-bound calculation uses a necessary condition for any cheaper plan. Given a candidate cost $C$, minimum capital cost $C_{\min}$ and positive annual site cost $k_a$ at site $a$, such a plan must satisfy

$$
X_a\le X_a^0+\Delta X_a^{\min}+(C-C_{\min})/k_a.
$$

This bound applies only when computing the cost certificate. It also bounds solar dispatch and reserve through availability, and storage energy through duration. Open sites with zero capital cost use the direct solver. The capacity decision has no imposed upper limit. Historical results retain a separate [capped workbook](cases/ieee39/input_data/CapExp_IEEE39_Capped.xlsx).

## 4. Hourly primary reserve and frequency constraints

For the loss of each injecting generator or discharging battery, the same pre-event reserve schedule must satisfy the following conditions in every hour. Suppress time indices. Let $L$ be lost dispatch and $U$ surviving synchronous reserve. Let $Q$ be the sum of upward inverter reserves, including batteries, excluding the lost unit. Exclude the tripped unit from both governor response and synchronous inertia. Let $f_0$ be nominal frequency, $R$ the absolute RoCoF limit, $N$ the nadir drop limit and $S$ the steady drop limit, with $N>S>0$.

### Deliverable upward reserve

Synchronous reserve satisfies $0\le q_g\le\min(a_gG_g-p_g,b_gNp_g/f_0)$ with governor gain $b_g$. Inverter generation requires $q_i+p_i\le a_iG_i$. For battery net injection $p_s=v_s-u_s$, one minute of activation requires

$$
q_s+p_s\le P_s,\qquad q_s\le60\eta_s^d(e_{st}-\rho_s E_s),\qquad
q_s+p_s\le60\eta_s^d(e_{s,t-1}-\rho_s E_s).
$$

When the fixed initial MWh may be below the floor, replace the last constraint in the first hour by $q_s+p_s\le0$. This allows charging interruption while preventing discharge from energy below the floor.

For inverter rating $X_i$, use the tighter of any common and device-specific machine limits. Omit a term when its corresponding limit is blank.

$$
0\le q_i\le X_i\min(1,M_i^{\max} R/f_0,b_i^{\max} S/f_0),\qquad
M_i=\frac{f_0q_i}{X_iR},\quad b_i=\frac{f_0q_i}{X_i S}.
$$

Virtual inertia and droop share one power limiter. Set both coefficients to zero at zero capacity. The objective captures the investment and dispatch cost of providing reserve. There is no reserve bid or controller price.

### Aggregate model and linear inequalities

Use $A=M_g\sum_{\mathrm{surv}}p_g/f_0$ for dispatch-based synchronous inertia and $D=d\sum_i X_i/f_0$ for damping on pre-trip generating and storage MW. Define $K=D+\phi U/N$ and $H_g=(1-\phi)U/N$ using the fast turbine fraction $\phi$. With $z=f_0-f$, delayed governor power $u$ and time constant $T_g$, the controller model is

$$
A\dot z=L-Kz-u-Q\,\mathrm{clip}(\dot z/R+z/S,0,1),\qquad T_g\dot u=H_gz-u .
$$

The six sufficient inequalities imposed in the investment LP are

$$
\begin{aligned}
L&\le Q+U & L&\le Q+RA \\
L&\le Q+NK & L&\le Q+S(K+H_g)\\
NH_g&\le NK+Q & NH_g&\le RT_gK .
\end{aligned}
$$

The first four rows cover surviving MW, initial RoCoF, nadir and steady frequency. The final two bound delayed recovery. The [derivation and outputs](skills/capexp/references/primary.md) explain the conservative continuous-time certificate and the separate fixed-dispatch sensitivity. Only the pre-event grid uses DC network equations. Local AC dynamics and inverter current limits require separate verification.

## 5. IEEE 39-bus benchmark and frequency validation

[Compare the three annual plans with the paper](cases/ieee39/) and inspect the reconstructed ANDES results for the same peak-hour schedules.

### Benchmark differences

The [benchmark formulation](skills/capexp/scripts/model.py) optimizes total site capacities and ratings. Its objective prices those totals and applies $8760/T$ to hourly generator costs. The original notebook's solver objective subtracts a fixed line reference cost of USD 23,515,200. This affects objective reporting but preserves the minimizing portfolio.

Define $q_t$ as the vector of net bus injections and $M$ as the power transfer distribution factor matrix. The benchmark imposes

$$
\mathbf{1}^{\mathsf{T}}q_t=0,\qquad f_t=M q_t,\qquad -F\leq f_t\leq F.
$$

With unit efficiencies and zero storage dispatch cost, the benchmark uses one signed injection $b_{st}$, positive on discharge. Its original settings are four hours of energy, 400 MWh initial energy per site, a 20% end-of-hour floor, and a free final energy within the bounds.

$$
-P_s\leq b_{st}\leq P_s,\qquad e_{st}=e_{s,t-1}-b_{st}\Delta t,\qquad 0.2E_s\leq e_{st}\leq E_s.
$$

The exact solar share in the original case implements the paper's Eq. (2). With only PV and synchronous generation, the constraint is

$$
\sum_{g\in\mathrm{PV}}G_g=\alpha\left(\sum_{g\in\mathrm{PV}}G_g+\sum_{g\in\mathrm{SG}}G_g\right).
$$

At 50% PV capacity, total PV MW equals total synchronous MW. The [8,760-hour benchmark](skills/capexp/references/study.md) reports about 4,330.31 MW of PV out of 8,660.62 MW and a solar energy share of 26.19%. The benchmark auto solver uses HiGHS through 336 hours, then a [structured primal-dual algorithm](skills/capexp/scripts/structured.py) with a dual check.

### How frequency enters the workflow

The [frequency model](FREQUENCY.md) continues from the optimized capacities and hourly dispatch. It explains the paper's Eqs. (3)–(6), derives the [per-inverter settings](FREQUENCY.md#4-virtual-inertia-and-droop-allocation) and defines the [bus and device checks in ANDES](FREQUENCY.md#5-andes-time-domain-validation).

The optional [hourly primary-response extension](skills/capexp/references/primary.md) includes dispatch-dependent individual injection losses, upward MW, inertia, droop, turbine dynamics and conservative aggregate RoCoF, nadir and steady limits in the capacity and dispatch decisions. Use `grid --primary-response` with Excel or JSON. The linked formulation gives the reserve inequalities, continuous-time bounds and solver checks.

The default economic model does not impose RoCoF, nadir or quasi-steady-state limits during expansion. A separate, optional benchmark constraint can require 60 seconds of battery reserve at peak load. That reserve condition alone cannot certify frequency performance.

In default screening mode, CapExp selects a contingency and estimates inertia and droop requirements. The built-in benchmark uses an aggregate frequency screen. A custom grid with matching parameters can run [ANDES](skills/capexp/references/andes.md) for AC initialization, a generator trip and time-domain checks. If no online synchronous unit survives under the current sizing method, the validation is inconclusive. A failed or incomplete dynamic check does not automatically change the investments.

**Source.** P. Basnet and X. Fang, [Frequency Stability Constrained Capacity Expansion Planning through Virtual Inertia and Droop Capacities Allocation of IBRs](https://ieeexplore.ieee.org/abstract/document/11562562), IEEE/PES T&D, 2026. [DOI 10.1109/TD48022.2026.11562562](https://doi.org/10.1109/TD48022.2026.11562562).
