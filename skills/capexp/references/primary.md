# Hourly upward primary response in expansion planning

Use a validated CapExp grid workbook or system JSON with a complete Frequency row. The standalone commands below preserve all profile hours and scenario objectives.

~~~bash
python CapExp.py grid CapExp_IEEE39_Template.xlsx --primary-response --validate
python CapExp.py grid CapExp_IEEE39_Template.xlsx --primary-response --out secured
~~~

For the agent, replace “CapExp.py grid” with “scripts/plan.py --system”. Add the same --config file to both commands when overriding Scenarios or Frequency. Desktop tools take primary_response=True. The default workflow retains the original economics and post-solve screen for comparison. Keep separate run directories.

## Decisions and contingency set

For each hour, schedule one upward reserve vector before any outage. Apply the following constraints for **each individual synchronous generator (SG) trip**. The loss is its dispatched power. Remove its inertia and reserve. The selected hour and trip control only the detailed trace. Redispatch can change the size of the contingency. Avoid interpreting this as a fixed external loss.

The objective prices new capacity, line expansion and energy production. Holding reserve can require new construction, curtailment or redispatch. There is no separate reserve bid or controller capital price. Equally priced plans may allocate reserve differently.

Use nominal frequency $f_0$ and positive limits $R$ in Hz/s, $N$ in Hz and $S$ in Hz for absolute RoCoF, nadir drop and steady drop respectively. Require $N>S$. Use $P_i$ for installed MW, $a_i$ for availability, $p_i$ for dispatch and $q_i$ for scheduled upward MW.

* **Synchronous generators.** $0\le q_i\le\min(a_iP_i-p_i,b_gNp_i/f_0)$. The scheduled governor gain on the machine base is $f_0q_i/(NP_i)$. Zero dispatch earns no response. The input inverse droop $b_g$ limits participation.
* **Inverter-based generation.** Require unused available generation $q_i\le a_iP_i-p_i$. Other nonparticipating generation has zero reserve.
* **Storage.** Positive $p_i$ is net discharge. Enforce $q_i+p_i\le P_i$. With discharge efficiency $\eta$, require $q_i\le60\eta(E_{end}-E_{min})$ and $q_i+p_i\le60\eta(E_{start}-E_{min})$. These conservative boundaries cover one minute of activation. When a fixed starting MWh could lie below the floor at maximum build, allow only a reduction of charging in the first hour, with $p_i+q_i\le0$. Retain the end-energy constraint.
* **All participating inverters, including storage.** Require $0\le q_i\le P_i$, $q_i\le P_i M_i^{max}R/f_0$ and $q_i\le P_i b_i^{max}S/f_0$. In this mode **ibr_m_s and ibr_inverse_droop are common upper bounds** on the machine base. A blank cell omits that bound and requests a design requirement. A zero disables this paired response. Entering equipment limits can change investment or cause infeasibility. The original post-solve screen uses specified values as fixed settings.

Scheduled machine coefficients are $M_i=f_0q_i/(P_iR)$ in seconds and $b_i=f_0q_i/(P_iS)$ for inverse droop. Set both to zero at zero capacity. The inertia convention is $M=2H_{inertia}$. Gains vary by hour and asset. A positive $b_i$ corresponds to $100/b_i$ percent droop at unity gain. Treat large gains as hardware requirements to verify.

## Aggregate dynamics

For one loss $L$, let $U$ be surviving SG reserve and $Q$ be total IBR reserve. Use $A=M_g\sum_{surv}p_i/f_0$ in MW s/Hz. This deliberately credits SG inertia on dispatched MW, a conservative proxy in the absence of unit commitment. Use $D=d\sum_iP_i/f_0$ in MW/Hz on the pre-trip generator plus storage power base, consistent with the workbook damping convention. Validate this damping assumption for a real system. Let $\phi$ be the turbine fraction, $T$ the governor time constant, $K=D+\phi U/N$ and $H=(1-\phi)U/N$.

Start at nominal frequency with $z=f_0-f=0$ and delayed turbine response $u=0$. Define $v=\dot z$. The response obeys

$$
A v = L-Kz-u-Q\,\mathrm{clip}(v/R+z/S,0,1), \qquad T\dot u=Hz-u .
$$

Each inverter clips the sum of virtual inertia and droop to **one** scheduled power block $q_i$. Common normalized ratios make the summed limiter exact for this policy. SG primary power is $\phi Uz/N+u$. The initial fall rate is $L/(A+Q/R)$. The equilibrium drop while response is sustained is $L/(K+H+Q/S)$. This equilibrium differs from the last sample of a 60-second simulation.

## Linear constraints and guarantee

The planning LP imposes six sufficient conditions for every hour and trip. Terms with nonpositive residual coefficients are redundant and can be omitted.

| Condition | Purpose |
|---|---|
| $L\le Q+U$ | Surviving upward MW cover the loss without counting load relief |
| $L\le Q+RA$ | Initial RoCoF |
| $L\le Q+NK$ | Nadir even before full delayed response |
| $L\le Q+S(K+H)$ | Steady frequency |
| $NH\le NK+Q$ | Bound the delayed governor state |
| $NH\le RTK$ | Bound recovery RoCoF |

For $B=L/(K+Q/N)$ these inequalities imply $B\le N$ and $HB\le L$. The rectangle $0\le z\le B$, $0\le u\le HB$ is invariant. At the upper frequency-drop boundary the response at zero slope is at least $KB+QB/N=L$. At the lower boundary $u\le L$. The turbine derivative points inward at both limits. This also keeps SG response within $U$.

On a smooth limiter segment, with $\chi=1$ only inside the unsaturated interval,

$$
(A+\chi Q/R)\dot v=-(K+\chi Q/S)v-\dot u .
$$

While the trajectory stays in the rectangle, $|\dot u|\le HB/T$. Thus $|v|$ cannot exceed the larger of its initial value and $HB/(TK)$, both at most $R$. Continuity extends the bound through switches. If no SG survives with positive dispatch, $A=H=0$ and $Q\ge L$ gives a first-order virtual response. At equilibrium the steady constraint keeps the inverter term within its cap. The nadir bound is sufficient and can increase cost relative to a less conservative nonlinear policy.

## Outputs and scope

Read comparison.csv and each result.json for solver status, gap and limits. For long lossless nameplate cases the reduced solver eliminates DC flows, angles, balance and storage recursion, then checks the lifted solution against the original equations. Its lower bound minimizes the Lagrangian over finite variable bounds, including residual stationarity errors. Report feasible_bounded with its gap. No failed run is certified.

* reserve.csv and hourly.csv report each unit's upward MW and system totals. Surviving reserve depends on the trip.
* virtual_m_s.csv, virtual_inverse_droop.csv and governor_inverse_droop.csv give hourly machine settings.
* outages.csv covers SG losses above 0.001 MW. Every SG row enters the optimization. It records conservative bounds and the held-response equilibrium. The independent audit checks headroom, energy and every inequality before publishing results.
* response.csv and frequency.csv show the selected event, surviving support and a 60-second aggregate trajectory. The 0.05 s samples supplement the continuous bounds. A missing or offline requested trip is reported explicitly.

The formulation covers one synchronous loss at a time and an intact pre-event DC grid. It assumes controllable upward response, instantaneous virtual inertia and droop, a single turbine lag and constant damping. It omits inverter outages, detailed control delays, current and ramp limits, local frequency, post-trip network constraints, recovery energy and secondary control. An aggregate pass cannot establish AC dynamic security or equipment feasibility. Primary mode skips automatic ANDES loading. Validate the actual dispatched point and tuned controllers with matching dynamic data in a separate study.
