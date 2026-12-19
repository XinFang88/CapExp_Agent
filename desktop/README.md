# CapExp Desktop installer and local tools

The [user guide](../README.md) links to the two launchers. The macOS archive contains a Bash executable with its executable bit set. The Windows archive contains one batch file that uses built-in Windows PowerShell. Both fetch the versioned desktop payload and the appropriate uv release from GitHub. These are online installers.

## Frequency-constrained planning

Pass `primary_response=True` to both `capexp_validate` and `capexp_run`. Use a workbook or JSON grid with a Frequency row. Check the `primary` summary in `capexp_results` and use `capexp_table` for hourly settings, contingency results and the event trace. The [formulation and assumptions](../skills/capexp/references/primary.md) describe the aggregate bounds and interpretation of inverter gains. ANDES validation requires a separate study.

## Startup sequence

1. The launcher verifies both archives with SHA-256 before running them. Version and download digests for [uv 0.10.12](https://github.com/astral-sh/uv/releases/tag/0.10.12) are in [uv.json](uv.json).
2. uv obtains CPython 3.12 under the user's home directory. The launcher's temporary environment starts [install.py](install.py) from the checked payload. A separate environment in the release directory holds the server, solver and simulator dependencies. Setup checks dependency compatibility with uv. The dependency ranges allow compatible wheels to differ across systems.
3. [probe.py](probe.py) starts an actual MCP client and a local standard-input/output server in a temporary study folder. It validates both Excel workbooks, dispatches the two-bus test, checks AC initialization, the 0.5 MW trip and output traces, and retrieves bus metrics. If the test fails, setup stops before desktop registration.
4. Setup saves the report, creates missing input examples and registers the tools. No desktop app credentials or model API keys are required. The client may request trust or tool approval. The receipt describes the computer's local setup. A successful test does not confirm that a specific chat client has approved a connection.

## Integration details

- ChatGPT uses a [personal plugin marketplace](https://developers.openai.com/plugins/build/plugins) in `~/.agents/plugins/marketplace.json`. The portable plugin has an absolute Python command and stdio server arguments generated for that computer. The optional Codex CLI checks installation and enablement.
- Claude Desktop uses the [local server configuration](https://modelcontextprotocol.io/docs/develop/connect-local-servers). Setup detects the usual macOS Application Support directory or Windows roaming profile, including the Windows Store package's roaming profile. First open and then quit Claude so its profile exists. Setup skips a missing Claude profile.
- Both use the same [server](server.py). It accepts simple filenames in `~/CapExp/Inputs` and creates independent studies under `~/CapExp/Runs`. Workbooks support data values only. Copy your grid into Inputs and use the tool to draft matching dynamics before calibrating the parameters.
- `CapExp_System_Template.xlsx` (three buses), `CapExp_IEEE39_Template.xlsx` (nameplate shares) and `IEEE39_SolarE50_Open.xlsx` (exact annual solar energy) are installed in `~/CapExp/Inputs`. If an installed IEEE template differs, the installer keeps it and adds a versioned copy. For SolarE50 use `primary_response=True` and `andes="off"` to reproduce the reserve study. Use the new workbook for battery sizing without upper limits. Explicit benchmark runs retain the original caps. The IEEE workbook runs 8,760 hours per scenario with the aggregate screen by default. Select primary response to schedule upward reserve in the optimization. Its planning data are independent of the separate research ANDES decks.
- Jobs run in a separate local process. The assistant polls by job ID rather than waiting on an open chat request. The job folder retains inputs, effective overrides, state and logs. A failed event can leave usable planning data. A missing or incomplete simulation is inconclusive.
- When changing a JSON configuration the installer keeps a sibling backup with a `.before-capexp-` suffix. Treat these backups as sensitive. Invalid settings, conflicting entries and user-edited example files are preserved. The installer does not change global Python or shell startup files.

## Maintenance

Build with Python 3.12 using `python desktop/build.py` from the project root. The code reads the engine files from an explicit allowlist, and embeds the payload hash in both launchers. Publish the versioned payload, launchers and updated checksums together. Keep old versioned payloads available to old launchers.

For development tests, install the requirements in the desktop payload, then run `python desktop/check.py`. It checks the launchers, config merge and backup behavior, workbook validation, custom targets, rejected paths, the two client command formats, and the full QuickCheck simulation. Use `python tools/check.py` for the core model tests.

The standalone Python and ChatGPT kits are version 0.1.5 and include automatic topology figures. Desktop 0.2.6 also returns the topology viewer, PDF and scenario figure paths. Older downloads remain historical artifacts. Please cite the [published paper](../CITATION.cff).
