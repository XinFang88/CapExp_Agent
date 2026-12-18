# CapExp Agent

Plan generation, storage, and transmission expansion for a power system you supply. Compare annualized costs and renewable targets, then simulate a generator outage in ANDES. Use **ChatGPT desktop** to describe a study in plain language or run the **Python command line** directly.

[Download the ChatGPT plugin](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/downloads/CapExp-ChatGPT-0.1.0.zip) · [Download the Python kit](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/downloads/CapExp-Python-0.1.0.zip) · [File checksums](https://github.com/XinFang88/CapExp_Agent/blob/main/downloads/SHA256SUMS.txt)

**Research preview 0.1.0** · Python 3.12 recommended · ANDES 2.0.0

## Install

### 1. Prepare the numerical environment

Download and extract the **Python kit** above. Open a terminal in the extracted folder containing `requirements.txt`. Use [Python 3.12](https://www.python.org/downloads/) and an internet connection for the first installation.

**macOS or Linux**

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

**Windows Command Prompt**

```bat
py -3.12 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
```

### 2. Add the conversational interface

1. Download the **ChatGPT plugin** above. Keep this second file zipped. Use the plugin ZIP linked above for import. The green Code button downloads the entire source tree.
2. On [ChatGPT web](https://chatgpt.com/), open **Plugins → Add ZIP file** and choose the ChatGPT ZIP. Review the contents and complete the import. Access depends on your plan and workspace permissions. See [OpenAI's plugin guide](https://help.openai.com/en/articles/20001256).
3. In the same workspace on ChatGPT desktop, open a local thread with access to the extracted Python kit folder. Select **CapExp** from the @ menu. Ask it to use the Python interpreter in the folder's `.venv`.
4. Try the prompt below. If your organization disables plugin import or local execution, use the command line in step 3.

> Use the .venv in this folder. Validate the three-bus example, then run all three scenarios with ANDES. Compare annualized investment, operating cost, renewable energy share, frequency nadir and peak absolute RoCoF. Explain any failed limits.

The conversational interface uses your ChatGPT account. The numerical tools call no external LLM API and require no LLM API key. ChatGPT still processes conversation content. Follow your data policies when using grid inputs. The standalone Python calculation can run independently of ChatGPT. Imported plugin copies need to be updated manually.

### 3. Verify the installation from the command line

In the activated environment, run the following from the extracted Python kit.

```sh
python CapExp.py grid CapExp_System_Template.xlsx --validate
python CapExp.py grid CapExp_System_Template.xlsx --out demo
```

The first command checks the data. The second optimizes the portfolios and runs ANDES because the companion JSON file is present. Initial model preparation can take several minutes. Choose a fresh output directory for each run.

| Check | Expected result |
| --- | --- |
| Input validation | Demo_3bus with 24 hourly profiles and three scenarios |
| Planning | Reference, Clean68 and Growth in `demo/comparison.csv` |
| Dynamic simulation | Each scenario's `andes_result.json` reports `completed: true` and `trip_verified: true` |
| Engineering limits | The illustrative example produces violations. A completed simulation can report FAIL. |
| Report | Open `demo/CapExp_ANDES_Validation.html` in a browser |

A nonzero program exit or incomplete simulation requires investigation. Review solver status, optimality gap, resource violations and frequency limits separately.

## Use your own system

Start from the [Excel workbook](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/assets/CapExp_System_Template.xlsx) or [JSON example](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/assets/CapExp_System_Example.json). See the [data dictionary](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/references/custom.md) for required fields, units and constraints. These files and the [illustrative ANDES parameters](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/assets/CapExp_System_Template.andes.json) are included in the Python kit.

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

### Questions to try in ChatGPT

- “Compare a 60% and a 75% minimum renewable energy share. Hold demand fixed and report new wind, solar, storage MW and MWh, and annual costs.”
- “Which lines need expansion in the higher-renewables case? Show the congested hours.”
- “Simulate loss of the largest dispatched synchronous generator. Check the frequency limits and whether the proposed inverter response exceeds power or energy limits.”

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

The planning model uses DC network constraints, annualized investment and operating cost. The synthetic day represents 8,760 hours through weighting. It cannot establish chronological full-year performance. For custom systems the ANDES step constructs a dynamic AC operating point for the selected contingency. Review headroom, power, energy and MVA limits alongside nadir, RoCoF and post-event frequency. One simulated contingency cannot establish system-wide security.

The [IEEE 39-bus workflow](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/references/study.md) uses a separate aggregate frequency calculation. See [benchmark input options](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/references/inputs.md) and [reserve checks](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/references/reserve.md). The example controls are illustrative. Exact reproduction of published dynamic traces requires the original calibrated dynamic data.

### Development

For development, clone this project and run `python -m pip install .` in a virtual environment. Run `python tools/check.py` for the regression suite and `python tools/package.py` to rebuild the two downloads. Plugin source is in `skills/capexp/`. The single-file command line is in `CapExp.py`. Keep both interfaces aligned when changing model logic. Publish only reviewed example data.

### Research and attribution

Prasant Basnet, Xin Fang and Jiazi Zhang, [Frequency Stability Constrained Capacity Expansion Planning through Virtual Inertia and Droop Capacities Allocation of IBRs](https://doi.org/10.1109/TD48022.2026.11562562), IEEE PES T&D, 2026.

The capacity expansion model and benchmark data are adapted from [Capacity_Expansion](https://github.com/XinFang88/Capacity_Expansion/tree/3d5898ad38aee178875012140325bded0cf0abe1). The original [BSD 3-Clause notice](LICENSE) is retained. Dynamic simulation uses [ANDES](https://docs.andes.app/).
