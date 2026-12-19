# Topology integration checks

The topology integration was exercised with the supplied synthetic three-bus example, a separate four-bus ring with parallel circuits, a single bus with a leading-zero identifier, and an extended five-bus input. The three-bus example's Reference, Clean68 and Growth scenarios all generated added and installed views.

Passed checks:

- Eight topology regressions: bus totals against solved generation/storage MW, output formats, identical positions across scenarios, scenario load scaling, regeneration without changing economics, arbitrary IDs, empty storage, parallel lines, explicit plotting failure, partial infeasibility, reserved report filenames, and standalone CLI compatibility.
- Existing benchmark model, reserve and custom-system suites: 23 checks.
- Five desktop checks covering launcher contents, configuration merging, preservation of existing files, upgrades, both client command formats, and a real custom planning job. The desktop response exposes the topology viewer, combined PDF, scenario figures and saved load table.
- Both standalone and modular interfaces validate the Excel template.
- Six scenario/view combinations in the offline viewer execute in a JavaScript DOM harness. PNGs were visually inspected; PDF and SVG files were checked. A full browser rendering test was unavailable in the execution environment.
- Updated distribution archives pass ZIP integrity and manifest checks; all listed SHA-256 checksums match their downloads.

ANDES 2.0.0 was unavailable in the execution environment, and dependency installation did not provide it. Three existing time-domain checks and the desktop real-trip check therefore could not pass here. The missing-simulator path retains solved economics and generated topology figures and marks dynamics inconclusive. No time-domain validation is claimed for this update. The existing macOS/Windows installation workflow will exercise the packaged real-trip path where the declared dependencies are installed.
