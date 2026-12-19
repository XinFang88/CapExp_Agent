"""Build the two downloadable archives from tracked inputs. No network access."""
import hashlib
import json
import os
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "capexp"
VERSION = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))["version"]
DIST = ROOT / "downloads"


def pack(kind, files):
    target = DIST / f"CapExp-{kind}-{VERSION}.zip"
    with tempfile.TemporaryDirectory(dir=DIST) as tmp:
        out = Path(tmp) / target.name
        with ZipFile(out, "w") as z:
            for name, src in sorted(files.items()):
                if src.is_symlink() or not src.is_file() or ROOT not in src.resolve().parents:
                    raise RuntimeError(f"Unexpected input {src}")
                info = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                z.writestr(info, src.read_bytes(), compress_type=ZIP_DEFLATED)
        with ZipFile(out) as z:
            if z.testzip() is not None or set(z.namelist()) != set(files):
                raise RuntimeError(f"Failed to verify {target.name}")
        os.replace(out, target)
    return target


def main():
    DIST.mkdir(exist_ok=True)
    if (ROOT / "requirements.txt").read_bytes() != (SKILL / "requirements.txt").read_bytes():
        raise RuntimeError("Synchronize plugin and CLI dependencies before packaging")
    allowed = (ROOT / "tools" / "plugin-files.txt").read_text(encoding="utf-8").splitlines()
    plugin = {name: ROOT / name for name in allowed}
    cli = {name: ROOT / name for name in ("CapExp.py", "README.md", "TOPOLOGY.md", "LICENSE", "requirements.txt", "pyproject.toml")}
    for name in ("CapExp_System_Example.json", "CapExp_System_Template.xlsx", "CapExp_System_Template.andes.json"):
        cli[name] = SKILL / "assets" / name
    cli["docs/CapExp_Topology_Example.png"] = ROOT / "docs/CapExp_Topology_Example.png"
    pack("ChatGPT", plugin)
    pack("Python", cli)
    outputs = sorted(DIST.glob("*.zip"))
    hashes = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in outputs]
    (DIST / "SHA256SUMS.txt").write_bytes(("\n".join(hashes) + "\n").encode())
    print("\n".join(hashes))


if __name__ == "__main__":
    main()
