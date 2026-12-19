# Virtual inertia, droop allocation and frequency stability

[Planning equations](MODEL.md) · [Workflow](README.md#workflow) · [Frequency model PDF](docs/CapExp_Frequency_Model.pdf) · [Worked example](#6-worked-example)

For frequency limits inside the expansion model see [hourly upward reserve and virtual control scheduling](skills/capexp/references/primary.md). The `--primary-response` option uses a shared inverter limiter and conservative linear bounds for every dispatched synchronous outage. Under this option, the [planning model](MODEL.md) chooses battery power without site or fleet ceilings in the current IEEE template. It applies the tighter of device and system gain limits when supplied. The hourly controller sensitivity holds investment, dispatch and governor response fixed, then computes the lowest common gain ceiling that can still deliver the required inverter MW. Compare `controller_check.csv` with the actual `reserve.csv` schedule and `inverter_limits.csv`. Unspecified equipment ratings require independent validation.

The remainder of this page describes the default post-planning workflow.

The [Basnet and Fang paper](https://doi.org/10.1109/TD48022.2026.11562562) sizes inverter support **after capacity expansion**. Section III gives the frequency response and stability limits. Section IV applies equal machine settings so larger inverters contribute more. CapExp keeps the investment plan fixed during this assessment.

## 1. Disturbance and system base

### Select the operating point

At peak demand or a specified hour $h$, trip one online synchronous generator $k$. The paper considers the largest synchronous generator. On a custom grid, `largest_capacity` selects by installed MW, `largest` selects by dispatched MW, and a unit ID specifies an exact event. The **power loss** always uses pre-trip output.

Let $S_i$ be installed MW. The base $S_B$ includes all installed generators and battery power, including the tripped unit. For a loss, define positive imbalance $\Delta p$ and positive per-unit frequency drop $y$. The symbol $f_n$ denotes nominal frequency in Hz.

$$
S_B=\sum_{g\in\mathcal{G}} G_g+\sum_{s\in\mathcal{S}} P_s,\qquad
\Delta p=\frac{p_{kh}}{S_B},\qquad y(t)=\frac{f_n-f(t)}{f_n}.
$$

The [screen](skills/capexp/scripts/frequency.py) treats synchronous units dispatched above 0.001 MW as online. Let $\mathcal{A}$ contain the online survivors and $\mathcal{I}$ the installed participating inverter-based resources (IBRs), including eligible batteries. At least one synchronous machine must survive for the present method.

### Frequency response in the paper

Equation (3) expresses the closed-loop response as the reciprocal of synchronous and inverter contributions. In the paper's notation, with $s$ the Laplace variable,

$$
G(s)=\frac{\Delta f(s)}{\Delta P(s)}=\frac{1}{Y_{\mathrm{SG}}(s)+Y_{\mathrm{IBR}}(s)}.
$$

$$
Y_{\mathrm{SG}}(s)=sM_{\mathrm{sg}}+D_{\mathrm{sg}}+
\sum_i\frac{K_{\mathrm{sg},i}(1+sF_{\mathrm{sg},i}T_{\mathrm{sg},i})}
{R_{\mathrm{sg},i}(1+sT_{\mathrm{sg},i})}.
$$

$$
Y_{\mathrm{IBR}}(s)=\sum_j\frac{sM_{\mathrm{ibr},j}+D_{\mathrm{ibr},j}}
{R_{\mathrm{ibr},j}(1+sT_{\mathrm{ibr},j})}.
$$

Here $M$ is inertia, $D$ damping, $R$ droop, $K$ gain, $F$ the turbine fraction and $T$ a response time constant. CapExp uses a reduced model to size controls, then a separate network simulation to test their performance.

## 2. Equivalent inertia and droop

### Capacity weighting in Eqs. (5) and (6)

Define the machine response gain $b_i=K_i/R_i$. With unity gain this is inverse droop, so 5% droop corresponds to $b_i=20$. The paper's $R_T$ denotes the **aggregate response gain**. A larger $R_T$ produces more power response for the same frequency deviation.

$$
M_T=\frac{\sum_{i\in\mathcal{A}}S_i M_i+\sum_{j\in\mathcal{I}}S_j M_j}{S_B}
=M_S+M_V.
$$

$$
R_T=\frac{\sum_{i\in\mathcal{A}} S_i b_i+\sum_{j\in\mathcal{I}} S_j b_j}{S_B}
=R_S+R_V.
$$

Subscripts $S$ and $V$ denote surviving synchronous and virtual contributions on the system base. The numerator excludes the lost machine. CapExp stores inertia coefficients in seconds ($M=2H$ for synchronous machines) and response gains in per unit. A machine's own setting differs from its contribution to the system total.

### Reduced response used for sizing

The aggregate screen uses a common turbine time constant $T$, turbine fraction $\phi$ and fixed damping $D_T$. It treats inverter droop as instantaneous. The fast gain $F$ plays the role of $F_g$ in Eq. (4a) and includes the instantaneous inverter contribution. The state $u$ is the delayed turbine response in per unit.

$$
F=\phi R_S+R_V,\qquad R_T-F=(1-\phi)R_S.
$$

$$
M_T\dot y=\Delta p-(D_T+F)y-u,\qquad T\dot u=(R_T-F)y-u.
$$

For zero initial deviations, eliminating $u$ gives the step-response model implemented in [frequency.py](skills/capexp/scripts/frequency.py). Here $\Delta p(s)$ is the transform of the power deficit.

$$
\frac{y(s)}{\Delta p(s)}=\frac{1+sT}{M_T T s^2+[M_T+T(D_T+F)]s+D_T+R_T}.
$$

The individual converter time constants in Eq. (3) do not appear in this approximation. Device and network dynamics enter the [ANDES simulation](skills/capexp/scripts/dynamics.py).

## 3. Frequency limits and sizing

### Three limits from Eq. (4)

For a positive generation loss, write $L_N$ for the maximum frequency drop in Hz, $L_R$ for the maximum absolute rate of change of frequency (RoCoF) in Hz/s and $L_S$ for the maximum steady deviation in Hz. The paper uses 60 Hz, 0.5 Hz/s and 0.2 Hz for $f_n$, $L_R$ and $L_S$. The workbook's 0.5 Hz nadir allowance is an illustrative input.

**Nadir, Eq. (4a).** If the response has a finite peak drop at $t_m$,

$$
d_N=\frac{f_n\Delta p}{D_T+R_T}
\left(1+\sqrt{\frac{T(R_T-F)}{M_T}}e^{-\zeta\omega_n t_m}\right)
\leq L_N,\qquad f_{\min}=f_n-d_N.
$$

**Initial RoCoF and steady deviation, Eqs. (4b) and (4c).**

$$
|\dot f(0^+)|=\frac{f_n\Delta p}{M_T}\leq L_R,\qquad
d_\infty=\frac{f_n\Delta p}{D_T+R_T}\leq L_S.
$$

### Time of the nadir

The reduced denominator defines natural frequency $\omega_n$ and decay rate $\gamma=\zeta\omega_n$. In the underdamped case the two-argument arctangent picks the first positive peak time.

$$
\omega_n^2=\frac{D_T+R_T}{M_T T},\qquad
\gamma=\frac{1}{2}\left(\frac{1}{T}+\frac{D_T+F}{M_T}\right).
$$

$$
\omega_d=\sqrt{\omega_n^2-\gamma^2},\qquad
t_m=\frac{\mathrm{atan2}(\omega_d,\gamma-1/T)}{\omega_d}.
$$

For critical damping, a finite peak requires $\gamma>1/T$ and occurs at $1/(\gamma-1/T)$. For overdamping, let $q=\sqrt{\gamma^2-\omega_n^2}$. If $\gamma-1/T>q$, then $t_m=\mathrm{atanh}(q/(\gamma-1/T))/q$. For a monotone response use $d_N=d_\infty$.

### Solve for the required support

First meet the steady limit with the available synchronous gain and the minimum additional gain. The RoCoF limit sets the starting inertia.

$$
R_V^\star=\max\left(0,\frac{f_n\Delta p}{L_S}-D_T-R_S\right),\qquad
M_{\mathrm{floor}}=\frac{f_n\Delta p}{L_R}.
$$

Fix $R_T=R_S+R_V^\star$. If $d_N(M_{\mathrm{floor}})\leq L_N$, set $M_{\mathrm{req}}=M_{\mathrm{floor}}$. Otherwise double the upper bound until it brackets a root, then use Brent's method to solve $d_N(M_{\mathrm{req}})-L_N=0$. The virtual inertia requirement is $M_V^\star=\max(0,M_{\mathrm{req}}-M_S)$.

## 4. Virtual inertia and droop allocation

### Equal machine settings

For automatic sizing with positive participating capacity $S_I$, let $\beta$ denote its share of the system base. Each inverter receives the same inertia and response gain on its own MW base. Its contribution on the system base is proportional to installed capacity.

$$
S_I=\sum_{j\in\mathcal{I}}S_j,\qquad \beta=\frac{S_I}{S_B},\qquad
w_j=\frac{S_j}{S_I}.
$$

$$
M_j^\star=\frac{M_V^\star}{\beta},\qquad b_j^\star=\frac{R_V^\star}{\beta},\qquad
R_j^\star=\frac{K_j}{b_j^\star}\quad (b_j^\star>0).
$$

$$
\frac{S_j}{S_B}M_j^\star=w_j M_V^\star,\qquad
\frac{S_j}{S_B}b_j^\star=w_j R_V^\star.
$$

Summing these contributions recovers the virtual requirements. With no participating capacity, a positive shortfall remains unmet. A zero gain disables droop response. Fixed `ibr_m_s` or `ibr_inverse_droop` settings override the corresponding proposals. The screen reevaluates the applied pair. The optional [battery reserve study](skills/capexp/references/reserve.md) uses different weights.

**Paper example.** At 30% PV, Table III reports system totals of 39.79 for inertia and 44.87 for gain. The IBR portions are 35.22 and 35.62. Subtraction gives synchronous contributions of 4.57 and 9.25 on that base. These are [paper reference values](skills/capexp/references/study.md#frequency-screen), independent of the synthetic example below.

### Can each device deliver the requested power?

An ideal inverter requests extra MW according to its applied inertia and gain. The headroom screen caps that request between zero and the available upward margin $h_j$. Net battery injection $p_j$ is positive on discharge.

$$
\Delta P_j^{\mathrm{ideal}}=S_j(M_j\dot y+b_j y),\qquad
\Delta P_j^{\mathrm{lim}}=\min(h_j,\max(0,\Delta P_j^{\mathrm{ideal}})).
$$

For solar or wind with available fraction $a_{jh}$, the upward margin is $h_j=\max(0,a_{jh}S_j-p_j)$. For a battery with beginning-of-hour energy $E_0$ in MWh, minimum energy $E_{\min}$ and discharge efficiency $\eta_d$, the screen uses a 60-second delivery interval $\tau$.

$$
h_j=\max\left(0,\min\left(S_j,\frac{3600\eta_d\max(0,E_0-E_{\min})}{\tau}\right)-p_j\right).
$$

The limited screen also caps each surviving generator's upward response. It solves the resulting power balance for $\dot y$ at every integration step. An inverter already at its available MW ceiling can have a positive assigned gain and zero upward headroom.

## 5. ANDES time-domain validation

The [IEEE 39-bus study](cases/ieee39/) applies the published inverter gains to three optimized portfolios. It compares the stock ANDES network with the planning data and reports bus measurements, rotor speeds, power limits and numerical sensitivities separately.

### Initialize the network and verify the trip

For a custom grid, the [ANDES adapter](skills/capexp/scripts/dynamics.py) solves AC power flow, initializes the machines and applies a generator trip at $t_e$. In the differential-algebraic model, $x$ contains dynamic states, $z$ contains algebraic variables and $\sigma$ denotes the connected equipment.

$$
\dot x=\mathcal{F}(x,z,\sigma),\qquad 0=\mathcal{H}(x,z,\sigma),\qquad
\sigma_k(t_e^+)=0.
$$

The adapter converts machine coefficients to the network base $S_{\mathrm{AC}}$ using $M_i S_i/S_{\mathrm{AC}}$ and $b_i S_i/S_{\mathrm{AC}}$. It uses GENCLS with TGOV1 where enabled and REGCV1 for participating inverters with positive inertia. It verifies initial dispatch, disconnection of the selected generator, loss of its electrical output and completion through $t_f$.

### Check every bus

Let $f_b(t)$ be the filtered BusFreq measurement in Hz at bus $b$. Use the event and post-trip samples for the nadir. Evaluate the configured RoCoF method, either adjacent samples or a sliding window of width $W$.

$$
f_{b,\min}=\min_{t_e\leq t\leq t_f}f_b(t)\geq f_n-L_N.
$$

$$
r_b^{\mathrm{sample}}=\max_{t_i>t_e}\left|\frac{f_b(t_i)-f_b(t_{i-1})}{t_i-t_{i-1}}\right|,\qquad
r_b^W=\max_{t_e+W\leq t\leq t_f}\left|\frac{f_b(t)-f_b(t-W)}{W}\right|.
$$

The [trace scorer](skills/capexp/scripts/check_trace.py) uses piecewise linear interpolation. The selected magnitude must satisfy $r_b\leq L_R$. For quasi-steady state, use the final interval $J=[t_f-L,t_f]$ of length $L$. The frequency must settle within the specified range $\epsilon$ before its time-weighted mean can pass.

$$
\max_J f_b-\min_J f_b\leq\epsilon,\qquad
\bar f_b=\frac{1}{L}\int_J f_b(t)\,dt,\qquad |\bar f_b-f_n|\leq L_S.
$$

### Check device limits separately

For an inverter, check available active power and apparent power rating. For batteries, integrate terminal MW over seconds using the positive part $[x]_+=\max(0,x)$ and enforce the stored-energy limits throughout the trace.

$$
P_j^{\min}\leq P_j(t)\leq P_j^{\max},\qquad
\sqrt{P_j(t)^2+Q_j(t)^2}\leq S_j^{\mathrm{rated}}.
$$

$$
E(t)=E_0+\frac{1}{3600}\int_0^t\left(\eta_c[-P(v)]_+-\frac{[P(v)]_+}{\eta_d}\right)dv,\qquad
E_{\min}\leq E(t)\leq E_{\max}.
$$

These are post-simulation audits. The simulated converter can exceed its resource limits. The bus measurements, settling test and equipment checks are CapExp implementation choices. See the [ANDES guide](skills/capexp/references/andes.md#what-is-verified) for the assumptions.

## 6. Worked example

### A three-bus test with the supplied workbook

The illustrative **Reference** scenario in the [template](skills/capexp/assets/CapExp_System_Template.xlsx) uses a 60 Hz system and [example dynamic data](skills/capexp/assets/CapExp_System_Template.andes.json). At peak hour 19, G1 trips at 1 s. The lost output is 61.45 MW on a 277.7953 MW base, so $\Delta p=0.221206$. G2 contributes $M_S=0.7200$ s and $R_S=1.7999$.

The RoCoF bound gives $M_{\mathrm{req}}=26.5447$ s and the steady limit gives $R_T=65.3618$. The nadir constraint requires no further increase here. Subtracting G2 gives $M_V^\star=25.8248$ s and $R_V^\star=63.5619$. The participating 191.3453 MW of PV, wind and storage receive common settings $M_j=37.4924$ s and $b_j=92.2793$.

![Three-bus simulation comparing ideal frequency with ANDES bus measurements and illustrating how the RoCoF measurement interval changes the result.](docs/CapExp_Frequency_Example.png)

| Metric | Ideal aggregate | ANDES, worst bus | Configured limit | ANDES result |
| --- | ---: | ---: | ---: | --- |
| Frequency nadir | 59.7976 Hz | 59.7203 Hz at North | At least 59.5 Hz | Pass |
| Absolute RoCoF | 0.5000 Hz/s initially | 6.4482 Hz/s at North, sampled | At most 0.5 Hz/s | Fail |
| Steady deviation | 0.2000 Hz | 0.20655 Hz at Metro, final 5 s | At most 0.2 Hz | Fail |

**Why the event fails.** The ideal model assumes unconstrained support. The separate headroom screen flags a shortfall. PV1, W1 and B1 have no upward MW margin at this dispatch. In ANDES all three exceed their available MW and B1 also exceeds its MVA rating. The maximum 0.5-second window RoCoF is 0.2334 Hz/s, but this case specifies the adjacent-sample method. The two measurements answer different questions.

### How to interpret the result

**PASS** requires a verified run, all bus criteria, no device violations and an online rotor angle spread below 180 degrees. The surviving generators' center-of-inertia frequency is diagnostic. It cannot substitute for local bus measurements.

**FAIL** indicates a measured frequency or device violation, or rotor angle spread of at least 180 degrees. **INCONCLUSIVE** covers an incomplete run, or an unsettled final interval or surviving generator overload requiring review when no other criterion has already failed. A planning-only run provides no ANDES verdict.

### Reproduce the example

In a configured environment, run the following from the repository root with a new output directory.

```sh
python CapExp.py grid skills/capexp/assets/CapExp_System_Template.xlsx --validate
python CapExp.py grid skills/capexp/assets/CapExp_System_Template.xlsx --out frequency_example
```

Inspect the `Reference` folder. The system and machine contributions are in `response.csv`. Compare `frequency.csv` with `andes_frequency.csv` after aligning the trip times. Read `andes_metrics.csv` for each bus, `andes_limits.csv` for the device checks and `andes_result.json` for completion and the two verdicts. The built-in IEEE 39-bus benchmark provides an aggregate screen. Reproducing the paper's time traces requires the original calibrated dynamic case.

**Source.** P. Basnet and X. Fang, [Frequency Stability Constrained Capacity Expansion Planning through Virtual Inertia and Droop Capacities Allocation of IBRs](https://ieeexplore.ieee.org/abstract/document/11562562), IEEE/PES T&D, 2026, Sections III–IV and Table III. [DOI 10.1109/TD48022.2026.11562562](https://doi.org/10.1109/TD48022.2026.11562562).
