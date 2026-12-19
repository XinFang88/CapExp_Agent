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
        for script in ("verify", "verify_reserve", "verify_system", "verify_dynamics", "verify_topology"):
            print("Running", script, flush=True)
            subprocess.run([sys.executable, str(SKILL / "scripts" / (script + ".py"))],
                           cwd=cwd, check=True)
        grid = str(SKILL / "assets" / "CapExp_System_Template.xlsx")
        for command in ([ROOT / "CapExp.py", "grid"], [SKILL / "scripts" / "plan.py", "--system"]):
            raw = subprocess.check_output([sys.executable, *command, grid, "--validate"], cwd=cwd)
            result = json.loads(raw)
            if result["scenarios"] != ["Reference", "Clean68", "Growth"]:
                raise RuntimeError("Unexpected template results")
        print("Both interfaces recognized all three example scenarios.")


if __name__ == "__main__":
    main()
