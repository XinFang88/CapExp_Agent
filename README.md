# CapExp Agent

Use **ChatGPT desktop or Claude Desktop** to plan generation, storage and transmission investments, compare annual costs and check the frequency response after a generator outage. Bring your own grid in an Excel or JSON file, or start with the included examples.

[Mathematical formulation](MODEL.md) · [Research citation](#cite-the-research)

## Install CapExp Desktop 0.2.1

**[Download for macOS](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/downloads/CapExp-macOS.zip)** · **[Download for Windows](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/downloads/CapExp-Windows.zip)** · [Checksums](downloads/SHA256SUMS.txt)

| Computer | Run after extracting the ZIP |
| --- | --- |
| Mac with Apple silicon or Intel | Double-click **Install CapExp.command** in Finder. |
| Windows 10 or 11, x64 | Double-click **Install CapExp.cmd** in File Explorer. |

1. Open your preferred desktop app once, sign in, then fully quit both desktop apps before installation. Either app is sufficient.
2. Download the ZIP for your computer using the links above, extract it and run the installer. Leave the window open while it downloads the software and performs a generator-trip test. The first run can take several minutes.
3. Open the **Start here** instructions shown when setup finishes. Restart the app and approve local tools if prompted.

These launchers are unsigned research previews. Your operating system or institution may restrict downloaded scripts. Review the [source](desktop/) and follow your organization's software policy. The installation needs internet access to GitHub, GitHub release assets and the Python package index. It uses your own account and requires no manual Python installation or shell commands.

### Ask for a first study

> Use CapExp to validate QuickCheck.json, run ANDES and check the finished job. Show the lost MW, frequency nadir, peak absolute RoCoF and whether the case passes.

The small 50 Hz test loses 0.5 MW and should pass near 49.987 Hz with a peak absolute RoCoF near 0.130 Hz/s. Open **CapExp → Checks** in your home folder to see the installation receipt and first HTML report.

> Use CapExp_System_Template.xlsx with its companion parameter file. Compare all three scenarios, their annualized costs, energy shares and storage needs. Run ANDES, explain the failed limits and give me the report path.

The larger example deliberately exercises the reporting of violations. A completed simulation may fail an engineering criterion. A case where the outage leaves no online synchronous generator is inconclusive in this version.

### Connect the desktop app

| App | What to check after restarting |
| --- | --- |
| ChatGPT desktop | In a local conversation, choose **CapExp Desktop** in the @ menu. If needed, open **Plugins**, choose the local source shown by setup and select **Install**. The installer uses the Codex plugin command when available. |
| Claude Desktop | Look for **capexp-desktop** among local tools. If Claude was missing at setup, open it once, quit fully and run the installer again. |
| Either | Ask the assistant to call `capexp_systems`. Check that it reports the Inputs folder and the two test systems. Local tool availability depends on the app version and administrator settings. |

For more detail see [OpenAI's local plugin guide](https://developers.openai.com/plugins/build/plugins) and [Claude Desktop local server setup](https://modelcontextprotocol.io/docs/develop/connect-local-servers). Each app uses its own account. CapExp makes no external LLM API calls. The numerical simulation runs locally. Your chat provider can process prompts and tool responses. Use only data approved for that service.

### What the installer sets up

- A private Python 3.12 installation under `~/.capexp` using [uv](https://docs.astral.sh/uv/), along with NumPy, pandas, SciPy, openpyxl, ANDES 2.0.0 and the MCP Python SDK. The installer checks the uv and CapExp downloads against embedded SHA-256 values.
- **Planning uses SciPy and HiGHS. PyPSA is not required.** ANDES provides the AC initialization, generator trip and time-domain checks.
- A local tool server shared by both clients. The server communicates over standard input and output. It starts on demand and accepts grid filenames inside the Inputs folder.
- A personal ChatGPT plugin catalog entry and, when Claude is detected, a Claude Desktop configuration entry. Setup backs up changed settings alongside the originals. Existing templates, unrelated settings and study folders are preserved.

### Bring your own grid

Place an Excel workbook or system JSON in **CapExp → Inputs** under your home folder. Ask the assistant to validate it and generate an ANDES parameter template. Review the parameters and keep `my_grid.xlsx` and `my_grid.andes.json` together. Ask for a planning-only study when you have no dynamic data. Results are stored by job ID in **CapExp → Runs**. Keep the job ID for follow-up questions.

> For my_grid.xlsx, compare minimum renewable energy shares of 60% and 75% with at least 15 MW of storage. Keep demand unchanged. Report solver gaps and total annual cost. Trip the largest dispatched synchronous unit at peak demand and check frequency limits with ANDES.

### Troubleshooting and removal

If setup stops, check the error in its window. It tests a full ANDES run before connecting the apps. If a client configuration needs review, check the message in **Start here**. Existing files with invalid JSON or conflicting CapExp entries are left unchanged. A repeat installation checks the existing release and keeps completed studies. If a launcher reports a checksum mismatch, download a fresh ZIP from this page.

To remove the desktop integration, uninstall CapExp Desktop in the ChatGPT plugin list, quit both apps, and remove only the `capexp-desktop` entries in `~/.agents/plugins/marketplace.json` and Claude's `claude_desktop_config.json` if present. Remove `~/.capexp` once you no longer need the runtime. The separate `~/CapExp` folder holds your data and results. On Windows, `~` means your user profile.

## Optional command-line workflow

Skip this section if you use the desktop installers. The [standalone Python kit](https://github.com/XinFang88/CapExp_Agent/raw/refs/heads/main/downloads/CapExp-Python-0.1.0.zip) contains the original numerical program, templates and requirements. Extract it, open a terminal there and use an activated Python 3.12 environment.

```sh
python -m pip install -r requirements.txt
python CapExp.py grid CapExp_System_Template.xlsx --validate
python CapExp.py grid CapExp_System_Template.xlsx --out demo
```

The validation command checks the data. The final command optimizes the portfolios and runs ANDES because the companion JSON file is present. Initial model preparation can take several minutes. Choose a fresh output directory for each run.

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

### Questions to try in ChatGPT or Claude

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

The [research notebook](https://github.com/XinFang88/Capacity_Expansion/blob/3d5898ad38aee178875012140325bded0cf0abe1/Capacity39_final.ipynb) builds the planning problem with PyPSA and calls Gurobi. CapExp Agent has its own [explicit mathematical formulation](MODEL.md) in Python. Its custom-grid solver uses SciPy and HiGHS. Its IEEE 39-bus mode also has a structured solver for longer horizons. Neither PyPSA nor a Gurobi license is needed to run the agent. ANDES is used for the custom-grid time-domain step after planning.

The planning model uses DC network constraints, annualized investment and operating cost. The synthetic day represents 8,760 hours through weighting. It cannot establish chronological full-year performance. For custom systems the ANDES step constructs a dynamic AC operating point for the selected contingency. Review headroom, power, energy and MVA limits alongside nadir, RoCoF and post-event frequency. One simulated contingency cannot establish system-wide security.

The [IEEE 39-bus workflow](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/references/study.md) uses a separate aggregate frequency calculation. See [benchmark input options](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/references/inputs.md) and [reserve checks](https://github.com/XinFang88/CapExp_Agent/blob/main/skills/capexp/references/reserve.md). The example controls are illustrative. Exact reproduction of published dynamic traces requires the original calibrated dynamic data.

### Development

The numerical source lives in `skills/capexp/`. The desktop bridge and installers live in `desktop/`. Use `python tools/check.py` to run the model regression suite. To build the installers, run `python desktop/build.py`. In a development environment with the numerical requirements and `mcp>=1.25,<2`, run `python desktop/check.py` to test the packaged workflow, protocol, settings merges and ANDES response. See [the installer design and tests](desktop/README.md).

## Cite the research

P. Basnet and X. Fang, “[Frequency Stability Constrained Capacity Expansion Planning through Virtual Inertia and Droop Capacities Allocation of IBRs](https://ieeexplore.ieee.org/abstract/document/11562562),” *2026 IEEE/PES Transmission and Distribution Conference and Exposition (T&D)*, Chicago, IL, USA, May 2026. [DOI 10.1109/TD48022.2026.11562562](https://doi.org/10.1109/TD48022.2026.11562562).

[IEEE Xplore](https://ieeexplore.ieee.org/abstract/document/11562562) · [BibTeX](citation.bib) · [GitHub citation metadata](CITATION.cff)

The capacity expansion model and benchmark data are adapted from [Capacity_Expansion](https://github.com/XinFang88/Capacity_Expansion/tree/3d5898ad38aee178875012140325bded0cf0abe1). The original [BSD 3-Clause notice](LICENSE) is retained. Dynamic simulation uses [ANDES](https://docs.andes.app/).
