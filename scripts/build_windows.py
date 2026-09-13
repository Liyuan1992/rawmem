"""Build from an explicit resource allowlist; never bundle local runtime data."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--onefile", "--windowed", "--name", "rawmem",
        "--paths", str(ROOT / "src"),
        "--specpath", str(ROOT / "build"),
        "--distpath", str(ROOT / "dist"),
        "--workpath", str(ROOT / "build" / "pyinstaller"),
        *[arg for name in ("manifest.json", "background.js", "options.js", "options.html")
          for arg in ("--add-data", f"{ROOT / 'extension' / name};extension")],
        "--hidden-import", "zstandard",
        str(ROOT / "scripts" / "desktop_entry.py"),
    ], check=True, cwd=ROOT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
