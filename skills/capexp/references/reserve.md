# Hourly diagnostics and optional replanning

Use the IEEE 39-bus benchmark only. These analyses extend the T&D study. Preserve the unconstrained run for comparison.

```bash
python3 "$ROOT/scripts/investigate.py" annual/PV50 --out review --replan --battery-test
```

Pass the original wind file with --wind when applicable. Omit both optional flags for a diagnostic only. By default the program reuses the saved peak controls, falling back to illustrative assumptions if no screen was requested. To specify a new complete peak control object, pass e.g. `--controls '{"trip":"gen_5"}'`. Omitted fields then take default values. Use rescreen.py for a single arbitrary hour.

## Results

Read decision.json, original/diagnostic.json and the CSVs inside original. For a replan also inspect reserve_variant/result.json and recheck/diagnostic.json. Read unavailable_events even when economic optimization succeeded. A missing event is inconclusive. Report the actual contingency, base and loss in both cases. A largest trip can change when the plan changes. A named unit that stops dispatching makes the named screen unavailable.

- In hourly_risk.csv each row covers every synchronous generator dispatched above 0.001 MW that hour. The row retains the lowest margin and number of negative margins. A zero online count has no modeled synchronous outage. Report such hours separately. The statistic depends on the economic dispatch and online approximation. It is neither an outage probability nor a loss-of-load metric.
- Each outage removes the unit's output and its own headroom. Surviving headroom counts unused capacity of other dispatched synchronous generators, available curtailed renewables and battery reserve. Ignore margins smaller in magnitude than 0.0001 MW for failure counts. Assume immediate access to spare power for this MW test. No ramp or network contingency constraints apply.
- For a scheduled net battery injection p, capacity P, start and end energy E0 and E1, and floor L, the one-minute incremental reserve in MW is the nonnegative part of min(P − p, 60(E0 − L) − p, 60(E1 − L)). A battery starting below its floor receives zero credit. The event lasts one minute and the schedule then resumes through the end of this hour. Later hours may need redispatch to restore energy. The original nameplate frequency screen only considers the start of the hour and one minute of delivery. Therefore its power ceiling can be higher.
- The peak and weakest outputs simulate the selected peak trip and the outage with the smallest hourly MW margin. These are aggregate calculations for selected events. Do not infer dynamic results for other hours. Check the 60-second trace, the limited response and the per-unit contributions in each response CSV.

## Separate sensitivities

With --replan the tool changes only peak_reserve to battery if a completed limited peak screen fails and this rule is absent. The 39-bus LP requires the sum of the three battery reserves to cover every individual scheduled synchronous loss at the first hour of maximum demand. All 27 linear combinations of the three limits per battery are enforced. At a first-snapshot peak the starting energy must meet the floor. The decision file gives signed changes relative to the original. A single peak constraint can leave shortfalls elsewhere and does not establish dynamic feasibility.

With --battery-test the tool additionally assigns all virtual response to batteries in proportion to the one-minute reserve. Synchronous machines retain inertia but contribute zero incremental governor response in this separate sensitivity. The tool recalculates aggregate M and inverse droop, then scales the resulting system contributions to each machine's base. Inspect the implied gains. The benchmark has no inverter-specific gain limits, measured delays, validated controller models or recovery requirements. A pass can sit exactly at a threshold. Report this as an illustrative controller requirement, never an engineering setting or ANDES validation.

For battery-weighted contributions alone use allocation battery_reserve in screen with automatic IBR sizing. Specify sg_inverse_droop 0 to match --battery-test. The default allocation nameplate distributes across all installed IBRs and includes the assumed SG droop.
