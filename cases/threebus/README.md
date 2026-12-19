# Three-bus planning example

[Download CapExp_System_Template.xlsx](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/cases/threebus/input_data/CapExp_System_Template.xlsx) or open [all input files](input_data/). This synthetic 60 Hz system connects North, Coast and Metro through three lines. Five generators and two battery sites serve a 24-hour sample. The model repeats the day 365 times for annualized costs and restores battery energy at the end of the day.

| Scenario | Load | Planning objective |
| --- | --- | --- |
| Reference | Original | Minimize cost with no additional share or fleet targets |
| Clean68 | Original | At least 68% renewable, 20% solar and 15% wind energy relative to demand, plus 15 MW minimum storage |
| Growth | 10% higher | Same energy shares and storage minimum as Clean68 |

## Run the example

From the repository root, choose a new output folder.

```sh
python CapExp.py grid cases/threebus/input_data/CapExp_System_Template.xlsx --validate
python CapExp.py grid cases/threebus/input_data/CapExp_System_Template.xlsx --andes off --out runs/threebus
```

The [scenario comparison](results/comparison.csv) and [added and installed capacity figures](results/CapExp_Topologies.pdf) come from the planning run with the aggregate frequency screen. Check the solver status and relative cost gap in the CSV. Reference and Clean68 were optimal. Growth had a certified cost gap below 0.001%. All three limited-response screens failed at least one frequency limit. The optimization does not enforce these limits.

For an optional time-domain simulation, omit `--andes off` and select a fresh output directory. The included [ANDES companion](input_data/CapExp_System_Template.andes.json) uses illustrative parameters. See the [dynamic simulation guide](../../skills/capexp/references/andes.md). For a full-year input example, see [IEEE 39-bus](../ieee39/input_data/).
