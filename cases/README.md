# Test systems

Each subfolder contains one system, its study inputs, instructions and comparison results. Use a fresh output directory under `runs/` for local simulations. Large hourly schedules, generated ANDES cases and full-resolution traces stay there.

| System | Scenarios | Included results |
|---|---|---|
| [Three-bus example](threebus/) · [Inputs](threebus/input_data/) | Reference, Clean68 and Growth, 24 weighted hours each | Scenario comparison and six bus-level topology figures |
| [IEEE 39-bus New England system](ieee39/) · [Inputs](ieee39/input_data/) | 30%, 40% and 50% installed PV, 8,760 hours each | Cost and capacity comparisons, virtual inertia and droop, 1,200 MW trip, bus and machine frequency checks, and sensitivities |

For a new grid, start with the [system template](threebus/input_data/CapExp_System_Template.xlsx) and [ANDES input guide](../skills/capexp/references/andes.md). Each system needs its own network, device mapping, operating point and controls. The IEEE 39-bus runner uses a specific version of the ANDES workbook.
