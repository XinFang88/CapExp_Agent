# Hourly upward primary response in expansion planning

With primary response enabled, enforce all six frequency inequalities for every single generator and battery in each hour. Use dispatched MW for a generator and discharge minus charge for a battery. A negative injection creates no upward deficit. Omit the lost unit from all reserves, inertia and droop. The recovery envelope also applies to inactive candidates as a conservative restriction. Report positive injections above 0.001 MW in outages.csv. Treat each site as one unit, with colocated devices independent. Check scheduled gains against equipment capabilities. The intact-grid aggregate model does not certify AC stability or cover the overfrequency caused by losing a charging load.


Use a validated CapExp grid workbook or system JSON with a complete Frequency row. The standalone commands below preserve all profile hours and scenario objectives.

~~~bash
python CapExp.py grid CapExp_IEEE39_Template.xlsx --primary-response --validate
python CapExp.py grid CapExp_IEEE39_Template.xlsx --primary-response --out secured
~~~

For the agent, replace “CapExp.py grid” with “scripts/plan.py --system”. Add the same --config file to both commands when overriding Scenarios or Frequency. Desktop tools take primary_response=True. The default workflow retains the original economics and post-solve screen for comparison. Keep separate run directories.

## Decisions and contingency set

For each hour, schedule one upward reserve vector before any outage. Apply the following constraints for **each individual injection loss**. The loss is its dispatched power. Remove its inertia and reserve. The selected hour and trip control only the detailed trace. Redispatch can change the size of the contingency. Avoid interpreting this as a fixed external loss.

The IEEE template leaves Storage.max_new_mw and Scenarios.storage_max_mw blank. The optimizer chooses battery MW at each bus subject to the 200 MW site floors, a 600 MW fleet minimum, four-hour duration and hourly constraints. A filled site or fleet maximum reinstates that limit. The historical case uses separate capped inputs.

The objective prices new capacity, line expansion and energy production. Holding reserve can require new construction, curtailment or redispatch. There is no separate reserve bid or controller capital price. Equally priced plans may allocate reserve differently.

Use nominal frequency $f_0$ and positive limits $R$ in Hz/s, $N$ in Hz and $S$ in Hz for absolute RoCoF, nadir drop and steady drop respectively. Require $N>S$. Use $P_i$ for installed MW, $a_i$ for availability, $p_i$ for dispatch and $q_i$ for scheduled upward MW.

* **Synchronous generators.** $0\le q_i\le\min(a_iP_i-p_i,b_gNp_i/f_0)$. The scheduled governor gain on the machine base is $f_0q_i/(NP_i)$. Zero dispatch earns no response. The input inverse droop $b_g$ limits participation.
* **Inverter-based generation.** Require unused available generation $q_i\le a_iP_i-p_i$. Other nonparticipating generation has zero reserve.
* **Storage.** Positive $p_i$ is net discharge. Enforce $q_i+p_i\le P_i$. With discharge efficiency $\eta$, require $q_i\le60\eta(E_{end}-E_{min})$ and $q_i+p_i\le60\eta(E_{start}-E_{min})$. These conservative boundaries cover one minute of activation. When a fixed starting MWh could lie below the floor at maximum build, allow only a reduction of charging in the first hour, with $p_i+q_i\le0$. Retain the end-energy constraint.
* **All participating inverters, including storage.** Require $0\le q_i\le P_i$, $q_i\le P_i M_i^{max}R/f_0$ and $q_i\le P_i b_i^{max}S/f_0$. In this mode **ibr_m_s and ibr_inverse_droop are common upper bounds** on the machine base. Optional Generators and Storage columns **ibr_m_max_s** and **ibr_inverse_droop_max** further restrict individual devices. Use the smaller supplied value for each coefficient. A blank common and unit value leaves that gain unspecified and requests a design requirement. A zero disables this paired response. Entering equipment limits can change investment or cause infeasibility. The original post-solve screen uses specified values as fixed settings.

Scheduled machine coefficients are $M_i=f_0q_i/(P_iR)$ in seconds and $b_i=f_0q_i/(P_iS)$ for inverse droop. Set both to zero at zero capacity. The inertia convention is $M=2H_{inertia}$. Gains vary by hour and asset. A positive $b_i$ corresponds to $100/b_i$ percent droop at unity gain. Treat large gains as hardware requirements to verify.

## Aggregate dynamics

For one loss $L$, let $U$ be surviving SG reserve and $Q$ be surviving IBR reserve. Use $A=M_g\sum_{surv}p_i/f_0$ in MW s/Hz. This deliberately credits SG inertia on dispatched MW, a conservative proxy in the absence of unit commitment. Use $D=d\sum_iP_i/f_0$ in MW/Hz on the pre-trip generator plus storage power base, consistent with the workbook damping convention. Validate this damping assumption for a real system. Let $\phi$ be the turbine fraction, $T$ the governor time constant, $K=D+\phi U/N$ and $H=(1-\phi)U/N$.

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

## Annual energy targets

In SolarE50 the reduced solver retains the exact annual solar energy balance as a global equality. A blank solar site maximum removes the upper bound on investment. The hourly condition $p_i+q_i\le a_iP_i$ still applies. Zero availability forces zero dispatch and reserve. Positive investment prices allow the cost check to bound each open site's capacity, available MW and reserve. Cases with zero-priced open sites or minimum energy shares use the direct solver.

## Outputs and scope

Read comparison.csv and each result.json for solver status, gap and limits. For eligible long lossless cases with capacity targets or exact energy shares the reduced solver eliminates DC flows, angles, balance and storage recursion, then checks the lifted solution against the original equations. Its lower bound minimizes the Lagrangian over variable bounds, including residual stationarity errors. For each solar or battery site without a ceiling, a positive annual price bounds the MW of any solution cheaper than the candidate. This objective-based bound is used only to verify cost and never added to the optimization. Report feasible_bounded with its gap. No failed run is certified.

* reserve.csv and hourly.csv report each unit's upward MW and system totals. Surviving reserve depends on the trip.
* virtual_m_s.csv, virtual_inverse_droop.csv and governor_inverse_droop.csv give hourly machine settings.
* outages.csv covers positive injection losses above 0.001 MW. Every unit row enters the optimization. It records conservative bounds and the held-response equilibrium. The independent audit checks headroom, energy and every inequality before publishing results.
* inverter_limits.csv lists the effective per-unit ceilings and maximum scheduled settings. Missing ratings are reported in incomplete_ibr_limits. Specified limits still require hardware verification.
* controller_check.csv reports the largest requirement for surviving IBR MW and the smallest common gain ceiling at fixed dispatch and governor schedules. Bisection checks each contingency against the sum of available reserves from surviving inverters only. minimum_ibr_reserve.csv records the common-ceiling allocation. Its total need not minimize procured MW.
* response.csv and frequency.csv show the selected event, surviving support and a 60-second aggregate trajectory. The 0.05 s samples supplement the continuous bounds. A missing or offline requested trip is reported explicitly.

The formulation covers one individual injection loss at a time and an intact pre-event DC grid. It assumes controllable upward response, instantaneous virtual inertia and droop, a single turbine lag and constant damping. It omits simultaneous outages, detailed control delays, current and ramp limits, local frequency, post-trip network constraints, recovery energy and secondary control. An aggregate pass cannot establish AC dynamic security or equipment feasibility. Primary mode skips automatic ANDES loading. Validate the actual dispatched point and tuned controllers with matching dynamic data in a separate study.
