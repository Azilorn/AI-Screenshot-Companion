# PyInstaller: AI-Screenshot-Companion.exe (the window) and ai-screenshot-companion-cli.exe
# (companion.py's commands) in one folder, sharing one _internal. Run by build.py.
import os
from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct,
                                                 StringTable, VarFileInfo, VarStruct, VSVersionInfo)

SOURCE = Path(SPECPATH)
VERSION = (SOURCE / "VERSION").read_text(encoding="utf-8").strip()
NUMBERS = tuple((list(map(int, VERSION.split("."))) + [0, 0, 0])[:4])
DATA = [(str(SOURCE / name), ".") for name in ("index.html", "app.js", "style.css", "VERSION", "companion.ico")]
TEST = bool(os.environ.get("ASC_TEST"))  # set by build.py --test
if TEST:
    DATA.append((str(SOURCE / "build" / "test-variant"), "."))  # store.TEST looks for it


NAME = "AI-Screenshot-Companion"


def program(script, name, console):
    # The packaging tools are only optional imports of cffi, and would bring licences with them.
    analysis = Analysis([str(SOURCE / script)], pathex=[str(SOURCE)], datas=DATA,
                        excludes=["setuptools", "packaging", "_distutils_hack"])
    words = {"CompanyName": "Azilorn", "FileDescription": NAME, "ProductName": NAME,
             "FileVersion": VERSION, "ProductVersion": VERSION, "OriginalFilename": f"{name}.exe"}
    version = VSVersionInfo(
        ffi=FixedFileInfo(filevers=NUMBERS, prodvers=NUMBERS),
        kids=[StringFileInfo([StringTable("040904B0", [StringStruct(*each) for each in words.items()])]),
              VarFileInfo([VarStruct("Translation", [1033, 1200])])])
    exe = EXE(PYZ(analysis.pure), analysis.scripts, exclude_binaries=True, name=name,
              console=console, icon=str(SOURCE / "companion.ico"), version=version)
    return [exe, analysis.binaries, analysis.datas]


COLLECT(*program("app.py", NAME, False),
        *program("companion.py", "ai-screenshot-companion-cli", True),
        name=f"{NAME}-Test" if TEST else NAME)
