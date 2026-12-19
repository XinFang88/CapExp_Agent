# Automatic network and expansion figures

Every successful **custom-system** economic solve now creates topology figures automatically for each requested planning scenario. This works with Excel or JSON inputs, with ANDES enabled or off, through the desktop tools, planning script, or standalone Python program. Validation-only runs do not solve or render.

![Automatically generated added-capacity figure for the supplied synthetic example](docs/CapExp_Topology_Example.png)

```bash
python CapExp.py grid my_grid.xlsx --andes off --out study
# Or use the modular engine:
python skills/capexp/scripts/plan.py --system my_grid.xlsx --andes off --out study
```

Open `study/CapExp_Topology.html` to select a scenario and switch between new and total installed capacity. The HTML embeds the SVG figures and works offline as a single file. The combined PDF remains a separate file. Resource tables show each unit's bus, technology, existing MW, added MW, installed MW and installed battery MWh. Transmission tables show each corridor's endpoints and existing, added and installed MW.

| Output | Contents |
| --- | --- |
| `CapExp_Topology.html` | Offline scenario and capacity-view selectors, figures and exact tables |
| `CapExp_Topologies.pdf` | Two pages per solved scenario: added and installed capacity |
| `<scenario>/topology.png`, `.svg`, `.pdf` | New generation and battery power associated with each bus |
| `<scenario>/topology_installed.png`, `.svg`, `.pdf` | Total installed generation and battery power at each bus |
| `<scenario>/topology.json` | Numeric bus, resource, line, scenario and layout data |
| `<scenario>/result.json` | Figure completion status, filenames, units and any rendering error |

The layout is derived from the effective user network once per study. All scenarios use the same bus positions; no three-bus or IEEE network is substituted. A single bus, arbitrary bus identifiers, empty storage tables, and parallel corridors are supported. Small networks include per-resource labels beside each bus. For more than ten buses, node labels summarize generation and battery power, with a complete bus summary beside the diagram. More than eighteen corridors omit edge text to reduce crowding; all line values remain in the HTML and JSON. Very large or densely connected grids can need manual layout refinement for publication.

Teal corridors have positive transmission additions. Line labels give **added / installed MW**, not flows. Generation sums exclude batteries. Installed battery energy in MWh is separate from battery power in MW; the added view does not label total battery energy as an addition. Peak load values are calculated per bus from solved scenario loads, so individual bus peaks need not occur in the same hour. Positions are schematic, not geographic. Figures retain the economic solver's `optimal` or `feasible_bounded` status and make no claim of dynamic security. The ANDES validation report links to the topology viewer.

If a scenario is infeasible or has no solved result, the viewer explicitly marks its figures unavailable. Rendering errors preserve economic tables and are recorded as `topology_error` in the scenario result and in `errors.json`; the run returns an incomplete status. Other solved scenarios retain their figures.

Regenerate an existing custom study without solving again:

```bash
python CapExp.py topology study
# Or:
python skills/capexp/scripts/topology.py study
```

Keep the effective `system.json` and each scenario's `result.json`, `assets.csv`, `lines.csv` and `loads.csv`. Regeneration reads those saved results; it does not change the dispatch or dynamic assessments. Plotting requires `matplotlib>=3.8,<4`, included in the updated requirements and desktop packages.

Desktop `capexp_results` returns `topology_report`, `topology_pdf` and a `topology` filename-to-path mapping per solved scenario. The existing `capexp_table` can also read `loads` for supporting demand checks.

To refresh the single-file program after editing the modular topology/custom/report implementation, run `python tools/sync_standalone.py`. Run `python tools/check.py` for regression checks, including topology totals, stable positions, arbitrary IDs, partial failures, regeneration and standalone compatibility.
