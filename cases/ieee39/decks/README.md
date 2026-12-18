# Native ANDES cases

Each JSON is a complete 39-bus ANDES 2.0.0 case. It contains five GENROU machines, their governors, exciters and stabilizers, **four solar and three storage REGF2 converters**, 39 bus frequency monitors and a 1,200 MW generator trip at 5 s. The controller settings, peak dispatch and voltage setpoints vary by case.

| Installed PV share | Native case |
|---|---|
| 30% | [PV30.json](PV30.json) |
| 40% | [PV40.json](PV40.json) |
| 50% | [PV50.json](PV50.json) |

From the repository root, run `python cases/ieee39/replay.py --out runs/replay` after installing the [requirements](../../../requirements.txt). The replay uses [the matching unit data](../results/units.csv) to audit resource limitations. The [study notes](../) explain the distinction between converter nameplate ratings and available solar power. Native ANDES cases have a different input schema from CapExp Desktop planning templates.

## Source and changes

These three data files adapt [CURENT/andes, ieee39_full.xlsx, v2.0.0](https://github.com/CURENT/andes/blob/eda5163c9ee8d19945a1dd5d1771fec5da608c27/andes/cases/ieee39/ieee39_full.xlsx). ANDES copyright © 2015–2026 Hantao Cui. The derived cases in this directory are distributed under the [GNU General Public License, version 3 or later](LICENSE).

CapExp modified the cases on December 18, 2026. [simulate.py](../simulate.py) retains the network and selected synchronous equipment, resizes units, constructs seven REGF2 inverters, redistributes generation for AC losses, adjusts voltage targets, adds monitors and replaces the original event. The schedules come from the [planning study](https://github.com/XinFang88/Capacity_Expansion/tree/3d5898ad38aee178875012140325bded0cf0abe1), copyright © 2026 Prasant Basnet, under its [BSD 3-Clause license](../../../skills/capexp/assets/LICENSE.txt).
