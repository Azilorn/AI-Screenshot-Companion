"""Builds the program into dist/AI-Screenshot-Companion and its installer into dist/.

python build.py [--no-installer] [--test]

Uses build/venv, and makes it from requirements.txt if it is not there. Needs Inno Setup for
the installer: build/inno/ISCC.exe, or iscc on PATH. It also writes dist/SHA256SUMS.txt with the
installer's checksum. --test makes dist/AI-Screenshot-Companion-Setup-Test.exe, which installs as
"AI-Screenshot-Companion Test", apart from the real one. Its program, in
dist/AI-Screenshot-Companion-Test, keeps its data in "AI-Screenshot-Companion Test Files" and uses
port 8797.
"""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
BUILD = SOURCE / "build"
DIST = SOURCE / "dist"
PYTHON = BUILD / "venv" / "Scripts" / "python.exe"
NAME = "AI-Screenshot-Companion"


def inno() -> str | None:
    bundled = BUILD / "inno" / "ISCC.exe"
    return str(bundled) if bundled.is_file() else shutil.which("iscc")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="build.py", description=f"Builds {NAME} and its installer.")
    parser.add_argument("--no-installer", action="store_true", help=f"only dist/{NAME}")
    parser.add_argument("--test", action="store_true", help=f'the installer of "{NAME} Test"')
    args = parser.parse_args(argv)
    if os.name != "nt":
        print(f"{NAME} can only be built on Windows.", file=sys.stderr)
        return 1
    compiler = None if args.no_installer else inno()
    if not args.no_installer and not compiler:
        print(f"Inno Setup is missing: unpack it to {BUILD / 'inno'}, or use --no-installer.",
              file=sys.stderr)
        return 1
    version = (SOURCE / "VERSION").read_text(encoding="utf-8").strip()
    if not PYTHON.is_file():
        subprocess.run([sys.executable, "-m", "venv", str(BUILD / "venv")], check=True)
        subprocess.run([str(PYTHON), "-m", "pip", "install", "--index-url", "https://pypi.org/simple",
                        "-r", str(SOURCE / "requirements.txt")], check=True)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.pop("ASC_TEST", None)
    program = DIST / (f"{NAME}-Test" if args.test else NAME)
    if args.test:
        BUILD.mkdir(exist_ok=True)
        (BUILD / "test-variant").write_text("The test variant\n", encoding="utf-8")
        env["ASC_TEST"] = "1"
    subprocess.run([str(PYTHON), "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
                    "--distpath", str(DIST), "--workpath", str(BUILD / ("work-test" if args.test else "work")),
                    str(SOURCE / "companion.spec")], env=env, check=True)
    print(f"Built {program}")
    if compiler:
        extra = ["/DTest"] if args.test else []
        subprocess.run([compiler, "/Q", f"/DAppVersion={version}", *extra,
                        str(SOURCE / "installer.iss")], check=True)
        setup = DIST / f"{NAME}-Setup{'-Test' if args.test else ''}.exe"
        print(f"Built {setup}")
        if not args.test:
            checksum = hashlib.sha256(setup.read_bytes()).hexdigest()
            (DIST / "SHA256SUMS.txt").write_text(f"{checksum}  {setup.name}\n", encoding="utf-8",
                                                 newline="\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as problem:
        sys.exit(problem.returncode)
