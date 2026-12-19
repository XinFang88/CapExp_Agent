"""Run the CapExp regression programs from a temporary working directory."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "capexp"


def main():
    with tempfile.TemporaryDirectory() as cwd:
        for script in ("verify", "verify_reserve", "verify_system", "verify_primary", "verify_ieee39", "verify_dynamics", "verify_topology"):
            print("Running", script, flush=True)
            subprocess.run([sys.executable, str(SKILL / "scripts" / (script + ".py"))],
                           cwd=cwd, check=True)
        grid = str(SKILL / "assets" / "CapExp_System_Template.xlsx")
        for command in ([ROOT / "CapExp.py", "grid"], [SKILL / "scripts" / "plan.py", "--system"]):
            raw = subprocess.check_output([sys.executable, *command, grid, "--validate"], cwd=cwd)
            result = json.loads(raw)
            if result["scenarios"] != ["Reference", "Clean68", "Growth"]:
                raise RuntimeError("Unexpected template results")
            ieee = ROOT / "cases" / "ieee39" / "input_data" / "CapExp_IEEE39_Template.xlsx"
            raw = subprocess.check_output([sys.executable, *command, ieee, "--validate"], cwd=cwd)
            check = json.loads(raw)
            if check["scenarios"] != ["PV50", "PV40", "PV30"] or check["rows"]["Profiles"] != 8760:
                raise RuntimeError("Unexpected IEEE 39-bus workbook")
            solar = ieee.with_name("IEEE39_SolarE50_Open.xlsx")
            raw = subprocess.check_output([sys.executable, *command, solar, "--primary-response", "--validate"], cwd=cwd)
            case = json.loads(raw)
            if (case["scenarios"] != ["SolarE50"] or case["rows"]["Profiles"] != 8760
                    or case["uncapped_solar_buses"] != ["30", "32", "34", "37"]
                    or not case["primary_response"] or case["targets"][0]["basis"] != "energy"):
                raise RuntimeError("Unexpected SolarE50 workbook")
        print("Both interfaces recognized all three workbooks and seven scenarios.")


if __name__ == "__main__":
    main()
